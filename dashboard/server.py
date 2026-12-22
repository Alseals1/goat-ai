"""Local read-only executive dashboard. No model launches, writes or merge actions."""
import argparse
import json
import re
import sqlite3
import sys
import threading
import time
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from goat import autopilot, coordinator, events, health, improvements, learning, operations, pause, providers, tui_sources, views
from goat.github import GitHubClient, GitHubError

HERE = Path(__file__).resolve().parent
ASSETS = {"/": ("index.html", "text/html; charset=utf-8"),
          "/dashboard.css": ("dashboard.css", "text/css; charset=utf-8"),
          "/dashboard.js": ("dashboard.js", "text/javascript; charset=utf-8"),
          "/grain.svg": ("grain.svg", "image/svg+xml")}
REPO = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
REFRESH_SECONDS = 30


def safe(call):
    """Never export a local path, raw command error, or credentials."""
    try:
        return {"data": call(), "error": None}
    except (OSError, ValueError, TypeError, KeyError, AttributeError, sqlite3.Error, GitHubError):
        return {"data": None, "error": "Source unavailable; inspect the operator CLI."}


def read_config():
    with open(coordinator.CONFIG_FILE, encoding="utf-8") as f:
        raw = json.load(f)
    if not isinstance(raw, dict):
        raise ValueError("invalid config")
    repos = raw.get("repos") or {}
    if not isinstance(repos, dict) or any(not REPO.fullmatch(r) or
                                         any(p in (".", "..") for p in r.split("/")) for r in repos):
        raise ValueError("invalid repository list")
    return raw


def read_board(repo, now, client_factory=GitHubClient):
    items = views.goat_items(client_factory(repo), {"repo": repo})
    return [dict(tui_sources.board_row(i, now), repo=repo, priority=i.priority, size=i.size,
                 risk=i.risk, url=i.url) for i in views.list_order(items, now)]


def safe_agents(state):
    # Paths, prompts, session IDs and process IDs are deliberately not exported.
    runs = state.get("runs") or []
    return [{k: run.get(k) for k in ("repo", "role", "item", "model", "startedAt")}
            for run in runs if isinstance(run, dict)]


def live(now, previous=None, client_factory=GitHubClient):
    cfg = safe(read_config)
    config = cfg["data"]
    prev = {b["repo"]: b for b in (previous or {}).get("boards", [])}
    boards = []
    for repo in config.get("repos", {}) if config is not None else []:
        result = safe(lambda: read_board(repo, now, client_factory))
        if result["error"]:
            old = prev.get(repo, {})
            boards.append({"repo": repo, "rows": old.get("rows", []), "fetched_at": old.get("fetched_at"),
                           "error": result["error"]})
        else:
            boards.append({"repo": repo, "rows": result["data"], "fetched_at": events.now_text(now), "error": None})
    heartbeat = health.assess(health.read(health.HEARTBEAT_FILE), now)
    state = tui_sources.read_state()
    history = safe(events.read_only_all)
    runs = safe(operations.read_runs)
    def score():
        if history["error"] or runs["error"]:
            raise ValueError("ledger unavailable")
        h = history["data"]
        decisions = [e for e in h if e["role"] == "review" and e["review_sha"] is None and
                     e["decision"] in ("pass", "return")]
        return operations.scorecards(runs["data"], now=now, decisions=decisions, history=h)
    def budget():
        if config is None or runs["error"]:
            raise ValueError("budget source unavailable")
        return operations.budget_status(config, runs["data"], now=now)
    def policy():
        if config is None:
            raise ValueError("configuration unavailable")
        p = autopilot.settings(config)
        return {"review_provider": providers.review_provider(config), "autopilot_repos": p["repos"],
                "required_checks": p["requiredChecks"], "max_starts_per_day": p["maxStartsPerDay"]}
    return {"version": 1, "demo": False, "generated_at": events.now_text(now), "config_error": cfg["error"],
            "heartbeat": {"state": heartbeat[0], "text": heartbeat[1]}, "paused": pause.read() is not None,
            "boards": boards, "policy": safe(policy), "agents": safe(lambda: safe_agents(state)),
            "providers": safe(tui_sources.providers),
            "reviews": safe(lambda: [{k: row.get(k) for k in ("repo","issue","pr","head","status")}
                                    for row in tui_sources.reviews_from(state)]),
            "requests": safe(lambda: [{k: row.get(k) for k in ("repo","issue","requestedAt")}
                                     for row in coordinator.list_review_requests()]),
            "events": safe(lambda: [{k: row.get(k) for k in ("repo", "issue", "at", "role", "provider", "decision")}
                                  for row in (history["data"] or [])[-50:][::-1]]) if not history["error"] else history,
            "learning": safe(lambda: learning.report(now=now)),
            "improvements": safe(lambda: improvements.report(now=now)),
            "scorecards": safe(score), "budgets": safe(budget)}


def demo(now):
    """Explicit synthetic data. Never opens a real config, DB, process or repository."""
    def envelope(data):
        return {"data": data, "error": None}
    stamp = events.now_text(now)
    repo = "demo/calendar"
    specs = [(78,"Calendar subscription feeds","review","merge-review","high"),
             (77,"Detect overlapping family events","implement","working","medium"),
             (120,"Kitchen wall display","plan","ready","low"),
             (122,"Improve notification settings","intake","tier-review",""),
             (125,"Shared household calendars","implement","ready",""),
             (130,"Recurring event exceptions","review","answer-question","medium"),
             (131,"Improve offline sync","plan","plan-review",""),
             (132,"Activity history","intake","ready","")]
    steps = {"merge-review":"waits for a person: merge review", "working":"implementation claim active",
             "ready":"ready for the next agent", "tier-review":"waits for a person: confirm task size",
             "answer-question":"waits for a person: answer question",
             "plan-review":"waits for a person: review plan"}
    rows = [{"id": str(n), "repo": repo, "name": title, "stage": stage, "goat_status": status,
             "next_step": steps[status], "risk": risk, "size":"M", "priority":"next", "url":None, "pr_url":None}
            for n,title,stage,status,risk in specs]
    h, runs = [], []
    for i in range(8):
        at = now - timedelta(hours=30-i*3)
        start, finished = events.now_text(at), events.now_text(at+timedelta(minutes=12))
        issue = 50+i
        runs.append({"id": str(i), "repo": repo, "issue": issue, "role": "implement", "provider": "claude",
                     "model": "sonnet", "started":start, "finished": finished, "outcome":"0",
                     "reported":200000+i*10000, "reserved":500000, "input_tokens": 9500+i*300,
                     "output_tokens":1200+i*50, "cached_tokens":500, "cache_write_tokens":0})
        h += [events.make_event(repo, issue, start, role="implement", decision="start"),
              events.make_event(repo, issue, events.now_text(at+timedelta(minutes=15)), role="review",
                                provider="codex", decision="return" if i in (2,6) else "pass")]
        if i not in (2,6):
            h.append(events.make_event(repo, issue, events.now_text(at+timedelta(minutes=20)), role="autopilot", decision="merged"))
    observations = [{"repo":repo,"issue":51,"categories":[("testing","P1")]},
                    {"repo":repo,"issue":52,"categories":[("testing","P1"),("reliability","P2")]}]
    report = dict(version=1, data_status="ok", **learning.summarize(observations))
    decisions = [e for e in h if e["role"] == "review"]
    return {"version":1,"demo":True,"generated_at":stamp,"config_error":None,
            "heartbeat":{"state":"running","text":"Synthetic coordinator heartbeat."},"paused":False,
            "boards":[{"repo":repo,"rows":rows,"fetched_at":stamp,"error":None}],
            "policy":envelope({"review_provider":"codex","autopilot_repos":[],"required_checks":["demo/test"],"max_starts_per_day":10}),
            "agents":envelope([{"repo":repo,"role":"implement","item":"77","model":"sonnet","startedAt":stamp},
                               {"repo":repo,"role":"plan","item":"120","model":"opus","startedAt":stamp}]),
            "providers":envelope([{"name":"claude","status":"ok"},{"name":"codex","status":"ok"}]),
            "reviews":envelope([{"repo":repo,"issue":"78","pr":23,"head":"a"*40,
                                  "status":"Codex passed; waits for the other parts of the stack"}]),
            "requests":envelope([]),
            "events":envelope(list(reversed(h[-12:]))),
            "learning":envelope(report),"improvements":envelope({"version":1,"improvements":[]}),
            "scorecards":envelope(operations.scorecards(runs,now=now,decisions=decisions,history=h)),
            "budgets":envelope(operations.budget_status({"budgets":{"dailyUsd":10,"monthlyUsd":100,
                                  "reservationUsd":{"claude":0.5,"codex":0.5}}},runs,now=now))}


class SnapshotCache:
    def __init__(self, demo_mode=False, clock=health.utc_now, monotonic=time.monotonic, source=live):
        self.demo_mode, self.clock, self.monotonic, self.source = demo_mode, clock, monotonic, source
        self.lock = threading.Lock()
        self.value, self.expires = None, 0

    def get(self):
        with self.lock:
            if self.value is None or self.monotonic() >= self.expires:
                now = self.clock()
                self.value = demo(now) if self.demo_mode else self.source(now, self.value)
                self.expires = self.monotonic() + REFRESH_SECONDS
            return self.value


def handler(cache):
    class Handler(BaseHTTPRequestHandler):
        def reply(self, code, content, mime="text/plain; charset=utf-8"):
            self.send_response(code)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(content)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self'; style-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
            self.end_headers()
            self.wfile.write(content)

        def do_GET(self):
            port = self.server.server_port
            hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
            origin = self.headers.get("Origin")
            if self.headers.get("Host") not in hosts or (origin and origin not in {"http://"+h for h in hosts}):
                return self.reply(403, b"Local dashboard only")
            if self.path == "/api/snapshot":
                try:
                    body = json.dumps(cache.get(), allow_nan=False).encode("utf-8")
                except (OSError, ValueError, TypeError, KeyError, AttributeError, sqlite3.Error):
                    return self.reply(503, b'{"error":"Snapshot unavailable"}', "application/json")
                return self.reply(200, body, "application/json; charset=utf-8")
            if self.path in ASSETS:
                filename, mime = ASSETS[self.path]
                return self.reply(200, (HERE/filename).read_bytes(), mime)
            self.reply(404, b"Not found")

        def do_POST(self):
            self.reply(405, b"Read-only dashboard")

        def log_message(self, *args):
            pass
    return Handler


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--demo", action="store_true", help="synthetic fixtures; no local or GitHub reads")
    parser.add_argument("--port", type=int, default=8766)
    args = parser.parse_args(argv)
    with ThreadingHTTPServer(("127.0.0.1", args.port), handler(SnapshotCache(args.demo))) as server:
        print("G.O.A.T. dashboard {}: http://127.0.0.1:{}".format("DEMO" if args.demo else "read-only", server.server_port), flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
