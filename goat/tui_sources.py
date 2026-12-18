"""T14: what the terminal view reads. `live_snapshot` reads the real state; `demo_snapshot` returns labeled fixtures for an
offline look (goat.py tui --demo). Both return the snapshot dict that goat/tui_model.py builds the view from.

Everything here is read-only. The coordinator's state, the heartbeat and the event log are read as files; the board is
read from GitHub with the `gh` login. When a board read fails, the last good rows are kept and marked stale with the
reason, so the view never shows an old board as if it were fresh.
"""

import json
import os
import shutil

from goat import coordinator, events, health, pause, views
from goat.config import COORDINATOR_STATE_FILE, ConfigError, load_board, project_env
from goat.github import GitHubClient, GitHubError

PROVIDER_COMMANDS = {"claude": "claude", "codex": "codex"}


def read_state(path=None):
    path = path or COORDINATOR_STATE_FILE
    try:
        with open(path) as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def providers():
    """Whether each review provider's command is on PATH. A missing one is shown as unavailable, with the reason."""
    rows = []
    for name, command in PROVIDER_COMMANDS.items():
        if shutil.which(command):
            rows.append({"name": name, "status": "ok", "detail": ""})
        else:
            rows.append({"name": name, "status": "unavailable", "detail": "{} is not on PATH".format(command)})
    return rows


def agents_from(state):
    rows = []
    for run in state.get("runs") or []:
        rows.append({"repo": os.path.basename(run.get("repoPath") or "") or "-", "role": run.get("role"),
                     "item": run.get("item"), "model": run.get("model"), "pid": run.get("pid"),
                     "since": run.get("startedAt"), "log": run.get("log")})
    return rows


def reviews_from(state):
    """The Codex passes waiting for the rest of their stack. Keys are "owner/name#issue" (F20); any other key is an
    old entry the coordinator has not migrated yet, and is left out."""
    rows = []
    for key, prs in (state.get("codexReviews") or {}).items():
        if "#" not in str(key):
            continue
        repo, issue = str(key).rsplit("#", 1)
        for pr, entry in (prs or {}).items():
            rows.append({"repo": repo, "issue": issue, "pr": pr, "head": str(entry.get("head") or ""),
                         "status": "Codex passed; waits for the other parts of the stack",
                         "reason": entry.get("reason")})
    return rows


def board_row(item, now):
    return {"id": item.id, "name": item.name, "stage": item.status or "-", "goat_status": item.goat_status,
            "next_step": views.next_step(item, now), "pr_url": item.pr_url}


def live_board(now, previous=None):
    """The board from GitHub for the project in this folder. On failure the previous rows stay, marked stale."""
    try:
        env = project_env()
        board = load_board(env)
        client = GitHubClient(board["repo"])
        items = views.goat_items(client, board)
    except (ConfigError, GitHubError, OSError) as error:
        kept = dict(previous or {"rows": [], "fetched_at": None})
        kept["error"] = str(error) or error.__class__.__name__
        return kept
    return {"rows": [board_row(item, now) for item in items], "fetched_at": now, "error": None,
            "repo": board["repo"]}


def live_snapshot(now, previous_board=None):
    heartbeat = health.read(health.HEARTBEAT_FILE)
    state_name, text = health.assess(heartbeat, now)
    paused_info = pause.read()
    state = read_state()
    board = live_board(now, previous_board)
    return {
        "demo": False,
        "repo": board.get("repo") or "",
        "heartbeat": {"state": state_name, "text": text},
        "paused": pause.status_line(paused_info) if paused_info is not None else None,
        "board": board,
        "agents": agents_from(state),
        "reviews": reviews_from(state),
        "review_requests": coordinator.list_review_requests(),
        "providers": providers(),
        "events": events.read_only_recent(50),
        "analytics_events": events.read_only_all(),
    }


def _demo_event(repo, issue, at, role, decision, duration=None, sha=None):
    return {"repo": repo, "issue": issue, "at": at, "role": role, "provider": None, "duration_seconds": duration,
            "review_sha": sha, "decision": decision, "reason": "DEMO fixture"}


# Labeled fixtures for the summary panel: two repos, a first-pass pass, a return, a hold, a merge and an open issue.
# PR-level rows ("pr-*") carry a head SHA and a run time. The issue-level outcome (pass or return, no SHA) is what the
# first-pass rate counts (F28).
DEMO_ANALYTICS = [
    _demo_event("demo/app", 101, "2026-12-16T09:00:00Z", "implement", "start"),
    _demo_event("demo/app", 101, "2026-12-16T11:00:00Z", "review", "pr-pass", 40.0, "a" * 40),
    _demo_event("demo/app", 101, "2026-12-16T11:00:01Z", "review", "pass"),
    _demo_event("demo/app", 101, "2026-12-16T11:05:00Z", "autopilot", "merged"),
    _demo_event("demo/app", 102, "2026-12-16T10:00:00Z", "implement", "start"),
    _demo_event("demo/app", 102, "2026-12-16T12:00:00Z", "review", "pr-return", 55.0, "b" * 40),
    _demo_event("demo/app", 102, "2026-12-16T12:00:01Z", "review", "return"),
    _demo_event("demo/app", 102, "2026-12-17T09:00:00Z", "implement", "start"),
    _demo_event("demo/app", 102, "2026-12-17T11:00:00Z", "review", "pr-pass", 38.0, "c" * 40),
    _demo_event("demo/app", 102, "2026-12-17T11:00:01Z", "review", "pass"),
    _demo_event("demo/app", 102, "2026-12-17T11:05:00Z", "autopilot", "merged"),
    _demo_event("demo/app", 103, "2026-12-17T13:00:00Z", "review", "pr-hold", 12.0, "d" * 40),
    _demo_event("demo/other", 7, "2026-12-17T14:00:00Z", "implement", "start"),
    _demo_event("demo/other", 7, "2026-12-17T16:00:00Z", "review", "pr-pass", 44.0, "e" * 40),
    _demo_event("demo/other", 7, "2026-12-17T16:00:01Z", "review", "pass"),
]


def demo_snapshot(now, previous_board=None):
    """Labeled fixtures. Nothing is read from disk or GitHub. The names and numbers are made up."""
    stamp = now.replace(microsecond=0)
    rows = [
        {"id": "101", "name": "DEMO: add a settings screen", "stage": "implement", "goat_status": "ready",
         "next_step": "run /goat-implement 101", "pr_url": None},
        {"id": "102", "name": "DEMO: fix the score rounding", "stage": "review", "goat_status": "merge-review",
         "next_step": "waits for a person: merge review", "pr_url": "https://github.com/demo/app/pull/12"},
        {"id": "103", "name": "DEMO: question about the map", "stage": "plan", "goat_status": "answer-question",
         "next_step": "waits for a person: answer the question in a comment, then set goat:ready",
         "pr_url": None},
        {"id": "104", "name": "DEMO: slow import job", "stage": "implement", "goat_status": "stalled",
         "next_step": "waits for a person: stalled, check the agent log, then set goat:ready to retry",
         "pr_url": None},
    ]
    return {
        "demo": True,
        "repo": "demo/app",
        "heartbeat": {"state": health.RUNNING, "text": "DEMO: the coordinator's heartbeat is not read here."},
        "paused": None,
        "board": {"rows": rows, "fetched_at": stamp, "error": None, "repo": "demo/app"},
        "agents": [{"repo": "app", "role": "implement", "item": "101", "model": "demo", "pid": 4242,
                    "since": "2026-12-18T08:55:00Z", "log": "~/.goat-ai/logs/demo-101.log"}],
        "review_requests": [{"issue": 101, "repo": "demo/app", "requestedAt": "2026-12-18T08:58:00Z",
                             "by": "DEMO"}],
        "reviews": [{"issue": "102", "pr": 12, "head": "a1b2c3d4e5f6a7b8c9d0e1f2a3b4c5d6e7f8a9b0",
                     "status": "Codex passed; waits for the other parts of the stack",
                     "reason": "DEMO: no problems in the diff; the other part is still to review."}],
        "providers": [{"name": "claude", "status": "ok", "detail": ""},
                      {"name": "codex", "status": "unavailable", "detail": "codex is not on PATH (DEMO)"}],
        "analytics_events": DEMO_ANALYTICS,
        "events": [{"repo": "demo/app", "issue": 102, "at": "2026-12-18T08:50:00Z", "role": "review",
                    "provider": "codex", "duration_seconds": 41.0, "review_sha": None, "decision": "pass",
                    "reason": "DEMO: fixture event"}],
    }
