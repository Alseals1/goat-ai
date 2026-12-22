# Software factory: operator runbook

G.O.A.T. is the factory, not the application it builds. Keep a separate GitHub repository
and local checkout for each product. GitHub is the source of truth for tasks and code;
the factory is the orchestration layer on your machine. SQLite is the local evidence
and learning ledger, not a second issue board.

## Architecture

| Layer | Location | Job |
| --- | --- | --- |
| Dispatcher (Dex) | `goat/coordinator.py` | Reads issues, schedules roles within limits, watches completion, handles waits and recovery |
| Board and GitHub | `goat/board.py`, `goat/actions.py`, `goat/github.py` | Stage, status, owner, milestone, claim, documents, PRs and GitHub I/O |
| Model adapters | `goat/providers.py`, `goat/review_result.py` | Claude work; optional read-only structured Codex review; failure and revision validation |
| Role instructions | `skills/`, `goat-config.json`, `agent-settings.json` | Team roles, model effort, gate and lease policy, permitted operations |
| Workspace isolation | `goat/worktrees.py`, `goat/cleanup.py` | Per-issue branches/worktrees; preserve unsaved work |
| Test and merge policy | `goat/autopilot.py`, `.github/workflows/ci.yml`, `docs/workflows/` | Factory CI, target-repo workflow templates, exact-head review records and merge restrictions |
| Evidence and learning | `goat/events.py`, `goat/analytics.py`, `goat/learning.py`, `goat/improvements.py`, `goat/operations.py` | Events, recurring themes, owner decisions, routing, reservations and scorecards |
| Operator tools | `goat/cli.py`, `goat/tui*.py`, `goat/health.py`, `goat/pause.py`, Discord | Control and monitor the work; no direct TUI merge |
| Existing visualization | `viz/` | Optional local animated floor; distinct from the read-only executive dashboard |

GitHub issue → Maya (intake) → size gate → Theo (plan) → plan gate where required →
Jordan (implementation in an isolated worktree) → draft PR → CI + Priya (review via
Codex when configured) → fix and review again, or human merge gate → staging →
QA/retro/cleanup. Morgan selects backlog work only for autopilot; Rae researches proposals;
Quinn tests products; Sam identifies retrospective patterns. Names do not change permissions.
Alandis owns approvals and production merges.

## Bring up a workstation

1. Install Python 3.10 or newer, git, GitHub CLI, Claude Code and Codex CLI. Authenticate the
   tools on your workstation (`gh auth login`, Claude login, `codex login`); never put credentials
   into a repository.
2. With the coordinator stopped, from the reviewed factory checkout run `scripts/install.sh`.
   It links the CLI and skills and initializes or preserves the local configuration.
3. Add local checkouts by editing `~/.goat-ai/config.json`. Merge your actual values into
   your existing configuration, not a replacement. Example:

   ```json
   {
     "repos": {"owner/app": "~/Developer/app"},
     "coordinator": {"maxAgents": 2, "maxAgentsPerRepo": 1, "intervalSeconds": 300},
     "review": {"provider": "codex"}
   }
   ```

   Keep autopilot off for the first live validation. Review provider defaults to Claude if not
   explicitly configured; setting Codex requires the executable and does not silently fall back
   to Claude. Set routing and budgets later using the [README](../README.md#intelligence-engine-setup).
4. From each app checkout, run `python3 ~/.goat-ai/goat.py setup-repo --check`. With owner
   authorization run `setup-repo` to install missing labels. Write the app's own instructions
   and real test/run commands in its `CLAUDE.md`. Install its required GitHub checks and review
   protection separately using the [PR workflow guide](pr-workflow.md).
5. Start with one test issue. Assign it to the operator account, add `stage:intake` and
   `goat:ready` only when ready to spend agent time.

## Daily operations

From any terminal (the coordinator uses the configured repos):

```sh
python3 ~/.goat-ai/goat.py run --once --dry-run
python3 ~/.goat-ai/goat.py run
```

Use a dedicated terminal for the second command. Open another for:

```sh
python3 ~/.goat-ai/goat.py health
python3 ~/.goat-ai/goat.py status
python3 ~/.goat-ai/goat.py tui
python3 ~/.goat-ai/goat.py learning --json
python3 ~/.goat-ai/goat.py scorecards --json
python3 ~/.goat-ai/goat.py budgets --json
```

In GitHub, approve size and plan gates as needed. Review PRs with actual CI and independent
review before merging. The factory's local code review does not automatically post a formal
GitHub approval on every PR. Use the separate release audit (see the PR workflow guide).
If anything unexpected happens, `goat.py pause` stops new model launches and merges,
`goat.py pause --stop` also interrupts running agents, and `goat.py resume` resumes work.
Prefix commands with `python3 ~/.goat-ai/` as above. Keep the coordinator and its state on
one machine; do not run a second coordinator against the same projects.

## Improvement loop and safety

Codex observations retain bounded categories, not raw review text. Repeated issues generate
advisory proposals. The owner accepts or rejects a recommendation; a normal reviewed PR
implements it, and an owner attestation starts a comparable before/after measurement.
Historic reviews are not backfilled. This is workflow learning, not fine-tuning or autonomous
prompt rewriting. No recommendation edits instructions, runs a new agent or merges by itself.

Routing can promote cheaper implementation models to Opus based on size and attributable
review failure history; it never changes the independent review provider. The SQLite model
ledger records known tokens and provider-reported amounts where available. An optional budget
reserves allowance before admission; it is not a real-time hard billing cap. Missing usage
stays unknown. Back up the SQLite database while the coordinator is stopped or via SQLite's
backup operation, and back up config privately. Do not delete the ledger as routine maintenance.

## Backend exit criteria before the dashboard

- Both providers run on the intended workstation; one live low-risk disposable issue completes
  Claude implementation, tests, Codex review and the owner gate.
- Required CI and independent review are enforced on protected branches; new revisions invalidate
  prior evidence. Test human-authored and factory-authored PRs as described in the live checklist.
- Learning, owner improvement decisions, budget holds and routing are exercised on controlled
  data and checked against the live ledger. A budget hold must not count as a failed implementation.
- All offline tests and independently reviewed PRs pass. Keep the actual run links and reviewed
  SHAs. The dashboard must consume existing versioned JSON contracts and not duplicate gate,
  model or budget policy.

The initial read-only dashboard is documented in [the dashboard README](../dashboard/README.md). Its demo and local data reads do not waive the outstanding live enforcement checks above.
