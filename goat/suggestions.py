"""Review suggestions the owner approves or denies, one at a time, before a PR moves on.

When the Review agent finds no `must fix` but at least one suggestion the owner has not decided, it releases the issue
to `goat:suggestion-review` (stage review) instead of `goat:merge-review`. Then:

1. The coordinator posts the open suggestions in the research channel, once per review round (tell_suggestions).
2. The owner answers each one in that channel (or in the approvals channel): `approve 12 F3 F5`, `deny 12 F4`, or
   `approve 12 all` / `deny 12 all`. goat/inbox.py reads the message; decide() below does the rest.
3. Every answer leaves a decision comment on the issue (hidden JSON plus a readable line), so the decisions survive a
   restart and any reader can see them.
4. Once every open suggestion has an answer, the issue moves on. Any approved: a comment tells Implement which to apply
   and which to skip, then `stage:implement` and `goat:ready`. None approved: `goat:merge-review`, as if Review had
   released there (the PR is already out of draft).

A round that ends here does not count toward Review's two send-back rounds: those count `must fix` rounds only.
On GitHub, without Discord, the owner can do the same by hand (see goat/views.py waiting_hint).
"""

import json
import re
from collections import namedtuple

from goat import board as fb
from goat import team
from goat.discord import DiscordError, clean, MAX_DESCRIPTION, MAX_TITLE

DECISION_MARKER = "<!-- goat:suggestion-decision "
REVIEW_NOTES_PREFIX = "review notes"
# "- **F5 suggestion** `path:10`. Missed implication: ..." in the review notes (skills/goat-review/notes-template.md).
SUGGESTION_LINE = re.compile(r"^\s*[-*]\s+\*\*(F\d+)\s+suggestion\*\*\s*(.*)$", re.IGNORECASE)
MAX_LINE = 300
COLOR = 0xFBCA04

Suggestion = namedtuple("Suggestion", ["id", "text"])
# text: the reply to the owner. run_turn: an agent can now start. done: every suggestion has an answer.
Decision = namedtuple("Decision", ["text", "run_turn", "done"])


def latest_review_notes(item):
    """(index in item.comments, doc section) of the newest "Review notes" Doc section, or (None, None)."""
    found = (None, None)
    for index, comment in enumerate(item.comments):
        title = fb.doc_title(comment.get("body"))
        if title is not None and title.strip().lower().startswith(REVIEW_NOTES_PREFIX):
            found = (index, {"id": comment["id"], "title": title, "body": comment["body"]})
    return found


def parse_suggestions(markdown):
    """The suggestions in review notes, in order: [Suggestion(id "F3", text)]. Each ID once."""
    found, seen = [], set()
    for line in (markdown or "").splitlines():
        match = SUGGESTION_LINE.match(line)
        if match and match.group(1).upper() not in seen:
            seen.add(match.group(1).upper())
            found.append(Suggestion(match.group(1).upper(), match.group(2).strip()))
    return found


def open_suggestions(item):
    """The suggestions in the newest review notes. [] when there are none or the notes cannot be found."""
    _, section = latest_review_notes(item)
    return parse_suggestions(fb.doc_markdown(section["body"])) if section else []


def parse_decision(body):
    """{"F3": "approved", ...} from a decision comment, or {} when the body is not one."""
    if not (body or "").startswith(DECISION_MARKER):
        return {}
    end = body.find(" -->")
    try:
        data = json.loads(body[len(DECISION_MARKER):end])
    except ValueError:
        return {}
    if not isinstance(data, dict):
        return {}
    return {str(key).upper(): value for key, value in data.items() if value in ("approved", "denied")}


def decisions(item):
    """The owner's answers since the newest review notes: {"F3": "approved", "F4": "denied"}. A later answer wins."""
    start, _ = latest_review_notes(item)
    if start is None:
        return {}
    found = {}
    for comment in item.comments[start + 1:]:
        found.update(parse_decision(comment.get("body")))
    return found


def undecided(item):
    """The open suggestions that still need an answer."""
    made = decisions(item)
    return [entry for entry in open_suggestions(item) if entry.id not in made]


def owner_label(owner):
    name = (owner or {}).get("name") or ""
    return name or "The owner"


def decision_comment(answers, owner, where):
    """The comment that records some answers. It has no robot header: agents read it as the owner's words."""
    approved = [key for key, value in answers.items() if value == "approved"]
    denied = [key for key, value in answers.items() if value == "denied"]
    parts = []
    if approved:
        parts.append("approved " + ", ".join(approved))
    if denied:
        parts.append("denied " + ", ".join(denied))
    return "{}{} -->\nReview suggestions: {}.\n\n<sub>Decided {} by {}.</sub>".format(
        DECISION_MARKER, fb.hidden_json(answers), "; ".join(parts), where, owner_label(owner))


def apply_comment(approved, denied, section_title):
    """What Implement reads when the owner approved some suggestions. No robot header: it is the owner's request."""
    lines = ["**Change request:** apply the approved review suggestions from \"{}\": {}.".format(
                 section_title, ", ".join(approved))]
    if denied:
        lines.append("Do not apply {}: the owner denied them, so leave that code as it is.".format(", ".join(denied)))
    lines.append("Treat each approved suggestion like a `must fix`: list it as `fixed` or `not valid` in your handoff.")
    return "\n\n".join(lines)


def decide(client, item, ids, verdict, owner, where="in Discord"):
    """Records the owner's answer for some suggestions on an issue at suggestion review. Returns a Decision.

    ids: ["F3", "F5"], or ["ALL"] for every undecided one. verdict: "approved" or "denied".
    The caller has checked that the issue is the owner's, at goat:suggestion-review, with no live claim."""
    suggestions = open_suggestions(item)
    if not suggestions:
        return Decision("I can't find any suggestions in the newest review notes of #{}. Nothing changed. Check the issue "
                        "on GitHub.".format(item.id), False, False)
    made = decisions(item)
    known = {entry.id for entry in suggestions}
    if ids == ["ALL"]:
        ids = [entry.id for entry in suggestions if entry.id not in made] or [entry.id for entry in suggestions]
    unknown = [key for key in ids if key not in known]
    if unknown:
        return Decision("#{} has no open suggestion {}. Its suggestions are {}. Nothing changed.".format(
            item.id, ", ".join(unknown), ", ".join(sorted(known, key=lambda key: int(key[1:])))), False, False)
    answers = {key: verdict for key in ids}
    client.create_comment(item.id, decision_comment(answers, owner, where))
    made.update(answers)
    left = [entry.id for entry in suggestions if entry.id not in made]
    word = "approved" if verdict == "approved" else "denied"
    if left:
        return Decision("{} {} on #{}. Still waiting on {}.".format(word, ", ".join(ids), item.id, ", ".join(left)),
                        False, False)
    approved = [entry.id for entry in suggestions if made.get(entry.id) == "approved"]
    denied = [entry.id for entry in suggestions if made.get(entry.id) == "denied"]
    if approved:
        _, section = latest_review_notes(item)
        client.create_comment(item.id, apply_comment(approved, denied, section["title"]))
        add, remove = fb.label_changes(item, goat_status=fb.READY, stage="implement")
        client.set_labels(item.id, add=add, remove=remove)
        return Decision("{} {} on #{}. That was the last one: it goes back to Implement to apply {}.".format(
            word, ", ".join(ids), item.id, ", ".join(approved)), True, True)
    add, remove = fb.label_changes(item, goat_status=fb.MERGE_REVIEW)
    client.set_labels(item.id, add=add, remove=remove)
    return Decision("{} {} on #{}. No suggestion was approved, so the PR moves on to merge review.".format(
        word, ", ".join(ids), item.id), True, True)


# ---------- telling the owner ----------

def suggestions_message(item, suggestions, shared, owner_name):
    """(username, content, embed) that lists a review round's suggestions and how to answer."""
    lines = []
    for entry in suggestions:
        lines.append("**{}** {}".format(entry.id, clean(entry.text, MAX_LINE)))
    first, second = suggestions[0].id, suggestions[-1].id
    how = ("\n\n**What to do:** answer each one here: `approve {n} {a}`, `deny {n} {b}`, or `approve {n} all` / "
           "`deny {n} all`. Approved ones go back to Implement; if you deny them all, the PR moves on.").format(
        n=item.id, a=first, b=second)
    description = clean("\n".join(lines), MAX_DESCRIPTION - len(how)) + how
    embed = {"title": clean("#{} {}".format(item.id, item.name), MAX_TITLE), "url": item.url,
             "description": description, "color": COLOR, "footer": {"text": item.board_id}}
    count = len(suggestions)
    opener = "no must-fix left on this one, but I have {} suggestion{} for you to decide.".format(
        count, "" if count == 1 else "s")
    text = "{}, {}".format(owner_name, opener) if owner_name else opener[:1].upper() + opener[1:]
    return team.signature(shared, "review"), text, embed


def tell_suggestions(webhook, candidates, user_id, state, fetch_item, shared, owner_name, now, dry_run, log):
    """Posts each issue's open suggestions once per review round. Returns how many messages were sent.

    candidates: [(repo path, GoatItem)]. fetch_item(repo path, item) reads the issue with its comments (None if it
    cannot). state["suggestions"] remembers the review notes comment each issue was told about."""
    told = state.setdefault("suggestions", {})
    waiting_now = set()
    sent = 0
    for repo_path, item in candidates:
        if (not item.is_owned_by(user_id) or not fb.same_label(item.goat_status, fb.SUGGESTION_REVIEW)
                or item.claim_is_live(now)):
            continue
        key = "{}#{}".format(item.board_id, item.id)
        waiting_now.add(key)
        full = fetch_item(repo_path, item)
        if full is None:
            continue
        _, section = latest_review_notes(full)
        left = undecided(full)
        if section is None or not left or told.get(key) == section["id"]:
            continue
        if dry_run:
            log("Would tell Discord: #{} has {} suggestion(s) to decide.".format(item.id, len(left)))
            continue
        try:
            webhook.send(*suggestions_message(full, left, shared, owner_name))
        except DiscordError as error:
            log("Discord: could not post the suggestions of #{}: {}".format(item.id, error))
            continue
        told[key] = section["id"]
        sent += 1
        log("Discord: posted {} suggestion(s) of #{} for a decision.".format(len(left), item.id))
    repos_read = {item.board_id for _, item in candidates}
    for key in list(told):
        if key not in waiting_now and key.split("#")[0] in repos_read:
            del told[key]
    return sent
