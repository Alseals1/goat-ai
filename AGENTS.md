# G.O.A.T. AI: agent guidance

This file is the short form for agents that read `AGENTS.md`. `CLAUDE.md` is the full project instruction set and wins if the two ever disagree. Read `docs/design.md` before changing behavior, and `README.md` for use.

## Rules

- Python standard library only. No third-party dependencies.
- All GitHub access goes through `goat/github.py` (the `gh` CLI). Other code takes a client, so tests use `goat/tests/fakes.py` (`FakeClient`) and never touch the network.
- Label names and the state-comment format live only in `goat/board.py`. A change there also updates `goat.py setup-repo` output, `goat/guide.md`, `skills/goat-board/protocol.md` and the tests.
- Agents never merge, approve a gate, or call `gh api`, `gh issue` or `gh label`. Autopilot merges are made by the coordinator in code, never into `main` or `master`.
- Do not create or push tags, and do not change `VERSION` except in a release PR.

## Test

```sh
python3 -m unittest discover -s goat/tests -t . -v
python3 skills/goat-board/tests/test_run_usage.py
```

The suite runs on Python 3.10 and 3.14 in CI (`.github/workflows/ci.yml`). It needs no network and no GitHub access.
