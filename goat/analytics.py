"""T17: read-only analytics over the local event log (goat/events.py). Pure functions over event rows: no file, no GitHub,
no writes. The terminal summary (goat/tui_model.py) and any later report use the same numbers.

Definitions, all per issue (repo and issue number together, so two repos' issue 5 stay apart):

- first-pass rate, CODEX ONLY, ISSUE LEVEL: of the issues whose whole stack Codex handed off (an issue-level "pass" or
  "return" row, written with no review SHA), the share whose first such handoff was a pass. A stack counts once, at the
  handoff, so a part that passes before a later part returns is not a first pass. PR-level rows ("pr-pass", "pr-return",
  "pr-hold", and any row with a review SHA) are not used for the rate. Holds are not counted: they mean a person was
  asked, not that the review failed. Claude review runs are not recorded in the event log, so they are not in this rate.
  Every place that shows it says "Codex".
- review time: the median Codex model run, from the durations of the PR-level review rows. Those rows keep their
  durations, so this stays per PR.
- rounds: the implement agent starts of an issue. One round is one attempt to build it. Only issues that started are
  counted, so the average is over real work.
- cycle time: from an issue's first recorded event to its "merged" event (the autopilot merge), in hours, median. Open
  issues are not counted, and the summary says how many are still open.
- cost: unknown. The event log records no cost, and this module never guesses one. It says so.
"""

import statistics
from datetime import datetime, timezone

TIME_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
COST_TEXT = "unknown: the event log records no cost"
REVIEW_DECISIONS = ("pass", "return")  # issue-level stack outcomes only; PR-level rows are "pr-*" with a review SHA


def parse_at(text):
    try:
        return datetime.strptime(text or "", TIME_FORMAT).replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def repos(events):
    """The repository names in the events, sorted."""
    return sorted({event["repo"] for event in events if event.get("repo")})


def _percent(part, whole):
    if not whole:
        return None
    return 100.0 * part / whole


def summarize(events, repo=None):
    """One summary dict for the events of one repo, or of all repos when repo is None. The input is not changed."""
    chosen = [e for e in events if repo is None or e.get("repo") == repo]
    by_issue = {}
    for event in sorted(chosen, key=lambda e: (e.get("at") or "", e.get("id") or 0)):
        by_issue.setdefault((event["repo"], event["issue"]), []).append(event)

    reviewed = passed = 0
    rounds = []
    cycles = []
    merged = 0
    for history in by_issue.values():
        decisions = [e["decision"] for e in history
                     if e.get("role") == "review" and e.get("decision") in REVIEW_DECISIONS and e.get("review_sha") is None]
        if decisions:
            reviewed += 1
            passed += decisions[0] == "pass"
        starts = sum(1 for e in history if e.get("decision") == "start" and e.get("role") == "implement")
        if starts:
            rounds.append(starts)
        end = [e for e in history if e.get("decision") == "merged"]
        if end:
            merged += 1
            first, last = parse_at(history[0].get("at")), parse_at(end[0].get("at"))
            if first and last:
                cycles.append((last - first).total_seconds() / 3600.0)

    review_seconds = [e["duration_seconds"] for e in chosen
                      if e.get("role") == "review" and e.get("duration_seconds") is not None]
    return {
        "repo": repo or "all repos",
        "issues": len(by_issue),
        "merged": merged,
        "open": len(by_issue) - merged,
        "reviewed": reviewed,
        "first_pass_rate": _percent(passed, reviewed),
        "rounds_average": (sum(rounds) / len(rounds)) if rounds else None,
        "rounds_max": max(rounds) if rounds else None,
        "cycle_median_hours": statistics.median(cycles) if cycles else None,
        "review_median_seconds": statistics.median(review_seconds) if review_seconds else None,
        "cost": COST_TEXT,
    }


def summary_lines(summary):
    """Plain sentences for the summary panel. Missing numbers say why they are missing."""
    def number(value, unit="", places=1):
        return "n/a" if value is None else "{:.{p}f}{}".format(value, unit, p=places)

    rate = summary["first_pass_rate"]
    return [
        "Issues seen: {}   merged: {}   still open: {}".format(summary["issues"], summary["merged"], summary["open"]),
        "Codex first-pass rate: {} (per issue stack; {} Codex handoffs; Claude reviews are not recorded)".format(
            "n/a, no Codex handoffs yet" if rate is None else "{:.0f}%".format(rate), summary["reviewed"]),
        "Rounds per issue: {} average, {} most".format(number(summary["rounds_average"]),
                                                     "n/a" if summary["rounds_max"] is None else summary["rounds_max"]),
        "Cycle time (merged issues): {} hours median".format(number(summary["cycle_median_hours"])),
        "Codex review time: {} seconds median".format(number(summary["review_median_seconds"], places=0)),
        "Cost: {}".format(summary["cost"]),
    ]
