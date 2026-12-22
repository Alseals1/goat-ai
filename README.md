# G.O.A.T. AI

A software factory where AI agents and people work together on a project's GitHub Issues, taking tasks to pull requests that are ready for human review.

G.O.A.T. stands for **Greatness. Ownership. Ambition. Technology.** It is four Claude Code agent skills (intake, plan, implement, review), a CLI (`goat.py`) that does every issue read and write, and a coordinator that starts the agents. Tasks live in GitHub Issues: labels hold the stage and the state, assignees are owners, milestones group releases, and comments are the thread. The design is in [docs/design.md](docs/design.md). See the [operator runbook](docs/operator-runbook.md) for architecture and daily operation.

This repo is the **factory**. The app it builds lives in a **separate repo** (see [Set up a project repo](#set-up-a-project-repo)). The factory is not tied to one app: any repo can be a project.

## Folder layout

| Path | What it is |
| --- | --- |
| `goat.py`, `goat/` | The CLI and the coordinator: add, claim, post, doc, summary, release, list, show, guide, setup-repo, cleanup, worktree, retro-facts, retro-save, retro-pending, retro-aggregate-save, version, update, and run, status, stop, pause, resume, chat. `goat/guide.md` is the guide that `goat.py guide` prints. `goat/github.py` is the only code that talks to GitHub |
| `VERSION` | The factory version (SemVer). See [Versions and updates](#versions-and-updates) |
| `goat-config.json` | Shared gate rules, claim leases, the team's names, and each agent's effort level |
| `agent-settings.json` | Allow and deny rules for the headless agents the coordinator starts. They may use `goat.py`, `gh stack` and read-only `gh pr` commands. They may not merge, call `gh api`, `gh issue` or `gh label`, force-push, or build and release the app |
| `skills/goat/` | General skill: runs `goat.py guide`, then uses the CLI |
| `skills/goat-board/` | Board status skill, and `protocol.md`: the rules every role skill follows |
| `skills/goat-intake/`, `goat-plan/`, `goat-implement/`, `goat-review/` | The four role skills |
| `skills/goat-qa/` | The QA skill: runs the app on local services in a browser and files bugs and UX or UI recommendations as backlog issues. See [QA](#qa) |
| `skills/goat-research/` | The Research skill: researches a planned part on the public web and files sourced design proposals as backlog issues. See [Research](#research) |
| `skills/goat-herdr/` | The herdr skill for your own interactive session: sets up a G.O.A.T. workspace in [herdr](https://herdr.dev), reads the coordinator's pane, opens chats and the app in panes. Role agents never use it. See [Run it in herdr](#run-it-in-herdr) |
| `skills/goat-pm/` | The project manager skill (autopilot): picks which backlog issues start next. See [Autopilot](#autopilot) |
| `goat/autopilot.py` | Autopilot: gate approvals, merges, QA after merge, and starting the PM's picks |
| `skills/goat-retro/`, `goat-retro-aggregate/` | The retro skills: one reviews a closed issue and saves a local note; the aggregate finds patterns across notes and adds improvement issues. See [Retros](#retros) |
| `scripts/install.sh` | Links the skills and the CLI, and creates the local config with default agent limits |
| `viz/` | The G.O.A.T. floor: a read-only, local web page that shows the agents and issues as an animated office. Run `python3 viz/live_server.py` and open http://127.0.0.1:8765. See [viz/README.md](viz/README.md) |
| `docs/` | The design |

## Requirements

- Python 3 (standard library only; developed on 3.10), `git`, the GitHub CLI `gh` (logged in: `gh auth login`), and the `claude` CLI.
- `gh stack` (GitHub's stacked-PR extension) is optional. Without it, agents use plain git and gh for PR stacks.
- Your `gh` login needs write access to the project repo: issues, labels, and pull requests.

## Set up (each developer)

1. Clone this repo, check out the newest release tag (or stay on `main` while the factory is in development), and run `scripts/install.sh`. It links the skills into `~/.claude/skills` and the CLI to `~/.goat-ai/goat.py`. It also creates `~/.goat-ai/config.json` with default agent limits.

   ```sh
   scripts/install.sh
   ```

2. Log in to GitHub with `gh auth login`, and make sure Claude Code is logged in (`/login`).

Any agent can run `python3 ~/.goat-ai/goat.py guide` to learn the CLI: the commands, the labels, and which commands agents may run.

## Set up a project repo

A project is a GitHub repo whose issues the factory works on, with a local checkout.

1. Clone the project repo. G.O.A.T. finds its GitHub repo from the checkout's `origin` remote. If the issues live in a different repo than `origin`, put this in the checkout's `.env` (gitignored):

   ```
   GOAT_GITHUB_REPO=owner/name
   ```

2. Create the factory's labels in the repo, from the checkout. It is safe to repeat, and `--check` only reports:

   ```sh
   python3 ~/.goat-ai/goat.py setup-repo --milestone "v0.1"
   ```

3. Give agents the project's own instructions in the project repo's `CLAUDE.md`: how to run the app, the tests and the linter, and the conventions. The Plan agent reads it, and the Implement agent uses the test commands the plan names.

## Run an issue

1. Create an issue (`goat.py add`, or on GitHub). Assign it to yourself, and add the labels `stage:intake` and `goat:ready`. Issues without a `goat:` label are never touched by the goat. `stage:discovery` is the backlog.
2. In the project repo, start a Claude Code session and run the agent for the issue's stage, or let the [coordinator](#run-the-coordinator) do it. The issue is named by its number.

   | Labels | Command |
   | --- | --- |
   | `stage:intake` + `goat:ready` | `/goat-intake <number>` |
   | `stage:intake` + `goat:approved` | `/goat-plan <number>` |
   | `stage:plan` + `goat:ready` | `/goat-plan <number>` |
   | `stage:plan` + `goat:approved` | `/model sonnet` (sizes S and M) or `/model opus` (L), then `/goat-implement <number>` |
   | `stage:implement` + `goat:ready` | The same as the row above |
   | `stage:review` + `goat:ready` | `/goat-review <number>` (in a new session) |

3. Answer questions and approve gates on GitHub, by changing labels and commenting:
   - **`goat:answer-question`:** answer in a comment, then replace the label with `goat:ready`.
   - **`goat:chat`:** run `python3 ~/.goat-ai/goat.py chat <number>` in a terminal. It resumes the agent's session in its start folder, so you can talk it through.
   - **`goat:stalled`:** agents ran twice on the issue and changed nothing, so the coordinator stopped retrying, commented on the issue (it names the agent log) and showed a desktop notification. Read the log or the issue, add a comment that says what to change if you can, then replace the label with `goat:ready` to retry.
   - **`goat:tier-review`, `goat:plan-review`:** replace the label with `goat:approved`, or comment with the changes you want and set `goat:ready`.
   - **`goat:merge-review`:** merge the PR on GitHub. The coordinator then moves the issue to `stage:staging`. To ask for changes instead, comment, then replace `stage:review` with `stage:implement` and `goat:merge-review` with `goat:ready`.
4. When the issue is finished, **close it**. Do not add `goat:done` yourself: the cleanup sets it after it has removed the local worktree and branches, and an issue that already has it is skipped, so its leftovers would stay on disk. The coordinator starts a [retro](#retros) for it. After the retro, the coordinator (or `python3 ~/.goat-ai/goat.py cleanup` in the project repo, which does not wait for the retro) removes its local worktrees and `goat/` branches and sets the label `goat:done`. It keeps anything with unsaved work and says why. Add `--dry-run` to see what it would do.

`/goat-board` shows your issues and the next command for each.

## The team

Every role has a first name, so a thread on an issue reads like a small team working together. The cast is in `goat-config.json` (the `agents` section):

| Role | Name | Voice |
| --- | --- | --- |
| Intake | **Maya** | Curious and friendly; says the task back in plain words and asks one sharp question |
| Plan | **Theo** | Calm and experienced; lays out options and says which to pick and why |
| Implement | **Jordan** | Upbeat and quick; says what got built and what to watch |
| Review | **Priya** | Sharp and fair; credits good work, then states what must change |
| Retro | **Sam** | Reflective and honest; what to repeat, what to change, no blame |
| QA | **Quinn** | Hands-on and skeptical; says what a first-time user would see and where they get stuck |
| Research | **Rae** | Well-read and upbeat; brings back what players and designers say, with the link |
| Project manager (autopilot) | **Morgan** | Organised and steady; says what starts next and why |
| Dispatcher (the coordinator) | **Dex** | Keeps things moving; short pings that say what needs a person |

You will see them in every comment header (for example `🤖 Priya · Review agent · handoff · G.O.A.T. 0.1.0`), in the comments the coordinator writes (Dex signs merges, stalled issues and stranded stacks), and in desktop notifications.

- **The role is always shown next to the name**, so nobody mistakes an agent for a person.
- **The voice is only a light touch**: the first and last sentence of a post. Plans, code, commit messages, PR titles and review findings stay exact and professional, and bad news is never softened. This is a rule in the protocol (section 5).
- **Change the names or voices** by editing `agents` in `goat-config.json`. A role with no entry keeps its plain title ("Plan agent"). Nothing in the logic depends on a name.
- **The owner** (you, and your title) is set in your local config, not in the repo: add `"owner": {"name": "Alandis", "title": "CEO"}` to `~/.goat-ai/config.json`. Dex then addresses you by name in notifications.
- `goat.py team` prints the cast, and `goat.py team --role plan` prints one role. Agents run it during setup to learn their voice.

## Discord

The team can post into a private Discord channel, each teammate under their own name, so you hear about a checkpoint without opening GitHub. **You can also answer from Discord**: type `approve 9` and the coordinator changes the label for you (see "Approving from Discord" below).

**What you get.** One short message each time an issue starts waiting for you (a size check from Maya, a plan from Theo, a merge from Priya, or a question or chat from whoever was working), each with the issue as a link, a short excerpt of its summary, and what to do. Dex posts when a PR is merged and when an issue stalls. Each waiting state is announced once; a plan that comes back for a second review is announced again.

**The play-by-play.** The same channel also gets three short messages about your own issues, and each says who the issue is on (**On:** Jordan, or **On:** you when it waits for you):
- **An agent started.** Signed by that agent: "I'm starting on this one now."
- **An agent finished.** Signed by that agent: "I'm done for now," or "I stopped with an error (exit 1). The log has the details." It says who has the issue next.
- **A stage move.** Signed by Dex: "Moved from plan to implement." Moves into staging and done are skipped (the merge message and the retro cover them), and a restart of the coordinator does not announce issues it is seeing for the first time.

`"discordActivity": false` in the coordinator config turns these three off and leaves the waiting, merge and stalled messages as they are.

**Set up (once).**
1. Create a private Discord server and a channel, for example `#dispatch`.
2. In that channel: **Edit Channel, Integrations, Webhooks, New Webhook, Copy Webhook URL**.
3. Put the URL in `~/.goat-ai/discord.env`, outside the repository, readable only by you:
   ```
   touch ~/.goat-ai/discord.env && chmod 600 ~/.goat-ai/discord.env
   ```
   ```
   DISCORD_WEBHOOK_DISPATCH=the-url
   ```
4. Check it with `python3 ~/.goat-ai/goat.py discord-test`. It posts one message as Dex. `discord-test --as plan` posts as Theo.

### The research channel

Rae and Morgan's discussion about each research run (see [Research](#research)) can go to a channel of its own, so it does not crowd your dispatch channel.

1. Create a private text channel, for example `#research`.
2. In that channel: **Edit Channel, Integrations, Webhooks, New Webhook, Copy Webhook URL**.
3. Add it to `~/.goat-ai/discord.env`:
   ```
   DISCORD_WEBHOOK_RESEARCH=the-url
   ```

The Research agent posts each turn with `goat.py research-say`: Rae opens with her draft proposals, Morgan answers with where each fits and a suggested priority, Rae replies, and Rae closes with the issues she filed. Without this line nothing is posted and the research runs as before. The URL is a secret like the dispatch one: agents cannot read the file, and `goat.py` never prints it.

### Approving from Discord

Type in a private **#approvals** channel (only you and the bot can see it):

| You type | What the coordinator does |
| --- | --- |
| `start 9` (or `start 9: assign me`) | Releases a backlog issue: assigns it to you, then sets `stage:intake` and `goat:ready`. Refused if the issue is closed, already in the factory, past the backlog, or assigned to someone else |
| `approve 9` | Swaps `goat:tier-review` or `goat:plan-review` for `goat:approved` on issue 9 |
| `send back 9: add a skip button` | Comments your note, then sets `goat:ready` (a merge checkpoint goes back to `stage:implement`) |
| `answer 9: yes, use Birmingham` | Comments your answer on an agent's question, then sets `goat:ready` |
| `status` | Lists what is waiting on you (and says so when the coordinator is paused) |
| `pause` | Pauses the coordinator: no new agent starts, no gate is approved, nothing merges. Agents already running finish their step. See [Pause the coordinator](#pause-the-coordinator) |
| `stop` | Pauses, and interrupts the agents running now |
| `resume` | Ends the pause: a turn runs at once |
| `help` | Lists these commands |

Dex replies in the channel, the issue gets a note ("approved in Discord"), and a turn runs at once so the next agent starts.

**Who does it.** Not an agent. The coordinator reads the channel and makes the same label change you would make by hand, with your own `gh` login. Agents never read Discord and never change a gate label.

**Set up (once).** In the same `~/.goat-ai/discord.env`:
```
DISCORD_BOT_TOKEN=the-bot-token
DISCORD_GUILD_ID=your-server-id
DISCORD_OWNER_USER_ID=your-user-id
```
1. In the Discord Developer Portal, open your application, then **Bot**, and switch on **Message Content Intent**. Save.
2. In your server, create a private text channel named `approvals` and add the bot to it (channel settings, Permissions, add the bot with View Channel, Send Messages and Read Message History). To use another name, put its id in `DISCORD_CHANNEL_APPROVALS`.
3. Run `python3 ~/.goat-ai/goat.py discord-check`. It tells you what is missing and sends nothing.
4. Start the coordinator. It logs `Discord inbox: listening for your commands`.

**The safety rules.**
- Only your account counts: the message must come from `DISCORD_OWNER_USER_ID`, in the approvals channel, and not from a bot. Anyone else is ignored.
- You name the issue number, and the issue must be open, assigned to you, free of any agent, and waiting at the gate that command is for (`start` is the exception: it is for a backlog issue that nobody else owns, and it assigns it to you). Otherwise nothing changes and Dex says why.
- **A merge never happens from Discord.** `approve` on a merge checkpoint is refused: merge the PR on GitHub.
- A message is only run if it was sent after this coordinator started and is under 30 minutes old. Anything earlier is skipped and Dex says so ("I had not started listening when you sent that"), so a command typed while the coordinator was off never runs late, and is never silently ignored.
- Each message is looked at once. The coordinator marks it seen before acting, so a crash can lose a command (you get no reply: type it again) but never runs one twice.
- Your note is saved as plain text in a comment, and agents read it as information, like any comment.
- Replies never ping anyone. The bot token is a secret like the webhook URL: never printed, and agents are blocked from reading it.
- If someone takes over your Discord account, they could approve a size or a plan (never a merge). Turn on two-step verification for your Discord account.

It only works while the coordinator is running, and it checks the channel every 15 seconds. `"discordReplies": false` in the coordinator config turns it off.

**Good to know.**
- Messages are sent by the coordinator, so they only appear while it is running.
- `"discord": false` in the coordinator config turns the messages off. A dry run (`run --dry-run`) never sends anything.
- The webhook URL is a secret: anyone who has it can post to your channel. It is never printed, never put in an error message, and agents are blocked from reading the file or reaching Discord. If it leaks, delete the webhook in Discord and make a new one.
- Messages never ping anyone (`@everyone` and roles are switched off), and text from an issue is cut to Discord's limits.
- Certificates are always checked. The python.org build of Python on macOS has none of its own, so the macOS system certificates are used instead.

## The labels

`goat.py setup-repo` creates all of these:

| Label | Meaning |
| --- | --- |
| `stage:discovery`, `stage:intake`, `stage:plan`, `stage:implement`, `stage:review`, `stage:staging` | The stage. A closed issue is done |
| `goat:ready`, `goat:working`, `goat:approved`, `goat:answer-question`, `goat:chat`, `goat:tier-review`, `goat:plan-review`, `goat:merge-review`, `goat:stalled`, `goat:done` | What G.O.A.T. is doing or waiting for |
| `size:S`, `size:M`, `size:L`, `size:XL` | The size: sets the gates and the model |
| `prio:blocker`, `first`, `next`, `later`, `last`, `best-effort` | Priority, in this order |
| `risk:low`, `risk:medium`, `risk:high` | The merge risk the Review agent scored for the PR. It only informs: nothing acts on it yet |

An issue keeps one label of each kind. G.O.A.T. keeps the claim, the PR link and a short summary in one comment that starts with a hidden `goat:state` marker: do not edit or delete it. The long stage outputs (intake summary, spec and plan, review notes) are "Doc" comments.

### Label Doctor

Moving an issue by hand means editing labels, and a small slip makes G.O.A.T. ignore the issue without a word: `stage:intake` with no `goat:ready`, or `goat:approved` added at a gate while the wrong label was removed. Run the doctor in the project repo:

```sh
python3 ~/.goat-ai/goat.py doctor
```

It checks your issues and unassigned ones, and prints each problem with its fix:

```
#14 Add the login screen  [goat:tier-review, goat:approved]
  Problem: It has a goat: label but no stage label, so no agent can pick it up.
  Fix: Add `stage:intake`: `goat:tier-review` is set at that stage.
  Problem: It has 2 goat: labels (`goat:tier-review` and `goat:approved`), so G.O.A.T. cannot tell what it waits for.
  Fix: If you approved the gate, remove `goat:tier-review`. If you did not, remove `goat:approved`.
```

It finds: no stage label or more than one, more than one `goat:` label, an agent stage with no `goat:` label, a `goat:` label in the backlog or after the merge, `goat:approved` where no agent follows (`stage:implement`, `stage:review`), a gate label at the wrong stage, `goat:working` with no claim or a claim that ended over an hour ago, an unassigned issue, `goat:done` on an open issue, a closed issue that still has another `goat:` label, and labels with the `stage:` or `goat:` prefix that G.O.A.T. does not know. It only reads, and it exits with code 1 when it finds a problem. `goat.py list --problems` shows the same issues one per line.

## Retros

A retro looks back at one closed issue and saves a short note: what went well, what went badly, and what to change in the factory. Run it in the project repo:

```sh
/goat-retro <number>
```

The skill reads the issue with `goat.py show`, and its local facts with `goat.py retro-facts <number>`: the run records, the coordinator logs, and a digest of each session. It saves the note with `goat.py retro-save`. It does not claim the issue or post to GitHub.

Notes are in `~/.goat-ai/retros/tasks/<owner>_<repo>-<number>.md`, on your machine only. They can quote session text, so they are not committed or posted.

The coordinator starts the retro by itself when a G.O.A.T. issue is closed, before the cleanup.

### Aggregate retro

The aggregate retro (`/goat-retro-aggregate`, on Opus) reads the notes that no aggregate has read, and finds two kinds of suggestions: patterns (seen in 2 or more issues) and high-value changes (seen once, but they prevent a serious failure or save much effort). It adds the top 5 at most to the factory's own repo with `goat.py add`, in `stage:discovery`, for a person to review. The rest go in its report's "Carried over" list. A carried suggestion with no new support for 3 aggregates in a row is dropped.

Reports are in `~/.goat-ai/retros/aggregates/`. `goat.py retro-pending` lists the waiting notes and the reports.

The coordinator starts it when at least 15 notes wait **and** at least 3 days passed since the last aggregate. It runs in the factory repo's checkout, so its issues go to the factory's own repo: that checkout needs a GitHub `origin` remote (or `GOAT_GITHUB_REPO` in its `.env`), and a `repos` entry in the config. To pick another entry, or to change the thresholds, set `coordinator.retro` in `~/.goat-ai/config.json`:

```json
"retro": { "aggregateMinRetros": 15, "aggregateMinDays": 3, "repo": "me/goat-ai" }
```

`repo` is a key of `repos`. If no entry matches, the coordinator logs that and does not start the aggregate.

### Recurring items (read-only)

`python3 ~/.goat-ai/goat.py retro-proposals` reads the saved retro notes and lists the problems and suggestions that recur in two or more of them, with the notes each came from. It is read-only: it creates no issue, writes no file and makes no GitHub call. Deciding whether to open an issue is yours.

## QA

The QA agent (`/goat-qa`, on Sonnet) uses the app the way a first-time user would. It is not a stage agent: it never claims an issue and never blocks a merge. The coordinator starts it only in an [autopilot](#autopilot) repo, after each merge. Run it in the project repo's main checkout when you want the app exercised, for example after a batch of PRs merged:

```sh
/goat-qa            # sweep the main flows on the current default branch
/goat-qa 33         # focus on the screens issue 33 changed
```

What it does:
1. Reads the project's `CLAUDE.md`, README and specs to list the flows, then starts the **local** database and the web build (for an Expo app, `expo start --web`). It stops if the project's Supabase URL is not `127.0.0.1` or `localhost`.
2. Drives the app in a browser with Playwright at a phone viewport, from a tooling folder under `~/.goat-ai/qa/tools`, so the project gets no new dependency. It takes screenshots and records console errors and failed requests, and tries the unhappy paths.
3. Sorts findings into **Bug**, **UX add**, **UX cut** and **UI**, each with a severity and a screenshot.
4. Files the top 5 at most with `goat.py add` (never `--ready`), so they land in `stage:discovery` for you to triage. It skips duplicates of work in the pipeline and of its own earlier reports. It cannot see backlog issues you filed by hand.
5. Saves one report with screenshots in `~/.goat-ai/qa/<repo>/<date>/report.md`, including what only a real device can check.

It tests the web build, so it cannot judge haptics, native gestures or performance on a phone: the report lists those under "Needs a device pass". It runs only on local services with sample data, and never changes the project's files. The rules are in protocol section 16.

## Research

The Research agent (`/goat-research`, Rae, on Sonnet) finds out what would make a planned part of the project more fun, from what players, parents, teachers and designers say in public. Like QA, it is a side role: it never claims an issue. Run it in the project repo's main checkout:

```sh
/goat-research phase 3     # a roadmap phase or milestone, as the docs name it
/goat-research 52          # one issue
```

What it does:
1. Learns the brief from the project first: `CLAUDE.md`'s product rules and the design doc sections for the topic (audience, features in scope, what the project will never do).
2. Asks 4 to 6 research questions and sends one subagent per question to public sources: Reddit threads, game design and gaming sites (Game Developer, GDC talks, postmortems, reviews), reviews of comparable games, and research on play and motivation.
3. Keeps what makes a game fun on its own terms (mastery, discovery, self-expression, collections with an end) and rejects what pulls players back against their interest (random rewards, streaks, daily logins, timers, energy, leaderboards), plus anything the project's rules rule out.
4. **Talks it over with the project manager.** Before filing, Rae discusses the proposals with Morgan (an Opus subagent that reads the PM skill, the roadmap and the backlog): where each fits, which issues it must wait for, and a suggested priority. Up to two rounds; any disagreement is recorded with both views. With a research channel set up (see [Discord](#discord)), you can follow the talk there, each turn signed by Rae or Morgan.
5. Files the top 5 proposals at most with `goat.py add` (never `--ready`), each with quotes, links, Morgan's view and a `Depends on` line, so they land in `stage:discovery` for you to triage. An idea that would change an approved design decision goes in the report for you to decide, not into an issue.
6. Saves one report in `~/.goat-ai/research/<repo>/<date>-<topic>.md`, with every source.

**You approve with a label.** Proposals are filed with no priority. In an autopilot repo the coordinator never starts one until you give it a `prio:` label (for example the priority Morgan suggested), so nothing from the web gets built before you agree to it.

It reads public pages one at a time, never logs in or crawls, does not retry a site that refuses automated access, and never puts your project's name or code in a search. The rules are in protocol section 18.

## Autopilot

A repo can run with no person at the gates. Turn it on per repo in `~/.goat-ai/config.json`:

```json
"autopilot": {
  "repos": ["me/game"],
  "inFlight": 2,
  "maxStartsPerDay": 10,
  "mergeMethod": "squash",
  "qa": true
}
```

For those repos the coordinator does, on every turn:

1. **Approves the size gate** at once, and **the plan gate** once every issue on the issue's `Depends on:` line is closed.
2. **Merges** the PR of an issue the Review agent passed (`goat:merge-review`), once it is not a draft, GitHub says it merges cleanly and no check is failing or pending. It merges at most one PR per turn, and only while the default branch's own CI is green: a red default branch pauses all merges in the repo (Dex tells you once). In a repo with CI, a PR with no checks waits for them, and is held after 30 minutes. For a stack, the repo's CI must run when a PR's base changes (`pull_request` type `edited`). One PR uses `mergeMethod`; a stack is merged one part per turn, bottom first, with merge commits, each part re-targeted to the default branch once the part below is in. A failing check or a conflict sends the issue back to Implement with a comment, at most twice. After that, or for anything it cannot judge (a draft, a refused merge, an odd base branch), it **holds**: it comments, @mentions you and leaves the merge to you.
3. **Runs QA** (Quinn) on the merged default branch, in its own worktree `<repo folder>-goat/qa`, then copies QA's summary onto the issue and **closes it**, which starts the retro and the cleanup. QA files at most 3 findings per run, high or medium only. With `"qa": false` the issue is closed right after the merge.
4. **Starts the next work.** While fewer than `inFlight` issues are moving (an issue waiting for you does not count; one waiting for QA does), it starts the **project manager** (Morgan, `/goat-pm`). The PM reads `goat.py backlog`, picks issues whose dependencies are closed, in priority and roadmap order, avoiding clashes with work in flight, and records them with `goat.py pick`. When it ends, the coordinator checks each pick again and starts it (assigned to you, `stage:intake`, `goat:ready`). QA's findings are picked like any other backlog issue. At most `maxStartsPerDay` issues start in a day.

What stays with you: answering questions (`goat:answer-question`), chats, stalled issues, holds, and promoting the default branch to production. **The autopilot never merges into `main` or `master`**, so point the repo's default branch at an integration branch such as `dev`. Agents still never merge or change a gate label: the coordinator does it in code, as you, and the deny rules are unchanged. Every action leaves a short comment on the issue and, with Discord set up, a message from Dex. The design is in [docs/design.md](docs/design.md#autopilot), the agents' rules in protocol section 17.

## Add an issue

```sh
python3 ~/.goat-ai/goat.py add "Fix the login redirect" --priority next --milestone "v0.1"
```

- The description comes from `--file <path>` (`-` for stdin), or from stdin when it is piped. It is the issue body, in Markdown.
- By default the issue gets `stage:discovery`, no `goat:` label and no assignee. G.O.A.T. does not touch it until a person moves it into the pipeline.
- `--ready` skips that gate: `stage:intake`, `goat:ready`, and assigned to you. The coordinator starts Intake on its next turn.
- The command prints the issue number and link, for example `Added #27: https://github.com/...`.
- `--milestone` needs an existing milestone (`setup-repo --milestone <title>` creates one).
- Agents may add issues, but never with `--ready`. In a headless agent session (`GOAT_HEADLESS=1`), `add --ready` stops with an error, and `agent-settings.json` denies it. This does not cover a person's own interactive Claude session.

## Run the coordinator

The coordinator starts the agents for you: every 15 minutes it reads each project's issues and starts the right agent for each of your ready issues, up to 3 at a time. When one of its agents ends, it reads only that issue and starts the next agent at once (for example Review right after Implement opens the PR), until the issue stops at a gate or a question. It also moves an issue to `stage:staging` when you merge its PR. It runs from any folder: it reads the config and each repo's own `.env`, not the current folder's. You still answer questions, approve gates, and merge, unless the repo runs on [autopilot](#autopilot).

1. Add your local checkouts to `~/.goat-ai/config.json`, one per project repo. One coordinator runs all of them:

   ```json
   {
     "repos": {
       "me/fitness-app": "~/Developer/fitness-app",
       "me/goat-ai": "~/Desktop/goat-ai"
     },
     "coordinator": {
       "maxAgents": 3,
       "intervalSeconds": 300,
       "maxAgentsPerRepo": 1,
       "autoAdvanceMerged": true,
       "notifications": true,
       "maxAgentsByRole": { "intake": 2, "plan": 2, "implement": 2, "review": 2, "retro": 1 }
     }
   }
   ```

   - The `repos` keys are labels for you. The GitHub repo of each checkout comes from its `.env` or its `origin` remote. All repos use your one `gh` login.
   - Do not set `GOAT_GITHUB_*` variables in the shell that runs the coordinator. They would win over every project's `.env`, so the coordinator stops with a message.
   - `maxAgents` limits agents across all repos. `maxAgentsPerRepo` is optional (no limit when it is not set). Set it to 1 when a repo's agents would share local services, such as a database or a dev server port.
   - `maxAgentsByRole` is optional: the most agents at once in one role, so long Implement runs cannot take every slot. The caps are ceilings in the shared `maxAgents` pool, not reserved slots. `retro` defaults to 1 and only gets the slots that stage agents leave free. The autopilot roles `qa` and `pm` default to 1 each.
   - `notifications` (default `true`): a desktop notification (macOS or Linux) when an issue stalls. Set it to `false` to turn them off. The comment on the issue is posted either way.
   - `autoAdvanceMerged` (default `true`): when a person merges a PR, the coordinator moves its issue from `goat:merge-review` to `stage:staging`. Set it to `false` to do that by hand.
   - When issues wait for a slot and an agent ends, the coordinator runs a full early turn, so the waiting issues start in priority order. Early turns run at most once a minute. After a GitHub error, an early turn tries again after 120, 240, then 480 seconds.
2. Each agent runs in its issue's own worktree, `<repo folder>-goat/<number>` next to the checkout. The coordinator fetches, makes or refreshes the worktree at the latest default branch, and copies the project's env files into it, so tests can run there. Your main checkout can be on any branch, with local changes.
   - Env files: `GOAT_WORKTREE_ENV_FILES` in the project's `.env`, comma-separated paths from the repo root. Default: `.env`. Only files that git ignores are copied, and a file that is already in the worktree is never overwritten.
   - For a manual run, `python3 ~/.goat-ai/goat.py worktree <number>` does the same setup and prints the path.
3. See what it would start without starting anything:

   ```sh
   python3 ~/.goat-ai/goat.py run --once --dry-run
   ```

4. Run it in its own terminal, and stop it with Ctrl-C:

   ```sh
   python3 ~/.goat-ai/goat.py run
   ```

   `--loop-count N` stops after N turns, `--loop-interval S` sets the seconds between turns, `--once` is one turn, `--delay S` waits before the first turn. While it waits, press `r` to run a turn now.
5. Between turns it checks its agents every 15 seconds. When one ends, it reads only that issue and starts its next agent at once, within the same limits. The log shows `Finished: ...` and then `Started: ...` or `Not starting ...: <reason>`.
6. `python3 ~/.goat-ai/goat.py status` shows whether the coordinator is running and lists the agents it started. `python3 ~/.goat-ai/goat.py stop` interrupts them. Logs are in `~/.goat-ai/coordinator/logs/`.

### Pause the coordinator

To stop spending without closing the coordinator, for example when your usage runs low, pause it. While paused it starts no agent of any kind, approves no gate and merges nothing. It keeps running, so it hears the resume.

| Where | Pause | Pause and interrupt the running agents | Resume |
| --- | --- | --- | --- |
| Discord (#approvals) | `pause` | `stop` | `resume` |
| Terminal | `goat.py pause` | `goat.py pause --stop` | `goat.py resume` |

- From your phone: type it in Discord (needs [Approving from Discord](#approving-from-discord) set up), or run the terminal command through a Claude Code session on your laptop that you reach with Remote Control.
- The pause is a file (`~/.goat-ai/coordinator/paused.json`), so it outlasts a restart: a coordinator you start while paused stays paused until you resume. `goat.py status` says when it is paused.
- Interrupted agents leave their issues with an expired claim. After the resume the coordinator starts them again.
- Only a person pauses or resumes. Agents are denied both commands.

### Keeping token use down

Each step of an agent re-reads its whole context, so the coordinator keeps that context small:

- **No MCP servers for agents.** Headless agents start with `--strict-mcp-config`, so your connectors (Notion, Monday, Box and the rest) are not loaded into them. None of the skills uses one. Your own Claude Code sessions are unchanged.
- **Effort per role.** `effort` in `goat-config.json` sets `claude --effort` for each role. Plan, Implement, Review and the project manager run on `high`; Intake, Retro and QA on `medium`. Lower one to spend less, raise one if its work gets thin.
- **Lean habits in the protocol** (section 10): trimmed test output, targeted tests while building with the full set before every push, and screenshots checked by a subagent.

### Is the coordinator running?

```sh
python3 ~/.goat-ai/goat.py health
```

While it runs, the coordinator writes a heartbeat file every few seconds (`~/.goat-ai/coordinator/heartbeat.json`). `health` reads it and says one of:

| State | Meaning |
| --- | --- |
| running | The process is alive and reported in the last 5 minutes. The line also says when the last check ran and when the next one is due. |
| stale | The process exists but has not reported for over 5 minutes. Usually the laptop was asleep. It carries on when it wakes. |
| died | It did not stop on purpose and the process is gone (terminal closed, a crash, a restart). Tasks are paused: start it again. |
| stopped | You stopped it on purpose (Ctrl-C, `kill`, or a finished `--once` run). |
| never | It was never started on this machine. |

The exit code is 0 only for running, so scripts can use it. `health --json` prints the same as JSON. `health --notify` also shows a desktop notification for stale or died (not for stopped), so you can watch the coordinator from a scheduled job. On macOS, cron has no desktop session, so its notifications may silently not appear: use a launchd LaunchAgent (it runs in your login session), or just run `goat.py health --notify` by hand. G.O.A.T. does not install any schedule for you.

If the coordinator cannot read GitHub several turns in a row, `health` says so.

### Run it in herdr

[herdr](https://herdr.dev) is a terminal workspace for agents. If you use it, the `goat-herdr` skill lets your own Claude session run the factory's panes for you:

1. Install herdr and its Claude integration (`herdr integration install claude`), then start `herdr` and run `claude` in a pane, in the project repo. `scripts/install.sh` already links `goat-herdr` with the other skills. The skill reads herdr's own guide with `herdr --skill`, so you do not need to install herdr's skill separately.
2. Ask things like "set up the goat workspace and start the coordinator", "what is the coordinator doing?", "open the chat for 14" or "start the app for 14 so I can check the PR".

Role agents never control herdr: the coordinator removes herdr's variables (`HERDR_*`) from every agent it starts, and `agent-settings.json` denies `herdr`. The skill also stops when `GOAT_HEADLESS=1`.

## goat.py for scripts and agents

`list`, `show`, `setup-repo`, `doctor` and `health` take `--json`. They then print one JSON document on stdout and nothing else. Each document has `"version": "0.1"`, so a reader can see when a shape changes.

`claim` and `release` print JSON already, without a version field.

Errors print one line on stderr, and the exit code tells the failure type:

| Code | Meaning |
| --- | --- |
| 0 | Success |
| 1 | Other failure. `setup-repo --check` also exits 1 when it finds missing labels, and `doctor` when it finds a label problem |
| 2 | Bad usage: wrong command or arguments |
| 3 | Configuration missing: the repo, the `gh` login, or the session id |
| 4 | Not available: issue not found, no `goat:` label, not assigned to you, or not ready for this role |
| 5 | Claim conflict: another session claimed the issue, or a person changed it. Stop work |
| 6 | GitHub API error (gh failed, rate limit, no network) |

`goat.py --help` shows the same table.

## Versions and updates

The factory version is in `VERSION` (SemVer). Each release has a git tag, `vX.Y.Z`. Use a release tag for real work. `main` is for factory development: the skills are symlinks into this checkout, so a branch checked out here changes how agents behave.

- `python3 ~/.goat-ai/goat.py version` prints the version and the commit.
- Every agent comment shows the version in its header, and every run record has `goatVersion`.
- `claim` checks that the repo has every G.O.A.T. label before it writes. If not, it stops and names them: run `goat.py setup-repo`. Run it again after an update that adds a label (`goat:stalled` is one of those).
- `python3 ~/.goat-ai/goat.py update` fetches the tags and moves your clone to the newest release tag. If the release adds a skill, run `scripts/install.sh` again, and restart the coordinator.

`update` refuses, and says why, when the clone is on a branch, HEAD is not at a release tag, the clone has local changes, or the coordinator has agents running.

**Make a release** (a person, not an agent): in a PR, change `VERSION`, merge it, then tag the merge commit and push the tag:

```sh
git tag vX.Y.Z <merge commit>
git push origin vX.Y.Z
```

## Review with Codex (optional)

By default the Review agent is Claude. You can run the review with the Codex CLI instead, in the coordinator, without an agent session. Set it in `~/.goat-ai/config.json`:

```json
"review": { "provider": "codex" }
```

Setup:

- The `codex` command must be on `PATH` and logged in to the Codex CLI. The coordinator refuses to start otherwise, with the message `review.provider is codex, but the codex command is not on PATH.`
- Codex runs read-only, in an empty folder, with an empty environment except `PATH`, `HOME`, `LANG`, `LC_ALL`, `TMPDIR`, `CODEX_HOME` and `OPENAI_API_KEY`. It gets the PR diff, the spec and the supplied Test evidence on stdin, and it does not run the project's tests.
- In an autopilot repo, `autopilot.requiredChecks` must name at least one CI check, for example `["test"]`, or the coordinator refuses to start. Review records are then required, and cannot be turned off.

What it does, on each turn:

- One Codex call at most per turn, and at most 180 seconds per call. That leaves a margin of about two minutes under the 300-second heartbeat threshold for the rest of the turn. It is a margin, not a guarantee: if the rest of the turn is slow (a slow GitHub call, for example), the heartbeat can still look stale for that turn. See the known risks in [docs/design.md](docs/design.md#known-limits).
- A stack is reviewed one PR per turn. Passes are cached per repo, issue, PR, head and base. A new push to a PR starts its review again.
- A `return` sends the issue back to Implement with the findings. After two returns, or a P2 finding with no exception, it holds for you.
- A P2 finding passes only with an exception comment from your own account: `goat-exception: <finding id> <head SHA>` on its own line.
- A passing stack goes to `goat:merge-review` with one review record per PR, and the autopilot merges from there.

What Codex does not do: it does not run the tests. The Test evidence section is written by the Implement agent, so it is self-reported. For autopilot repos, the independent check is the named CI check and the `goat/tests` status (see [Local and hosted enforcement](#local-and-hosted-enforcement)).

To ask for a fresh review of an issue, use `R` in the terminal view (below). The coordinator clears that issue's cached passes on its next turn and sets `goat:ready`. It never merges.

## Terminal view

```sh
python3 ~/.goat-ai/goat.py tui            # interactive; needs a terminal
python3 ~/.goat-ai/goat.py tui --once     # print the same view as text
python3 ~/.goat-ai/goat.py tui --demo     # labeled made-up data; changes nothing
```

The view has six panels: **Board** (your issues and the exact next step of each), **Agents** (running agents, and any review provider that is unavailable, with the reason), **Reviews** (Codex passes waiting for the rest of a stack, and re-review requests waiting for the coordinator), **Inbox** (what waits for a person), **Logs** (recent decisions from the event log) and **Summary** (metrics, see below). A board read older than 5 minutes is marked STALE, and a failed read says why. The view never shows an old board as fresh.

| Key | Does |
| --- | --- |
| `j` / `k`, arrows | move the cursor |
| `Tab`, `1`-`6` | switch panel |
| `Enter` | show the selected row's detail |
| `/` | search every panel; `Enter` or `Esc` to finish, `Esc` clears |
| `f` | Summary panel: cycle the repo filter (all repos, then each repo) |
| `p` / `r` | pause / resume the coordinator (asks first; `y` confirms) |
| `R` | ask for a fresh Codex review of the selected issue (asks first; `y` confirms) |
| `?` | help |
| `q` | quit (in detail or help, `q` goes back) |

There is no merge key. Pause, resume and re-review run the coordinator's own handlers. The view itself only reads files and GitHub.

## Executive dashboard (local, read-only)

From the factory checkout, preview the dashboard with labeled example data:

```sh
python3 dashboard/server.py --demo
```

Open http://127.0.0.1:8766. To use the real configured repositories and local SQLite ledger, stop the demo
and run `python3 dashboard/server.py` instead. It is safe to open while the coordinator is stopped.
The dashboard does not start, pause or resume agents, change labels, post reviews or merge PRs.
See [dashboard/README.md](dashboard/README.md) for sources and limitations.

## Event log and metrics

The coordinator writes a local log to `~/.goat-ai/events.sqlite3`. It records what happened and how long it took: the start and finish of each agent run (with its duration and exit code), stalls, autopilot merges, Codex decisions (pass, return, hold, with the head SHA and the model's run time), and re-review requests and refusals. Each row holds the repository, the issue number, the time, the role, the provider, the duration, the review head SHA, the decision and a reason of at most 200 characters. Token-shaped text is replaced before it is written. Prompts, agent output and credentials are not stored.

The log is local and never decides anything. GitHub stays the record of what happened. Deleting the file loses history only.

The Summary panel reads the log, read-only:

- **Codex first-pass rate**: of the issues whose stack Codex handed off, the share whose first handoff was a pass. It is counted per issue stack, at the handoff: a stack whose first part passes and whose second part returns is not a first pass. Per-PR decisions (`pr-pass`, `pr-return`, `pr-hold`) are kept for durations and are not used for the rate. It covers Codex reviews only. Claude reviews are not recorded, so the rate says nothing about them.
- **Rounds per issue**: implement agent starts per issue. This is attempts, not hours.
- **Cycle time**: from an issue's first recorded event to its autopilot merge, median in hours. Open issues are counted separately.
- **Codex review time**: the median model run.
- **Cost**: always `unknown`. The log records no cost, and nothing here estimates one.

## Learning from Codex reviews

```sh
python3 ~/.goat-ai/goat.py learning
python3 ~/.goat-ai/goat.py learning --repo owner/name --days 7
python3 ~/.goat-ai/goat.py learning --json
```

The coordinator adds a small observation to the existing local SQLite database after each substantive Codex PR review
whose head and base still match. It stores repository, issue, PR, commit, a hash of the base branch, time, decision, and
coarse finding categories by priority. No raw finding text, code, file names, prompts or test evidence is stored in
this new table. The table is created on the next coordinator write; existing events are preserved.

The report looks back 30 days by default. It groups keyword-based finding categories by distinct repository and issue.
A PR head/base is counted once, even if reviewed again, and multiple PRs in one stack do not inflate the distinct issue
count. Two or more issues with the same known theme produce an advisory improvement proposal and references to the
source issues. Categories are approximate and can overlap; inspect the original reviews before acting. Operational
holds without findings and moved revisions are excluded. Logs predating the new table cannot be reconstructed into
findings, and Claude reviews are not covered. No data is collected by running the report.

This complements `retro-proposals`; the owner can compare both sources when opening a backlog issue. The report does
not change instructions, start agents, contact GitHub, or train a model. Use the improvement decisions and scorecards
below to record feedback and measure outcomes.

## Limits, retries and spend

| What | Limit | Where |
| --- | --- | --- |
| Agents running at once | `maxAgents` (default 3), with optional `maxAgentsPerRepo` and `maxAgentsByRole` | `coordinator` in config |
| Turn interval | `intervalSeconds` (default 900). An early turn waits 60 seconds after an agent ends, with up to 3 retries | `goat/early_ticks.py` |
| Claim length | 30 minutes, renewed by the agent | `goat/config.py` |
| Retries of a stalled item | 2 agent attempts that change nothing, then `goat:stalled` until a person sets `goat:ready` | `goat/choose.py` |
| GitHub calls | rate limits and network errors retried twice | `goat/github.py` |
| Codex calls | one per turn; 180 seconds each | `goat/review_result.py` |
| Codex returns per issue | 2, then a hold | `goat/coordinator.py` |
| PRs in one Codex stack | 8 | `goat/coordinator.py` |
| Re-review requests waiting | 50 | `goat/coordinator.py` |
| Autopilot in flight | `inFlight` (default 2) | `autopilot` in config |
| Autopilot starts per day | `maxStartsPerDay` (default 10) | `autopilot` in config |
| Autopilot send-backs per issue | 2, then a hold | `goat/autopilot.py` |
| PR with no checks in a repo with CI | held after 30 minutes | `goat/autopilot.py` |
| Heartbeat | stale after 300 seconds without a report | `goat/health.py` |

**Spend.** In addition to the concurrency and retry limits, optional local admission budgets stop new Claude and Codex
calls when the next reservation would exceed a configured daily, monthly, or repository daily allowance. Actual
in-flight consumption may exceed that allowance. See the engine setup below.

## Intelligence engine setup

The existing SQLite event store also holds model runs and owner-approved improvements. No dashboard is needed.

```sh
python3 ~/.goat-ai/goat.py learning --days 7
python3 ~/.goat-ai/goat.py improvements --approve testing --repo owner/name
python3 ~/.goat-ai/goat.py improvements --json
# In the factory checkout, export the approved proposal to hand to an implementation agent:
python3 ~/.goat-ai/goat.py improvements --proposal <id>
# Once the approved change has independently passed review and shipped:
python3 ~/.goat-ai/goat.py improvements --implemented <id> <full-commit-sha>
python3 ~/.goat-ai/goat.py scorecards --days 30 --json
python3 ~/.goat-ai/goat.py budgets --json
```

An owner can approve or reject a recurring theme with evidence from at least two distinct issues. The decision is
deduplicated by theme, repository scope and source issues. Approval records intent; it never edits a skill or opens a PR.
Implement the proposal using the normal GitHub and independent-review workflow. The `--implemented` command records
the owner's attestation of the reviewed commit (it does not check GitHub). The before/after report compares the same
number of days, excludes baseline issues from the post-change sample and flags incomplete windows. Results are
observational and can be confounded by issue complexity or changes in reviewers. Headless agents cannot record owner
decisions.

Optional sections in `~/.goat-ai/config.json` (merge into your existing config; amounts below are examples only):

```json
{
  "routing": {
    "adaptive": true,
    "models": {"intake": "haiku", "retro": "sonnet"},
    "implementationBySize": {"S": "sonnet", "M": "sonnet", "L": "opus", "XL": "opus"}
  },
  "budgets": {
    "dailyUsd": 20,
    "monthlyUsd": 200,
    "repoDailyUsd": {"owner/name": 10},
    "reservationUsd": {"claude": 1, "codex": 0.5}
  }
}
```

Without these sections, existing model selection and unlimited admissions are preserved. Model options are Claude
aliases, and the existing review provider remains independent. With adaptive routing enabled, Implement escalates
to Opus after a Codex return on that issue, or if fewer than 70% of the last up to ten attributable first-pass results
for its selected cheaper model in that repository passed (at least five samples). Large and unclassified changes
remain on Opus. Quality attribution requires exactly one recorded successful implementation before the first
whole-stack Codex verdict. Ambiguous cases are excluded. No automatic model downgrade occurs.

The coordinator atomically reserves a configured amount before every model launch, including follow-ups, PM, QA,
retro and independent Codex review. It keeps the reservation when actual reported cost is missing; for older unpriced
runs in a current budget window, it uses the current configured allowance for that provider. Windows use UTC and are
based on launch time. The reported Claude USD estimate replaces its reservation when available. Codex records
numeric token usage from completed JSONL turns (provider-native token semantics), but has no reported USD amount, so its reservation remains.
If budgeting is enabled and the ledger is unavailable, new calls wait. A held launch does not count as a failed task
attempt. Neither budgets nor the scorecards change GitHub merge rules. A crashed coordinator can leave conservative
reservations until the window expires.

The scorecards group actual recorded launches by role, provider and configured model (Codex uses `cli-default` when
the CLI selects the model). They report run outcomes, median runtime, known input/output/cache tokens, reported cost
and missing samples, and attributable first-pass rates. The pipeline view adds observed cycle time, implementation rounds and accounted
usage per priced merged issue. It does not infer missing cost or tokens, and the reports cannot
measure subscription billing, manual agent sessions, post-merge defects or all human interventions. The budget caps
estimated admission only, not the maximum charge of an individual call. No automatic prices are assumed.
The JSON reports are versioned for the future dashboard.

## Local and hosted enforcement

The rules come in two layers, and they do different jobs.

- **Local (the coordinator and the agents' settings, on the developer's machine).** The coordinator makes every merge, gate approval, Codex decision and label change in code, as you. Agents cannot merge, approve a gate or call `gh api`, `gh issue` or `gh label` (deny rules in `agent-settings.json`, and checks in code). A coordinator that is not running enforces nothing. Anyone with your `gh` login can do the same things.
- **Hosted (GitHub).** The repo itself decides what can merge, through branch protection and required status checks. Require the `goat/tests` status (the hosted test verdict, [docs/pr-workflow.md](docs/pr-workflow.md)) and your CI checks, and protect `.github/workflows` and `.github/goat` with CODEOWNERS. Without these, a merge is only as safe as the local coordinator.

The autopilot never merges into `main` or `master`, whatever the hosted settings. The hosted test status runs on the pull request's head commit, not on the result of merging it into the base (see [docs/pr-workflow.md](docs/pr-workflow.md#what-the-status-does-not-test-f18)).

### Release-readiness check before a human merge

```sh
python3 ~/.goat-ai/goat.py release-check --repo owner/name --pr 42 \
  --reviewer independent-reviewer --check 'Tests (Python 3.10)' --check 'Tests (Python 3.14)'
```

Use the target repository's actual check names and the login of an independently designated reviewer.
The read-only command holds for stale or absent exact-head/base approvals, missing or non-successful
CI, drafts, conflicts and unverified classic branch protection. `--json` emits a versioned report.
This does not configure or replace hosted protection, submit a review, prove reviewer independence,
or merge. See the [installation guide and live acceptance checklist](docs/pr-workflow.md#owner-release-readiness-audit).

## Rollback and troubleshooting

**Back to Claude reviews.** Change `review.provider` to `claude` (or delete the `review` section) and run `python3 ~/.goat-ai/goat.py stop`, then `run` again. Cached Codex passes are not used under Claude. Autopilot review records are then optional again, which means a merge can happen without one, so check `requireReviewRecord` and `requiredChecks` before you rely on it.

**Stop everything.** `python3 ~/.goat-ai/goat.py pause` stops new work; `stop` interrupts running agents.

**Remove the event log.** Delete `~/.goat-ai/events.sqlite3`. The coordinator recreates it. GitHub is not affected.

**Clear waiting re-reviews.** Delete the `.json` files in `~/.goat-ai/coordinator/review-requests/`.

**Hosted rollback.** Remove the two workflow files and the `goat/tests` requirement from branch protection. Nothing else depends on them.

| Symptom | Cause and fix |
| --- | --- |
| `review.provider is codex, but the codex command is not on PATH` | Install the Codex CLI and log in, then `run` again. |
| The coordinator refuses with `requiredChecks must name at least one CI check` | Set `autopilot.requiredChecks` to a check that runs on every PR. |
| The view says `Board STALE` or `Board unavailable` | Check `gh auth status` and your network. The last good rows are kept, marked. |
| `goat.py tui needs a terminal` | Run it in a terminal, or use `--once`. |
| A Codex review holds: `no supplied test evidence` | The Implement agent must write the Test evidence section. Re-run the review after it does. |
| A re-review says `waits: an agent holds its claim` | Wait for the agent to finish. The request stays queued. |
| `Could not record an event` in the log | The event file cannot be written. Check the disk and the permissions of `~/.goat-ai`. The turn continues. |
| `Dropped N Codex review cache entries` after an upgrade | Expected once. Those issues get one fresh Codex review. |
| Heartbeat stale in `goat.py status` | A GitHub call or a Codex run is blocking the turn. It recovers when the call returns. |

## Tests


```sh
python3 -m unittest discover -s goat/tests -t . -v
python3 skills/goat-board/tests/test_run_usage.py
```

The tests use an in-memory fake of GitHub (`goat/tests/fakes.py`) and temporary git repos. They never call GitHub. The event log and the coordinator state are redirected to a temporary folder for the whole run, so a test cannot write to `~/.goat-ai`. `test_events.py` checks that.
