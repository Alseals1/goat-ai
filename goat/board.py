"""G.O.A.T.'s view of a GitHub issue: which stage it is in, who holds it, and what runs next.

State lives on the issue, in labels and one hidden comment (see docs/design.md):

- stage:<name>   the stage. discovery (backlog) -> intake -> plan -> implement -> review -> staging. A closed issue is done.
- goat:<name>    what G.O.A.T. is doing or waiting for. No goat: label means G.O.A.T. never touches the issue.
- size:S|M|L|XL, prio:<name>   size and priority.
- risk:low|medium|high   the merge risk the Review agent scored for the PR. It only informs: nothing branches on it yet.
- assignee       the owner. G.O.A.T. only works on issues assigned to the person whose `gh` login it uses.
- milestone      a release or a phase. G.O.A.T. only shows it.
- the "goat state" comment   claim, claim expiry, PR link and the short summary, as JSON in an HTML comment.
- "goat doc" comments        the long stage output (intake summary, spec and plan, review notes), one comment per section.
"""

import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone

# The stages an agent works in.
STAGES = ("intake", "plan", "implement", "review")
# Stage labels that are not an agent stage: the backlog, and after the merge.
DISCOVERY = "discovery"
STAGING = "staging"
STAGE_NAMES = (DISCOVERY,) + STAGES + (STAGING,)
# Status of a closed issue.
DONE_STATUS = "done"

# Goat statuses (the goat:* labels, without the prefix).
READY = "ready"
WORKING = "working"
APPROVED = "approved"
ANSWER_QUESTION = "answer-question"
TIER_REVIEW = "tier-review"
PLAN_REVIEW = "plan-review"
MERGE_REVIEW = "merge-review"
# A headless agent asks for a live discussion. The developer resumes its session with `goat.py chat`.
CHAT_WITH_AGENT = "chat"
# Set by the cleanup (goat/cleanup.py) after it removes a Done item's local worktrees and branches.
DONE = "done"
# Set by the coordinator (goat/coordinator.py) when agents ran on an issue twice and changed nothing. Agents never set it.
STALLED = "stalled"
GOAT_STATUSES = (READY, WORKING, ANSWER_QUESTION, CHAT_WITH_AGENT, TIER_REVIEW, PLAN_REVIEW, MERGE_REVIEW, APPROVED,
                 STALLED, DONE)

# The statuses an agent may set when it releases an item.
RELEASE_STATUSES = (READY, ANSWER_QUESTION, CHAT_WITH_AGENT, TIER_REVIEW, PLAN_REVIEW, MERGE_REVIEW)
GATES = (TIER_REVIEW, PLAN_REVIEW, MERGE_REVIEW)
# Statuses where a person must act. The coordinator @mentions the owner when an item reaches one.
WAITS_FOR_PERSON = (ANSWER_QUESTION, CHAT_WITH_AGENT, STALLED) + GATES

SIZES = ("S", "M", "L", "XL")

# Merge risk, scored by the Review agent from three separate measures: potential damage, blast radius and behavioral
# complexity. The overall level is the highest of the three, and a measure it cannot judge counts as high.
RISK_LEVELS = ("low", "medium", "high")

# When a person approves a gate, the item goes to the next stage's agent.
NEXT_STAGE = {"intake": "plan", "plan": "implement"}

# Set by Intake on a small fix that needs no Plan stage. It is a label, not a field of the state comment, because the
# coordinator's list read has no comments, and because a person can see it at the size gate and remove it to get a plan.
SKIP_PLAN_LABEL = "plan:skip"
SKIP_PLAN_SIZE = "S"

# Coordinator order. Unknown or empty priority sorts last.
PRIORITY_ORDER = ("blocker", "first", "next", "later", "last", "best-effort")

GOAT_PREFIX = "goat:"
STAGE_PREFIX = "stage:"
SIZE_PREFIX = "size:"
PRIORITY_PREFIX = "prio:"
RISK_PREFIX = "risk:"

# Hidden first lines of G.O.A.T.'s comments.
STATE_MARKER = "<!-- goat:state "
DOC_MARKER = "<!-- goat:doc "
# Hidden line in the body of an issue the Research agent filed. The autopilot starts such an issue only once a person
# has given it a prio: label, so an idea from the web is never built before the owner agrees to it.
RESEARCH_MARKER = "<!-- goat:research-proposal -->"


def same_label(a, b):
    """Labels compare without case or surrounding space."""
    return (a or "").strip().lower() == (b or "").strip().lower()


def display(status):
    """A status for people: "plan-review" is shown as "plan review"."""
    return (status or "").replace("-", " ")


def goat_label(status):
    return GOAT_PREFIX + status


def stage_label(stage):
    return STAGE_PREFIX + stage


def size_label(size):
    return SIZE_PREFIX + size


def priority_label(priority):
    return PRIORITY_PREFIX + priority


def risk_label(risk):
    return RISK_PREFIX + risk


# ---------- Goat state comment and doc comments ----------

def parse_date(text):
    """An ISO timestamp (UTC, "2026-11-01T10:00:00Z") as a datetime, or None."""
    if not text:
        return None
    try:
        return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def format_date(moment):
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_claim(text):
    """Claim text is "role|session id". Returns (role, session id), or (None, None) when empty."""
    if not text or "|" not in text:
        return None, None
    role, session = text.split("|", 1)
    return role, session


def claim_text(role, session_id):
    return "{}|{}".format(role, session_id)


def is_state_comment(body):
    return (body or "").startswith(STATE_MARKER)


def parse_state(body):
    """G.O.A.T. state dict in a goat state comment, or {} when it is not one or is damaged."""
    if not is_state_comment(body):
        return {}
    end = body.find(" -->")
    if end < 0:
        return {}
    try:
        parsed = json.loads(body[len(STATE_MARKER):end])
    except ValueError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def hidden_json(data):
    """JSON that is safe inside an HTML comment: no "<" or ">" can end the comment early."""
    return json.dumps(data, sort_keys=True).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")


def render_state(state):
    """G.O.A.T. state comment: the machine-readable JSON first, then a short readable view of it."""
    lines = [STATE_MARKER + hidden_json(state) + " -->", "**🤖 G.O.A.T. state** · kept up to date by `goat.py`, please do not edit", ""]
    claim = state.get("claim")
    if claim:
        role, session = parse_claim(claim)
        lines.append("- Claim: {} agent, session `{}`, until {}".format(role, session, state.get("claimExpires") or "?"))
    else:
        lines.append("- Claim: none")
    lines.append("- PR: {}".format(state.get("prUrl") or "none"))
    if state.get("summary"):
        lines += ["", "**Summary**", "", state["summary"]]
    return "\n".join(lines)


def doc_title(body):
    """The section title of a goat doc comment, or None when it is not one."""
    if not (body or "").startswith(DOC_MARKER):
        return None
    end = body.find(" -->")
    try:
        return json.loads(body[len(DOC_MARKER):end]).get("title")
    except (ValueError, AttributeError):
        return None


def render_doc(title, markdown):
    return "{}{} -->\n# {}\n\n{}\n".format(DOC_MARKER, hidden_json({"title": title}), title, markdown.strip())


def doc_markdown(body):
    """The text of a goat doc comment without its hidden marker line."""
    return body.split("\n", 1)[1].strip() if "\n" in body else ""


@dataclass
class GoatItem:
    """One GitHub issue as G.O.A.T. sees it. `id` is the issue number (a string); the repo is `board_id`."""
    id: str
    board_id: str
    name: str
    url: str
    updated_at: str
    status: str = ""
    goat_status: str = ""
    size: str = ""
    priority: str = ""
    # The merge risk label without its prefix, or "" when Review has not scored the PR.
    risk: str = ""
    owner_ids: list = field(default_factory=list)
    milestone: str = ""
    claim: str = ""
    claim_expires: datetime = None
    summary: str = ""
    pr_url: str = ""
    state_comment_id: int = None
    labels: list = field(default_factory=list)
    body: str = ""
    # Every comment of the issue, oldest first, when this read included them (see comments_loaded).
    comments: list = field(default_factory=list)
    stage: str = None
    # True when this read included the comments. A list read has them only for goat:working issues.
    comments_loaded: bool = False

    @classmethod
    def from_github(cls, raw):
        """Builds a GoatItem from a raw item (see goat/github.py)."""
        labels = list(raw.get("labels") or [])

        def with_prefix(prefix):
            return next((name[len(prefix):] for name in labels if name.startswith(prefix)), "")

        stage_name = with_prefix(STAGE_PREFIX)
        status = DONE_STATUS if raw.get("state") == "closed" else stage_name
        state_comment_id = None
        state = {}
        comments = raw.get("comments")
        for comment in comments or []:
            if is_state_comment(comment.get("body")):
                state = parse_state(comment["body"])
                state_comment_id = comment["id"]
        return cls(
            id=str(raw["number"]),
            board_id=raw.get("repo") or "",
            name=raw["title"],
            url=raw["url"],
            updated_at=raw["updated_at"],
            status=status,
            goat_status=with_prefix(GOAT_PREFIX),
            size=with_prefix(SIZE_PREFIX),
            priority=with_prefix(PRIORITY_PREFIX),
            risk=with_prefix(RISK_PREFIX),
            owner_ids=list(raw.get("assignees") or []),
            milestone=raw.get("milestone") or "",
            claim=state.get("claim") or "",
            claim_expires=parse_date(state.get("claimExpires")),
            summary=state.get("summary") or "",
            pr_url=state.get("prUrl") or "",
            state_comment_id=state_comment_id,
            labels=labels,
            body=raw.get("body") or "",
            comments=list(comments or []),
            stage=stage_name if stage_name in STAGES and status != DONE_STATUS else None,
            comments_loaded=comments is not None,
        )

    @property
    def doc_sections(self):
        """The item's doc sections, oldest first: [{"id", "title", "body"}]. Each is one goat doc comment."""
        found = []
        for comment in self.comments:
            title = doc_title(comment.get("body"))
            if title is not None:
                found.append({"id": comment["id"], "title": title, "body": comment["body"]})
        return found

    @property
    def is_goat_item(self):
        """Only open issues with a goat: label are goat items that the coordinator handles. G.O.A.T. never touches the
        others. A closed issue is finished, even when a person closed it while it still had a gate label."""
        return bool(self.goat_status.strip()) and self.status != DONE_STATUS

    @property
    def goat_touched(self):
        """True for an issue G.O.A.T. has worked on: it has a goat: label, or a stage past the backlog.
        After the merge the goat: label is gone, but the issue is still G.O.A.T.'s, for the retro and the cleanup."""
        past_backlog = [name[len(STAGE_PREFIX):] for name in self.labels if name.startswith(STAGE_PREFIX)]
        return bool(self.goat_status.strip()) or any(stage != DISCOVERY for stage in past_backlog)

    @property
    def claim_role(self):
        return parse_claim(self.claim)[0]

    @property
    def claim_session(self):
        return parse_claim(self.claim)[1]

    def claim_is_live(self, now):
        return bool(self.claim) and self.claim_expires is not None and self.claim_expires > now

    def is_owned_by(self, user_id):
        return str(user_id).lower() in [owner.lower() for owner in self.owner_ids]


def label_changes(item, goat_status=None, stage=None, size=None, priority=None, clear_goat_status=False, risk=None,
                  skip_plan=None):
    """The labels to add and to remove, so each label group (goat:, stage:, size:, prio:, risk:) keeps one value.

    skip_plan: True adds the plan:skip label, False removes it, None leaves it.
    Returns (add, remove). A label the issue already has is neither added nor removed.
    """
    wanted = []
    groups = []
    if goat_status is not None:
        wanted.append(goat_label(goat_status))
        groups.append(GOAT_PREFIX)
    elif clear_goat_status:
        groups.append(GOAT_PREFIX)
    if stage is not None:
        wanted.append(stage_label(stage))
        groups.append(STAGE_PREFIX)
    if size is not None:
        wanted.append(size_label(size))
        groups.append(SIZE_PREFIX)
    if priority is not None:
        wanted.append(priority_label(priority))
        groups.append(PRIORITY_PREFIX)
    if risk is not None:
        wanted.append(risk_label(risk))
        groups.append(RISK_PREFIX)
    remove = [name for name in item.labels if name.startswith(tuple(groups)) and name not in wanted]
    add = [name for name in wanted if name not in item.labels]
    if skip_plan is True and SKIP_PLAN_LABEL not in item.labels:
        add.append(SKIP_PLAN_LABEL)
    if skip_plan is False and SKIP_PLAN_LABEL in item.labels:
        remove.append(SKIP_PLAN_LABEL)
    return add, remove


def stage_after_approval(item):
    """The stage that starts when a person approves the item's gate, or None. A size S fix with the plan:skip label goes
    from the size gate to Implement. Any other size gets a plan, so raising the size at the gate is enough."""
    if item.stage == "intake" and item.size == SKIP_PLAN_SIZE and SKIP_PLAN_LABEL in item.labels:
        return "implement"
    return NEXT_STAGE.get(item.stage)


def next_role(item, now):
    """The role that should work on this item now, or None.

    Ready: the stage's own agent. Approved: the next stage's agent (a gate was approved).
    Working with an expired claim: the agent of the issue's stage may take over.
    The coordinator uses this, so chat must stay None here: only the resumed session claims it.
    """
    if item.stage is None:
        return None
    if same_label(item.goat_status, READY):
        return item.stage
    if same_label(item.goat_status, APPROVED):
        return stage_after_approval(item)
    if same_label(item.goat_status, WORKING) and not item.claim_is_live(now):
        return item.stage
    return None


def priority_rank(priority):
    label = (priority or "").strip().lower()
    if label in PRIORITY_ORDER:
        return PRIORITY_ORDER.index(label)
    return len(PRIORITY_ORDER)


# G.O.A.T.'s labels, with a color and a description, for `goat.py setup-repo`.
def all_labels():
    """[(name, color, description)] for every label G.O.A.T. uses."""
    labels = []
    descriptions = {
        DISCOVERY: "Backlog. G.O.A.T. ignores it until a person moves it to stage:intake",
        "intake": "Intake agent: summarize the task and propose a size",
        "plan": "Plan agent: write the spec and plan",
        "implement": "Implement agent: write the code and open a draft PR",
        "review": "Review agent: review the PR",
        STAGING: "Merged. Close the issue when it is done",
    }
    stage_colors = {DISCOVERY: "d4c5f9", "intake": "c5def5", "plan": "bfd4f2", "implement": "9ecbf5", "review": "7fb8f0",
                    STAGING: "0e8a16"}
    for name in STAGE_NAMES:
        labels.append((stage_label(name), stage_colors[name], descriptions[name]))
    goat_descriptions = {
        READY: "The stage's agent can start",
        WORKING: "An agent has claimed this issue (see G.O.A.T. state comment)",
        APPROVED: "A person approved the gate: the next stage's agent can start",
        ANSWER_QUESTION: "Waiting for a person: answer the agent's question, then set goat:ready",
        CHAT_WITH_AGENT: "Waiting for a person: run `goat.py chat <number>`",
        TIER_REVIEW: "Waiting for a person: confirm the size, then set goat:approved",
        PLAN_REVIEW: "Waiting for a person: review the plan, then set goat:approved",
        MERGE_REVIEW: "Waiting for a person: review and merge the PR",
        STALLED: "Stopped: agents ran twice and changed nothing. Check the log, then set goat:ready to retry",
        DONE: "G.O.A.T. cleaned up this issue",
    }
    goat_colors = {READY: "fbca04", WORKING: "1d76db", APPROVED: "0e8a16", ANSWER_QUESTION: "d93f0b", CHAT_WITH_AGENT: "d93f0b",
                   TIER_REVIEW: "e99695", PLAN_REVIEW: "e99695", MERGE_REVIEW: "e99695", STALLED: "b60205", DONE: "ededed"}
    for name in GOAT_STATUSES:
        labels.append((goat_label(name), goat_colors[name], goat_descriptions[name]))
    for size in SIZES:
        labels.append((size_label(size), "5319e7", "Size {}: sets the gates and the model".format(size)))
    for name in PRIORITY_ORDER:
        labels.append((priority_label(name), "b60205" if name == "blocker" else "f9d0c4", "Priority: {}".format(name)))
    risk_descriptions = {
        "low": "Merge risk low: small damage, small reach, simple change (scored by the Review agent)",
        "medium": "Merge risk medium: one measure is medium (see the review notes)",
        "high": "Merge risk high: one measure is high or could not be judged (see the review notes)",
    }
    risk_colors = {"low": "c2e0c6", "medium": "fef2c0", "high": "f9a8a8"}
    for name in RISK_LEVELS:
        labels.append((risk_label(name), risk_colors[name], risk_descriptions[name]))
    labels.append((SKIP_PLAN_LABEL, "bfdadc", "Small fix: goes from the size gate to Implement. Remove it to get a plan"))
    return labels
