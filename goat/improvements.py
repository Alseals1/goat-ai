"""Owner decisions on learning recommendations and before/after measurements.

This ledger is advisory. Implementation still requires a version-controlled
change and normal independent review. No agent can use the CLI to approve.
"""
import hashlib
import json
import os
import re
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

from goat import events, learning



def _now(moment=None):
    return (moment or datetime.now(timezone.utc)).astimezone(timezone.utc)


def _write_allowed(environ=None):
    if (os.environ if environ is None else environ).get("GOAT_HEADLESS") == "1":
        raise ValueError("only the owner may record improvement decisions")


def _theme_count(rows, theme):
    summary = learning.summarize(rows)
    return next((t["issues"] for t in summary["themes"] if t["theme"] == theme), 0)


def decide(theme, repo=None, days=30, approve=True, path=None, now=None, environ=None):
    _write_allowed(environ)
    now = _now(now)
    path = path or events.EVENTS_FILE
    if type(days) is not int or not 1 <= days <= 36500:
        raise ValueError("days must be between 1 and 36500")
    since, until = events.now_text(now - timedelta(days=days)), events.now_text(now)
    rows, _ = learning.read(path, since, until, repo)
    summary = learning.summarize(rows)
    match = next((t for t in summary["themes"] if t["theme"] == theme and t["recommendation"]), None)
    if not match:
        raise ValueError("theme must have a current recurring recommendation")
    baseline = {"issues": sorted({(r["repo"].lower(), r["issue"]) for r in rows}),
                "affected": match["issues"], "sources": match["sources"], "since": since, "until": until}
    # Evidence identity is scope + theme + distinct affected issues (independent of reruns).
    identity = json.dumps([repo.lower() if repo else None, theme, match["sources"]], sort_keys=True)
    identifier = hashlib.sha256(identity.encode()).hexdigest()[:20]
    status = "approved" if approve else "rejected"
    with events.EventStore(path) as store:
        cursor = store.db.execute("INSERT OR IGNORE INTO improvement_decisions "
                                  "(id,theme,repo,recommendation,decided_at,days,status,baseline)"
                                  " VALUES (?,?,?,?,?,?,?,?)",
                                  (identifier, theme, repo.lower() if repo else None, match["recommendation"],
                                   until, days, status, json.dumps(baseline)))
        store.db.commit()
        if cursor.rowcount == 0:
            raise ValueError("this recommendation already has an owner decision: " + identifier)
    return identifier


def implemented(identifier, commit, path=None, now=None, environ=None):
    """Owner attests that an approved improvement was shipped in a reviewed commit."""
    _write_allowed(environ)
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise ValueError("provide a full lowercase commit SHA")
    with events.EventStore(path) as store:
        cursor = store.db.execute("UPDATE improvement_decisions SET status='implemented', implemented_at=?, commit_sha=? "
                                  "WHERE id=? AND status='approved'",
                                  (events.now_text(_now(now)), commit, identifier))
        store.db.commit()
        if cursor.rowcount != 1:
            raise ValueError("no approved, unimplemented recommendation with that id")


def report(path=None, now=None):
    path = Path(path or events.EVENTS_FILE)
    if not path.exists():
        return {"version": 1, "improvements": []}
    db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)
    try:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='improvement_decisions'").fetchone():
            return {"version": 1, "improvements": []}
        db.row_factory = sqlite3.Row
        decisions = [dict(row) for row in db.execute("SELECT * FROM improvement_decisions ORDER BY decided_at,id")]
    finally:
        db.close()
    now = _now(now)
    for decision in decisions:
        baseline = json.loads(decision["baseline"])
        decision["baseline"] = {"reviewed_issues": len(baseline["issues"]), "affected": baseline["affected"],
                                "sources": baseline["sources"], "since": baseline["since"], "until": baseline["until"]}
        decision["after"] = None
        if decision["status"] != "implemented":
            continue
        start = datetime.strptime(decision["implemented_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        end = start + timedelta(days=decision["days"])
        rows, _ = learning.read(path, events.now_text(start), events.now_text(min(now, end)), decision["repo"])
        before = {tuple(key) for key in baseline["issues"]}
        fresh = [r for r in rows if r["at"] > decision["implemented_at"] and (r["repo"].lower(), r["issue"]) not in before]
        total = len({(r["repo"].lower(), r["issue"]) for r in fresh})
        affected = _theme_count(fresh, decision["theme"])
        decision["after"] = {"reviewed_issues": total, "affected": affected, "window_complete": now >= end,
                             "rate_percent": affected / total * 100 if total else None,
                             "note": "New issues only; observational comparison, not proof of causality."}
    return {"version": 1, "improvements": decisions}


def proposal_markdown(identifier, path=None, now=None):
    """Export a reviewed-scope backlog task for an approved owner decision."""
    decision = next((d for d in report(path, now)["improvements"] if d["id"] == identifier), None)
    if not decision or decision["status"] != "approved":
        raise ValueError("no approved, unimplemented recommendation with that id")
    baseline = decision["baseline"]
    lines = [
        "# Improvement proposal " + decision["id"], "", "## Evidence", "",
        "- Theme: " + decision["theme"],
        "- Scope: " + (decision["repo"] or "all repositories"),
        "- Baseline: {affected}/{reviewed_issues} observed issues in the recorded window.".format(**baseline),
        "- Source review issues:",
    ]
    lines += ["  - https://github.com/{repo}/issues/{issue}".format(**source) for source in baseline["sources"]]
    lines += ["", "## Proposed change", "", decision["recommendation"], "",
              "## Acceptance criteria", "",
              "- Inspect the original reviews and confirm the recurring problem before changing instructions.",
              "- Propose a focused, version-controlled change with regression tests or reproducible validation.",
              "- Follow normal independent review and CI; preserve all existing merge and approval rules.",
              "- After the reviewed change ships, the owner records its commit with "
              "`goat.py improvements --implemented {} <full-commit-sha>`.".format(identifier),
              "- Compare the next equal observation window and record whether recurrence fell.", "",
              "The theme is a keyword-based signal; the evidence may justify rejecting the proposed change."]
    return "\n".join(lines) + "\n"
