"""T13: the local event store. A small sqlite3 log of what the coordinator and the agents decided, for the terminal view
(goat.py tui) and for a person who wants the history.

GitHub stays the authority. An event records a decision that was made there, so nothing here decides anything, and a
lost or deleted store changes no issue or PR. Each event has only these fields: repository, issue number, time, role,
provider, duration, review head SHA, decision and a short reason. Raw prompts, agent output and credentials are never
stored: the reason is cut to 200 characters and token-like strings are replaced before it is written.

The review_observations table retains bounded learning categories from current Codex reviews. The model_runs table
tracks operational accounting and the improvement_decisions table records owner decisions. See goat/learning.py,
goat/operations.py and goat/improvements.py.
No raw finding summary, path, diff or evidence is written to that table.

Events are deduplicated: the same repository, issue, time, role, decision and review SHA is stored once, so a retried
write does not count twice.
"""

import hashlib
import json
import os
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from goat.config import LOCAL_DIR

EVENTS_FILE = os.path.join(LOCAL_DIR, "events.sqlite3")
MAX_REASON = 200
MAX_TEXT = 80
SHA = re.compile(r"^[0-9a-f]{40}$")
TIME = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
# Token shapes that must never reach the store: GitHub and OpenAI keys, bearer tokens, and KEY=value secrets.
SECRETS = [
    re.compile(r"gh[pousr]_[A-Za-z0-9]{16,}"),
    re.compile(r"github_pat_[A-Za-z0-9_]{16,}"),
    re.compile(r"sk-[A-Za-z0-9_-]{16,}"),
    re.compile(r"(?i)bearer\s+\S+"),
    re.compile(r"(?i)\b([A-Z0-9_]*(?:TOKEN|SECRET|PASSWORD|API_KEY|KEY))=\S+"),
]

FIELDS = ("repo", "issue", "at", "role", "provider", "duration_seconds", "review_sha", "decision", "reason")

SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY,
    dedupe TEXT NOT NULL UNIQUE,
    repo TEXT,
    issue INTEGER,
    at TEXT NOT NULL,
    role TEXT,
    provider TEXT,
    duration_seconds REAL,
    review_sha TEXT,
    decision TEXT,
    reason TEXT
);
CREATE INDEX IF NOT EXISTS events_at ON events (at);

CREATE TABLE IF NOT EXISTS review_observations (
    repo TEXT NOT NULL,
    issue INTEGER NOT NULL,
    pr INTEGER NOT NULL,
    head_sha TEXT NOT NULL,
    base_digest TEXT NOT NULL,
    at TEXT NOT NULL,
    decision TEXT NOT NULL,
    categories TEXT NOT NULL,
    PRIMARY KEY (repo, issue, pr, head_sha, base_digest)
);
CREATE INDEX IF NOT EXISTS review_observations_at ON review_observations (at);

CREATE TABLE IF NOT EXISTS model_runs (
    id TEXT PRIMARY KEY,
    repo TEXT NOT NULL,
    issue INTEGER,
    role TEXT NOT NULL,
    provider TEXT NOT NULL,
    model TEXT NOT NULL,
    started TEXT NOT NULL,
    finished TEXT,
    outcome TEXT,
    reserved INTEGER,
    reported INTEGER,
    input_tokens INTEGER,
    output_tokens INTEGER,
    cached_tokens INTEGER,
    cache_write_tokens INTEGER
);
CREATE INDEX IF NOT EXISTS model_runs_started ON model_runs(started);

CREATE TABLE IF NOT EXISTS improvement_decisions (
    id TEXT PRIMARY KEY,
    theme TEXT NOT NULL,
    repo TEXT,
    recommendation TEXT NOT NULL,
    decided_at TEXT NOT NULL,
    days INTEGER NOT NULL,
    status TEXT NOT NULL,
    baseline TEXT NOT NULL,
    implemented_at TEXT,
    commit_sha TEXT
);


"""


def redact(text):
    """The text with token-like strings replaced, and cut to MAX_REASON characters on one line."""
    cleaned = re.sub(r"[\x00-\x1f\x7f]+", " ", str(text or "")).strip()
    for pattern in SECRETS:
        cleaned = pattern.sub("[redacted]", cleaned)
    return cleaned[:MAX_REASON]


def _short(value, name):
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip() or len(value) > MAX_TEXT:
        raise ValueError("{} must be text of 1 to {} characters".format(name, MAX_TEXT))
    return value.strip()


def make_event(repo, issue, at, role=None, provider=None, duration_seconds=None, review_sha=None, decision=None,
               reason=None):
    """A checked event dict. Raises ValueError for values that would make the log misleading."""
    if not _short(repo, "repo"):
        raise ValueError("repo is required")
    if isinstance(issue, bool) or not isinstance(issue, int) or issue <= 0:
        raise ValueError("issue must be a positive issue number")
    if not isinstance(at, str) or not TIME.match(at):
        raise ValueError("at must be a UTC time like 2026-12-18T09:00:00Z")
    if duration_seconds is not None:
        if isinstance(duration_seconds, bool) or not isinstance(duration_seconds, (int, float)) \
                or duration_seconds < 0:
            raise ValueError("duration_seconds must be zero or more")
        duration_seconds = float(duration_seconds)
    if review_sha is not None and not SHA.match(review_sha):
        raise ValueError("review_sha must be a 40-character lowercase commit SHA")
    return {
        "repo": _short(repo, "repo"),
        "issue": issue,
        "at": at,
        "role": _short(role, "role"),
        "provider": _short(provider, "provider"),
        "duration_seconds": duration_seconds,
        "review_sha": review_sha,
        "decision": _short(decision, "decision"),
        "reason": redact(reason) if reason else None,
    }


def dedupe_key(event):
    """The same decision with the same reason about the same issue, time and revision gets the same key, so a retried
    write is stored once. A different reason in the same second is a different decision and is kept."""
    basis = json.dumps([event["repo"], event["issue"], event["at"], event["role"], event["decision"],
                        event["review_sha"], event["reason"]], sort_keys=True)
    return hashlib.sha256(basis.encode("utf-8")).hexdigest()


def now_text(moment=None):
    return (moment or datetime.now(timezone.utc)).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class EventStore:
    """The sqlite3 file. Use as a context manager, or call close()."""

    def __init__(self, path=None):
        self.path = path or EVENTS_FILE
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        self.db = sqlite3.connect(self.path, timeout=5)
        self.db.executescript(SCHEMA)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def close(self):
        self.db.close()

    def record(self, event):
        """Stores a checked event (see make_event). Returns True when it was new, False when it was already stored."""
        cursor = self.db.execute(
            "INSERT OR IGNORE INTO events (dedupe, repo, issue, at, role, provider, duration_seconds, review_sha, "
            "decision, reason) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (dedupe_key(event), event["repo"], event["issue"], event["at"], event["role"], event["provider"],
             event["duration_seconds"], event["review_sha"], event["decision"], event["reason"]))
        self.db.commit()
        return cursor.rowcount == 1

    def recent(self, limit=50, repo=None, issue=None):
        """The newest events first, as dicts with FIELDS. Optionally only one repo, or one issue of it."""
        query = "SELECT " + ", ".join(FIELDS) + " FROM events"
        clauses, values = [], []
        if repo is not None:
            clauses.append("repo = ?")
            values.append(repo)
        if issue is not None:
            clauses.append("issue = ?")
            values.append(issue)
        if clauses:
            query += " WHERE " + " AND ".join(clauses)
        query += " ORDER BY at DESC, id DESC LIMIT ?"
        values.append(max(1, int(limit)))
        return [dict(zip(FIELDS, row)) for row in self.db.execute(query, values)]


def _read_only(query, values, path):
    if not os.path.exists(path):
        return []
    db = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True, timeout=5)
    try:
        rows = db.execute(query, values).fetchall()
    except sqlite3.Error:
        # A file that is not a store yet, or is locked by a writer, shows as no events rather than a crash.
        return []
    finally:
        db.close()
    return [dict(zip(FIELDS, row)) for row in rows]


def read_only_recent(limit=50, path=None):
    """The newest events from an existing store, opened read-only. [] when there is no store yet. Never creates one."""
    return _read_only("SELECT " + ", ".join(FIELDS) + " FROM events ORDER BY at DESC, id DESC LIMIT ?",
                      (max(1, int(limit)),), path or EVENTS_FILE)


def read_only_all(path=None):
    """Every event, oldest first, for analytics. Read-only, like read_only_recent. [] when there is no store."""
    return _read_only("SELECT " + ", ".join(FIELDS) + " FROM events ORDER BY at ASC, id ASC", (), path or EVENTS_FILE)
