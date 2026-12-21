"""Phase 2: evidence-based improvement recommendations from local Codex reviews.

The store retains bounded finding categories, not review text, code, or prompts.
A category is a heuristic signal for a human to verify, never a merge criterion.
"""

import hashlib
import json
import re
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

from goat import events

# Conservative, multi-label keyword classification. Never persist raw summaries,
# file names or evidence. Unknown themes remain unclassified.
THEMES = {
    "testing": (r"\b(?:tests?|regressions?|coverage|fixtures?|assertions?)\b",
                "Add a regression-test checklist to implementation and review instructions."),
    "security": (r"\b(?:secrets?|credentials?|permissions?|authorization|authentication|injection|security|tokens?)\b",
                 "Review permission boundaries and add security-focused regression tests."),
    "reliability": (r"\b(?:timeouts?|retr(?:y|ies)|exceptions?|error handling|crashes?|failover|race conditions?|deadlocks?|concurren\w*)\b",
                    "Add failure, retry and interruption cases to the implementation checklist."),
    "data integrity": (r"\b(?:data loss|corrupt\w*|duplicates?|idempotenc\w*|transactions?|migrations?|stale)\b",
                       "Review data invariants and require tests for repeated and interrupted operations."),
    "compatibility": (r"\b(?:backward compatib\w*|breaking changes?|compatibility|legacy|deprecat\w*)\b",
                      "Require compatibility and upgrade-path evidence for changes to existing interfaces."),
    "performance": (r"\b(?:performance|latency|memory leak|quadratic|n\+1|rate limits?|resource exhaustion)\b",
                    "Add representative workload measurements and resource-limit tests."),
}
PRIORITIES = ("P0", "P1", "P2", "P3", "P4")
MIN_ISSUES = 2
DEFAULT_DAYS = 30


def categories(findings):
    """Unique category/priority pairs observed in a revision; a finding can match several themes."""
    found = set()
    for finding in findings:
        summary = finding["summary"]
        priority = finding["priority"]
        if priority not in PRIORITIES:
            raise ValueError("unknown finding priority")
        matched = [name for name, (pattern, _) in THEMES.items() if re.search(pattern, summary, re.I)]
        found.update((name, priority) for name in matched or ["unclassified"])
    return sorted(found)


def record(store, repo, issue, expected, judgement, at=None):
    """Capture the first substantive, current review of a PR head/base pair.

    Operational holds without findings (timeouts, malformed results, missing evidence)
    are excluded. Re-review of an unchanged revision adds no sample.
    Caller checks the head and base again before invoking this function.
    """
    if judgement.action == "hold" and not judgement.findings:
        return False
    if judgement.action not in ("pass", "return", "hold"):
        raise ValueError("unknown review decision")
    at = at or events.now_text()
    event = events.make_event(repo=repo, issue=issue, at=at, review_sha=expected.head_sha)
    if repo.casefold() != expected.repo.casefold() or isinstance(expected.pr, bool) or not isinstance(expected.pr, int) or expected.pr <= 0:
        raise ValueError("review observation does not match repository or PR")
    base_digest = hashlib.sha256(expected.base.encode("utf-8")).hexdigest()
    tags = json.dumps(categories(judgement.findings), separators=(",", ":"))
    cursor = store.db.execute(
        "INSERT OR IGNORE INTO review_observations "
        "(repo, issue, pr, head_sha, base_digest, at, decision, categories) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (event["repo"].lower(), event["issue"], expected.pr, expected.head_sha, base_digest, at, judgement.action, tags))
    store.db.commit()
    return cursor.rowcount == 1


def read(path, since, until, repo=None):
    """Read an existing DB without creating or migrating it. Distinguish absence from errors."""
    path = Path(path)
    if not path.exists():
        return [], "no database"
    db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)
    try:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='review_observations'").fetchone():
            return [], "no observations table"
        sql = ("SELECT repo, issue, pr, head_sha, base_digest, at, decision, categories "
               "FROM review_observations WHERE at >= ? AND at <= ?")
        args = [since, until]
        if repo is not None:
            sql += " AND repo = ? COLLATE NOCASE"
            args.append(repo)
        sql += " ORDER BY at, repo, issue, pr, head_sha, base_digest"
        db.row_factory = sqlite3.Row
        rows = [dict(row) for row in db.execute(sql, args)]
        for row in rows:
            row["categories"] = json.loads(row["categories"])
        return rows, "ok"
    finally:
        db.close()


def summarize(rows):
    """Measure recurrence by distinct repository/issue pairs, never by repeated review runs."""
    issues = {(row["repo"].lower(), row["issue"]) for row in rows}
    buckets = {}
    for row in rows:
        key = (row["repo"].lower(), row["issue"])
        for theme, priority in row["categories"]:
            bucket = buckets.setdefault(theme, {"issues": set(), "priority_issues": {}})
            bucket["issues"].add(key)
            bucket["priority_issues"].setdefault(priority, set()).add(key)
    results = []
    for theme, bucket in buckets.items():
        count = len(bucket["issues"])
        results.append({
            "theme": theme,
            "issues": count,
            "priority_issue_counts": {p: len(keys) for p, keys in sorted(bucket["priority_issues"].items())},
            "sources": [{"repo": repo, "issue": issue} for repo, issue in sorted(bucket["issues"])],
            "recommendation": THEMES[theme][1] if theme in THEMES and count >= MIN_ISSUES else None,
        })
    return {
        "reviewed_revisions": len(rows),
        "reviewed_issues": len(issues),
        "themes": sorted(results, key=lambda row: (-row["issues"], row["theme"])),
    }


def report(path=None, repo=None, days=DEFAULT_DAYS, now=None):
    """Versioned read-only report for the CLI and a later dashboard."""
    now = now or datetime.now(timezone.utc)
    if not isinstance(days, int) or isinstance(days, bool) or days < 1 or days > 36500:
        raise ValueError("days must be between 1 and 36500")
    since = events.now_text(now - timedelta(days=days))
    until = events.now_text(now)
    rows, status = read(path or events.EVENTS_FILE, since, until, repo)
    return {
        "version": 1, "repository": repo, "since": since, "until": until, "data_status": status,
        "minimum_distinct_issues": MIN_ISSUES,
        "method": "Keyword-based categories from substantive Codex reviews; first observation per PR head/base.",
        **summarize(rows),
    }


def text_lines(result):
    lines = [
        "GOAT AI | Learning report",
        "Repository: {} | {} to {}".format(result["repository"] or "all repos", result["since"], result["until"]),
        "Data: {} | {} reviewed revisions across {} issues".format(
            result["data_status"], result["reviewed_revisions"], result["reviewed_issues"]),
        result["method"],
    ]
    if not result["themes"]:
        lines.append("No categorized findings in this window. This does not prove the reviews were defect-free.")
    for theme in result["themes"]:
        counts = ", ".join("{}: {}".format(p, n) for p, n in theme["priority_issue_counts"].items())
        lines.append("{} — {} distinct issues ({})".format(theme["theme"], theme["issues"], counts))
        lines.append("  Sources: " + ", ".join("{}#{}".format(s["repo"], s["issue"]) for s in theme["sources"]))
        if theme["recommendation"]:
            lines.append("  Proposed improvement: " + theme["recommendation"])
    lines.append("Advisory only. Inspect source reviews before changing instructions; no changes were made.")
    return lines
