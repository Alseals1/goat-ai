"""Review suggestions: the Markdown the Review agent writes, the comments that carry them, and the owner's Discord
decisions (approve makes a backlog issue, deny notes the denial). No test touches the network or the real settings."""

import unittest
from datetime import datetime, timezone

from goat import board as fb
from goat import inbox, suggestions
from goat.github import GitHubError
from goat.tests.fakes import FakeClient, ME, raw_item

OWNER = {"name": "Alandis", "title": "CEO"}
SHARED = {"agents": {"review": {"name": "Sam"}}}
NOW = datetime(2026, 12, 9, 12, 0, 0, tzinfo=timezone.utc)
MARKDOWN = """### S1: Name the cache key
The key ignores the locale, so two languages share one entry. Add the locale to the key.

### S2: Drop the extra query
The second query repeats the first. One query with a join would do.
"""


def comments_for(text, pr=96, issue=92):
    return [{"id": 1, "body": suggestions.render(issue, pr, suggestions.parse(text)), "author": "me"}]


class ParseSuggestionsTests(unittest.TestCase):
    def test_each_heading_becomes_one_suggestion_with_its_body(self):
        found = suggestions.parse(MARKDOWN)
        self.assertEqual([s.id for s in found], ["S1", "S2"])
        self.assertEqual(found[0].title, "Name the cache key")
        self.assertTrue(found[1].body.startswith("The second query"))

    def test_no_heading_is_an_error_that_says_how_to_write_one(self):
        with self.assertRaisesRegex(suggestions.SuggestionError, "### S1"):
            suggestions.parse("Just some prose, no headings.")

    def test_more_than_the_limit_is_refused(self):
        text = "".join("### S{}: t{}\nbody\n\n".format(n, n) for n in range(1, suggestions.MAX_SUGGESTIONS + 2))
        with self.assertRaisesRegex(suggestions.SuggestionError, "At most"):
            suggestions.parse(text)

    def test_a_repeated_id_is_refused(self):
        with self.assertRaisesRegex(suggestions.SuggestionError, "S1 is used more than once"):
            suggestions.parse("### S1: a\nx\n\n### S1: b\ny\n")

    def test_an_empty_body_is_refused(self):
        with self.assertRaisesRegex(suggestions.SuggestionError, "S1 has no body"):
            suggestions.parse("### S1: a\n\n### S2: b\ny\n")

    def test_an_over_long_body_is_refused(self):
        text = "### S1: a\n" + "x" * (suggestions.MAX_BODY + 1)
        with self.assertRaisesRegex(suggestions.SuggestionError, "longer than"):
            suggestions.parse(text)


class CommentTests(unittest.TestCase):
    def test_the_rendered_comment_says_it_is_not_must_fix_and_names_the_pr(self):
        body = suggestions.render(92, 96, suggestions.parse(MARKDOWN))
        self.assertIn("not must-fix", body)
        self.assertEqual(suggestions.pr_of([{"body": body}]), 96)
        self.assertIn("approve S1 on 92", body)

    def test_find_returns_the_suggestion_with_that_id(self):
        comments = comments_for(MARKDOWN)
        self.assertEqual(suggestions.find(comments, "S2").title, "Drop the extra query")
        self.assertIsNone(suggestions.find(comments, "S9"))

    def test_ordinary_comments_are_not_suggestions(self):
        self.assertIsNone(suggestions.pr_of([{"body": "### S1: looks like one but is not ours"}]))
        self.assertIsNone(suggestions.find([{"body": "### S1: x"}], "S1"))

    def test_a_decision_is_recorded_once_per_id(self):
        comments = comments_for(MARKDOWN)
        self.assertFalse(suggestions.decided(comments, "S1"))
        comments.append({"body": suggestions.decision_comment("S1", "approved in Discord by Alandis.")})
        self.assertTrue(suggestions.decided(comments, "S1"))
        self.assertFalse(suggestions.decided(comments, "S2"))


class DecisionCommandTests(unittest.TestCase):
    def test_approve_takes_an_id_and_an_issue_number(self):
        command = inbox.parse("approve S1 on 92")
        self.assertEqual((command.kind, command.number, command.text), ("suggestion_approve", 92, "S1"))

    def test_deny_keeps_the_reason(self):
        command = inbox.parse("deny s2 on 92: not now")
        self.assertEqual((command.kind, command.number, command.text), ("suggestion_deny", 92, "S2: not now"))

    def test_approve_with_a_note_or_deny_without_one_is_unclear(self):
        self.assertEqual(inbox.parse("approve S1 on 92: looks good").kind, "unclear")
        self.assertEqual(inbox.parse("deny S1 on 92").kind, "unclear")

    def test_the_old_approve_for_a_checkpoint_still_works(self):
        command = inbox.parse("approve 92")
        self.assertEqual((command.kind, command.number), ("approve", 92))


class ApplySuggestionTests(unittest.TestCase):
    def setUp(self):
        self.client = FakeClient(raw_item(92, stage="review", goat_status="merge-review", title="Cache locale",
                                          comments=comments_for(MARKDOWN)),
                                 raw_item(96, stage="", goat_status="", title="PR"))
        self.item = fb.GoatItem.from_github(self.client.get_item(92))

    def apply(self, kind, text, number=92):
        found = [(self.client, self.item, ME["id"])]
        return inbox.apply(inbox.Command(kind, number, text), found, [], SHARED, OWNER, NOW)

    def test_approve_makes_a_backlog_issue_and_leaves_the_pr_and_labels_alone(self):
        labels_before = list(self.client.items[92]["labels"])
        outcome = self.apply("suggestion_approve", "S1")
        new = self.client.created[-1]
        self.assertIn("backlog issue #{}".format(new), outcome.text)
        self.assertEqual(self.client.items[new]["labels"], [fb.stage_label(fb.DISCOVERY)])
        self.assertEqual(self.client.items[new]["assignees"], [])
        self.assertIn("Name the cache key", self.client.items[new]["title"])
        self.assertEqual(self.client.items[92]["labels"], labels_before)
        self.assertTrue(suggestions.decided(self.client.items[96]["comments"], "S1"))
        self.assertFalse(outcome.run_turn)

    def test_deny_notes_the_reason_on_the_issue_and_the_pr_and_creates_nothing(self):
        before = len(self.client.items)
        outcome = self.apply("suggestion_deny", "S2: already covered")
        self.assertEqual(len(self.client.items), before)
        self.assertIn("Denied S2", outcome.text)
        self.assertIn("already covered", self.client.items[96]["comments"][-1]["body"])

    def test_a_decided_suggestion_is_not_decided_twice(self):
        self.apply("suggestion_deny", "S2: no")
        outcome = self.apply("suggestion_approve", "S2")
        self.assertIn("already decided", outcome.text)

    def test_an_unknown_suggestion_changes_nothing(self):
        before = len(self.client.writes)
        outcome = self.apply("suggestion_approve", "S9")
        self.assertIn("no review suggestion S9", outcome.text)
        self.assertEqual(len(self.client.writes), before)

    def test_an_issue_without_suggestions_changes_nothing(self):
        plain = FakeClient(raw_item(7, stage="review", goat_status="merge-review"))
        item = fb.GoatItem.from_github(plain.get_item(7))
        outcome = inbox.apply(inbox.Command("suggestion_approve", 7, "S1"), [(plain, item, ME["id"])], [], SHARED,
                              OWNER, NOW)
        self.assertIn("no review suggestion S1", outcome.text)
        self.assertEqual(plain.writes, [])

    def test_a_github_failure_on_create_says_so(self):
        def boom(*args, **kwargs):
            raise GitHubError("network down")
        self.client.create_issue = boom
        outcome = self.apply("suggestion_approve", "S1")
        self.assertIn("could not create the backlog issue", outcome.text)


if __name__ == "__main__":
    unittest.main()
