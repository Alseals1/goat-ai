# G.O.A.T. command center

A separate local, read-only dashboard written in HTML, CSS, browser JavaScript and Python's standard library.
It does not replace the terminal interface, the animated floor in `viz/`, GitHub or the coordinator.

## Preview and run

From the factory checkout:

```sh
python3 dashboard/server.py --demo
```

Open http://127.0.0.1:8766. This is clearly labeled synthetic data, and never reads your real configuration,
projects, process state or ledger. Use Ctrl-C to stop. Run without `--demo` to inspect real data:

```sh
python3 dashboard/server.py
```

Use `--port 8767` if the default port is occupied. Keep the address on localhost; this is **not a remotely
hosted application**, and exposing it publicly is not supported.

## Sections

- **Overview** — heartbeat, open factory-managed issues, human gates, stages, recent recorded decisions and local policy.
- **Pipeline** — filter by repository, issue text and status, inspect next steps and review cache. Real issue links open GitHub.
- **Agent team** — role identities, recorded assignments (not proof of live processes), and CLI presence.
- **Intelligence** — recurring learning themes, recommendations, owner decision status, no automatic instruction edits.
- **Usage & budgets** — estimates, known or unknown usage, scorecards, budget status. These are not subscription billing.

## Data and trust

The server's `/api/snapshot` is version 1. It calls the existing GitHub client, board and next-step logic,
SQLite readers, scorecards, learning reports, improvement reports, budget calculations, coordinator heartbeat
and policy parsing. It reads configured repository names from local configuration and never exports full config,
checkout paths, raw agent logs, prompts, tokens or session identifiers. Cached board rows on an unsuccessful read are
explicitly stale, and incomplete board totals are unknown. A snapshot is refreshed at most every 30 seconds; the UI
polls every 30 seconds and shows the snapshot timestamp. A slow GitHub read can delay updates.

The server only listens on loopback, accepts expected local Host/Origin headers and serves fixed static assets and
the single JSON snapshot. It has no write endpoints, browser cross-origin access grants or model calls. The issue title
and metadata are rendered as text, not interpreted as HTML. Any local process can read this local dashboard; it is
not an authentication boundary against other users or software on the workstation.

The dashboard is not hosted enforcement. Branch protection, current independent approvals, correct model credentials,
and the true health of other hosts are not verified by it. No enabled controls, auto-merging or production rollout are
part of this version. Continue to review and merge manually until the live verification checklist is complete.

## Tests

```sh
python3 -m unittest goat.tests.test_dashboard -v
python3 -m unittest discover -s goat/tests -t . -v
python3 skills/goat-board/tests/test_run_usage.py
```

For an optional JavaScript rendering contract check (requires Node, no packages), run `node dashboard/tests/smoke.js` from the factory checkout. It is a DOM shim, not a visual browser test.

Tests check offline fixtures, source failures, cache behavior, actual local HTTP requests, no arbitrary static-file serving,
no write route, and rejection of foreign origins and hosts.
