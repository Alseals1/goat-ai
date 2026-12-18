"""T18 backlog proposals from recurring retros. READ-ONLY: it reads the local retro notes and returns proposals for a
person to read. It creates no issue, writes no file and makes no GitHub call.

A retro note (goat/retros.py) has "## Went badly" and "## Suggestions" sections of bullets. A bullet that says
roughly the same thing in two or more different notes is a recurring problem. Similar bullets are grouped by word
overlap (Jaccard similarity of their words), so small wording changes still count together. Each proposal lists the
notes it came from, so a person can check the evidence before deciding anything. Whether it becomes an issue is the
person's decision, made with the aggregate retro or by hand.
"""

import os
import re

from goat import events
from goat.config import RETROS_DIR
from goat.retros import tasks_dir

SECTIONS = ("went badly", "suggestions")
SIMILAR = 0.6
MIN_NOTES = 2
MAX_SUMMARY = 200
BULLET = re.compile(r"^\s*[-*]\s+(.*\S)\s*$")
HEADING = re.compile(r"^##\s+(.*\S)\s*$")
STOP = {"a", "an", "and", "the", "of", "to", "in", "on", "for", "is", "was", "were", "it", "that", "this", "with", "as",
        "be", "by", "at", "or", "not", "but", "from"}


def words(text):
    """The meaningful words of a bullet: lower case, no evidence in brackets, no numbers, no stop words."""
    cleaned = re.sub(r"\([^)]*\)|\[[^\]]*\]", " ", text.lower())
    cleaned = re.sub(r"[^a-z\s]", " ", cleaned)
    return {w for w in cleaned.split() if len(w) > 2 and w not in STOP}


def similar(a, b):
    if not a or not b:
        return False
    return len(a & b) / len(a | b) >= SIMILAR


def bullets_by_section(text):
    """{section name (lower case): [bullet text]} for the sections a proposal may come from."""
    found = {}
    current = None
    for line in text.splitlines():
        heading = HEADING.match(line)
        if heading:
            current = heading.group(1).strip().lower()
            continue
        bullet = BULLET.match(line)
        if bullet and current in SECTIONS:
            found.setdefault(current, []).append(bullet.group(1))
    return found


def read_notes(retros_dir=None):
    """[(note id, [(section, bullet)])] for each saved note, sorted by id. Read-only; [] when there are no notes."""
    folder = tasks_dir(retros_dir or RETROS_DIR)
    if not os.path.isdir(folder):
        return []
    notes = []
    for name in sorted(os.listdir(folder)):
        if not name.endswith(".md"):
            continue
        with open(os.path.join(folder, name), encoding="utf-8", errors="replace") as f:
            text = f.read(200000)
        items = [(section, bullet) for section, found in bullets_by_section(text).items() for bullet in found]
        notes.append((name[:-3], items))
    return notes


def proposals(notes, min_notes=MIN_NOTES):
    """Recurring bullets, most widespread first. Each: summary, the notes it came from, and its section. The summary is
    redacted and cut, so a token that a retro quoted never reaches a screen."""
    clusters = []  # each: {"words": set, "bullets": [(note id, section, text)]}
    for note_id, items in notes:
        for section, bullet in items:
            bag = words(bullet)
            for cluster in clusters:
                if similar(cluster["words"], bag):
                    cluster["bullets"].append((note_id, section, bullet))
                    break
            else:
                clusters.append({"words": bag, "bullets": [(note_id, section, bullet)]})
    found = []
    for cluster in clusters:
        sources = sorted({note_id for note_id, _, _ in cluster["bullets"]})
        if len(sources) < min_notes:
            continue
        first = cluster["bullets"][0]
        found.append({
            "summary": events.redact(first[2])[:MAX_SUMMARY],
            "section": first[1],
            "notes": sources,
            "count": len(sources),
            "status": "for human review: no issue is created",
        })
    return sorted(found, key=lambda p: (-p["count"], p["summary"]))


def report(retros_dir=None):
    """The proposals for the saved notes. Returns a dict for the CLI (--json) and the text view."""
    notes = read_notes(retros_dir)
    return {"notes": len(notes), "proposals": proposals(notes)}


def text_lines(result):
    if result["notes"] < MIN_NOTES:
        return ["Needs at least {} retro notes to find a recurring item; there are {}.".format(
            MIN_NOTES, result["notes"])]
    if not result["proposals"]:
        return ["No recurring item in {} retro notes. Nothing to propose.".format(result["notes"])]
    lines = []
    for index, proposal in enumerate(result["proposals"], 1):
        lines.append("{}. ({} notes, {}) {}".format(index, proposal["count"], proposal["section"], proposal["summary"]))
        lines.append("   from: {}".format(", ".join(proposal["notes"])))
    lines.append("Read-only. Nothing was created. To act on one, write the issue yourself or in the aggregate retro.")
    return lines
