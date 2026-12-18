"""T14-T15: the terminal view, as data. No curses here, so every rule can be tested without a terminal (T16).

A snapshot (see goat/tui_sources.py) is a plain dict of what was read: the coordinator's heartbeat, the pause, the board
(with when it was read), the agents, the Codex review cache, the provider check and the event log. `build_view` turns a
snapshot into panels of rows. Each row says one thing, and its detail says why. `apply_key` is the key handling: it
moves the cursor, opens detail, filters with search, and asks for confirmation before a pause or resume. It returns an
action for the caller to run (goat/tui.py); it never runs a command itself, and there is no merge action at all.

Panels: board, agents, reviews, inbox, logs. Stale or missing data is shown in the header and on each row it affects,
never silently left out.
"""

from goat import analytics

PANELS = ("board", "agents", "reviews", "inbox", "logs", "summary")
REFRESH_SECONDS = 30
PANEL_TITLES = {"board": "Board", "agents": "Agents", "reviews": "Reviews", "inbox": "Inbox", "logs": "Logs",
                "summary": "Summary"}
# The board is read from GitHub on each refresh. Older than this, the view says so.
BOARD_STALE_SECONDS = 300
PERSON_PREFIX = "waits for a person"
HELP = [
    "j / k or arrows   move the cursor",
    "Tab / 1-6         switch panel (Tab next, 1 board, 2 agents, 3 reviews, 4 inbox, 5 logs, 6 summary)",
    "f                 summary: cycle the repo filter (all repos, then each repo in the events)",
    "Enter             show the detail of the selected row",
    "/                 search every panel (Enter or Esc to finish, Esc clears)",
    "p / r             pause / resume the coordinator (asks first; y to confirm)",
    "?                 this help",
    "q                 quit (in detail or help, q goes back)",
    "",
    "There is no merge key. Merges are made by the coordinator in autopilot repos, after the gates pass.",
    "R                 ask for a fresh Codex review of the selected issue (y to confirm; the coordinator takes it",
    "                  on its next turn and never merges)",
]


def clean(text, limit=None):
    """One line of text: control characters become spaces, and it is cut to `limit` when given."""
    line = " ".join(str(text or "").split())
    if limit is not None and len(line) > limit:
        line = line[:max(0, limit - 1)] + "~"
    return line


def age_text(seconds):
    if seconds < 90:
        return "{} s".format(int(seconds))
    if seconds < 90 * 60:
        return "{} min".format(int(seconds // 60))
    return "{} h".format(int(seconds // 3600))


def board_freshness(board, now):
    """(text, stale) for the board's read time. A failed read is stale too, and says why."""
    if board.get("error"):
        return "Board unavailable: {}".format(clean(board["error"])), True
    fetched = board.get("fetched_at")
    if fetched is None:
        return "Board: not read yet", True
    seconds = (now - fetched).total_seconds()
    if seconds > BOARD_STALE_SECONDS:
        return "Board STALE: last read {} ago".format(age_text(seconds)), True
    return "Board read {} ago".format(age_text(max(0.0, seconds))), False


def board_rows(board):
    rows = []
    for item in board.get("rows") or []:
        text = "#{} {} | {} | {}".format(item["id"], clean(item["name"], 40), item["stage"], item["next_step"])
        detail = ["#{} {}".format(item["id"], clean(item["name"])),
                  "Stage: {}   Label: {}".format(item["stage"], item["goat_status"] or "none"),
                  "Next: {}".format(item["next_step"])]
        if item.get("pr_url"):
            detail.append("PR: {}".format(item["pr_url"]))
        rows.append({"text": text, "detail": detail, "issue": item["id"], "next": item["next_step"],
                     "person": item["next_step"].startswith(PERSON_PREFIX)})
    return rows


def agent_rows(snapshot):
    rows = []
    for provider in snapshot.get("providers") or []:
        status = provider["status"]
        text = "{}: {}{}".format(provider["name"], status, "" if status == "ok" else " ({})".format(
            clean(provider.get("detail"), 60)))
        rows.append({"text": text, "detail": ["Review provider {}: {}".format(provider["name"], clean(
            provider.get("detail") or status))], "issue": None})
    for run in snapshot.get("agents") or []:
        text = "{} {} #{} {} pid {} since {}".format(clean(run.get("repo"), 16), run.get("role") or "-",
                                                    run.get("item") or "-", run.get("model") or "-",
                                                    run.get("pid") or "-", run.get("since") or "-")
        detail = ["Agent {} for #{} in {}".format(run.get("role") or "-", run.get("item") or "-",
                                                  clean(run.get("repo"))),
                  "Started {}, pid {}".format(run.get("since") or "-", run.get("pid") or "-")]
        if run.get("log"):
            detail.append("Log: {}".format(run["log"]))
        rows.append({"text": text, "detail": detail, "issue": run.get("item")})
    return rows


def review_rows(snapshot):
    rows = []
    for review in snapshot.get("reviews") or []:
        text = "#{} PR #{} at {}: {}".format(review["issue"], review["pr"], review["head"][:7], review["status"])
        detail = [text, "Why: {}".format(clean(review.get("reason")) or "no reason recorded")]
        rows.append({"text": clean(text, 120), "detail": detail, "issue": review["issue"]})
    for request in snapshot.get("review_requests") or []:
        text = "#{} re-review waits for the coordinator (asked {} UTC)".format(request["issue"],
                                                                              request["requestedAt"][11:16])
        detail = [text, "On its next turn the coordinator clears this issue's cached Codex passes, then reviews "
                        "again. A re-review never merges."]
        rows.append({"text": clean(text, 120), "detail": detail, "issue": str(request["issue"])})
    return rows


def inbox_rows(board_list):
    rows = []
    for row in board_list:
        if row["person"]:
            rows.append({"text": "#{} {}".format(row["issue"], clean(row["next"], 90)),
                         "detail": [row["text"], "Only a person can act on this. See the issue for the question."],
                         "issue": row["issue"]})
    return rows


def log_rows(snapshot):
    rows = []
    for event in snapshot.get("events") or []:
        parts = [event["at"], "{}#{}".format(event["repo"], event["issue"])]
        for field in ("role", "provider", "decision"):
            if event.get(field):
                parts.append(event[field])
        if event.get("duration_seconds") is not None:
            parts.append("{:.0f}s".format(event["duration_seconds"]))
        if event.get("review_sha"):
            parts.append(event["review_sha"][:7])
        text = " ".join(clean(part) for part in parts)
        if event.get("reason"):
            text += " - " + clean(event["reason"], 90)
        rows.append({"text": text, "detail": [text, "Recorded in the local event log only; GitHub is authoritative."],
                     "issue": event["issue"]})
    return rows


def build_view(snapshot, now):
    """The whole view: header lines, and the rows of each panel. Panels with no rows say why in `empty`."""
    board = snapshot.get("board") or {}
    freshness, board_stale = board_freshness(board, now)
    header = [("DEMO DATA: labeled fixtures, not your repo" if snapshot.get("demo") else
               "G.O.A.T. {}".format(clean(snapshot.get("repo") or "")).rstrip()),
              clean(snapshot.get("heartbeat", {}).get("text") or "Coordinator state unknown."),
              freshness]
    if snapshot.get("paused"):
        header.append(clean(snapshot["paused"]))
    board_list = board_rows(board)
    panels = {
        "board": board_list,
        "agents": agent_rows(snapshot),
        "reviews": review_rows(snapshot),
        "inbox": inbox_rows(board_list),
        "logs": log_rows(snapshot),
        "summary": [],
    }
    empty = {
        "board": "Board unavailable." if board.get("error") else "No G.O.A.T. issues.",
        "agents": "No agents running.",
        "reviews": "No Codex review is in progress.",
        "inbox": "Nothing waits for a person.",
        "logs": "No events recorded yet. The local event log fills as the coordinator decides.",
        "summary": "No events recorded yet, so there is nothing to summarize.",
    }
    # T17: the summary for every repo filter, all repos first. The filter is chosen in the UI, not here.
    analytics_events = snapshot.get("analytics_events") or []
    names = analytics.repos(analytics_events)
    summaries = {None: analytics.summarize(analytics_events)}
    for name in names:
        summaries[name] = analytics.summarize(analytics_events, name)
    return {"header": header, "panels": panels, "empty": empty, "board_stale": board_stale,
            "repo": snapshot.get("repo") or "", "demo": bool(snapshot.get("demo")), "summaries": summaries,
            "repos": names}


def matches(row, query):
    if not query:
        return True
    needle = query.lower()
    return needle in row["text"].lower() or any(needle in line.lower() for line in row["detail"])


def summary_rows(view, repo_filter=None):
    """The summary panel's rows for one repo filter (None means all repos). Each sentence is one row."""
    summary = view["summaries"].get(repo_filter) or view["summaries"][None]
    rows = []
    for line in analytics.summary_lines(summary):
        rows.append({"text": line, "detail": [line, "Read-only, from the local event log. GitHub is authoritative."],
                     "issue": None})
    return rows


def visible_rows(view, panel, query="", repo_filter=None):
    if panel == "summary":
        return [row for row in summary_rows(view, repo_filter) if matches(row, query)]
    return [row for row in view["panels"][panel] if matches(row, query)]


def new_ui():
    return {"panel": 0, "cursor": {name: 0 for name in PANELS}, "mode": "browse", "query": "", "message": "",
            "repo_filter": None,
            "confirm": None}


def _move(ui, delta, count):
    name = PANELS[ui["panel"]]
    if count == 0:
        ui["cursor"][name] = 0
    else:
        ui["cursor"][name] = min(max(0, ui["cursor"][name] + delta), count - 1)


def selected_issue(view, ui):
    """The issue number (a string) of the selected row on the Board, Reviews or Inbox panel, or None."""
    name = PANELS[ui["panel"]]
    if name not in ("board", "reviews", "inbox"):
        return None
    rows = visible_rows(view, name, ui["query"], ui.get("repo_filter"))
    if not rows:
        return None
    return rows[min(ui["cursor"][name], len(rows) - 1)].get("issue")


def apply_key(ui, key, view):
    """Returns (ui, action). action is None, "quit", "pause", "resume" or ("re-review", issue). Pure: the caller runs
    the action after the person confirms with y."""
    ui = dict(ui, cursor=dict(ui["cursor"]))
    if ui["mode"] == "confirm":
        if key in ("y", "Y"):
            action = ui["confirm"]
            ui.update(mode="browse", confirm=None, message="Working...")
            return ui, action
        ui.update(mode="browse", confirm=None, message="Cancelled. Nothing changed.")
        return ui, None
    if ui["mode"] == "search":
        if key in ("\n", "\r", "KEY_ENTER", "\x1b"):
            ui["mode"] = "browse"
            if key == "\x1b":
                ui["query"] = ""
            ui["cursor"] = {name: 0 for name in PANELS}
        elif key in ("KEY_BACKSPACE", "\x7f", "\b"):
            ui["query"] = ui["query"][:-1]
        elif len(key) == 1 and key.isprintable():
            ui["query"] += key
        return ui, None
    if ui["mode"] in ("help", "detail"):
        if key in ("q", "\x1b", "\n", "\r", "KEY_ENTER", "?"):
            ui["mode"] = "browse"
        return ui, None
    # Browse.
    name = PANELS[ui["panel"]]
    rows = visible_rows(view, name, ui["query"], ui.get("repo_filter"))
    if key == "q":
        return ui, "quit"
    if key in ("j", "KEY_DOWN"):
        _move(ui, 1, len(rows))
    elif key in ("k", "KEY_UP"):
        _move(ui, -1, len(rows))
    elif key in ("\t", "KEY_RIGHT"):
        ui["panel"] = (ui["panel"] + 1) % len(PANELS)
    elif key in ("KEY_LEFT", "KEY_BTAB"):
        ui["panel"] = (ui["panel"] - 1) % len(PANELS)
    elif len(key) == 1 and key in "123456":
        ui["panel"] = int(key) - 1
    elif key in ("\n", "\r", "KEY_ENTER"):
        if rows:
            ui["mode"] = "detail"
    elif key == "f":
        options = [None] + view.get("repos", [])
        current = options.index(ui.get("repo_filter")) if ui.get("repo_filter") in options else 0
        chosen = options[(current + 1) % len(options)]
        ui.update(repo_filter=chosen, message="Summary filter: {}.".format(chosen or "all repos"))
        ui["cursor"][PANELS[ui["panel"]]] = 0
    elif key == "/":
        ui.update(mode="search", query="")
    elif key == "?":
        ui["mode"] = "help"
    elif key == "p":
        ui.update(mode="confirm", confirm="pause", message="Pause the coordinator? It starts no new work. y/n")
    elif key == "r":
        ui.update(mode="confirm", confirm="resume", message="Resume the coordinator? y/n")
    elif key == "R":
        target = selected_issue(view, ui)
        if target is None:
            ui["message"] = "Select an issue on the Board, Reviews or Inbox panel first."
        else:
            ui.update(mode="confirm", confirm=("re-review", target),
                      message="Ask for a fresh Codex review of #{}? y/n".format(target))
    return ui, None


def detail_lines(view, ui):
    name = PANELS[ui["panel"]]
    rows = visible_rows(view, name, ui["query"], ui.get("repo_filter"))
    if not rows:
        return []
    index = min(ui["cursor"][name], len(rows) - 1)
    return rows[index]["detail"]


def render_lines(view, ui, width=100, height=None):
    """Plain text of the view: the header, the panel tabs, the selected panel's rows, and the footer. Used by
    `goat.py tui --once` and by the tests. goat/tui.py draws the same lines with curses."""
    lines = [clean(line, width) for line in view["header"]]
    tabs = []
    for index, name in enumerate(PANELS):
        label = "{}:{}".format(index + 1, PANEL_TITLES[name])
        tabs.append("[{}]".format(label) if index == ui["panel"] else " {} ".format(label))
    lines.append(" ".join(tabs))
    name = PANELS[ui["panel"]]
    if ui["mode"] == "help":
        lines.extend(HELP)
    elif ui["mode"] == "detail":
        lines.extend(detail_lines(view, ui))
    else:
        rows = visible_rows(view, name, ui["query"], ui.get("repo_filter"))
        if not view["panels"][name] and name != "summary":
            lines.append(view["empty"][name])
        elif not rows:
            lines.append("No row matches {!r}.".format(ui["query"]))
        for index, row in enumerate(rows):
            marker = ">" if index == min(ui["cursor"][name], len(rows) - 1) else " "
            lines.append(marker + " " + row["text"])
    footer = ui["message"]
    if ui["mode"] == "search":
        footer = "/" + ui["query"]
    elif ui["mode"] == "confirm":
        footer = ui["message"]
    elif not footer:
        footer = "j/k move  Enter detail  / search  ? help  p pause  r resume  q quit"
    lines.append(clean(footer, width))
    if height is not None:
        lines = lines[:height]
    return [clean(line, width) for line in lines]
