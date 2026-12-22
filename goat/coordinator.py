"""G.O.A.T. AI coordinator: starts role agents for this developer's ready GitHub issues.

Every turn it:
  1. Reads each project's GitHub issues with G.O.A.T. client (goat/github.py, through `gh`). Each repo in
     the config `repos` is a local checkout. Its issues' repo is GOAT_GITHUB_REPO in its .env, else its origin
     remote. No model is used.
  2. Chooses what to start (goat/choose.py): ready issues assigned to the `gh` user, up to maxAgents in all,
     up to maxAgentsPerRepo in one repo, and up to maxAgentsByRole[role] in one role.
  3. Prepares the item's worktree (goat/worktrees.py): fetches the repo once, makes or refreshes
     <repo folder>-goat/<ref> next to the main checkout, and copies the project's env files into it.
     <ref> is the issue number.
  4. Starts each agent as a headless `claude -p "/goat-<role> <ref>"` session in that worktree,
     in auto mode, with the deny rules in agent-settings.json (repo root).
  5. Starts a retro agent (`/goat-retro <ref>`, skills/goat-retro) for each closed issue with no retro note, in
     the repo's main checkout, with the slots the stage agents left. Items already cleaned up get one too.
  6. Cleans up closed issues (goat/cleanup.py): removes their local worktrees and goat/ branches,
     and sets the label goat:done. It waits for the item's retro note, or for MAX_ATTEMPTS failed retros.

Between turns it checks its running agents every FOLLOW_UP_POLL_SECONDS. When one ends, it reads only
that item and starts the item's next agent at once (a follow-up), with the same limits as a turn. So an
item moves stage after stage until it stops at a human gate, a question or a chat.

While items wait for a slot (the last turn or a follow-up skipped one for a slot limit), a run that ends
gets no follow-up. The coordinator runs a full early turn instead, so the normal order picks what fills
the slot. goat/early_ticks.py limits how often, and backs off after a GitHub error.

The coordinator writes to GitHub in two places: the label goat:done in the cleanup, and, when a person merged
a PR, the move to stage:staging (goat/merge.py, "autoAdvanceMerged" in the config). Agents claim, post and
release with goat.py.

Usage (from any folder; goat.py commands are in goat/cli.py):
  python3 ~/.goat-ai/goat.py run --once --dry-run   # show what it would start
  python3 ~/.goat-ai/goat.py run                    # loop until Ctrl-C
  python3 ~/.goat-ai/goat.py run --loop-count 5 --loop-interval 300   # 5 turns, 5 minutes apart
  python3 ~/.goat-ai/goat.py run --delay 60         # wait 60 seconds, then loop
  python3 ~/.goat-ai/goat.py status                 # agents it started
  python3 ~/.goat-ai/goat.py stop                   # interrupt those agents
  python3 ~/.goat-ai/goat.py pause [--stop]         # start nothing new until resume (goat/pause.py)
  python3 ~/.goat-ai/goat.py resume

While it waits between turns, press r to run a turn now.
"""

import json
import os
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import time
from datetime import datetime, timezone

from goat import discord as discord_client
from goat import autopilot, events, health, inbox, learning, messenger, operations, pause, providers, review_result, team, worktrees
from goat.board import ANSWER_QUESTION, DONE, DONE_STATUS, READY, STAGES, STALLED, GoatItem, label_changes, same_label
from goat.board import MERGE_REVIEW as fb_MERGE_REVIEW, PLAN_REVIEW as fb_PLAN_REVIEW, STAGING as fb_STAGING, \
    TIER_REVIEW as fb_TIER_REVIEW
from goat.choose import (DEFAULT_RETRO_CAP, RETRO_ROLE, SLOTS_FULL as SLOTS_FULL_TEXT, STAGE_PRIORITY, choose_launches,
                         choose_retros, effort_for, is_slot_limit, retro_candidates, MAX_ATTEMPTS, stalled_items)
from goat.cleanup import clean_up
from goat.early_ticks import EarlyTicks, TickResult
from goat.config import (COORDINATOR_STATE_FILE, REPO_ROOT, ConfigError, board_env_names, load_board, load_shared,
                         main_checkout, project_env)
from goat.github import GitHubClient, GitHubError, ItemNotFound
from goat.keys import KeyListener
from goat.merge import advance_merged
from goat.notify import notify
from goat.retro_launch import (AGGREGATE_LABEL, AGGREGATE_ROLE, aggregate_text, choose_aggregate,
                               fill_retro_defaults, has_retro_note, retro_cleanup_ids)
from goat.views import all_items, only_goat_items

CONFIG_FILE = os.path.expanduser("~/.goat-ai/config.json")
STATE_FILE = COORDINATOR_STATE_FILE
STATE_DIR = os.path.dirname(STATE_FILE)
LOG_DIR = os.path.join(STATE_DIR, "logs")
AGENT_SETTINGS = os.path.join(REPO_ROOT, "agent-settings.json")
# Headless agents load no MCP servers: none of the skills uses one (QA drives Playwright from the shell), and the
# developer's servers and connectors added about 14,000 tokens to every step of every run. The per-machine parts of the
# system prompt (folder, git status) move into the first message, so agents in different worktrees share one cached
# system prompt.
LEAN_FLAGS = ["--strict-mcp-config", "--exclude-dynamic-system-prompt-sections"]

DEFAULT_MAX_AGENTS = 3
DEFAULT_INTERVAL_SECONDS = 900
# A person's merged PR moves its issue to stage:staging. Set "autoAdvanceMerged": false to turn it off.
DEFAULT_AUTO_ADVANCE_MERGED = True
# Desktop notifications (macOS or Linux) when an issue stalls. Set "notifications": false to turn them off.
DEFAULT_NOTIFICATIONS = True
# How often the wait between turns checks for finished agents, to start follow-ups.
FOLLOW_UP_POLL_SECONDS = 15
# Keys that run a turn now while the coordinator waits between turns.
TRIGGER_KEYS = ("r", "R")

# Child processes started by this coordinator process, by pid. poll() on them also reaps them.
children = {}

# The heartbeat of this coordinator run (goat/health.py). None except inside command_run, and not in a dry run.
current_beat = None

# Reads the owner's commands from Discord while the coordinator waits (goat/inbox.py). None unless set up in
# command_run: not in a dry run, and not when Discord replies are off or not configured.
current_inbox = None

# Notices a pause or a resume made from another process (goat.py pause, goat.py resume) while the coordinator waits.
# None except inside run_ticks.
current_watch = None


def log(message):
    stamp = datetime.now().strftime("%H:%M:%S")
    print("[{}] {}".format(stamp, message), flush=True)


def now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---------- Config and state ----------

def load_config():
    """The developer config, with coordinator defaults filled in. Exits with a message when it is not usable."""
    if not os.path.exists(CONFIG_FILE):
        sys.exit("No {}. Run scripts/install.sh <handle> first.".format(CONFIG_FILE))
    with open(CONFIG_FILE) as f:
        config = json.load(f)
    if not config.get("repos"):
        sys.exit("{} has no repos. Add the local checkout of each project repo.".format(CONFIG_FILE))
    fill_coordinator_defaults(config)
    return config


def fill_coordinator_defaults(config):
    """Fills in the coordinator defaults and checks the role caps. Exits with a message when they are not usable."""
    coordinator = config.setdefault("coordinator", {})
    coordinator.setdefault("maxAgents", DEFAULT_MAX_AGENTS)
    coordinator.setdefault("intervalSeconds", DEFAULT_INTERVAL_SECONDS)
    # None means no per-repo limit. Set it to 1 for a repo whose agents would share local services.
    coordinator.setdefault("maxAgentsPerRepo", None)
    # A role that is not listed has no limit of its own. scripts/install.sh writes default caps.
    coordinator.setdefault("maxAgentsByRole", {})
    coordinator.setdefault("autoAdvanceMerged", DEFAULT_AUTO_ADVANCE_MERGED)
    coordinator.setdefault("notifications", DEFAULT_NOTIFICATIONS)
    check_role_caps(coordinator["maxAgentsByRole"])
    # The review provider (goat/providers.py): Claude unless the config names another. An unknown name stops here.
    try:
        providers.review_provider(config)
        operations.settings(config)
        operations.routing_settings(config)
    except (providers.ProviderError, ValueError) as error:
        sys.exit("{}: {}".format(CONFIG_FILE, error))
    try:
        config["autopilot"] = autopilot.settings(config)
    except autopilot.SettingsError as error:
        sys.exit("{}: {}".format(CONFIG_FILE, error))
    # The aggregate retro thresholds and repo (goat/retro_launch.py).
    fill_retro_defaults(coordinator, config.get("repos") or {}, CONFIG_FILE)


def check_role_caps(caps):
    """Exits with a message when maxAgentsByRole is not a map of known roles to whole numbers of 1 or more."""
    where = "{}: coordinator.maxAgentsByRole".format(CONFIG_FILE)
    if not isinstance(caps, dict):
        sys.exit("{} must be an object, for example {{\"implement\": 2}}.".format(where))
    for role, cap in caps.items():
        if role not in STAGES + (RETRO_ROLE,) + autopilot.ROLES:
            sys.exit("{} has an unknown role \"{}\". Use intake, plan, implement, review, retro, qa or pm.".format(
                where, role))
        # bool is a kind of int in Python, so check for it first.
        if isinstance(cap, bool) or not isinstance(cap, int) or cap < 1:
            sys.exit("{}.{} must be a whole number of 1 or more, not {}.".format(where, role, json.dumps(cap)))


def limits_text(coordinator_config):
    """The agent limits in one line, for example "up to 5 agents (1 per repo; per role: intake 3, plan 2)"."""
    parts = []
    per_repo = coordinator_config.get("maxAgentsPerRepo")
    if per_repo is not None:
        parts.append("{} per repo".format(per_repo))
    caps = coordinator_config.get("maxAgentsByRole") or {}
    # Roles in board order: intake first.
    role_caps = ["{} {}".format(role, caps[role]) for role in reversed(STAGE_PRIORITY) if role in caps]
    # The retro cap has a default, so it is always shown.
    role_caps.append("{} {}".format(RETRO_ROLE, caps.get(RETRO_ROLE, DEFAULT_RETRO_CAP)))
    if role_caps:
        parts.append("per role: " + ", ".join(role_caps))
    text = "up to {} agents".format(coordinator_config["maxAgents"])
    if parts:
        text += " ({})".format("; ".join(parts))
    return text


def migrate_codex_reviews(state):
    """F20: the Codex cache is keyed by repository and issue ("owner/name#12"). Entries saved before that are keyed by
    issue number alone and cannot say which repo they belong to, so they are discarded. A discarded entry costs one
    extra Codex run for that issue and never lets a review be skipped. Returns how many entries were discarded."""
    cache = state.get("codexReviews")
    if not isinstance(cache, dict):
        state["codexReviews"] = {}
        return 0
    legacy = [key for key in cache if "#" not in str(key)]
    for key in legacy:
        del cache[key]
    return len(legacy)


def load_state():
    if not os.path.exists(STATE_FILE):
        return {"runs": [], "attempts": {}}
    with open(STATE_FILE) as f:
        state = json.load(f)
    dropped = migrate_codex_reviews(state)
    if dropped:
        log("Dropped {} Codex review cache entr{} saved before repositories were part of the key. Those issues are "
            "reviewed again.".format(dropped, "y" if dropped == 1 else "ies"))
    return state


def save_state(state):
    os.makedirs(STATE_DIR, exist_ok=True)
    # Keep the attempts list short. Old keys belong to item states that have moved on.
    recent = list(state["attempts"].items())[-200:]
    state["attempts"] = dict(recent)
    with open(STATE_FILE, "w") as f:
        json.dump(state, f, indent=2)


def is_alive(pid):
    if pid in children:
        return children[pid].poll() is None
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def prune_finished(state, announce=None):
    """Removes finished runs from the state, logs each one, and returns them.

    announce(run, exit code), when given, tells Discord about each one (see activity_announcers)."""
    still_running = []
    finished = []
    for run in state["runs"]:
        if is_alive(run["pid"]):
            still_running.append(run)
            continue
        exit_code = children.pop(run["pid"]).returncode if run["pid"] in children else "unknown"
        log("Finished: {} {} (exit {}). Log: {}".format(run["role"], run.get("label", run["item"]), exit_code, run["log"]))
        record_issue_event(run.get("repo"), run.get("item"), "finished", "{} agent exited with code {}.".format(
            run["role"], exit_code), role=run["role"], duration_seconds=run_seconds(run, datetime.now(timezone.utc)))
        finish_usage(run.get("usageId"), str(exit_code), operations.claude_usage(run["log"]) if run.get("usageId") else None)
        finished.append(run)
        if announce is not None:
            announce(run, exit_code)
    state["runs"] = still_running
    return finished


# ---------- Pause (goat/pause.py) ----------

def paused():
    """The pause info while the owner has paused the coordinator, else None."""
    return pause.read()


class PauseWatch:
    """Remembers whether the coordinator was paused, so the wait can log a new pause and run a turn on a resume."""

    def __init__(self, read=paused):
        self.read = read
        self.was_paused = read() is not None

    def check(self):
        """Returns "paused", "resumed" or None (no change since the last check or sync)."""
        now_paused = self.read() is not None
        change = None
        if now_paused and not self.was_paused:
            change = "paused"
        elif self.was_paused and not now_paused:
            change = "resumed"
        self.was_paused = now_paused
        return change

    def sync(self):
        """After a turn: the turn already acted on the current state, so it is no change."""
        self.was_paused = self.read() is not None


def interrupt_runs(state):
    """Interrupts every agent in the state (SIGINT to its process group). Returns how many were interrupted."""
    prune_finished(state)
    interrupted = 0
    for run in state["runs"]:
        # SIGINT lets the agent end its turn. Its claim then expires and the issue shows as stale.
        try:
            os.killpg(run["pid"], signal.SIGINT)
            log("Interrupted {} {} (pid {}).".format(run["role"], run["item"], run["pid"]))
            interrupted += 1
        except OSError as error:
            log("Could not interrupt pid {}: {}".format(run["pid"], error))
    return interrupted


# How the owner resumes or stops, in the words of where they typed the pause.
HINTS = {"Discord": ("Type `resume` to start again.", "type `stop` to interrupt them"),
         "a terminal": ("Run `goat.py resume` to start again.", "run `goat.py pause --stop` to interrupt them")}


def pause_reply(kind, state, by):
    """Does a pause, stop or resume for the owner. Returns (text for the owner, True when a turn should run now).

    by: "Discord" or "a terminal", for the log and the wording of the reply."""
    resume_hint, stop_hint = HINTS[by]
    if kind == "resume":
        if pause.resume():
            log("Resumed by the owner ({}).".format(by))
            return "resumed. I start work again now.", True
        return "I was not paused, so nothing changed.", False
    info, already = pause.pause(by)
    if not already:
        log("Paused by the owner ({}). No new agent starts until resume.".format(by))
    when = pause.since_text(info)
    head = "I was already paused{}.".format(" (" + when + ")" if when else "") if already else "paused."
    if kind == "stop":
        count = interrupt_runs(state)
        save_state(state)
        return "{} I interrupted {} running agent(s), and no new agent starts. {}".format(
            head, count, resume_hint), False
    running = len(state["runs"])
    text = "{} No new agent starts, and nothing is approved or merged.".format(head)
    if running:
        text += " {} agent(s) still running will finish their step: {}.".format(running, stop_hint)
    return text + " " + resume_hint, False


# ---------- GitHub ----------

def read_boards(repos):
    """Reads G.O.A.T. issues of each repo.

    Returns (candidates, user id, boards, github failed): candidates are (repo path, GoatItem) for G.O.A.T.
    items that are not Done. boards are (repo path, env, client, board, all items) for the worktrees, the merge
    check and the cleanup. A repo whose .env or issue read fails is logged and left out, so one broken project
    does not stop the others. github failed is True when a GitHub read raised GitHubError (network, rate limit
    or gh error) in any repo; the early-turn back-off uses it. Returns (None, None, None, github failed) when
    no repo could be read.
    """
    candidates = []
    boards = []
    user_id = None
    read_any = False
    github_failed = False
    for repo, path in repos.items():
        try:
            env = project_env(path)
            board = load_board(env, path)
            client = GitHubClient(board["repo"])
            user = client.me()
            if user_id is not None and user["id"] != user_id:
                log("Skipping {}: the gh login is {}, not the other repos' user.".format(repo, user["name"]))
                continue
            user_id = user["id"]
            items = all_items(client, board)
            # Done items have no next step. Leaving them out keeps them out of the "Not starting" log lines.
            candidates += [(path, item) for item in only_goat_items(items) if not same_label(item.goat_status, DONE)]
            boards.append((path, env, client, board, items))
            read_any = True
        except (ConfigError, GitHubError) as error:
            log("Skipping {}: {}".format(repo, error))
            if isinstance(error, GitHubError):
                github_failed = True
    if not read_any:
        return None, None, None, github_failed
    return candidates, user_id, boards, github_failed


def read_item(repo_path, item_id):
    """Reads one issue with the repo's .env. Returns (GoatItem, user id, env).

    The follow-up uses it so that a finished run reads only its own issue, not all of them.
    Raises ConfigError or GitHubError.
    """
    env = project_env(repo_path)
    board = load_board(env, repo_path)
    client = GitHubClient(board["repo"])
    user_id = client.me()["id"]
    item = GoatItem.from_github(client.get_item(item_id))
    return item, user_id, env


def discord_webhook(config):
    """The Discord webhook from ~/.goat-ai/discord.env, or None when it is not set up or turned off.

    "discord": false in the coordinator config turns the messages off. A bad URL is logged and ignored."""
    if config.get("coordinator", {}).get("discord", True) is False:
        return None
    try:
        return discord_client.from_settings(discord_client.settings())
    except discord_client.DiscordError as error:
        log("Discord: {}".format(error))
        return None


def say(webhook, message, what):
    """Sends (username, content, embed) to Discord. A failure is logged and never stops the coordinator."""
    if webhook is None:
        return
    try:
        webhook.send(*message)
    except discord_client.DiscordError as error:
        log("Discord: could not send {}: {}".format(what, error))


def tell_discord(webhook, config, state, candidates, user_id, boards, now, dry_run):
    """Announces issues that newly wait for a person. See goat/messenger.py."""
    if webhook is None and not dry_run:
        return
    clients = {board[0]: board[2] for board in boards}

    def fetch_summary(repo_path, item):
        try:
            return GoatItem.from_github(clients[repo_path].get_item(item.id)).summary
        except (GitHubError, KeyError):
            return ""

    shared = load_shared()
    owner_name = team.owner(config)["name"]
    messenger.tell_waiting(webhook, autopilot_quiet(config, candidates), user_id, state, fetch_summary, shared, owner_name,
                           now, dry_run, log)
    if activity_on(config):
        messenger.tell_stage_moves(webhook, candidates, user_id, state, shared, owner_name, now, dry_run, log)


def activity_on(config):
    """True unless "discordActivity": false in the coordinator config turns off the started, finished and moved messages."""
    return config.get("coordinator", {}).get("discordActivity", True) is not False


def activity_announcers(config, webhook):
    """(on_start, on_finish) for start_launches and prune_finished: they tell Discord that an agent started or ended.

    Both are None when there is no webhook or the activity messages are off. The aggregate retro has no issue, so it
    is not announced. After a stage run ends, the issue is read once so the message can say who it is on."""
    if webhook is None or not activity_on(config):
        return None, None
    shared = load_shared()
    owner_name = team.owner(config)["name"]

    def on_start(run):
        if run["role"] == AGGREGATE_ROLE:
            return
        say(webhook, messenger.started_message(run["role"], run["label"], run.get("url", ""), run.get("model", ""), shared),
            "the started message")

    def on_finish(run, exit_code):
        if run["role"] == AGGREGATE_ROLE:
            return
        on = None
        if run["role"] in STAGES and run.get("repoPath"):
            try:
                item, _, _ = read_item(run["repoPath"], run["item"])
                on = messenger.on_whom(item, shared, owner_name, datetime.now(timezone.utc))
            except (ConfigError, GitHubError):
                pass
        say(webhook, messenger.finished_message(run["role"], run.get("label", run["item"]), run.get("url", ""), exit_code, on,
                                                shared), "the finished message")

    return on_start, on_finish


def locate_item(config, number):
    """Finds issue `number` in each configured repo, read just now. Returns (found, problems).

    found is [(client, GoatItem, user id)] for each repo that has it. problems are texts for repos that could not be read."""
    found, problems = [], []
    for repo, path in check_repos(config).items():
        try:
            board = load_board(project_env(path), path)
            client = GitHubClient(board["repo"])
            user_id = client.me()["id"]
            found.append((client, GoatItem.from_github(client.get_item(number)), user_id))
        except ItemNotFound:
            continue
        except (ConfigError, GitHubError) as error:
            problems.append("{}: {}".format(repo, error))
    return found, problems


def waiting_items(config):
    """The owner's issues that wait for them (a gate, a question, a chat, a stall). Returns (items, problems)."""
    candidates, user_id, _, _ = read_boards(check_repos(config))
    if candidates is None:
        return [], ["no repo could be read"]
    return [item for _, item in candidates if item.is_owned_by(user_id)
            and (item.goat_status in messenger.WAITING or same_label(item.goat_status, STALLED))], []


def approvals_channel(bot, values):
    """The id of the approvals channel: DISCORD_CHANNEL_APPROVALS, else the server's channel named "approvals"."""
    explicit = values.get(discord_client.APPROVALS_KEY, "").strip()
    if explicit:
        return explicit
    for channel in bot.channels(values.get(discord_client.GUILD_KEY, "").strip()):
        if (channel.get("name") or "").lower() == discord_client.APPROVALS_CHANNEL_NAME:
            return str(channel["id"])
    return None


def build_inbox(config):
    """The Inbox that reads the owner's commands from Discord, or None when that is off or not set up.

    Needs the bot token and the owner's Discord id in ~/.goat-ai/discord.env. "discordReplies": false in the
    coordinator config turns it off."""
    if config["coordinator"].get("discord", True) is False or config["coordinator"].get("discordReplies", True) is False:
        return None
    values = discord_client.settings()
    if not values.get(discord_client.WEBHOOK_KEY):
        return None
    try:
        bot = discord_client.bot_from_settings(values)
    except discord_client.DiscordError as error:
        log("Discord inbox: {}".format(error))
        return None
    owner_id = values.get(discord_client.OWNER_KEY, "").strip()
    if bot is None or not discord_client.SNOWFLAKE.match(owner_id):
        log("Discord inbox: off. It needs {} and {} in {}.".format(
            discord_client.BOT_TOKEN_KEY, discord_client.OWNER_KEY, discord_client.ENV_FILE))
        return None
    shared = load_shared()
    webhook = discord_webhook(config)
    owner = team.owner(config)
    channel = {"id": None}

    def reply(text, message_id):
        try:
            bot.send(channel["id"], text, reply_to=message_id)
        except discord_client.DiscordError as error:
            # The bot may not be allowed to write in the channel. The webhook can still reach the dispatch channel.
            log("Discord inbox: the bot could not reply in the approvals channel ({}). Using the webhook.".format(error))
            say(webhook, (team.dispatcher_signature(shared), text, None), "an approvals reply")

    def resolve():
        channel["id"] = approvals_channel(bot, values)
        return channel["id"]

    def control(kind, state):
        return inbox.Outcome(*pause_reply(kind, state, "Discord"))

    return inbox.Inbox(bot, owner_id, resolve, lambda number: locate_item(config, number),
                       lambda: waiting_items(config), reply, save_state, shared, owner, log,
                       control=control, pause_line=lambda: pause.status_line(paused()))


def advance_merged_boards(boards, user_id, dry_run, webhook=None, owner_name="", config=None, state=None):
    """Moves the issues whose PR was merged to stage:staging, in each repo. Logs what it did.

    With a Discord webhook, Dex also says so. In an autopilot repo the issue is queued for QA (or closed at once when
    autopilot QA is off), instead of waiting for a person to close it."""
    shared = load_shared()
    paths = autopilot_paths(config or {})

    def mover(path, client):
        repo = paths.get(path)

        def on_moved(item, urls):
            if repo is None:
                text = "the PR for #{} is merged. Close the issue when it's finished: that starts the retro and the " \
                       "cleanup.".format(item.id)
            elif pilot_settings(config)["qa"]:
                autopilot.queue_qa(state, repo, path, item)
                text = "#{} is merged. QA tests it next, then I close it.".format(item.id)
            else:
                client.close_issue(item.id)
                text = "#{} is merged, and autopilot QA is off, so I closed it.".format(item.id)
            say(webhook, messenger.dispatcher_message(text, shared, owner_name, "#{} {}".format(item.id, item.name),
                                                      item.url), "the merge message")

        return on_moved

    for path, _, client, _, items in boards:
        try:
            lines = advance_merged(client, items, user_id, datetime.now(timezone.utc), dry_run=dry_run,
                                   on_moved=mover(path, client), autopilot=path in paths)
        except GitHubError as error:
            lines = ["Merge check failed in {}: {}".format(path, error)]
        for line in lines:
            log("Merge: " + line)


def clean_up_boards(boards, user_id, running_items, dry_run, retro_wait_ids=(), retro_failed_ids=()):
    """Runs the closed-issue cleanup in each repo and logs what it did. Items with a running agent are skipped.
    Items in retro_wait_ids wait for their retro note; items in retro_failed_ids are cleaned with a note.

    Like goat.py cleanup, it uses the repo's main checkout, so a config path that points at a worktree
    still finds the <repo name>-goat folder.
    """
    for path, _, client, board, items in boards:
        try:
            lines = clean_up(main_checkout(path), client, board, items, user_id, datetime.now(timezone.utc),
                             dry_run=dry_run, skip_ids=running_items, wait_ids=retro_wait_ids,
                             retro_failed_ids=retro_failed_ids)
        except OSError as error:
            lines = ["Cleanup failed in {}: {}".format(path, error)]
        for line in lines:
            log("Cleanup: " + line)


# ---------- Agents ----------

# herdr (https://herdr.dev) injects HERDR_ENV, HERDR_SOCKET_PATH, HERDR_PANE_ID and others into its panes.
HERDR_ENV_PREFIX = "HERDR_"


def agent_env():
    """The environment for headless sessions, with the headless flag the protocol reads."""
    env = dict(os.environ)
    env["GOAT_HEADLESS"] = "1"
    # Each session gets its own id. Do not pass on the id of a session that started the coordinator.
    env.pop("CLAUDE_CODE_SESSION_ID", None)
    # A coordinator run in a herdr pane would pass on herdr's socket, and with it control of every pane.
    # Headless agents stay out of the terminal: they work only through goat.py, git and gh.
    for name in [name for name in env if name.startswith(HERDR_ENV_PREFIX)]:
        del env[name]
    return env


def prepare_worktree(launch, env, fetch_errors):
    """Makes or refreshes the launch's worktree and copies the env files. Returns the worktree path.

    Fetches each repo at most once per turn. fetch_errors (repo -> error, or None after a good fetch) is
    shared across one turn's launches, so a failed fetch skips the repo's other launches too.
    Raises WorktreeError, or OSError from a failed git or file step.
    """
    repo = main_checkout(launch["repoPath"])
    if repo not in fetch_errors:
        try:
            worktrees.fetch(repo)
            fetch_errors[repo] = None
        except worktrees.WorktreeError as error:
            fetch_errors[repo] = error
    if fetch_errors[repo] is not None:
        raise fetch_errors[repo]
    paths = worktrees.env_file_paths(env)
    path = worktrees.prepare(repo, launch["ref"])
    for line in worktrees.copy_env_files(repo, path, paths):
        log("{}: {}".format(launch["ref"], line))
    return path


def prepare_qa_worktree(launch, env, fetch_errors):
    """Makes or refreshes the autopilot's QA worktree (detached at the default branch) and copies the env files."""
    repo = main_checkout(launch["repoPath"])
    if repo not in fetch_errors:
        try:
            worktrees.fetch(repo)
            fetch_errors[repo] = None
        except worktrees.WorktreeError as error:
            fetch_errors[repo] = error
    if fetch_errors[repo] is not None:
        raise fetch_errors[repo]
    path = worktrees.prepare_qa(repo)
    for line in worktrees.copy_env_files(repo, path, worktrees.env_file_paths(env)):
        log("QA: {}".format(line))
    return path


def start_agent(launch, worktree):
    """Starts one agent in the background, in `worktree` (the item's worktree, or the main checkout for a
    retro), and returns its run record."""
    os.makedirs(LOG_DIR, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    # The item is a file name part: an issue number, or a name like "pm-owner__repo". Anything else is replaced, so a
    # "/" can never point into a missing folder.
    safe_item = re.sub(r"[^A-Za-z0-9_.-]", "_", str(launch["item"]))
    log_path = os.path.join(LOG_DIR, "{}-{}-{}.json".format(stamp, safe_item, launch["role"]))
    command = [
        # The aggregate retro has no item, so its ref is empty and the command has no argument.
        "claude", "-p", "/goat-{} {}".format(launch["role"], launch["ref"]).strip(),
        "--model", launch["model"],
        "--permission-mode", "auto",
        "--permission-prompts", "none",
        "--settings", AGENT_SETTINGS,
        "--output-format", "json",
    ] + LEAN_FLAGS
    effort = effort_for(launch["role"], load_shared())
    if effort:
        command += ["--effort", effort]
    with open(log_path, "w") as log_file:
        # A new session (process group) keeps agents running when the coordinator gets Ctrl-C.
        process = subprocess.Popen(
            command,
            cwd=worktree,
            env=dict(agent_env(), **(launch.get("env") or {})),
            stdin=subprocess.DEVNULL,
            stdout=log_file,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    children[process.pid] = process
    return {
        "item": launch["item"],
        "label": launch["label"],
        "role": launch["role"],
        "model": launch["model"],
        "pid": process.pid,
        "startedAt": now_iso(),
        "log": log_path,
        "repoPath": launch["repoPath"],
        "repo": launch.get("repo", ""),
        "url": launch.get("url", ""),
        "worktree": worktree,
    }


CODEX_REVIEW_HELD = ("review.provider is codex, so the Codex review runs in the coordinator; it starts from "
                     "goat:ready")


def held_roles(config):
    """Role -> skip reason, for the roles the coordinator never starts as an agent under this config: the review while
    review.provider is codex. choose_launches skips them before it counts slots, so an issue waiting for its Codex
    review does not take its repo's agent slot from the other issues there."""
    if providers.review_provider(config) == "codex":
        return {"review": CODEX_REVIEW_HELD}
    return {}


def hold_review_launches(launches, config):
    """Drops the review launches while review.provider is codex: the Codex review runs in codex_reviews, not as an
    agent, and Claude must never stand in for a required Codex review. Returns the launches that remain.
    choose_launches already skips them through held_roles; this is the backstop for any other path to a launch."""
    if providers.review_provider(config) != "codex":
        return launches
    kept = []
    for launch in launches:
        if launch["role"] == "review":
            log("Not starting {}: {}.".format(launch["label"], CODEX_REVIEW_HELD))
        else:
            kept.append(launch)
    return kept


CODEX_RETURN_LIMIT = 2
# Codex calls per coordinator turn (F17). Each can take up to REVIEW_TIMEOUT_SECONDS.
CODEX_REVIEWS_PER_TURN = 1
# Most PRs of one stack the Codex review handles. One PR is reviewed per turn (one model run of up to
# review_result.REVIEW_TIMEOUT_SECONDS), and the results are cached per head and base in the coordinator state.
CODEX_MAX_PARTS = 8


# ---------- Event log (T13) ----------

def record_event(repo, issue, decision, reason, role=None, provider=None, duration_seconds=None, review_sha=None,
                 at=None, path=None):
    """Writes one decision to the local event log. The coordinator is the only writer. A failed write is logged and
    never stops a turn: GitHub stays the record of what happened, and the log is for the terminal view."""
    try:
        event = events.make_event(repo=repo, issue=int(issue), at=at or now_iso(), role=role, provider=provider,
                                  duration_seconds=duration_seconds, review_sha=review_sha, decision=decision,
                                  reason=reason)
        with events.EventStore(path) as store:
            store.record(event)
    except (ValueError, sqlite3.Error, OSError) as error:
        log("Could not record an event for #{}: {}".format(issue, error))


def record_issue_event(repo, issue, decision, reason, role=None, duration_seconds=None, at=None, path=None):
    """An ordinary issue decision (a launch, a finish, a stall, a merge). Skipped when the run has no repo or issue
    number (for example a retro or an aggregate run), so no event is half written."""
    if not repo or not str(issue or "").isdigit():
        return
    record_event(repo, issue, decision, reason, role=role, duration_seconds=duration_seconds, at=at, path=path)


RUN_TIME_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


def run_seconds(run, now):
    """How long a run has been going at `now`, or None when its start time is unknown."""
    try:
        started = datetime.strptime(run.get("startedAt") or "", RUN_TIME_FORMAT).replace(tzinfo=timezone.utc)
    except ValueError:
        return None
    return max(0.0, (now - started).total_seconds())


def record_review_decision(item, expected, judgement, seconds, path=None):
    """One Codex review decision (pass, return or hold) for one PR, with the time the model run took."""
    record_event(item.board_id, item.id, "pr-" + judgement.action, judgement.reason, role="review", provider="codex",
                 duration_seconds=seconds, review_sha=expected.head_sha, path=path)


def finish_usage(run_id, outcome, usage=None):
    try:
        operations.finish(run_id, outcome, usage)
    except (OSError, sqlite3.Error) as error:
        log("Could not finish model usage record: {}".format(error))


def record_review_observation(item, expected, judgement, path=None):
    """Retain a small learning observation only after checking the reviewed revision is current."""
    try:
        with events.EventStore(path) as store:
            learning.record(store, item.board_id, int(item.id), expected, judgement)
    except (ValueError, sqlite3.Error, OSError) as error:
        log("Could not record a learning observation for #{}: {}".format(item.id, error))


# ---------- Re-review requests (T15) ----------

REVIEW_REQUEST_DIR = "review-requests"
REVIEW_REQUEST_LIMIT = 50
REVIEW_REQUEST_SCHEMA = 1


class ReviewRequestError(Exception):
    """A re-review request that was refused. The text is for the person who asked."""


def review_request_dir():
    return os.path.join(STATE_DIR, REVIEW_REQUEST_DIR)


def read_review_request(path):
    """The request in one file, or None when the file is not a valid request."""
    try:
        with open(path) as f:
            doc = json.load(f)
    except (OSError, ValueError):
        return None
    if not isinstance(doc, dict) or doc.get("schema") != REVIEW_REQUEST_SCHEMA:
        return None
    issue, repo, stamp = doc.get("issue"), doc.get("repo"), doc.get("requestedAt")
    if isinstance(issue, bool) or not isinstance(issue, int) or issue <= 0:
        return None
    if not isinstance(repo, str) or not repo or not isinstance(stamp, str):
        return None
    return {"issue": issue, "repo": repo, "requestedAt": stamp, "by": str(doc.get("by") or "")[:40]}


def list_review_requests(directory=None):
    """The valid requests waiting for the coordinator, oldest first. Read-only."""
    directory = directory or review_request_dir()
    if not os.path.isdir(directory):
        return []
    found = []
    for name in sorted(os.listdir(directory)):
        if name.startswith("review-") and name.endswith(".json"):
            request = read_review_request(os.path.join(directory, name))
            if request is not None:
                found.append(request)
    return sorted(found, key=lambda r: r["requestedAt"])


def request_review(issue_id, repo, by="a terminal", now=None, directory=None):
    """The coordinator-owned handler for a re-review. It writes one request file for the issue. The coordinator takes
    the file on its next turn (process_review_requests), which clears the issue's cached Codex passes. The request
    never merges anything: the Codex review and the autopilot's gates still decide. Returns the text for the person.
    Agents may not ask for one. Exclusive create: a second request for the same issue waits as the first."""
    if os.environ.get("GOAT_HEADLESS") == "1":
        raise ReviewRequestError("Agents may not ask for a re-review. Only a person does that.")
    try:
        number = int(issue_id)
    except (TypeError, ValueError):
        raise ReviewRequestError("the issue must be a number")
    if number <= 0 or not repo:
        raise ReviewRequestError("the issue and its repository are required")
    directory = directory or review_request_dir()
    os.makedirs(directory, exist_ok=True)
    if len(list_review_requests(directory)) >= REVIEW_REQUEST_LIMIT:
        raise ReviewRequestError("{} re-review requests already wait. Try again after the next turn.".format(
            REVIEW_REQUEST_LIMIT))
    stamp = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    doc = {"schema": REVIEW_REQUEST_SCHEMA, "issue": number, "repo": repo, "requestedAt": stamp,
           "by": str(by)[:40]}
    path = os.path.join(directory, "review-{}.json".format(number))
    try:
        with open(path, "x") as f:
            json.dump(doc, f, indent=2)
    except FileExistsError:
        raise ReviewRequestError("#{} already has a re-review waiting. It runs on the next turn.".format(number))
    return "Asked for a fresh Codex review of #{}. The coordinator takes it on its next turn.".format(number)


def review_refusal(item, user_id):
    """Why a re-review cannot run on this issue, or None. Only the owner's issue at the Review stage may be re-reviewed."""
    if not item.is_owned_by(user_id):
        return "the issue is not assigned to you."
    if item.stage != "review":
        return "the issue is at stage {}, not review.".format(item.stage)
    return None


def re_review_note(shared):
    return ("**🤖 {}** · A re-review was requested from the terminal. The Codex review runs again on the next turn, and "
            "the earlier passes for this issue no longer count.").format(team.dispatcher_signature(shared))


def process_review_requests(state, user_id, clients, shared_loader=None, directory=None, path=None, now=None):
    """Takes each waiting re-review. For each request it re-reads the issue from GitHub (the client of its repo), then:

    - refuses it (the request file is removed and the refusal recorded) when the issue is not the owner's or not at the
      Review stage, or the issue is gone;
    - waits, keeping the file, when an agent holds the issue's claim, the repo is not in this turn's boards, or GitHub
      cannot be read or written;
    - otherwise clears the issue's cached Codex passes, posts a request note and sets goat:ready through label_changes
      (so the Codex review runs on the next turn, whatever label the issue had: merge review, answer question, stalled).

    It never merges and never approves a gate. Returns the log lines. A crash after the note and before the file is
    removed repeats the note on the next turn: the note is the only visible side effect and it is harmless to repeat.
    """
    directory = directory or review_request_dir()
    now = now or datetime.now(timezone.utc)
    lines = []
    if not os.path.isdir(directory):
        return lines
    for name in sorted(os.listdir(directory)):
        if not (name.startswith("review-") and name.endswith(".json")):
            continue
        full = os.path.join(directory, name)
        request = read_review_request(full)
        if request is None:
            os.remove(full)
            lines.append("Dropped a re-review request that is not valid: {}".format(name))
            continue
        number, repo, stamp = request["issue"], request["repo"], request["requestedAt"]
        client = clients.get(repo)
        if client is None:
            lines.append("Re-review of #{} in {} waits: that repo is not in this turn's boards.".format(number, repo))
            continue
        try:
            item = GoatItem.from_github(client.get_item(number))
        except ItemNotFound as error:
            os.remove(full)
            record_event(repo, number, "re-review-refused", "the issue was not found.", role="review",
                         provider="codex", at=stamp, path=path)
            lines.append("Re-review of #{} refused: {}".format(number, error))
            continue
        except GitHubError as error:
            lines.append("Re-review of #{} waits: could not read the issue: {}".format(number, error))
            continue
        refusal = review_refusal(item, user_id)
        if refusal is not None:
            os.remove(full)
            record_event(repo, number, "re-review-refused", refusal, role="review", provider="codex", at=stamp,
                         path=path)
            lines.append("Re-review of #{} refused: {}".format(number, refusal))
            continue
        if item.claim_is_live(now):
            lines.append("Re-review of #{} waits: an agent holds its claim.".format(number))
            continue
        try:
            if not same_label(item.goat_status, READY):
                shared = shared_loader() if shared_loader else {}
                client.create_comment(number, re_review_note(shared))
                add, remove = label_changes(item, goat_status=READY)
                client.set_labels(number, add=add, remove=remove)
        except GitHubError as error:
            lines.append("Re-review of #{} waits: GitHub write failed: {}".format(number, error))
            continue
        state.get("codexReviews", {}).pop(codex_key(repo, number), None)
        record_event(repo, number, "re-review", "Asked from the terminal ({}).".format(request["by"] or "a person"),
                     role="review", provider="codex", at=stamp, path=path)
        os.remove(full)
        lines.append("Re-review of #{} requested: its Codex passes are cleared and it is ready.".format(number))
    return lines


def codex_due(item, user_id, now):
    """A Review-stage issue that waits for its review: goat:ready, owned by this user, and no live claim."""
    return (item.stage == "review" and item.goat_status == READY and item.is_owned_by(user_id)
            and not item.claim_is_live(now))


def codex_hold(client, item, reason, shared):
    """Holds a Codex review for a person: a note that says why and what to do (posted first), then goat:answer-question,
    which the coordinator does not launch and the waiting list announces. Returns a log line."""
    mention = "@{} ".format(item.owner_ids[0]) if item.owner_ids else ""
    client.create_comment(item.id, "{}\n**🤖 {}** · {}The Codex review stopped: {}\n\nTo run it again, swap "
                                   "`goat:answer-question` for `goat:ready`. To accept a P2 finding, comment on the PR "
                                   "`goat-exception: <finding id> <head SHA>` from your own account, then run it "
                                   "again.".format(review_result.HOLD_MARKER, team.dispatcher_signature(shared), mention,
                                                   reason))
    add, remove = label_changes(item, goat_status=ANSWER_QUESTION)
    client.set_labels(item.id, add=add, remove=remove)
    return "Held #{} for a person: {}".format(item.id, reason)


def codex_pass(client, item, reviews, shared):
    """A pass for every PR of the stack: one note with the verdict and one review record per PR (autopilot.record_text,
    written under the owner's login, the only login the autopilot trusts), then goat:merge-review. The stage stays
    review, as for a Review pass. Merge risk is not scored by Codex, so the label is high until someone scores it."""
    described = "\n".join("- PR #{} at {} (base {}).".format(e.pr, e.head_sha, e.base) for e, _ in reviews)
    records = "\n".join(autopilot.record_text(e.pr, e.head_sha, e.base) for e, _ in reviews)
    findings = "\n\n".join(review_result.findings_text(j.findings) for _, j in reviews)
    client.create_comment(item.id, "{}\n**🤖 {}** · Codex review passed:\n{}\n\nTests were supplied by Implement and were not "
                                   "run by the reviewer. Merge risk is not scored by Codex and is recorded as high until it "
                                   "is scored.\n\n{}\n\n{}".format(review_result.PASS_MARKER,
                                                                 team.dispatcher_signature(shared), described, findings,
                                                                 records))
    add, remove = label_changes(item, goat_status=fb_MERGE_REVIEW, risk="high")
    client.set_labels(item.id, add=add, remove=remove)
    # The issue's outcome for the whole stack (F28): one "pass" per issue, with no PR SHA or duration.
    record_issue_event(item.board_id, item.id, "pass", "Codex passed the stack: {} PR(s).".format(len(reviews)),
                       role="review")
    return "Codex passed #{} ({} PR(s)): merge review.".format(item.id, len(reviews))


def codex_return(client, item, returning, shared):
    """A return: the blocking findings of each PR that needs them, as one note, then back to Implement (stage:implement
    and goat:ready), the same labels a Review send-back sets."""
    described = "\n\n".join("PR #{} at {} (base {}):\n{}".format(e.pr, e.head_sha, e.base,
                                                              review_result.findings_text(j.findings))
                             for e, j in returning)
    client.create_comment(item.id, "{}\n**🤖 {}** · Codex review sent the PR back to Implement:\n\n{}\n\nBack to the "
                                   "Implement agent: fix these on the same branch, run the tests, update the Test evidence "
                                   "section, and push. Review runs again after that.".format(
                                       review_result.RETURN_MARKER, team.dispatcher_signature(shared), described))
    add, remove = label_changes(item, goat_status=READY, stage="implement")
    client.set_labels(item.id, add=add, remove=remove)
    # The issue's outcome for the whole stack (F28): one "return" per issue, with no PR SHA or duration.
    record_issue_event(item.board_id, item.id, "return",
                       "Codex returned {} PR(s) of the stack.".format(len(returning)), role="review")
    return "Codex sent #{} back to Implement: {}".format(item.id, "; ".join(
        "PR #{}: {}".format(e.pr, j.reason) for e, j in returning))


def codex_key(repo, item_id):
    """The key of one issue's Codex cache. It includes the repository, so two repos' issue 5 never share a cache (F20)."""
    return "{}#{}".format(repo, item_id)


def codex_cache(state, repo, item_id):
    """The Codex review results of one issue's PRs, kept in the coordinator state (so they survive a restart). Keyed by
    repo and issue, then by PR number; each entry holds the head and base it was passed at, and an entry only counts for
    that exact pair."""
    return state.setdefault("codexReviews", {}).setdefault(codex_key(repo, item_id), {})


def codex_cached(cache, read):
    """The cached pass of this PR, or None when it is absent or was passed at another head or base."""
    entry = cache.get(str(read["number"]))
    if entry and entry.get("head") == read["head_sha"] and entry.get("base") == read["base"]:
        return entry
    return None


def codex_moved(client, reads):
    """The number of the first PR whose head or base changed since it was read, or None."""
    for read in reads:
        again = client.pr_review(read["number"])
        if again["head_sha"] != read["head_sha"] or again["base"] != read["base"]:
            return read["number"]
    return None


def codex_review_item(client, item, user_id, shared, state, budget=None, config=None):
    """Advances the Codex review of one Review-stage issue, by ONE PR per turn, then acts on it.

    A turn reviews the first PR of the stack that has no pass cached for its current head and base. A pass is cached
    in the coordinator state, so the next turn goes on with the next PR, and a restart loses nothing. When every PR has
    a cached pass, the pass is written (one record per PR) and the issue goes to merge review. A hold or a return sends
    the issue to a person or to Implement at once, and clears the cache. Every write first re-reads the PRs, and a PR
    whose head or base moved writes nothing: its result is not cached, so the next turn reviews the new head.
    Missing evidence, a PR that is not open and a stack over CODEX_MAX_PARTS are holds. GitHubError is raised to
    codex_reviews, which logs it and retries next turn.
    budget, when given, is {"left": n}: each Codex call takes one from it, and an item with no budget left waits for
    the next turn without calling Codex. Recorded passes and holds never use it.
    """
    item.comments = client.comments(item.id)
    cache = codex_cache(state, item.board_id, item.id)
    parts = autopilot.own_prs(client.pull_requests("open"), item.id)
    if not parts:
        state.get("codexReviews", {}).pop(codex_key(item.board_id, item.id), None)
        return codex_hold(client, item, "this issue has no open PR on its goat/{}-* branches.".format(item.id), shared)
    if len(parts) > CODEX_MAX_PARTS:
        return codex_hold(client, item, "the stack has {} open PRs, and one review handles at most {}.".format(
            len(parts), CODEX_MAX_PARTS), shared)
    reads = []
    for part in parts:
        read = client.pr_review(part["number"])
        if read["state"] != "OPEN":
            return codex_hold(client, item, "PR #{} is not open.".format(read["number"]), shared)
        reads.append(read)
    for key in list(cache):
        if key not in {str(read["number"]) for read in reads}:
            del cache[key]
    try:
        supplied = review_result.parse_supplied_tests(review_result.section_text(item, review_result.TEST_SECTION))
    except review_result.ReviewError as error:
        return codex_hold(client, item, "the Test evidence section is malformed: {}".format(error), shared)
    if not supplied:
        return codex_hold(client, item, "no supplied test evidence. Implement must write a Test evidence section that "
                                        "lists the commands it ran.", shared)
    pending = [read for read in reads if codex_cached(cache, read) is None]
    if pending:
        read = pending[0]
        expected = review_result.Expected(read["repo"], read["number"], read["head_sha"], read["base"])
        spec = review_result.section_text(item, review_result.SPEC_SECTION)
        prior = [c["body"] for c in item.comments if review_result.RETURN_MARKER in (c.get("body") or "")]
        material = review_result.build_material(expected, item.body, spec, "", prior, read["diff"], supplied)
        excepted = review_result.parse_exceptions(read.get("comments"), user_id, expected.head_sha)
        if budget is not None:
            if budget["left"] <= 0:
                return "Codex review of #{} waits for the next turn: one Codex review runs per turn.".format(item.id)
        usage_id, hold_reason = operations.reserve(config or {}, expected.repo, item.id, "review", "codex", "cli-default")
        if hold_reason:
            return "Codex review of #{} waits: {}.".format(item.id, hold_reason)
        if usage_id is None:
            log("Usage ledger unavailable; proceeding without accounting (no budget enabled).")
        if budget is not None:
            budget["left"] -= 1
        started = time.monotonic()
        judgement = review_result.run_review(expected, material, supplied, excepted)
        finish_usage(usage_id, judgement.action, judgement.usage)
        record_review_decision(item, expected, judgement, time.monotonic() - started)
        moved = codex_moved(client, [read])
        if moved is not None:
            return "Not acting on #{}: PR #{} moved during the review. The next turn reviews the new head.".format(
                item.id, moved)
        record_review_observation(item, expected, judgement)
        if judgement.action == "hold":
            state.get("codexReviews", {}).pop(codex_key(item.board_id, item.id), None)
            return codex_hold(client, item, "PR #{} at {}: {}".format(expected.pr, expected.head_sha[:12],
                                                                     judgement.reason), shared)
        if judgement.action == "return":
            state.get("codexReviews", {}).pop(codex_key(item.board_id, item.id), None)
            returns = sum(review_result.RETURN_MARKER in (c.get("body") or "") for c in item.comments)
            if returns >= CODEX_RETURN_LIMIT:
                return codex_hold(client, item, "sent back to Implement {} times already. PR #{}: {}".format(
                    returns, expected.pr, judgement.reason), shared)
            return codex_return(client, item, [(expected, judgement)], shared)
        cache[str(expected.pr)] = {"head": expected.head_sha, "base": expected.base, "reason": judgement.reason,
                                   "findings": judgement.findings}
        pending = [r for r in reads if codex_cached(cache, r) is None]
        if pending:
            return "Codex passed PR #{} at {}. {} PR(s) of #{} wait for their review, one per turn.".format(
                expected.pr, expected.head_sha[:12], len(pending), item.id)
    moved = codex_moved(client, reads)
    if moved is not None:
        return "Not acting on #{}: PR #{} moved during the review. The next turn reviews the new head.".format(
            item.id, moved)
    reviews = []
    for read in reads:
        entry = codex_cached(cache, read)
        expected = review_result.Expected(read["repo"], read["number"], read["head_sha"], read["base"])
        reviews.append((expected, review_result.Judgement("pass", entry["reason"], entry["findings"])))
    state.get("codexReviews", {}).pop(codex_key(item.board_id, item.id), None)
    return codex_pass(client, item, reviews, shared)


def codex_reviews(config, candidates, user_id, boards, dry_run, state):
    """Runs the Codex review for each Review-stage issue that waits for one (review.provider codex). Runs in the
    coordinator, not as an agent, so it needs no slot. A dry run only says what it would review."""
    clients = {board[0]: board[2] for board in boards}
    shared = load_shared()
    now = datetime.now(timezone.utc)
    # One Codex call per turn (F17): a call can take up to REVIEW_TIMEOUT_SECONDS, and several in one turn would make
    # the heartbeat stale. The other due issues wait for the next turn; their passes and holds are not delayed.
    budget = {"left": CODEX_REVIEWS_PER_TURN}
    for path, item in candidates:
        if not codex_due(item, user_id, now):
            continue
        if dry_run:
            log("Would review #{} with Codex.".format(item.id))
            continue
        client = clients.get(path)
        if client is None:
            continue
        try:
            log(codex_review_item(client, item, user_id, shared, state, budget, config=config))
        except GitHubError as error:
            log("Codex review of #{} waits: {}".format(item.id, error))


def check_repos(config):
    """Logs repos in the config whose local path is missing. Returns the usable ones."""
    usable = {}
    for repo, path in config["repos"].items():
        expanded = os.path.expanduser(path)
        if os.path.isdir(expanded):
            usable[repo] = expanded
        else:
            log("Config repos: {} points to {}, which does not exist.".format(repo, path))
    return usable


# ---------- Commands ----------

def slot_counts(config, state):
    """Returns (free slots, repo path -> agents running there, role -> agents running in it) for the runs
    in the state."""
    free_slots = max(0, config["coordinator"]["maxAgents"] - len(state["runs"]))
    running_per_repo = {}
    running_per_role = {}
    for run in state["runs"]:
        # Runs saved before worktrees have no repoPath. They count toward maxAgents only.
        repo_path = run.get("repoPath")
        if repo_path:
            running_per_repo[repo_path] = running_per_repo.get(repo_path, 0) + 1
        role = run.get("role")
        if role:
            running_per_role[role] = running_per_role.get(role, 0) + 1
    return free_slots, running_per_repo, running_per_role


def start_launches(launches, envs, state, dry_run, announce=None, config=None):
    """Prepares each launch's worktree and starts its agent. Adds the runs and attempts to the state.
    announce(run), when given, tells Discord that the agent started.

    Retros need no worktree: they read and save through goat.py, so they start in the repo's main checkout.
    envs: repo path -> that repo's .env, for the env files to copy into the worktree.
    """
    fetch_errors = {}
    for launch in launches:
        launch = dict(launch)
        launch["model"] = operations.route(config or {}, launch, launch.get("size"))
        # Retros and the project manager read and write through goat.py only. QA has its own worktree.
        needs_worktree = launch["role"] not in (RETRO_ROLE, AGGREGATE_ROLE) + autopilot.ROLES
        if dry_run:
            path = main_checkout(launch["repoPath"])
            if needs_worktree:
                path = worktrees.worktree_path(path, launch["ref"])
            elif launch["role"] == autopilot.QA_ROLE:
                path = worktrees.worktree_path(path, worktrees.QA_FOLDER)
            log("Would start: /goat-{} {} on {} in {}".format(launch["role"], launch["label"], launch["model"], path))
            continue
        try:
            if needs_worktree:
                path = prepare_worktree(launch, envs[launch["repoPath"]], fetch_errors)
            elif launch["role"] == autopilot.QA_ROLE:
                path = prepare_qa_worktree(launch, envs[launch["repoPath"]], fetch_errors)
            else:
                path = main_checkout(launch["repoPath"])
        except (worktrees.WorktreeError, OSError) as error:
            # Not counted as an attempt: the agent did not run. OSError covers a failed git worktree list,
            # makedirs or copy; catching it keeps this turn's earlier runs for save_state.
            log("Not starting {}: {}".format(launch["label"], error))
            continue
        description = "/goat-{} {} on {} in {}".format(launch["role"], launch["label"], launch["model"], path)
        usage_id, hold_reason = operations.reserve(config or {}, launch.get("repo"), launch["item"],
                                                   launch["role"], "claude", launch["model"])
        if hold_reason:
            log("Not starting {}: {}".format(launch["label"], hold_reason))
            continue
        if usage_id is None:
            log("Usage ledger unavailable; proceeding without accounting (no budget enabled).")
        try:
            run = start_agent(launch, path)
        except OSError as error:
            finish_usage(usage_id, "launch-error")
            log("Not starting {}: {}".format(launch["label"], error))
            continue
        if usage_id:
            run["usageId"] = usage_id
        state["runs"].append(run)
        record_issue_event(run.get("repo"), run.get("item"), "start", "{} agent started.".format(run["role"]),
                           role=run["role"])
        state["attempts"][launch["attemptKey"]] = state["attempts"].get(launch["attemptKey"], 0) + 1
        log("Started: {} (pid {})".format(description, run["pid"]))
        if announce is not None:
            announce(run)


def retro_items_of(boards, user_id, now):
    """(repo path, GoatItem) for each closed issue that may need a retro, from every repo read this turn."""
    found = []
    for path, _, _, board, items in boards:
        for item in retro_candidates(items, board["doneLabel"], user_id, now):
            found.append((path, item))
    return found


def latest_log(item_id, role):
    """The newest coordinator log file of this item and role, or None."""
    try:
        names = sorted(name for name in os.listdir(LOG_DIR) if name.endswith("-{}-{}.json".format(item_id, role)))
    except OSError:
        return None
    return os.path.join(LOG_DIR, names[-1]) if names else None


def stall_comment(item, role, log_path, shared=None):
    """The comment that tells the owner an issue stopped, and how to restart it."""
    mention = "@{} ".format(item.owner_ids[0]) if item.owner_ids else ""
    lines = [
        "**🤖 {} · stalled**".format(team.dispatcher_signature(shared)),
        "",
        "{}The {} agent ran {} times on this issue and nothing changed each time, so I stopped retrying instead of "
        "spending more.".format(mention, role, MAX_ATTEMPTS),
        "",
        "- Stage: {}".format(item.status or "none"),
        "- Goat status before: {}".format(item.goat_status or "none"),
        "- Latest agent log: `{}`".format(log_path) if log_path else "- No agent log was found on this machine.",
        "",
        "To retry, replace the label `goat:stalled` with `goat:ready`. If you can see what went wrong, add a comment "
        "that says what to change first: the agent reads the comments.",
    ]
    return "\n".join(lines)


def escalate_stalled(candidates, user_id, boards, running_items, attempts, now, config, dry_run, webhook=None):
    """Stops each stalled issue visibly: sets goat:stalled, comments for the owner, and shows a desktop notification.

    The label goes first. If it cannot be set (for example the repo has no goat:stalled label yet), nothing else is
    posted, and the next turn tries again without spamming comments.
    """
    shared = load_shared()
    clients = {board[0]: board[2] for board in boards}
    for repo_path, item, role in stalled_items(candidates, user_id, running_items, attempts, now):
        name = "#{} {}".format(item.id, item.name[:60])
        if dry_run:
            log("Would mark {} stalled: the {} agent ran {} times and changed nothing.".format(name, role, MAX_ATTEMPTS))
            continue
        client = clients.get(repo_path)
        if client is None:
            continue
        try:
            add, remove = label_changes(item, goat_status=STALLED)
            client.set_labels(item.id, add=add, remove=remove)
            record_issue_event(item.board_id, item.id, "stalled", "{} agent ran {} times and changed nothing.".format(
                role, MAX_ATTEMPTS), role=role)
        except GitHubError as error:
            log("Could not mark {} stalled: {}. If the label is missing, run `goat.py setup-repo` in {}.".format(
                name, error, repo_path))
            continue
        log("Stalled: {} ({} agent ran {} times and changed nothing). Set goat:ready to retry.".format(
            name, role, MAX_ATTEMPTS))
        try:
            client.create_comment(item.id, stall_comment(item, role, latest_log(item.id, role), shared))
        except GitHubError as error:
            log("Marked {} stalled, but could not comment: {}".format(name, error))
        if config["coordinator"].get("notifications", DEFAULT_NOTIFICATIONS):
            boss = team.owner(config)["name"]
            notify("{}: stalled".format(team.dispatcher_name(shared)),
                   "{}{} needs you. Agents ran {} times and changed nothing.".format(
                       boss + ", " if boss else "", name, MAX_ATTEMPTS))
        say(webhook, messenger.dispatcher_message(
            "{} stalled: the {} agent ran {} times and changed nothing, so I stopped retrying. Check the agent log, "
            "then set the label goat:ready to retry.".format(name, role, MAX_ATTEMPTS), shared,
            team.owner(config)["name"], "#{} {}".format(item.id, item.name), item.url), "the stalled message")


# ---------- Autopilot (goat/autopilot.py) ----------

def pilot_settings(config):
    """The autopilot settings that fill_coordinator_defaults checked, or autopilot off when there are none."""
    return config.get("autopilot") or autopilot.settings({})


def autopilot_paths(config):
    """repo path -> GitHub repo, for the configured repos that run on autopilot."""
    found = {}
    for repo, path in (config.get("repos") or {}).items():
        if autopilot.is_on(pilot_settings(config), repo):
            found[os.path.expanduser(path)] = repo
    return found


def mark_autopilot(config, launches):
    """Tells agents in autopilot repos that no person reads their gate (GOAT_AUTOPILOT=1, for the skills)."""
    paths = autopilot_paths(config)
    for launch in launches:
        if launch["repoPath"] in paths:
            launch.setdefault("env", {})["GOAT_AUTOPILOT"] = "1"
            launch.setdefault("repo", paths[launch["repoPath"]])
    return launches


def run_autopilot(config, state, boards, user_id, now, dry_run, webhook=None):
    """Approves gates and merges reviewed PRs in the autopilot repos. Changes the items read this turn in place, so
    this turn's launches see the new labels."""
    paths = autopilot_paths(config)
    if not paths:
        return
    shared = load_shared()
    owner_name = team.owner(config)["name"]
    for path, _, client, board, items in boards:
        if path not in paths:
            continue

        def on_red(url, repo=paths[path]):
            red = state.setdefault("autopilot", {}).setdefault("red", {})
            if red.get(repo) == url:
                return
            red[repo] = url
            say(webhook, messenger.dispatcher_message(
                "CI on the default branch of {} is failing, so autopilot stopped merging. It starts again once CI is "
                "green. Run: {}".format(repo, url or "see GitHub Actions"), shared, owner_name, repo,
                url or "https://github.com/{}/actions".format(repo)), "the red CI message")

        def on_merged(item, pr):
            record_issue_event(item.board_id, item.id, "merged", "Autopilot merged PR #{}.".format(pr.get("number", "")),
                               role="autopilot")
            say(webhook, messenger.dispatcher_message(
                "autopilot merged {} for #{} (Review passed, checks green).".format(pr["url"], item.id), shared,
                owner_name, "#{} {}".format(item.id, item.name), item.url), "the autopilot merge message")

        try:
            lines = autopilot.approve_gates(client, items, user_id, now, autopilot.IssueStates(client, items), shared,
                                            dry_run)
            lines += autopilot.merge_ready(client, items, user_id, now, pilot_settings(config), shared, dry_run, on_merged,
                                           on_red)
        except GitHubError as error:
            lines = ["Autopilot step failed in {}: {}".format(path, error)]
        for line in lines:
            log("Autopilot: " + line)


def pm_run_item(repo):
    """The run record's item for a repo's project manager run. It is also part of the log file name, so no "/"."""
    return "pm-" + repo.replace("/", "__")


def qa_pending(state, repo):
    """The merged issues of a repo that still wait for QA (queued or running)."""
    return [entry for entry in autopilot.qa_queue(state).values()
            if entry.get("repo", "").lower() == repo.lower() and entry.get("status") == "due"]


def autopilot_launches(config, state, boards, user_id, running_items, free_slots, running_per_repo, running_per_role,
                       now):
    """QA runs for merged issues, and a project manager run where the pipeline has room. Returns (launches, skipped).

    They get the slots the stage agents left. A PM run is skipped when the board is the same as on its last run
    (same backlog, same work in flight): it would pick the same nothing again."""
    settings = pilot_settings(config)
    paths = autopilot_paths(config)
    caps = dict(autopilot.DEFAULT_ROLE_CAPS)
    caps.update({role: cap for role, cap in config["coordinator"]["maxAgentsByRole"].items() if role in autopilot.ROLES})
    max_per_repo = config["coordinator"]["maxAgentsPerRepo"]
    per_repo = dict(running_per_repo)
    per_role = dict(running_per_role)
    launches, skipped = [], []

    def slot_reason(path, role):
        if len(launches) >= free_slots:
            return SLOTS_FULL_TEXT
        if max_per_repo is not None and per_repo.get(path, 0) >= max_per_repo:
            return "all agent slots for this repo are in use"
        if per_role.get(role, 0) >= caps[role]:
            return "all {} slots are in use".format(role)
        return None

    def add(launch):
        per_repo[launch["repoPath"]] = per_repo.get(launch["repoPath"], 0) + 1
        per_role[launch["role"]] = per_role.get(launch["role"], 0) + 1
        launches.append(launch)

    for path, _, client, board, items in boards:
        repo = paths.get(path)
        if repo is None:
            continue
        by_id = {item.id: item for item in items}
        for entry in qa_pending(state, repo):
            item = by_id.get(entry["item"])
            if item is None or item.status == DONE_STATUS:
                # Closed by a person: QA is no longer due.
                entry["status"] = "dropped"
                continue
            if item.status != fb_STAGING:
                # Queued in this turn: this turn's read still shows the stage before the merge.
                continue
            if entry["item"] in running_items:
                continue
            reason = slot_reason(path, autopilot.QA_ROLE)
            if reason:
                skipped.append(("QA " + entry["label"], reason))
                continue
            add({"item": entry["item"], "ref": entry["item"], "label": entry["label"], "role": autopilot.QA_ROLE,
                 "model": autopilot.MODELS[autopilot.QA_ROLE], "repoPath": path, "repo": repo, "url": entry["url"],
                 "attemptKey": "qa:{}:{}".format(autopilot.qa_key(repo, entry["item"]), entry.get("tries", 0)),
                 "env": {"GOAT_AUTOPILOT": "1"}})

        autopilot.prune_qa(state)
        pm_item = pm_run_item(repo)
        if pm_item in running_items:
            continue
        flying = autopilot.in_flight(items, user_id)
        waiting_qa = qa_pending(state, repo)
        free = autopilot.room(settings, len(flying) + len(waiting_qa), autopilot.starts_today(state, now))
        if free <= 0:
            continue
        try:
            ready, _ = autopilot.backlog(client, items, user_id)
        except GitHubError as error:
            log("Autopilot: could not read the backlog of {}: {}".format(repo, error))
            continue
        if not ready:
            continue
        key = "pm:{}:{}|{}|{}".format(repo, ",".join(item.id for item in ready),
                                      ",".join(sorted(item.id for item in flying)), free)
        if state["attempts"].get(key):
            continue
        reason = slot_reason(path, autopilot.PM_ROLE)
        if reason:
            skipped.append(("project manager for " + repo, reason))
            continue
        add({"item": pm_item, "ref": "", "label": "Project manager ({})".format(repo), "role": autopilot.PM_ROLE,
             "model": autopilot.MODELS[autopilot.PM_ROLE], "repoPath": path, "repo": repo,
             "url": "https://github.com/{}/issues".format(repo), "attemptKey": key, "env": {"GOAT_AUTOPILOT": "1"}})
    return launches, skipped


def finish_autopilot_runs(config, state, finished, dry_run, webhook=None):
    """Acts on QA and project manager runs that ended: closes the issue QA tested, starts the PM's picks.
    Returns True when an issue was started, so the caller runs a turn at once."""
    if dry_run:
        return False
    started_any = False
    shared = load_shared()
    owner_name = team.owner(config)["name"]
    for run in finished:
        role, repo = run.get("role"), run.get("repo") or ""
        if role not in autopilot.ROLES or not repo:
            continue
        client = GitHubClient(repo)
        try:
            if role == autopilot.QA_ROLE:
                entry = autopilot.qa_queue(state).get(autopilot.qa_key(repo, run["item"]))
                if entry is None:
                    continue
                line, closed = autopilot.finish_qa(client, entry, run, shared)
                log("Autopilot: " + line)
                if closed:
                    say(webhook, messenger.dispatcher_message(
                        "QA ran on #{} after the merge, so I closed it. Anything QA found is in the backlog.".format(
                            run["item"]), shared, owner_name, run.get("label"), run.get("url")), "the QA message")
                elif entry.get("status") == "failed":
                    say(webhook, messenger.dispatcher_message(
                        "QA could not finish on #{} after {} tries. It is still open: close it when it is done.".format(
                            run["item"], autopilot.MAX_QA_TRIES), shared, owner_name, run.get("label"), run.get("url")),
                        "the QA message")
            else:
                user_id = client.me()["id"]
                items = [GoatItem.from_github(raw) for raw in client.board_items()]

                def on_started(item, why):
                    say(webhook, messenger.dispatcher_message(
                        "{} started #{}: {}".format(team.signature(shared, autopilot.PM_ROLE), item.id,
                                                   why or "next in the plan"), shared, owner_name,
                        "#{} {}".format(item.id, item.name), item.url), "the start message")

                lines, started = autopilot.apply_picks(client, repo, items, user_id, pilot_settings(config), state, shared,
                                                       datetime.now(timezone.utc), on_started=on_started)
                for line in lines:
                    log("Autopilot: " + line)
                started_any = started_any or started > 0
        except GitHubError as error:
            log("Autopilot: could not finish the {} run of {}: {}".format(role, run.get("label"), error))
    autopilot.prune_qa(state)
    return started_any


def autopilot_quiet(config, candidates):
    """The candidates without autopilot gates that need nobody: Discord does not announce those as waiting."""
    paths = autopilot_paths(config)

    def quiet(path, item):
        if path not in paths:
            return False
        if same_label(item.goat_status, fb_TIER_REVIEW) or same_label(item.goat_status, fb_PLAN_REVIEW):
            return True
        return same_label(item.goat_status, fb_MERGE_REVIEW) and not autopilot.is_held(item)

    return [(path, item) for path, item in candidates if not quiet(path, item)]


def tick(config, state, dry_run):
    """Runs one full turn. Returns a TickResult for the early-turn logic."""
    webhook = None if dry_run else discord_webhook(config)
    finished = prune_finished(state, activity_announcers(config, webhook)[1])
    finish_autopilot_runs(config, state, finished, dry_run, webhook)
    if paused() is not None:
        log("Paused: nothing starts, no gate is approved and nothing merges. {} agent(s) running. "
            "Resume with `goat.py resume` or `resume` in Discord.".format(len(state["runs"])))
        return TickResult(slot_skipped=False, github_failed=False)
    repos = check_repos(config)
    candidates, user_id, boards, github_failed = read_boards(repos)
    if candidates is None:
        log("No repo could be read. Nothing started.")
        return TickResult(slot_skipped=False, github_failed=github_failed)
    running_items = {run["item"] for run in state["runs"]}
    now = datetime.now(timezone.utc)
    clients = {(board[3] or {}).get("repo"): board[2] for board in boards if (board[3] or {}).get("repo")}
    for line in process_review_requests(state, user_id, clients, shared_loader=load_shared):
        log(line)
    if providers.review_provider(config) == "codex":
        codex_reviews(config, candidates, user_id, boards, dry_run, state)
    run_autopilot(config, state, boards, user_id, now, dry_run, webhook)
    if config["coordinator"].get("autoAdvanceMerged", DEFAULT_AUTO_ADVANCE_MERGED):
        advance_merged_boards(boards, user_id, dry_run, webhook, team.owner(config)["name"], config, state)
    retro_items = retro_items_of(boards, user_id, now)
    retro_wait_ids, retro_failed_ids = retro_cleanup_ids(retro_items, state["attempts"])
    clean_up_boards(boards, user_id, running_items, dry_run, retro_wait_ids, retro_failed_ids)
    escalate_stalled(candidates, user_id, boards, running_items, state["attempts"], now, config, dry_run, webhook)
    tell_discord(webhook, config, state, candidates, user_id, boards, now, dry_run)
    free_slots, running_per_repo, running_per_role = slot_counts(config, state)
    # The pipeline's own agents (stage, QA, PM) in autopilot repos know no person reads their gate.
    max_per_repo = config["coordinator"]["maxAgentsPerRepo"]
    max_per_role = config["coordinator"]["maxAgentsByRole"]

    launches, skipped = choose_launches(
        candidates, user_id, running_items, state["attempts"], free_slots, now,
        running_per_repo=running_per_repo, max_per_repo=max_per_repo,
        running_per_role=running_per_role, max_per_role=max_per_role, held_roles=held_roles(config),
    )
    launches = hold_review_launches(launches, config)
    mark_autopilot(config, launches)
    # Count this turn's stage launches as running for what comes next.
    for launch in launches:
        running_per_repo[launch["repoPath"]] = running_per_repo.get(launch["repoPath"], 0) + 1
        running_per_role[launch["role"]] = running_per_role.get(launch["role"], 0) + 1
    # Autopilot QA and project manager runs get the slots the stage agents left.
    pilot_launches, pilot_skipped = autopilot_launches(
        config, state, boards, user_id, running_items, free_slots - len(launches), running_per_repo, running_per_role,
        now)
    launches += pilot_launches
    skipped += pilot_skipped
    for launch in pilot_launches:
        running_per_repo[launch["repoPath"]] = running_per_repo.get(launch["repoPath"], 0) + 1
        running_per_role[launch["role"]] = running_per_role.get(launch["role"], 0) + 1
    # Retros get the slots that are left.
    retro_launches, retro_skipped, retros_waiting = choose_retros(
        retro_items, has_retro_note, running_items, state["attempts"], free_slots - len(launches),
        running_per_repo=running_per_repo, max_per_repo=max_per_repo,
        running_per_role=running_per_role, max_per_role=max_per_role,
    )
    launches += retro_launches
    skipped += retro_skipped
    for launch in retro_launches:
        running_per_repo[launch["repoPath"]] = running_per_repo.get(launch["repoPath"], 0) + 1
    aggregate, reason = choose_aggregate(config["coordinator"], repos, state, free_slots - len(launches), now,
                                         running_per_repo)
    if aggregate:
        launches.append(aggregate)
    if reason:
        skipped.append((AGGREGATE_LABEL, reason))
    for item_label, reason in skipped:
        log("Not starting {}: {}".format(item_label, reason))
    if retros_waiting:
        log("{} retro(s) wait for a free slot.".format(retros_waiting))
    if not launches:
        log("Nothing to start. {} agent(s) running.".format(len(state["runs"])))
    details = {(path, item.id): item for path, item in candidates + retro_items}
    board_repos = {board[0]: (board[3] or {}).get("repo") for board in boards}
    for launch in launches:
        item = details.get((launch["repoPath"], launch["item"]))
        if item:
            launch["size"] = item.size
            launch["repo"] = item.board_id or launch.get("repo") or board_repos.get(launch["repoPath"])
        else:
            launch["repo"] = launch.get("repo") or board_repos.get(launch["repoPath"])
    envs = {board[0]: board[1] for board in boards}
    start_launches(launches, envs, state, dry_run, activity_announcers(config, webhook)[0], config=config)
    slot_skipped = any(is_slot_limit(reason) for _, reason in skipped)
    return TickResult(slot_skipped=slot_skipped, github_failed=github_failed)


def follow_up(config, state, run, dry_run):
    """After a run ends, reads only its item and starts the item's next agent, if it has one.

    Uses choose_launches with the item as the only candidate, so the rules and limits are the same as a
    turn. An item at a gate, a question or a chat gets no agent. When the read fails or no slot is free,
    the item waits for the next turn. Returns True when the item was skipped for a slot limit.
    """
    if run.get("role") not in STAGES:
        # Retros end at no gate and have no next agent.
        return False
    repo_path = run.get("repoPath")
    if not repo_path:
        # Runs saved before worktrees do not say which repo's .env to read.
        return False
    label = run.get("label", run["item"])
    try:
        item, user_id, env = read_item(repo_path, run["item"])
    except (ConfigError, GitHubError) as error:
        log("Follow-up for {}: {}".format(label, error))
        return False
    if same_label(item.goat_status, DONE):
        return False
    running_items = {other["item"] for other in state["runs"]}
    free_slots, running_per_repo, running_per_role = slot_counts(config, state)
    launches, skipped = choose_launches(
        [(repo_path, item)], user_id, running_items, state["attempts"], free_slots, datetime.now(timezone.utc),
        running_per_repo=running_per_repo, max_per_repo=config["coordinator"]["maxAgentsPerRepo"],
        running_per_role=running_per_role, max_per_role=config["coordinator"]["maxAgentsByRole"],
        held_roles=held_roles(config),
    )
    for item_label, reason in skipped:
        log("Not starting {}: {}".format(item_label, reason))
    launches = hold_review_launches(launches, config)
    for launch in launches:
        launch["size"] = item.size
        launch["repo"] = item.board_id
    mark_autopilot(config, launches)
    webhook = None if dry_run else discord_webhook(config)
    start_launches(launches, {repo_path: env}, state, dry_run, activity_announcers(config, webhook)[0], config=config)
    return any(is_slot_limit(reason) for _, reason in skipped)


def run_one_tick(config, state, dry_run):
    """Runs a full turn and saves the state. Returns the turn's TickResult."""
    if current_beat:
        current_beat.turn_started()
    result = tick(config, state, dry_run)
    save_state(state)
    if current_watch is not None:
        current_watch.sync()
    if current_beat:
        current_beat.turn_done(result.github_failed)
    return result


def start_follow_ups(config, state, dry_run, early):
    """Handles the runs that ended. Saves the state when a run ended, so `status` in another shell stays current.

    While items wait for a slot, it runs a full early turn when `early` (EarlyTicks) allows, and no
    single-item follow-ups, so a waiting item with a higher priority gets the slot first. Otherwise it
    starts a follow-up for each ended run.
    """
    webhook = None if dry_run else discord_webhook(config)
    finished = prune_finished(state, activity_announcers(config, webhook)[1])
    started_work = finish_autopilot_runs(config, state, finished, dry_run, webhook)
    if paused() is not None:
        # No follow-up and no early turn: the next agents wait for the resume.
        if finished:
            save_state(state)
        return
    if started_work:
        # The project manager started new work: a full turn starts its agents and the other follow-ups at once.
        log("Turn triggered by the autopilot: new work started.")
        early.after_tick(run_one_tick(config, state, dry_run))
        return
    if finished:
        early.run_ended()
    if early.waiting_for_slot:
        now = time.monotonic()
        if early.is_due(now):
            log("Early turn: an agent ended and items wait for a slot.")
            result = run_one_tick(config, state, dry_run)
            line = early.after_early_tick(result, now)
            if line:
                log(line)
        elif finished:
            save_state(state)
        return
    for run in finished:
        if follow_up(config, state, run, dry_run):
            early.follow_up_skipped_for_slot()
    if finished:
        save_state(state)


def wait_until(deadline, config, state, dry_run, keys, early):
    """Waits until `deadline` (a time.monotonic() value).

    Every FOLLOW_UP_POLL_SECONDS it handles runs that ended: follow-ups, or an early turn (start_follow_ups).
    A trigger key runs a manual turn at once. Neither one moves the deadline: when a manual turn ends after
    it, the wait ends right away.
    """
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return
        key = keys.wait_for_key(min(FOLLOW_UP_POLL_SECONDS, remaining))
        if current_beat:
            current_beat.alive()
        change = current_watch.check() if current_watch is not None else None
        if change == "paused":
            log("Paused: no new agent starts until resume.")
        elif change == "resumed":
            log("Resumed: running a turn now.")
            early.after_tick(run_one_tick(config, state, dry_run))
        if current_inbox is not None and current_inbox.is_due():
            if current_inbox.poll(state):
                log("Turn triggered by a Discord message.")
                early.after_tick(run_one_tick(config, state, dry_run))
        if key in TRIGGER_KEYS:
            log("Turn triggered by user (r).")
            early.after_tick(run_one_tick(config, state, dry_run))
            keys.discard_typed()
        else:
            start_follow_ups(config, state, dry_run, early)


def run_ticks(config, dry_run, count, interval, keys):
    """Run `count` turns (forever when None), `interval` seconds apart. No wait after the last turn.

    While it waits, `keys` (a KeyListener) can trigger manual turns. They do not count toward `count`
    and do not move the next scheduled turn. The wait keeps the turn's state, so its follow-ups see the
    runs that the turn just started. One EarlyTicks lives for the whole loop; every turn updates it.

    With a `count`, it logs how many scheduled turns remain after each scheduled turn.
    """
    global current_watch
    early = EarlyTicks()
    current_watch = PauseWatch()
    ticks_done = 0
    while True:
        state = load_state()
        early.after_tick(run_one_tick(config, state, dry_run))
        keys.discard_typed()
        ticks_done += 1
        if count is not None:
            log("Turn {} of {} done. {} turn(s) remaining.".format(ticks_done, count, count - ticks_done))
            if ticks_done >= count:
                return
        if current_beat:
            current_beat.scheduled(interval)
        wait_until(time.monotonic() + interval, config, state, dry_run, keys, early)


def command_run(args):
    config = load_config()
    shell_board_settings = board_env_names(os.environ)
    if shell_board_settings:
        # A real environment variable wins over every project's .env, so all repos would use one GitHub repo.
        sys.exit("Unset these in the shell before you start the coordinator. Each project sets them in its own "
                 ".env: {}".format(", ".join(shell_board_settings)))
    if shutil.which("claude") is None:
        sys.exit("The claude command is not on PATH.")
    if providers.review_provider(config) == "codex":
        if shutil.which("codex") is None:
            sys.exit("review.provider is codex, but the codex command is not on PATH.")
        if not hasattr(GitHubClient, "pr_review"):
            sys.exit("review.provider is codex, but goat/github.py has no pr_review read yet. Keep review.provider "
                     "claude until it lands.")
    if shutil.which("gh") is None:
        sys.exit("The gh command is not on PATH. Install the GitHub CLI and run `gh auth login`.")
    os.makedirs(STATE_DIR, exist_ok=True)
    # --once wins over --loop-count: when both are given, we do the more limited run.
    count = 1 if args.once else args.loop_count
    interval = config["coordinator"]["intervalSeconds"]
    if args.loop_interval is not None:
        interval = args.loop_interval
    count_text = ", for {} turn(s)".format(count) if count is not None else ""
    log("Coordinator for {} repo(s): {}, every {} seconds{}{}.".format(
        len(config["repos"]), limits_text(config["coordinator"]), interval, count_text,
        " (dry run)" if args.dry_run else ""))
    log(aggregate_text(config["coordinator"]))
    if autopilot.text_line(pilot_settings(config)):
        log(autopilot.text_line(pilot_settings(config)))
    if paused() is not None:
        log(pause.status_line(paused()))
    global current_beat, current_inbox, current_watch
    previous_handler = None
    if not args.dry_run:
        current_inbox = build_inbox(config)
        if current_inbox is not None:
            log("Discord inbox: listening for your commands (start, approve, send back, answer, status, pause, stop, "
                "resume).")
        current_beat = health.Beat(os.getpid(), interval, path=health.HEARTBEAT_FILE)
        # A stop signal ends the run like Ctrl-C, so the heartbeat says "stopped on purpose".
        previous_handler = signal.signal(signal.SIGTERM, raise_keyboard_interrupt)
    try:
        if args.delay > 0:
            log("Waiting {} seconds before the first turn.".format(args.delay))
            time.sleep(args.delay)
        # The with block restores the terminal before the KeyboardInterrupt handler runs.
        with KeyListener() as keys:
            if keys.active:
                log("Press r to run a turn now.")
            run_ticks(config, args.dry_run, count, interval, keys)
    except KeyboardInterrupt:
        log("Coordinator stopped. Agents it started keep running. Use `goat.py stop` to interrupt them.")
    finally:
        current_inbox = None
        current_watch = None
        if current_beat:
            current_beat.stopped()
            current_beat = None
            signal.signal(signal.SIGTERM, previous_handler)


def raise_keyboard_interrupt(signum, frame):
    raise KeyboardInterrupt


def command_status(args):
    state_name, text = health.assess(health.read(health.HEARTBEAT_FILE), health.utc_now())
    print("Coordinator: " + text)
    if paused() is not None:
        print(pause.status_line(paused()))
    if os.path.exists(CONFIG_FILE):
        # Not load_config: status also works before any repo is in the config.
        with open(CONFIG_FILE) as f:
            config = json.load(f)
        fill_coordinator_defaults(config)
        print("Limits: " + limits_text(config["coordinator"]))
    state = load_state()
    prune_finished(state)
    save_state(state)
    if not state["runs"]:
        print("No agents running.")
        return
    for run in state["runs"]:
        repo = os.path.basename(run.get("repoPath", "")) or "-"
        print("{:<20} {role:<10} {item:<14} {model:<7} pid {pid:<7} since {startedAt}  {log}".format(repo, **run))


def command_stop(args):
    state = load_state()
    interrupt_runs(state)
    save_state(state)


def refuse_pause_when_headless(environ):
    """Only a person pauses or resumes the coordinator. A headless agent that resumed it would undo the owner's stop."""
    if environ.get("GOAT_HEADLESS") == "1":
        sys.exit("Agents may not pause or resume the coordinator. Only a person does that.")


def coordinator_running():
    state_name, _ = health.assess(health.read(health.HEARTBEAT_FILE), health.utc_now())
    return state_name in (health.RUNNING, health.STALE)


def command_pause(args):
    refuse_pause_when_headless(os.environ)
    state = load_state()
    prune_finished(state)
    text, _ = pause_reply("stop" if args.stop else "pause", state, "a terminal")
    print(text[:1].upper() + text[1:])
    if not coordinator_running():
        print("The coordinator is not running now. It stays paused when you start it, until you resume.")


def command_resume(args):
    refuse_pause_when_headless(os.environ)
    if not pause.resume():
        print("The coordinator was not paused. Nothing changed.")
        return
    if coordinator_running():
        print("Resumed. The coordinator runs a turn within {} seconds.".format(FOLLOW_UP_POLL_SECONDS))
    else:
        print("Resumed. The coordinator is not running now: start it with `goat.py run`.")

