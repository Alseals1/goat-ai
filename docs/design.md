# G.O.A.T. AI: design

G.O.A.T. AI keeps every task in a GitHub Issue. Agents carry a task through four stages (intake, plan, implement, review) and hand a pull request to a person; people hold every gate and make every merge. This document explains how an issue carries its state, how agents avoid stepping on each other, and what happens when something goes wrong.

## The flow of one task

1. A task is an issue. Issues in `stage:discovery` (the backlog) are ignored. A person assigns the issue and labels it `stage:intake` and `goat:ready`.
2. **Intake** (Sonnet) restates the task, proposes a size, and stops at `goat:tier-review`. A small fix can skip step 3 (see "Small fixes skip the plan").
3. **Plan** (Opus) writes a spec and a plan. For sizes M, L and XL, or when the plan touches an always-gate area (a database migration, auth or permissions, CI or deploy settings, a new dependency), it stops at `goat:plan-review`. An XL task is split instead of planned.
4. **Implement** (Sonnet for S and M, Opus for L and XL) works in its own git worktree on a `goat/<number>-<slug>` branch and opens a draft PR. Size L is built as stacked PRs.
5. **Review** (Opus, in a fresh session) reads the diff and the CI checks. It either sends fixes back to Implement (at most two rounds, then it asks a question) or marks the PR ready and stops at `goat:merge-review`. Either way it scores the PR's merge risk (below).
6. **A person merges.** The coordinator notices and moves the issue to `stage:staging`.
7. **A person closes the issue.** The coordinator then runs a retro, removes the local worktrees and branches, and sets `goat:done`. Now and then an aggregate retro turns many retro notes into improvement issues.
8. **Whenever a person wants the app exercised,** they run `/goat-qa`. The QA agent starts the app on local services, walks it in a browser, and files bugs and UX or UI recommendations as `stage:discovery` issues. It is a side role like retro: no claim, no stage, never a gate.
9. **Whenever a person wants ideas for a planned part,** they run `/goat-research <topic>`. The Research agent reads the project's design docs first, then public sources (Reddit, game design and gaming sites, reviews, research on play), drops anything that breaks the project's rules or relies on compulsion, talks the proposals over with an Opus subagent playing the project manager (fit in the roadmap, issues to wait for, suggested priority), and files up to 5 proposals with their sources and that view as `stage:discovery` issues. In an autopilot repo they start only once the owner gives them a `prio:` label. Like QA it is a side role: no claim, no stage, never a gate.

Agents never approve a gate, answer a question or merge. The gate rules live in `goat-config.json`; the Intake and Plan agents apply them. A repo can also run on **autopilot** (below): then the coordinator, in code, approves the gates, merges, runs QA, closes the issue and starts the next one.

## How an issue holds its state

| Need | Where it lives |
| --- | --- |
| Stage | One `stage:*` label. A closed issue is done |
| Status (what it waits on) | At most one `goat:*` label. No `goat:` label means G.O.A.T. ignores the issue |
| Size and priority | `size:*` and `prio:*` labels |
| Merge risk | One `risk:*` label, set by Review |
| Skip the plan | `plan:skip`, set by Intake on a size S fix |
| Owner | The assignee. G.O.A.T. only works on issues assigned to the `gh` user |
| Grouping | The milestone. G.O.A.T. shows it, and `add` can set it |
| Identity | The issue number. Branches are `goat/<number>-<slug>` |
| Claim, claim expiry, PR link, short summary | One "G.O.A.T. state" comment: JSON inside a hidden HTML comment, followed by a short readable view |
| Long stage outputs | "Doc" comments, one per section, each with a hidden title marker. Writing a section whose title exists updates it in place |
| Conversation | The ordinary comment thread |

Label names are defined once, in `goat/board.py`. `goat.py setup-repo` creates them, and `claim` refuses to start when one is missing.

**Why labels plus one hidden comment.** Labels are visible, filterable and editable by hand on any GitHub screen, which is exactly how people operate the gates. One call changes a label and removes the old label of the same kind. A claim does not fit in a label because it holds a session id and a time, so it sits in a comment that only `goat.py` writes.

## Claims

GitHub offers no compare-and-set, so a claim is written and then read back:

1. `claim` reads the issue and checks that it is a G.O.A.T. issue, assigned to this user and ready for the role, and that the repo has every label.
2. It writes the state comment (claim as `role|session`, plus the expiry), then the labels (`goat:working`, and the new stage after an approved gate).
3. It reads the issue again. If the claim is not this session's, it stops with exit code 5 ("claim lost").

Every later write (`renew`, `post`, `doc`, `summary`, `release`) first re-reads the issue and stops with exit code 5 if the claim is no longer this session's, or if a person changed the `goat:` label.

A crashed agent leaves `goat:working` with a claim that eventually expires (10 minutes for intake, 30 for plan, 60 for implement, 15 for review). The stage's agent can then take over, after reading the last handoff. Two sessions claiming in the same second can still race; the read-back catches most such cases.

**Release** posts the handoff, writes the labels, then clears the claim. If it fails between the last two writes, the same session can run `release` again: it recognises the moved labels and its own claim, finishes the state write, and does not post the handoff twice.

## Human gates

| Gate | A person sees | To approve | To request changes |
| --- | --- | --- | --- |
| Size | `goat:tier-review`, the size label, the intake summary | Swap to `goat:approved` (change the `size:*` label first to override) | Comment, then swap to `goat:ready` |
| Plan | `goat:plan-review`, the "Spec and plan" Doc section | Swap to `goat:approved` | Comment, then swap to `goat:ready` |
| Merge | `goat:merge-review`, the review notes, a ready PR | Merge the PR; the coordinator moves the issue to `stage:staging` | Comment, then swap `stage:review` for `stage:implement` and `goat:merge-review` for `goat:ready` |
| Question | `goat:answer-question` and the agent's comment | Answer in a comment, then swap to `goat:ready` | |
| Chat | `goat:chat` and a comment with the resume command | Run `goat.py chat <number>` | |

When an agent hands an issue to a person, its comment ends with an @mention of the assignee. While agents use your own `gh` login GitHub does not notify you about your own comments, so the mention is only a visible marker; a separate bot login for the agents makes it a real notification (see "Open decisions").

## Small fixes skip the plan

Size says how much code changes, not how much is undecided. A size S bug fix, wording, test or docs change whose issue already says what "done" looks like gains little from a Plan run. A size S feature can still hide a product question, so it gets a plan. The goat-intake skill has the exact list; when unsure, it plans.

- Intake writes a short "Spec and plan" section itself and releases with `--skip-plan`, which sets the `plan:skip` label.
- **The size gate stays.** The person (or the autopilot) approves it as usual, and Implement starts. Removing the label or raising the size before approving gives the issue a plan.
- The CLI refuses `--skip-plan` from any role but Intake, for any size but S, without the "Spec and plan" section, around the size gate, or in a repo without the label (`goat.py setup-repo` adds it). It also refuses Intake releasing to Implement without the flag.
- Implement sends the issue back to Plan when it turns out not to be small. Tests and Review do not change.
- `tiers.S.skipPlan` in `goat-config.json` turns it off for every repo.

It is a label and not a field in the state comment because the coordinator's list read has no comments.

## Merge risk

Review findings say what is wrong with a change. Merge risk says what could go wrong if it merged, which is a separate question. The Review agent scores three separate measures, each low, medium or high with one sentence of evidence:

- **Potential damage:** how much the code matters if it breaks (payments or auth against a docs page).
- **Blast radius:** what else it can reach (callers, screens, data), and whether it is a one-way door such as a database migration or a deleted column.
- **Behavioral complexity:** not size. Ordering, concurrency, state machines and algorithm changes are complex even when small.

The overall level is the highest of the three. A measure Review cannot judge counts as high: unknown is never low. A stack is scored per PR and as a whole. The notes also say what would lower the level, if anything would.

`release --risk` sets the `risk:` label, and the CLI refuses a Review release to `merge-review` without it, and `--risk` from any other role. The Review agent runs in a fresh session and stops if it wrote the code, so the code is never scored by its author.

**For now the score only informs.** Nothing branches on the label: the autopilot merges as before. The plan is to watch the scores on real PRs, then let the autopilot merge only `risk:low` and hold `medium` and `high` for the owner.

## Stalled issues and the health check

Two failures that would otherwise be silent.

**A stalled issue.** When an agent runs on an issue and nothing about the issue changes, the coordinator retries, but at most twice. On the turn that reaches that cap, `escalate_stalled` (in `goat/coordinator.py`):

1. Swaps the issue's `goat:` label for `goat:stalled`. This goes first: if the repo lacks that label, nothing else is posted, and the next turn tries again without flooding the issue with comments.
2. Comments on the issue, @mentioning the owner, with the agent, the number of runs, the stage, the previous status, the path of the latest agent log on this machine, and how to retry.
3. Shows a desktop notification (`goat/notify.py`: `osascript` on macOS, `notify-send` on Linux; the text is passed as arguments, so an issue title cannot run as code). `"notifications": false` turns it off.

A person retries by swapping `goat:stalled` for `goat:ready`; that also changes the attempt key, so counting restarts. Agents cannot set `stalled`, because it is not a release status.

**A dead coordinator.** The coordinator writes a heartbeat file (`goat/health.py`) at start, about every 15 seconds while idle, around each turn, and when it stops on purpose. `goat.py health` combines that file with a liveness check of the process and answers running, stale, died, stopped or never (see the README). The write is atomic, a failed write never stops the coordinator, dry runs write nothing, and a stop signal (Ctrl-C or SIGTERM) is recorded as a deliberate stop, so only a real death looks like one. G.O.A.T. does not restart the coordinator by itself: starting agents is a decision for whoever owns the laptop, and a crash loop would burn money. `health --notify` is meant for a scheduled job.

## The named team

Each role has a first name and a one-line voice (`agents` in `goat-config.json`; `goat/team.py` reads it). Comment headers become `🤖 Priya · Review agent · handoff · G.O.A.T. 0.1.0`, the coordinator signs as `Dex · Dispatcher`, and desktop notifications are titled with Dex's name and address the owner by the name in the local config (`owner`). It is cosmetic by design:

- Nothing branches on a name. The role stays in every header, and the name goes before it, so the Review skill's round counting (it looks for "Review agent · handoff") keeps working.
- A role with no entry in the cast keeps its plain title, so removing the section restores the old wording.
- The voice is limited to the first and last sentence of a post. Findings, plans, code, commit messages and PR titles stay plain, bad news is never softened, and an agent never claims to be a person (protocol section 5).
- The owner's name and title live in the local config, not in the repository.

## Discord messages

The coordinator can post into a Discord channel through a webhook (`goat/discord.py`, `goat/messenger.py`). Each message is signed by the teammate who owns the moment, using the webhook's per-message name.

- **When.** `tell_waiting` runs each turn. It announces an issue the first time it is seen at a gate, a question or a chat, and remembers what it announced in the coordinator's state file (`notified`). The memory is cleared when the issue leaves the waiting state, so a second round is announced again. A failed send is logged and retried on the next turn; it never stops the coordinator. Dex also announces merges and stalled issues.
- **Activity.** `tell_stage_moves` also runs each turn and remembers each issue's stage in the state file (`stages`). An issue seen for the first time, or one that moved into staging or done, is recorded without a message. `start_launches` and `prune_finished` take an optional `announce` callable (`activity_announcers` in `goat/coordinator.py`) for "agent started" and "agent finished". After a stage run ends, the issue is read once so the message can name who it is on (`messenger.on_whom`: the owner at a gate, a question, a chat or a stall; the agent with a live claim; else the agent due next). The aggregate retro has no issue, so it is not announced. A failed send is logged and, for moves, retried on the next turn. `"discordActivity": false` turns the three message kinds off. A run that ends while `goat.py status`, `stop` or `update` prunes the state first is not announced.
- **Secrets.** The webhook URL lives in `~/.goat-ai/discord.env`, outside the repo. It never appears in logs, errors or messages, and the agents' deny rules block reading that file and calling Discord (`agent-settings.json`).
- **Hardening.** `allowed_mentions` is empty on every message, so issue text cannot ping anyone. Text is stripped of control characters and cut to Discord's limits. Rate limits are waited out (capped) and retried, as are server errors.
- **Certificates.** Verification is never turned off. When Python has no root certificates of its own (the python.org build on macOS), the system bundle is used.
- **Tests.** The test package points the env file at an empty temporary folder, so no test can read the real settings or send a real message.

**The research channel.** `DISCORD_WEBHOOK_RESEARCH`, a second webhook for a channel of its own, carries the Research agent's talk with the project manager. The Research agent posts each turn with `goat.py research-say --as research|pm`: the agent never sees the URL, because `goat.py` reads the env file in its own process, and the deny rules still keep agents away from the file and from discord.com. Long turns are split at paragraph breaks into Discord-sized messages. With no research webhook, `research-say` posts nothing and exits 0, so a research run never fails on Discord.

## Approving from Discord

The owner types `start 9`, `approve 9`, `send back 9: note` or `answer 9: text` in a private channel. `goat/inbox.py` reads it (REST polling with the bot token, every 15 seconds while the coordinator waits between turns: no gateway connection and no libraries) and the coordinator makes the label change.

- **Not an agent.** The coordinator acts as the owner, with the owner's `gh` login, through `label_changes` and `set_labels`, the same path as a hand edit, so a label slip (removing the wrong label) cannot happen. Agents never read Discord and cannot change gate labels.
- **Checks, in order.** The message is from `DISCORD_OWNER_USER_ID` and not a bot or webhook, in the approvals channel, a plain message or reply, not empty, and under 30 minutes old. The issue is read fresh, is an open goat issue assigned to the owner, has no live claim, and waits at the gate the command is for. Approve: size or plan checkpoint. Send back: size, plan or merge checkpoint. Answer: a question. Everything else changes nothing and gets a reason.
- **Never a merge.** `approve` on a merge checkpoint is refused. Send back from merge review sets `stage:implement` and `goat:ready`, the documented path.
- **At most once.** The cursor (`state["inbox"]["after"]`) moves and is saved before the command runs.
- **Listening late.** The inbox remembers when it started. The first look reads the previous 30 minutes, so a message typed just before it started listening gets a reply ("I had not started listening") instead of silence, and a message typed just after is acted on. A message sent before the start is never run, including after a restart.
- **Start.** `start N` is for an open issue with no goat label, in the backlog (or with no stage), assigned to nobody or to the owner. The owner is assigned first, then `stage:intake` and `goat:ready` are set, then a note is left. Issues already in the factory, past the backlog, closed, or owned by someone else are refused.
- **Order of writes.** A note (send back, answer) is posted before the labels change, so an agent never restarts without it. For an approval the labels change first, then the audit note; a failed note is reported but the approval stands.
- **Audit.** Every action leaves a comment starting with `<!-- goat:discord -->`. The owner's words have no robot header, so agents read them as a person's comment.
- **Turn at once.** A successful command triggers a turn, like the `r` key, so the next agent starts without waiting for the interval.
- **Replies.** Dex answers in the channel as the bot, as a reply to the message. If the bot cannot write there, the webhook posts into the dispatch channel instead.
- **Quiet failures.** A problem (bad token, channel not found, bot not allowed in) is logged once until it changes. The channel is looked up again every 5 minutes, so creating it while the coordinator runs works. An empty message from the owner means Message Content Intent is off, and Dex says so once.
- **Secrets.** The token is only in the `Authorization` header and is removed from every error. `discord-check` reads only. Agents are denied the file, Discord, and both commands.
- **Residual risk.** A taken-over Discord account could approve a size or plan, never a merge. Two-step verification is the defence. A PIN word is an option if needed.

## Pausing the coordinator

The owner can turn the coordinator's spending off without reaching the laptop: `pause`, `stop` or `resume` in the approvals channel, or `goat.py pause [--stop]` and `goat.py resume` in a terminal (including a Claude Code session driven from a phone with Remote Control). `goat/pause.py` holds the switch.

- **A file, not a flag in memory.** The switch is `~/.goat-ai/coordinator/paused.json`. A terminal pause reaches a running coordinator, and a coordinator started while the file is there stays paused. An unreadable file counts as paused: the point is to stop spending, so in doubt it stays off.
- **What a pause stops.** The turn notes agents that ended and records what autopilot QA and project manager runs did (closing an issue QA tested, starting the PM's picks on the board), then returns. No agent of any kind starts, no gate is approved, nothing merges, no follow-up and no early turn runs. Running agents finish their step.
- **Stop.** `stop` (or `pause --stop`) is a pause plus `goat.py stop`: SIGINT to each running agent's process group. Their claims expire and the issues show as stale, as after `goat.py stop`; after the resume the coordinator starts them again.
- **Resume at once.** The wait checks the file every 15 seconds. A resume from a terminal runs a turn within that time; a resume from Discord runs one at once, like any command.
- **People only.** Agents are denied `goat.py pause` and `goat.py resume`, and the commands refuse to run when `GOAT_HEADLESS=1`: an agent that resumed the coordinator would undo the owner's stop.

## The Label Doctor

People operate the gates by editing labels, and G.O.A.T. acts only on an issue whose labels make sense, so a slip used to be a silent no-op. `goat/doctor.py` reads the same issues the coordinator reads and, for each issue assigned to the `gh` user or to nobody, checks that it has one known stage label, at most one known `goat:` label, and a pair that some agent or person acts on (see the README for the full list). Each problem has a stable code, a short form for `list --problems`, the text, and the fix.

- **It only reads.** `goat.py doctor` and `list --problems` change nothing.
- **It never decides a gate.** When two `goat:` labels disagree, such as `goat:approved` beside `goat:tier-review`, the fix names both choices ("if you approved the gate, remove ...; if not, remove `goat:approved`"). It never suggests turning a missing approval into one.
- **`goat:working` waits an hour.** An expired claim is normal for a while: the coordinator restarts the stage's agent on its next turn. The doctor reports it only when the claim ended more than an hour ago, or when there is no claim at all.
- **A closed issue** only needs `goat:done`. A leftover status is reported with `goat.py cleanup` as the fix, because the cleanup replaces it.

Planned next: the coordinator runs the same check each turn and tells the owner once per problem, and a `--fix` option makes only unambiguous structural fixes after asking.

## Merge detection

A merged PR is a native GitHub event, so the coordinator looks for it each turn (`goat/merge.py`). For each of your issues at `goat:merge-review` it looks for merged PRs on `goat/<number>-*` branches. It moves the issue only when the PR stored on the issue (the bottom PR of a stack) is among them, no `goat/<number>-*` branch still has an open PR, and **every merged part has actually reached the default branch**. It then posts a comment and sets `stage:staging` with no `goat:` label.

That last check matters for stacks. If you merge part 1 into `main` and then merge part 2 while its base is still part 1's branch, part 2 lands on that old branch and never reaches `main`, even though GitHub shows "Merged". The coordinator checks each merged PR's commit against the default branch (`commit_on_branch`). A stack merged top-down into the parent branches and finished by merging the bottom into `main` is fine, because the bottom part then contains the rest. When parts are stranded, the issue stays at merge review, a comment (marked `<!-- goat:stranded -->`, posted once) explains how to finish, and each turn logs "Not moving #N". Turning on "Automatically delete head branches" in the repo settings avoids the problem, because GitHub then re-targets the next part to the default branch after each merge. PR bodies say `Refs #<number>`, never `Closes`, so merging does not close the issue: closing is a person's step and starts the retro. `"autoAdvanceMerged": false` in the config turns this off.

## Autopilot

`goat/autopilot.py`, turned on per repo by the `autopilot` section of the local config. The coordinator does in code what a person does at each gate; agents gain no power. Each turn, for each autopilot repo, before the merge check and the launches:

- **Gates.** `tier-review` is approved at once. `plan-review` is approved once every issue on the body's first `Depends on` line is closed (closed issues come from this turn's read, others from one `gh issue view`, and an unreadable one counts as open). This replaces the habit of holding a plan approval until its dependencies merge. The label goes first, then a note marked `<!-- goat:autopilot-approved -->`. The items read this turn are updated in place, so the next agent starts in the same turn.
- **Merge.** For an issue at `merge-review` with no live claim and no hold since the last review handoff, it looks at its open `goat/<number>-*` PRs and acts on the lowest one (the one whose base is not another open part): re-target it to the default branch if the part below was merged, then on a later turn read `gh pr view` (draft, `mergeable`, `statusCheckRollup`) and merge it once it is not a draft, `MERGEABLE`, and no check failed or is pending. **CI guard:** before any merge it reads the default branch's own CI (`branch_ci`: the push runs on its head commit). Red stops every merge in that repo until it is green again, and Dex says so once per failing run; still running means wait. At most one PR merges per turn, so each merge waits for the CI run its own merge started, and a merge that breaks the branch stops the next one. In a repo with CI, a PR with no checks has not been tested yet (a re-targeted stack part waits for its new run): it waits, and is held after 30 minutes. Only a repo with no CI at all merges a PR that has no checks. One PR uses `mergeMethod`; a stack uses merge commits so each next part still applies cleanly. A failing check or `CONFLICTING` sends the issue back to Implement (note first, then `stage:implement` and `goat:ready`), at most `MAX_SEND_BACKS` (2) times, counted by `<!-- goat:autopilot-sendback -->` comments. Anything else is a **hold**: a `<!-- goat:autopilot-hold -->` comment that @mentions the owner; Discord then announces the merge review as usual, and the autopilot leaves the issue until a new review round. It never merges when the default branch is `main` or `master` (`NEVER_MERGE_INTO`): production stays a person's step.
- **QA.** When `goat/merge.py` moves an autopilot issue to staging, the issue is queued in the coordinator state (`autopilot.qa`). A `qa` run (`/goat-qa <number>`, Sonnet, cap 1) starts in `<repo>-goat/qa`, a worktree detached at `origin/<default>` that keeps untracked files (installed packages) between runs and refuses to move when a tracked file changed. An entry queued in this turn waits for the next turn's read (this turn's read still shows the stage before the merge); it is dropped only when the issue is closed. When the run ends, the coordinator reads the JSON log: on success it posts the final reply (cut at 6,000 characters, marked `<!-- goat:autopilot-qa -->`) and closes the issue, which starts the retro and the cleanup; on failure it tries once more, then comments and leaves the issue in staging. In autopilot QA files at most 3 issues, high or medium only, which keeps a polish loop from feeding itself.
- **Next work.** In flight means the owner's open issues with a goat label that do not wait on a person (a question, a chat or a stall), plus issues waiting for QA. While fewer than `inFlight` are in flight, the daily start count is under `maxStartsPerDay`, and the backlog has an issue whose dependencies are closed, a `pm` run (`/goat-pm`, Opus, cap 1) starts in the main checkout. Its attempt key is the ready list, the in-flight list and the room, so a PM that picked nothing is not run again until the board changes. The PM writes picks with `goat.py pick`, which checks the issue is ready and a slot is free and writes `~/.goat-ai/coordinator/picks/<owner>__<repo>.json`, nothing on GitHub. When the run ends the coordinator takes the file, checks each pick again (open, backlog, no goat label, not someone else's, dependencies closed, room left) and starts it like Discord's `start`: assign, then `stage:intake` and `goat:ready`, then a note. A start triggers a turn at once. A research proposal (`board.RESEARCH_MARKER` in its body) with no `prio:` label is blocked: ideas from the web are built only after the owner sets a priority.
- **Discord.** Dex announces merges, QA closes and PM starts. Gates the autopilot handles are not announced as waiting; held merges are.
- **Every agent in an autopilot repo** gets `GOAT_AUTOPILOT=1`. The skills read it: Review knows its pass is the go-ahead to merge, QA knows its worktree and its filing limit, and every agent knows that a question is the only way left to stop for a person (protocol section 17).
- **Limits.** Merges and closes use the owner's `gh` login, like the Discord inbox. Branch protection that requires an approving review blocks the merge (the owner cannot approve their own PR); the autopilot then holds. A bot account (see "Open decisions") would remove that limit.

## Safety

Safety comes in layers: deny rules in `agent-settings.json` (headless agents only), checks in code, rules in the protocol and skills, and the automatic permission classifier.

- Agents reach issues only through `goat.py`. `gh api`, `gh issue`, `gh label`, `gh project`, `curl` against `api.github.com`, and GitHub MCP write tools are denied. `goat.py` itself runs `gh` as a subprocess, which the agent's deny rules never see.
- Agents may run the read-only `gh pr view`, `diff`, `list` and `checks`, plus the PR commands the protocol lists. They may not merge, close, approve or request changes.
- Building and releasing the app is denied (`eas build`, `eas submit`, `eas update`, `fastlane`, store uploads), as are remote-database and hosting CLIs.
- In code: an agent can only set the statuses `release` allows (never `approved`, `working` or `done`), `add --ready` is refused for headless agents, ownership and claim are checked on every write, and the cleanup runs its "nothing can be lost" checks before it removes anything.
- Autopilot approvals, merges, closes and starts are coordinator code, never an agent action. The PM's `pick` only writes a local file, which the coordinator re-checks before it acts.
- herdr: a coordinator started in a herdr pane would pass herdr's socket to every agent, and with it control of every pane (typing `gh pr merge` into the developer's own session, for example). `agent_env()` removes all `HERDR_*` variables, so herdr's skill and CLI see no herdr session, and `herdr` is denied as a second layer. The `goat-herdr` skill is for the developer's interactive session and stops when `GOAT_HEADLESS=1`.
- Deny rules match command text, so they are a second line of defense rather than a boundary. Interactive sessions do not load `agent-settings.json`.

## Other design points

- **Issue numbers** make lookups direct: one call, no scanning of a board.
- **Review reads `gh pr checks`.** A failing check that the change caused is a `must fix`, and the verdict line shows `CI: pass | fail | pending | none`.
- **Retries.** `goat/github.py` retries rate limits and network errors twice before failing.
- **The summary is capped at 2,000 characters** to stay short; the full text always lives in the Doc sections and is never cut.
- **Gate rules are applied by agents**, not enforced inside `release`, and CI status is not required for `merge-review`.

## Keeping agent context small

Every token an agent reads stays in its context and is read again, from the prompt cache, on every later step. A plan run of 30 steps that reads 100k tokens of docs and threads re-reads about 3M tokens. So the CLI and the skills keep what an agent reads small:

- `goat.py protocol --sections N,N` prints only the protocol sections a skill names. Stage agents read 12 of the 17 sections (about 60% of the text) and open section 7, 15 or 17 only when a step needs it. `goat.py guide` is read only when an agent is unsure about a command.
- `goat.py show --brief` keeps the newest Doc section of each kind ("Spec and plan (revision 2)" replaces "Spec and plan") and the newest 6 comments, and says what it left out. On RocketPal it halves #39's thread and cuts #31's from about 100k to 23k characters. Review uses the full view, because it counts rounds and finding IDs across the history.
- Protocol section 10, "Reading for context": explore with Sonnet `Explore` subagents, read long files and docs by part and by named section, and batch independent reads into one step.
- Protocol section 10, "Keeping output short": trim test and build output, search saved output instead of reading it, let a Sonnet subagent look at screenshots, and run targeted tests while building with the full set once before the push. Transcripts of the costliest Implement runs (126 and 234 steps, context up to 280k tokens) showed whole test logs, saved outputs read in full, and screenshots kept in context.
- **Lean launches** (`LEAN_FLAGS` in `goat/coordinator.py`). Headless agents start with `--strict-mcp-config`, so the developer's MCP servers and connectors (none of which an agent uses; QA drives Playwright from the shell) stay out, and `--exclude-dynamic-system-prompt-sections`, so agents in different worktrees share one cached system prompt. On the owner's machine this cut the starting context of every step from about 48k to 31k tokens.
- **Effort per role** (`effort` in `goat-config.json`, passed as `claude --effort`). Plan, Implement, Review and the project manager stay on `high`; Intake, Retro and QA, which summarize or follow a checklist, run on `medium`. A role missing from the section uses `DEFAULT_EFFORT` in `goat/choose.py`; an unknown level is ignored.

## Retro proposals

`goat/retro_proposals.py` reads the saved retro notes (`## Went badly` and `## Suggestions` bullets) and groups bullets that say roughly the same thing, by word overlap, across two or more different notes. `goat.py retro-proposals` prints them with their source notes. It is read-only and creates no issue, which keeps the decision with a person. The aggregate retro agent does a similar job and can write issues; this view does not.

## Review providers

`review.provider` selects who reviews a PR: `claude` (the Review agent, the default) or `codex` (a read-only Codex CLI call made by the coordinator). Under `codex` the Review agent is never launched, so Claude cannot stand in for a required Codex review.

- The Codex call is read-only and ephemeral, in an empty folder, with the environment limited to `ALLOWED_ENV` in `goat/providers.py`. It returns a JSON result that must match `goat/review_result.py` exactly; anything else (a timeout, a non-zero exit, a malformed or stale result) is a hold, never a pass.
- The judge: a `return` verdict or any P0 or P1 finding returns the PR, even under a pass verdict; an unexcepted P2 holds; no supplied Test evidence holds; a failing supplied test returns.
- One Codex call per turn (`CODEX_REVIEWS_PER_TURN`), each at most 180 seconds. That leaves about two minutes of margin under the 300-second heartbeat threshold for the rest of the turn. It is a margin, not a guarantee (see Known limits). A stack takes one turn per PR. Results are cached per `owner/name#issue`, per PR, head and base.
- Codex does not run tests. Its verdict depends on the Test evidence the Implement agent wrote; that evidence is self-reported. For autopilot repos the independent check is a named CI check (`autopilot.requiredChecks`) and the hosted `goat/tests` status.

## Re-review requests

A person can ask for a fresh Codex review of an issue from the terminal view (`R`). The request is a file in `~/.goat-ai/coordinator/review-requests/`, one per issue, created exclusively, so a second request waits as the first. The coordinator takes it at the start of its next turn:

1. It re-reads the issue from GitHub. It refuses the request if the issue is not the owner's, not at the Review stage, or missing, and records the refusal.
2. It waits, keeping the file, if an agent holds the claim or GitHub cannot be read or written.
3. Otherwise it clears the issue's cached Codex passes, posts a note, and sets `goat:ready` through `label_changes`. A ready issue gets no note. The Codex review then runs on a later turn.

It never merges and never approves a gate.

## Event log and metrics

The coordinator writes the telemetry tables in `~/.goat-ai/events.sqlite3` (`goat/events.py`); owner improvement commands write a separate decision table. Each event row is a decision with a deduplication key (repository, issue, time, role, decision, head SHA, reason), so a retried write is stored once. Fields are fixed: no prompt, agent output or credential is stored, and reasons are short, redacted and single-line. A failed write is logged and never stops a turn.

Recorded: `start`, `finished` (exit code and duration), `stalled`, `merged` (autopilot), Codex `pass`, `return` and `hold`, `re-review`, and `re-review-refused`.

Not recorded in the original events table: Claude review outcomes, label changes made by agents through their skills, human approvals, or cost and tokens (the separate model_runs table tracks available usage). Analytics (`goat/analytics.py`) is a pure, read-only module over those rows. Its first-pass rate is Codex-only and per issue stack: it uses the issue-level "pass" or "return" written at the stack handoff (no review SHA), not the per-PR "pr-*" rows, which keep the review durations. A stack whose first part passes and whose second part returns is not a first pass. The rate is labeled that way everywhere it appears. Cycle time runs from an issue's first recorded event to its merge. Cost is reported as unknown.


### Learning observations

The coordinator extends the same SQLite file with an additive `review_observations` table. It records one substantive
Codex review per repository/issue/PR/head/base, only after the current head and base have been re-read. Repeated runs
on an unchanged revision do not inflate the sample. A hold without findings (such as a timeout) is not an observation.
The base branch is hashed. Finding summaries are classified in memory into a bounded set of coarse, possibly
overlapping themes and priorities; the raw summaries, evidence and paths are not retained in this table. Observation
write failures are logged without changing any review or merge decision.

`goat.py learning` opens the existing database read-only, filters a UTC lookback window and optional repository, and
counts distinct repository/issue pairs per theme. It offers a static advisory recommendation only for known themes
affecting at least two issues. A missing database or old schema is reported explicitly; corrupt data is an error.
No historic finding text is reconstructed, no new review is launched, and no instructions, GitHub objects, or model
parameters are modified. Keyword classification is approximate; these results are candidates for human validation
alongside the existing retrospective process. The JSON report is versioned for future dashboard use.


### Improvement decisions, routing and accounting

`improvement_decisions` stores owner decisions on current recurring themes, a frozen baseline of distinct issues and
implementation attestations. `goat.py improvements` measures fresh issue recurrence in the equivalent post-change
window. The normal review/merge process authorizes any version-controlled implementation. No automatic instruction
mutation occurs. Headless decision writes fail before accessing the ledger.

`model_runs` records each coordinator-managed call before admission and completes it once. Budget admission is a
SQLite transaction so concurrent calls cannot both allocate the same allowance. Claude's existing JSON output
provides numeric usage and a reported estimate when present. Codex's JSONL completed-turn usage is parsed without
storing the stream. Unreported costs retain configured admission reserves. An enabled budget fails closed on ledger
write failure; no-budget installations retain prior launch behavior. Actual spend, subscription billing, untracked
manual sessions and in-flight overruns are outside the local controller's reach. See README for config and examples.

Adaptive routing is opt-in and only promotes cheaper implementation routes to Opus after a return or a poor
attributable first-pass record. It uses at least five observed issues, excludes ambiguous outcomes and never changes
the review provider. The coordinator applies the same provider and accounting rules to immediate follow-ups as it
does to full turns. Scorecards and budget status are read-only versioned JSON views for future clients.

## Limits

These are the limits the code enforces. Optional estimated monetary admission budgets exist, but there is no hard cap on actual in-flight spend, token consumption or how long a Claude agent run may last.

| Limit | Value | Why |
| --- | --- | --- |
| `maxAgents`, `maxAgentsPerRepo`, `maxAgentsByRole` | 3 total by default | cap concurrent work |
| `intervalSeconds` | 900 by default | time between turns |
| Early turns | wait 60 s, up to 3 retries | start waiting work quickly without spinning |
| Attempts before stalled | 2 | stop an agent that changes nothing |
| Claim lease | 30 minutes | a dead agent's claim expires |
| Codex call | 180 s, one per turn | margin of about 120 s under the 300 s heartbeat threshold, not a guarantee |
| Codex returns per issue | 2 | then a person decides |
| PRs per Codex stack | 8 | bound one review |
| Re-review queue | 50 | bound the request folder |
| Autopilot `inFlight`, `maxStartsPerDay` | 2 and 10 by default | bound autopilot work |

## Local and hosted enforcement

Local enforcement is the coordinator and the agents' deny rules, on the developer's machine. It is only as strong as that machine's `gh` login and the coordinator's uptime. Hosted enforcement is GitHub's branch protection and required checks, and CODEOWNERS on the workflow folders. The autopilot never merges into `main` or `master`, whatever the hosted settings say. The split is described for users in the README and in [docs/pr-workflow.md](pr-workflow.md).

The owner can run the read-only `release-check` audit on any PR, including non-factory work. It checks exact
head and base evidence, independent-review login allowlists, named CI and readable classic branch protection.
It reports holds but never writes a status, authorizes a merge, or changes the automatic coordinator path.
Live GitHub branch enforcement, separate reviewer identity and the disposable-PR test remain owner setup
requirements. See the [release audit guide](pr-workflow.md#owner-release-readiness-audit).

## Known limits

- Codex does not run tests, and its evidence is self-reported (F15). Only a named CI check is independent, and only in autopilot repos under `codex`.
- Heartbeat margin: the coordinator is blocked while a Codex call runs (up to 180 s), so the heartbeat cannot report then. The rest of the turn has about 120 s of margin under the 300 s threshold. That is not a guarantee: a slow GitHub call or other slow step in the same turn can use it up, and the heartbeat then reads stale while the coordinator is still working. Not measured live. A non-blocking review would remove this risk.
- `goat/providers.py` defaults the bare Codex primitive to 180 s, the same as the review. A test checks the default against the heartbeat margin (F25).
- The event log records the coordinator's decisions only. A Claude review's outcome, and label changes made by agent skills, are not recorded, so the analytics are incomplete for those.
- No monetary spend cap exists, and no token data is recorded. Cost is unknown. This documentation does not estimate it (F27).
- No limit on agent run length exists. A stuck agent holds its slot until it exits.

Older limits:

- The claim is not atomic (see Claims).
- `board_items` reads at most 500 issues that carry a `goat:` or `stage:` label, newest first. A repo with more needs paging.
- Run records, attempt counts, retro notes and claim records live on one machine. A second machine cannot `chat`, run a retro, or count attempts.
- The coordinator trusts process ids with no start-time check, so a reused pid looks alive. `goat.py health` shares this weakness, but it reports "running" only while the heartbeat is also fresh, which makes a false positive unlikely, not impossible.
- The heartbeat proves the coordinator is alive, not that it makes progress: a coordinator stuck inside one turn goes stale after 5 minutes, but one that loops without progress does not.
- A person's label edit between two agent writes is caught by the next write's check, not before.
- GitHub limits a comment to 65,536 characters, so a longer spec must be split into two Doc sections.

## Open decisions

- **Agent identity.** Agents currently act as your own `gh` login. A separate bot account would give real notifications and clear attribution, and would let you approve a PR yourself. It needs a second account, a token (`GH_TOKEN` for the coordinator) and collaborator access. The code needs no change, because `gh` takes the login from `GH_TOKEN`.
- **The Supabase schema and the app's first screens** are still backlog issues in the app repo. G.O.A.T. does not depend on the app's stack: the Plan agent learns the test, lint and run commands from the project's own `CLAUDE.md`.
