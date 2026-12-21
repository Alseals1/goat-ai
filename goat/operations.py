"""Local model-run accounting, admission budgets, scorecards and routing.

Dollar amounts are provider-reported estimates or owner-configured reserves. They
are not invoices or a hard cap on in-flight calls or subscription consumption.
"""
import json
import re
import sqlite3
import statistics
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_UP
from pathlib import Path

from goat import analytics, events

ROLES = ("intake", "plan", "implement", "review", "retro", "retro-aggregate", "qa", "pm")
MODELS = ("haiku", "sonnet", "opus")
SIZES = ("S", "M", "L", "XL", "unknown")
REPO = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
MICRO = 1000000


def money(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("dollar amount must be a nonnegative number")
    try:
        amount = Decimal(str(value))
        if not amount.is_finite() or amount < 0 or amount > Decimal("1000000000"):
            raise ValueError("dollar amount must be finite and in range")
        return int((amount * MICRO).to_integral_value(rounding=ROUND_UP))
    except InvalidOperation as exc:
        raise ValueError("invalid dollar amount") from exc


def settings(config):
    raw = config.get("budgets", {})
    if not isinstance(raw, dict) or set(raw) - {"dailyUsd", "monthlyUsd", "repoDailyUsd", "reservationUsd"}:
        raise ValueError("budgets must contain only dailyUsd, monthlyUsd, repoDailyUsd and reservationUsd")
    repos = raw.get("repoDailyUsd", {})
    reserves = raw.get("reservationUsd", {})
    if not isinstance(repos, dict) or any(not REPO.fullmatch(k) for k in repos):
        raise ValueError("budgets.repoDailyUsd must map owner/repository to dollars")
    if len({k.lower() for k in repos}) != len(repos):
        raise ValueError("duplicate repository budget")
    if not isinstance(reserves, dict) or set(reserves) - {"claude", "codex"}:
        raise ValueError("budgets.reservationUsd must map claude and codex to dollars")
    limits = {k: money(raw[k]) if k in raw else None for k in ("dailyUsd", "monthlyUsd")}
    limits["repoDailyUsd"] = {k.lower(): money(v) for k, v in repos.items()}
    limits["reservationUsd"] = {k: money(v) for k, v in reserves.items()}
    if enabled(limits) and any(limits["reservationUsd"].get(p, 0) <= 0 for p in ("claude", "codex")):
        raise ValueError("enabled budgets require positive claude and codex reservationUsd")
    return limits


def enabled(limits):
    return limits["dailyUsd"] is not None or limits["monthlyUsd"] is not None or bool(limits["repoDailyUsd"])


def routing_settings(config):
    raw = config.get("routing", {})
    if not isinstance(raw, dict) or set(raw) - {"models", "implementationBySize", "adaptive"}:
        raise ValueError("routing must contain only models, implementationBySize and adaptive")
    if type(raw.get("adaptive", False)) is not bool:
        raise ValueError("routing.adaptive must be true or false")
    roles, sizes = raw.get("models", {}), raw.get("implementationBySize", {})
    if not isinstance(roles, dict) or set(roles) - (set(ROLES) - {"implement", "review"}):
        raise ValueError("routing.models may override non-review, non-implement roles")
    if not isinstance(sizes, dict) or set(sizes) - set(SIZES):
        raise ValueError("routing.implementationBySize has an unknown size")
    if any(v not in MODELS for v in list(roles.values()) + list(sizes.values())):
        raise ValueError("routing models must be haiku, sonnet or opus")
    if any(sizes.get(size, "opus") != "opus" for size in ("L", "XL", "unknown")):
        raise ValueError("large or unclassified implementation stays on opus")
    if sizes.get("M") == "haiku":
        raise ValueError("medium implementation requires sonnet or opus")
    return roles, sizes


def route(config, launch, size=None, history=None, decisions=None):
    roles, sizes = routing_settings(config)
    role = launch["role"]
    if role == "implement":
        chosen = sizes.get(size if size in SIZES else "unknown", launch["model"])
        if not config.get("routing", {}).get("adaptive") or chosen == "opus":
            return chosen
        # Escalate rework after a Codex return and avoid a model with a poor
        # first-pass record. Never downgrade or change the independent reviewer.
        if history is None:
            try:
                history, decisions = read_runs(), read_review_events()
            except (OSError, sqlite3.Error):
                return "opus"
        repo = (launch.get("repo") or "").lower()
        issue = str(launch["item"])
        if any(str(e["issue"]) == issue and (e["repo"] or "").lower() == repo and e["decision"] == "return"
               for e in decisions or []):
            return "opus"
        records = first_pass_outcomes(history, decisions or [], repo=repo)
        recent = [r for r in records if r["model"] == chosen][-10:]
        if len(recent) >= 5 and sum(r["passed"] for r in recent) / len(recent) < 0.7:
            return "opus"
        return chosen
    return roles.get(role, launch["model"])


def _utc(now):
    return (now or datetime.now(timezone.utc)).astimezone(timezone.utc)


def _cost(row):
    # A finished reported estimate replaces the reservation. Unknown/running
    # calls retain their configured allowance for conservative admission.
    return row["reported"] if row["reported"] is not None else row["reserved"]


def _rows(db, month):
    db.row_factory = sqlite3.Row
    return [dict(r) for r in db.execute("SELECT * FROM model_runs WHERE started >= ?", (month,))]


def admission(rows, limits, repo, provider, now):
    """Return a reason or None. All dates/budget windows are UTC."""
    reserve = limits["reservationUsd"].get(provider)
    if not enabled(limits):
        return None
    day, month = now.strftime("%Y-%m-%d"), now.strftime("%Y-%m")
    scoped = [
        ("daily", limits["dailyUsd"], [r for r in rows if r["started"].startswith(day)]),
        ("monthly", limits["monthlyUsd"], [r for r in rows if r["started"].startswith(month)]),
        ("repository daily", limits["repoDailyUsd"].get(repo),
         [r for r in rows if r["repo"] == repo and r["started"].startswith(day)]),
    ]
    for name, cap, chosen in scoped:
        if cap is None:
            continue
        # Older calls before budgeting may have no recorded reservation. Apply
        # the current configured allowance explicitly in that case.
        if sum(_cost(r) if _cost(r) is not None else limits["reservationUsd"][r["provider"]]
               for r in chosen) + reserve > cap:
            return name + " budget would be exceeded"
    if limits["repoDailyUsd"] and (repo == "unknown" or any(r["repo"] == "unknown" and r["started"].startswith(day) for r in rows)):
        return "repository is unknown; cannot apply repository budgets"
    return None


def reserve(config, repo, issue, role, provider, model, now=None, path=None):
    """Atomically check budgets and create a run reservation before launching.

    Returns (run_id, reason). When accounting fails with caps enabled, caller
    holds the launch; without caps the existing coordinator continues.
    """
    limits = settings(config)
    now = _utc(now)
    repo = (repo or "unknown").lower()
    if repo != "unknown" and not REPO.fullmatch(repo):
        repo = "unknown"
    if isinstance(issue, str) and issue.isdigit():
        issue = int(issue)
    if type(issue) is not int or issue <= 0:
        issue = None
    run_id = uuid.uuid4().hex
    try:
        with events.EventStore(path) as store:
            store.db.execute("BEGIN IMMEDIATE")
            reason = admission(_rows(store.db, now.strftime("%Y-%m")), limits, repo, provider, now)
            if reason:
                store.db.rollback()
                return None, reason
            store.db.execute("INSERT INTO model_runs (id,repo,issue,role,provider,model,started,reserved) "
                             "VALUES (?,?,?,?,?,?,?,?)",
                             (run_id, repo, issue, role, provider, model, events.now_text(now),
                              limits["reservationUsd"].get(provider)))
            store.db.commit()
    except (OSError, sqlite3.Error) as exc:
        return None, ("usage ledger unavailable: " + str(exc)) if enabled(limits) else None
    return run_id, None


def _token(value):
    return value if type(value) is int and 0 <= value <= 2**63-1 else None


def claude_usage(path):
    """Extract only numeric fields from the existing JSON result; missing is unknown."""
    try:
        with open(path, encoding="utf-8") as file:
            doc = json.load(file)
        if not isinstance(doc, dict) or doc.get("type") != "result":
            return {}
    except (OSError, ValueError, TypeError):
        return {}
    raw = doc.get("usage")
    raw = raw if isinstance(raw, dict) else {}
    result = {key: _token(raw.get(key)) for key in ("input_tokens", "output_tokens")}
    result["cached_tokens"] = _token(raw.get("cache_read_input_tokens"))
    result["cache_write_tokens"] = _token(raw.get("cache_creation_input_tokens"))
    try:
        result["reported"] = money(doc.get("total_cost_usd"))
    except ValueError:
        pass
    return result


def finish(run_id, outcome, usage=None, now=None, path=None):
    if not run_id:
        return
    usage = usage or {}
    with events.EventStore(path) as store:
        store.db.execute("UPDATE model_runs SET finished=?, outcome=?, reported=?, input_tokens=?, output_tokens=?, "
                         "cached_tokens=?, cache_write_tokens=? WHERE id=? AND finished IS NULL",
                         (events.now_text(_utc(now)), outcome, usage.get("reported"),
                          *(_token(usage.get(k)) for k in
                            ("input_tokens", "output_tokens", "cached_tokens", "cache_write_tokens")), run_id))
        store.db.commit()


def read_runs(path=None):
    path = Path(path or events.EVENTS_FILE)
    if not path.exists():
        return []
    db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)
    try:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='model_runs' AND type='table'").fetchone():
            return []
        return _rows(db, "")
    finally:
        db.close()


def budget_status(config, rows, now=None):
    """Expose admission accounting for the current UTC period without writes."""
    limits = settings(config)
    now = _utc(now)
    day, month = now.strftime("%Y-%m-%d"), now.strftime("%Y-%m")
    def period(cap, group):
        values = [_cost(r) if _cost(r) is not None else limits["reservationUsd"].get(r["provider"]) for r in group]
        total = sum(v for v in values if v is not None)
        return {"limit_usd": cap/MICRO if cap is not None else None,
                "accounted_usd": total/MICRO,
                "remaining_usd": max(0, cap-total)/MICRO if cap is not None else None,
                "unaccounted_runs": sum(v is None for v in values),
                "runs": len(group)}
    daily = [r for r in rows if r["started"].startswith(day)]
    monthly = [r for r in rows if r["started"].startswith(month)]
    return {"version": 1, "utc_day": day, "utc_month": month, "enabled": enabled(limits),
            "daily": period(limits["dailyUsd"], daily), "monthly": period(limits["monthlyUsd"], monthly),
            "repositories": {repo: period(cap, [r for r in daily if r["repo"] == repo])
                             for repo, cap in sorted(limits["repoDailyUsd"].items())},
            "unknown_repo_runs_today": sum(r["repo"] == "unknown" for r in daily),
            "reservation_usd": {p: v/MICRO for p,v in limits["reservationUsd"].items()},
            "note": "Admission estimates only. In-flight calls may exceed allowances; subscription billing is unknown."}


def read_review_events(path=None):
    """Use the existing event store, keeping missing history distinct from model calls."""
    return [e for e in events.read_only_all(path) if e["role"] == "review" and
            e["review_sha"] is None and e["decision"] in ("pass", "return")]


def first_pass_outcomes(rows, decisions, repo=None):
    """Attribute a first whole-stack verdict only when exactly one completed
    implementation run precedes it. Exclude ambiguous/partially recorded work.
    """
    first = {}
    for e in sorted(decisions, key=lambda r: r["at"]):
        if not e["repo"]:
            continue
        key = (e["repo"].lower(), e["issue"])
        if repo is None or key[0] == repo.lower():
            first.setdefault(key, e)
    result = []
    for key, e in first.items():
        candidates = [r for r in rows if (r["repo"], r["issue"]) == key and r["role"] == "implement"
                      and r["started"] <= e["at"]]
        if len(candidates) != 1:
            continue
        r = candidates[0]
        if not r["finished"] or r["finished"] > e["at"] or r["outcome"] != "0":
            continue
        result.append({"repo": key[0], "issue": key[1], "model": r["model"], "id": r["id"],
                       "at": e["at"], "passed": e["decision"] == "pass"})
    return sorted(result, key=lambda r: r["at"])


def pipeline_metrics(rows, history, repo=None, now=None, days=30):
    """Windowed issue metrics, with explicit missing-quality and cost coverage."""
    now = _utc(now)
    cutoff = events.now_text(now - timedelta(days=days))
    until = events.now_text(now)
    # Preserve earlier history for cycles and first passes of issues active this window.
    active = {(e["repo"], e["issue"]) for e in history if cutoff <= e["at"] <= until and
              (repo is None or (e["repo"] or "").lower() == repo.lower())}
    selected = [e for e in history if (e["repo"], e["issue"]) in active and e["at"] <= until]
    summary = analytics.summarize(selected)
    merged = {((e["repo"] or "").lower(), e["issue"]) for e in selected
              if e["decision"] == "merged" and cutoff <= e["at"] <= until}
    prices = []
    for key in merged:
        related = [r for r in rows if (r["repo"], r["issue"]) == key and r["started"] <= until]
        if related and all(_cost(r) is not None for r in related):
            prices.append(sum(_cost(r) for r in related)/MICRO)
    summary.update({"cost": "See accounted usage; actual cost unknown.", "merged_in_window": len(merged), "priced_merged_issues": len(prices),
                    "accounted_usd_per_priced_merged_issue": sum(prices)/len(prices) if prices else None,
                    "post_merge_defect_rate": None, "human_intervention_rate": None,
                    "coverage_note": "Active issues include their recorded earlier history. Cost is observed accounted usage, "
                                     "including reserves; missing/manual runs and actual billing are not measured."})
    return summary


def scorecards(rows, repo=None, now=None, days=30, decisions=(), history=()):
    now = _utc(now)
    since, until = events.now_text(now - timedelta(days=days)), events.now_text(now)
    selected = [r for r in rows if since <= r["started"] <= until and (repo is None or r["repo"] == repo.lower())]
    quality = {r["id"]: r for r in first_pass_outcomes(rows, decisions, repo)}
    buckets = {}
    for row in selected:
        buckets.setdefault((row["role"], row["provider"], row["model"]), []).append(row)
    def summary(group):
        def total(field):
            known = [r[field] for r in group if r[field] is not None]
            return {"known": sum(known) if known else None, "missing_runs": len(group)-len(known)}
        complete = [r for r in group if r["finished"]]
        known_cost = [r["reported"] for r in group if r["reported"] is not None]
        elapsed = [(datetime.strptime(r["finished"], "%Y-%m-%dT%H:%M:%SZ") -
                    datetime.strptime(r["started"], "%Y-%m-%dT%H:%M:%SZ")).total_seconds() for r in complete]
        measured = [quality[r["id"]] for r in group if r["id"] in quality and quality[r["id"]]["at"] <= until]
        return {"runs": len(group), "finished": len(complete),
                "median_seconds": statistics.median(elapsed) if elapsed else None,
                "first_pass_sample": len(measured),
                "first_pass_rate": 100 * sum(r["passed"] for r in measured) / len(measured) if measured else None,
                "outcomes": {o: sum(r["outcome"] == o for r in complete) for o in sorted({r["outcome"] for r in complete})},
                "input_tokens": total("input_tokens"), "output_tokens": total("output_tokens"),
                "cached_tokens": total("cached_tokens"), "cache_write_tokens": total("cache_write_tokens"),
                "reported_usd": sum(known_cost)/MICRO if known_cost else None,
                "unpriced_runs": len(group)-len(known_cost),
                "accounted_usd": sum(_cost(r) or 0 for r in group)/MICRO,
                "unaccounted_runs": sum(_cost(r) is None for r in group)}
    return {"version": 1, "since": since, "until": until, "repo": repo, "totals": summary(selected),
            "agents": [{"role": k[0], "provider": k[1], "model": k[2], **summary(v)} for k,v in sorted(buckets.items())],
            "pipeline": pipeline_metrics(rows, history, repo, now, days),
            "note": "Reported cost is an estimate, not subscription billing; accounted cost includes reserves."}
