"""Review suggestions: ideas the Review agent offers without holding the PR.

A suggestion is not a must fix. It never sends the issue back to the Implement agent and never changes the verdict or
the merge risk. The owner decides in Discord, in the approvals channel:

    approve S1 on 92               the suggestion becomes a backlog issue (stage:discovery, nobody is assigned)
    deny S1 on 92: not now         the denial is noted on the issue and on the PR

Both decisions are left as a comment on the issue and on the PR, so the record stays with the code. The Review agent
posts the suggestions with `goat.py suggestions`, which validates the Markdown first. Pure functions here; the GitHub
calls and the Discord reply live in goat/inbox.py and goat/cli.py.
"""

import re
from collections import namedtuple

COMMENT_PREFIX = "<!-- goat:suggestions"
PR_LINE = re.compile(r"<!-- goat:suggestions pr=(\d+) -->")
DECISION_MARKER = "<!-- goat:suggestion-decision -->"
MAX_SUGGESTIONS = 5
MAX_TITLE = 120
MAX_BODY = 1500
HEADING = re.compile(r"^###\s+(S\d{1,2})\s*:\s*(.+?)\s*$", re.MULTILINE)

Suggestion = namedtuple("Suggestion", ["id", "title", "body"])


class SuggestionError(ValueError):
    """The Review agent's suggestions text is not in the shape `goat.py suggestions` needs."""


def split(text):
    """(id, title, body) for each `### S1: title` heading in the text, body up to the next heading. No checks."""
    text = text or ""
    matches = list(HEADING.finditer(text))
    out = []
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        out.append(Suggestion(match.group(1), match.group(2).strip(), text[match.end():end].strip()))
    return out


def parse(text):
    """The suggestions in the Review agent's Markdown. Raises SuggestionError when there are none, too many, an id is
    repeated, or a title or body is empty or too long."""
    found = split(text)
    if not found:
        raise SuggestionError("No suggestions found. Start each one with a heading like `### S1: short title`.")
    if len(found) > MAX_SUGGESTIONS:
        raise SuggestionError("At most {} suggestions; got {}.".format(MAX_SUGGESTIONS, len(found)))
    ids = [item.id for item in found]
    repeated = sorted({sid for sid in ids if ids.count(sid) > 1})
    if repeated:
        raise SuggestionError("The id {} is used more than once.".format(", ".join(repeated)))
    for item in found:
        if not item.title or len(item.title) > MAX_TITLE:
            raise SuggestionError("{} needs a title of 1 to {} characters.".format(item.id, MAX_TITLE))
        if not item.body:
            raise SuggestionError("{} has no body. Say what to change and why.".format(item.id))
        if len(item.body) > MAX_BODY:
            raise SuggestionError("{} is longer than {} characters. Shorten it.".format(item.id, MAX_BODY))
    return found


def render(issue, pr, suggestions):
    """The comment for the issue and the PR. The PR number is in the first line, so a later decision can find it."""
    lines = ["{} pr={} -->".format(COMMENT_PREFIX, pr),
             "**🤖 Review suggestions** for #{} (PR #{}). These are not must-fix: the PR is not held for them.".format(
                 issue, pr),
             "The owner decides in Discord: `approve S1 on {0}` makes a backlog issue; `deny S1 on {0}: reason` "
             "notes the denial here.".format(issue), ""]
    for item in suggestions:
        lines += ["### {}: {}".format(item.id, item.title), "", item.body, ""]
    return "\n".join(lines).rstrip() + "\n"


def _suggestion_comments(comments):
    return [c.get("body") or "" for c in comments or [] if COMMENT_PREFIX in (c.get("body") or "")]


def pr_of(comments):
    """The PR number from the suggestions comment, or None when there is none."""
    for body in _suggestion_comments(comments):
        match = PR_LINE.search(body)
        if match:
            return int(match.group(1))
    return None


def find(comments, sid):
    """The suggestion with this id from the suggestions comment, or None."""
    for body in _suggestion_comments(comments):
        for item in split(body):
            if item.id == sid:
                return item
    return None


def decided(comments, sid):
    """True when a decision comment already records this id."""
    pattern = re.compile(r"\*\*%s\*\*" % re.escape(sid))
    return any(DECISION_MARKER in (c.get("body") or "") and pattern.search(c.get("body") or "") for c in comments or [])


def decision_comment(sid, text):
    return "{}\n**{}** {}".format(DECISION_MARKER, sid, text)
