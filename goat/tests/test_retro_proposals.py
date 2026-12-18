"""T18: recurring retro items, read-only. A proposal needs the same problem in two or more different notes. Nothing is
created, written or sent to GitHub."""

import contextlib
import io
import json
import os
import shutil
import tempfile
import unittest
from unittest import mock

from goat import cli, retro_proposals


def note(folder, name, went_badly=(), suggestions=(), went_well=()):
    tasks = os.path.join(folder, "tasks")
    os.makedirs(tasks, exist_ok=True)
    body = ["# Retro: {}".format(name), "", "## Went well", ""]
    body += ["- {}".format(line) for line in went_well]
    body += ["", "## Went badly", ""] + ["- {}".format(line) for line in went_badly]
    body += ["", "## Suggestions", ""] + ["- {}".format(line) for line in suggestions]
    with open(os.path.join(tasks, name + ".md"), "w") as f:
        f.write("\n".join(body) + "\n")


class Folder(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="goat-retro-prop-")
        self.addCleanup(shutil.rmtree, self.dir, True)


class ClusteringTests(unittest.TestCase):
    def test_words_ignore_evidence_numbers_and_stop_words(self):
        self.assertEqual(retro_proposals.words("The merge failed (2026-11-24) [comment 4] on a stack"),
                         {"merge", "failed", "stack"})

    def test_wording_changes_still_count_as_the_same_problem(self):
        self.assertTrue(retro_proposals.similar(
            retro_proposals.words("Autopilot merge failed on a stacked PR"),
            retro_proposals.words("the autopilot merge failed for a stacked pull request")))

    def test_different_problems_do_not_count_together(self):
        self.assertFalse(retro_proposals.similar(
            retro_proposals.words("Autopilot merge failed on a stacked PR"),
            retro_proposals.words("Tests were slow to start on the laptop")))

    def test_only_went_badly_and_suggestions_are_read(self):
        text = "## Went well\n- Good thing\n## Went badly\n- Bad thing\n## Suggestions\n- Try this\n"
        found = retro_proposals.bullets_by_section(text)
        self.assertEqual(found, {"went badly": ["Bad thing"], "suggestions": ["Try this"]})


class ProposalTests(Folder):
    def test_a_problem_in_two_notes_is_a_proposal_with_both_sources(self):
        note(self.dir, "me_app-1", went_badly=["Autopilot merge failed on a stacked PR"])
        note(self.dir, "me_app-2", went_badly=["The autopilot merge failed for a stacked pull request"])
        found = retro_proposals.proposals(retro_proposals.read_notes(self.dir))
        self.assertEqual(len(found), 1)
        self.assertEqual((found[0]["count"], found[0]["notes"]), (2, ["me_app-1", "me_app-2"]))
        self.assertEqual(found[0]["section"], "went badly")

    def test_a_problem_in_one_note_is_not_a_proposal(self):
        note(self.dir, "me_app-1", went_badly=["Autopilot merge failed on a stacked PR"])
        note(self.dir, "me_app-2", went_badly=["Unrelated slow build"])
        self.assertEqual(retro_proposals.proposals(retro_proposals.read_notes(self.dir)), [])

    def test_the_same_note_twice_does_not_count_twice(self):
        note(self.dir, "me_app-1", went_badly=["Merge failed", "merge failed again"])
        self.assertEqual(retro_proposals.proposals(retro_proposals.read_notes(self.dir)), [])

    def test_a_suggestion_recurring_across_notes_is_a_proposal(self):
        note(self.dir, "me_app-1", suggestions=["Add a test for the review record"])
        note(self.dir, "me_app-2", suggestions=["Add a review record test"])
        found = retro_proposals.proposals(retro_proposals.read_notes(self.dir))
        self.assertEqual(found[0]["section"], "suggestions")

    def test_went_well_is_never_a_proposal(self):
        note(self.dir, "me_app-1", went_well=["Quick merge"])
        note(self.dir, "me_app-2", went_well=["Quick merge"])
        self.assertEqual(retro_proposals.proposals(retro_proposals.read_notes(self.dir)), [])

    def test_the_most_widespread_comes_first(self):
        for n in (1, 2, 3):
            note(self.dir, "me_app-{}".format(n), went_badly=["Merge failed on stack"])
        note(self.dir, "me_app-4", went_badly=["Slow laptop start"])
        note(self.dir, "me_app-5", went_badly=["Slow laptop start again"])
        found = retro_proposals.proposals(retro_proposals.read_notes(self.dir))
        self.assertEqual([p["count"] for p in found], [3, 2])

    def test_a_quoted_token_is_redacted_and_the_summary_is_short(self):
        token = "ghp_" + "x" * 30
        note(self.dir, "me_app-1", went_badly=["Leaked " + token + " in a comment " + "y" * 400])
        note(self.dir, "me_app-2", went_badly=["Leaked " + token + " in a comment " + "y" * 400])
        found = retro_proposals.proposals(retro_proposals.read_notes(self.dir))
        self.assertNotIn("ghp_", found[0]["summary"])
        self.assertLessEqual(len(found[0]["summary"]), retro_proposals.MAX_SUMMARY)

    def test_no_notes_folder_means_no_notes(self):
        self.assertEqual(retro_proposals.read_notes(os.path.join(self.dir, "none")), [])


class ReadOnlyTests(Folder):
    def test_reading_writes_nothing_and_creates_nothing(self):
        note(self.dir, "me_app-1", went_badly=["Merge failed"])
        note(self.dir, "me_app-2", went_badly=["Merge failed"])
        before = sorted(os.listdir(os.path.join(self.dir, "tasks")))
        mtimes = {n: os.path.getmtime(os.path.join(self.dir, "tasks", n)) for n in before}
        retro_proposals.report(self.dir)
        self.assertEqual(sorted(os.listdir(os.path.join(self.dir, "tasks"))), before)
        self.assertEqual({n: os.path.getmtime(os.path.join(self.dir, "tasks", n)) for n in before}, mtimes)

    def test_the_module_imports_no_github_and_no_writer(self):
        import re
        with open(retro_proposals.__file__) as f:
            source = f.read()
        for forbidden in ("goat.github", "subprocess", "save_", "os.remove", "os.replace", "makedirs", "GitHubClient"):
            self.assertNotIn(forbidden, source, msg=forbidden)
        # open() may read; it may not write, append or create.
        self.assertIsNone(re.search(r"open\([^)]*[\"'][wax+]", source))


class TextAndCliTests(Folder):
    def test_text_says_when_there_are_too_few_notes(self):
        note(self.dir, "me_app-1", went_badly=["Merge failed"])
        lines = retro_proposals.text_lines(retro_proposals.report(self.dir))
        self.assertIn("Needs at least 2 retro notes", lines[0])

    def test_text_says_when_nothing_recurs(self):
        note(self.dir, "me_app-1", went_badly=["Merge failed"])
        note(self.dir, "me_app-2", went_badly=["Other thing"])
        lines = retro_proposals.text_lines(retro_proposals.report(self.dir))
        self.assertIn("No recurring item in 2 retro notes", lines[0])

    def test_text_lists_each_proposal_with_its_notes_and_says_nothing_was_created(self):
        note(self.dir, "me_app-1", went_badly=["Merge failed on stack"])
        note(self.dir, "me_app-2", went_badly=["Merge failed on stack"])
        lines = retro_proposals.text_lines(retro_proposals.report(self.dir))
        self.assertTrue(lines[0].startswith("1. (2 notes, went badly) Merge failed on stack"))
        self.assertIn("from: me_app-1, me_app-2", lines[1])
        self.assertIn("Nothing was created", lines[-1])

    def test_the_cli_view_and_json_read_the_folder_and_never_touch_github(self):
        note(self.dir, "me_app-1", went_badly=["Merge failed on stack"])
        note(self.dir, "me_app-2", went_badly=["Merge failed on stack"])
        with mock.patch.object(retro_proposals, "RETROS_DIR", self.dir), \
                mock.patch("goat.github.GitHubClient", side_effect=AssertionError("GitHub was called")):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(cli.main(["retro-proposals", "--json"]), 0)
            data = json.loads(out.getvalue())
            self.assertEqual(data["proposals"][0]["count"], 2)
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(cli.main(["retro-proposals"]), 0)
            self.assertIn("Read-only", out.getvalue())


if __name__ == "__main__":
    unittest.main()
