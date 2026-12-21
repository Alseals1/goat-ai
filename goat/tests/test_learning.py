"""Learning observations from real coordinator review paths and read-only reports (offline)."""
import io
import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from goat import cli, coordinator, events, learning, review_result

AT = "2026-12-20T09:00:00Z"
NOW = datetime(2026, 12, 21, 9, tzinfo=timezone.utc)
HEAD = "a" * 40


def finding(summary="Missing regression tests", priority="P1"):
    return {"id": "F1", "summary": summary, "priority": priority,
            "file": "private-filename.py", "evidence": "private-evidence"}


class LearningTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, "event log?#.sqlite3")
        patch = mock.patch.object(events, "EVENTS_FILE", self.path)
        patch.start()
        self.addCleanup(patch.stop)

    def observe(self, issue=5, repo="Me/App", pr=12, head=HEAD, base="dev",
                action="return", findings=None, at=AT):
        if findings is None:
            findings = [finding()]
        with events.EventStore(self.path) as store:
            return learning.record(store, repo, issue, review_result.Expected(repo, pr, head, base),
                                   review_result.Judgement(action, "reason", findings), at)

    def report(self, **kwargs):
        return learning.report(self.path, now=NOW, **kwargs)

    def test_missing_database_does_not_create_any_file(self):
        self.assertEqual(self.report()["data_status"], "no database")
        self.assertFalse(os.path.exists(self.path))

    def test_existing_database_migrates_without_losing_events(self):
        db = sqlite3.connect(self.path)
        db.executescript(events.SCHEMA.split("CREATE TABLE IF NOT EXISTS review_observations")[0])
        db.execute("INSERT INTO events (dedupe, at, decision) VALUES (?, ?, ?)", ("one", AT, "start"))
        db.commit()
        db.close()
        self.assertEqual(self.report()["data_status"], "no observations table")
        self.observe()
        self.assertEqual(len(events.read_only_all(self.path)), 1)
        self.assertEqual(self.report()["reviewed_revisions"], 1)

    def test_repeated_revision_does_not_inflate_counts(self):
        self.assertTrue(self.observe())
        self.assertFalse(self.observe(at="2026-12-20T10:00:00Z"))
        self.assertFalse(self.observe(repo="me/app"))
        self.assertTrue(self.observe(head="b" * 40))
        self.assertTrue(self.observe(base="staging"))
        self.assertTrue(self.observe(pr=13))
        result = self.report()
        self.assertEqual(result["reviewed_revisions"], 4)
        self.assertEqual(result["reviewed_issues"], 1)
        self.assertIsNone(result["themes"][0]["recommendation"])

    def test_recurrence_across_issues_and_repos_with_filter(self):
        self.observe()
        self.observe(issue=6, pr=13, findings=[finding(), finding(priority="P2")])
        self.observe(repo="me/other")
        result = self.report()
        theme = result["themes"][0]
        self.assertEqual(theme["issues"], 3)
        self.assertEqual(theme["priority_issue_counts"], {"P1": 3, "P2": 1})
        self.assertIsNotNone(theme["recommendation"])
        self.assertEqual(len(theme["sources"]), 3)
        self.assertEqual(self.report(repo="ME/APP")["themes"][0]["issues"], 2)

    def test_window_excludes_old_and_future_observations(self):
        self.observe()
        self.observe(issue=6, at="2026-11-01T09:00:00Z")
        self.observe(issue=7, at="2026-12-22T09:00:00Z")
        self.assertEqual(self.report(days=7)["reviewed_issues"], 1)

    def test_empty_hold_excluded_and_clean_pass_included(self):
        self.assertFalse(self.observe(action="hold", findings=[]))
        self.assertTrue(self.observe(action="pass", findings=[]))
        result = self.report()
        self.assertEqual(result["reviewed_revisions"], 1)
        self.assertEqual(result["themes"], [])

    def test_p2_hold_with_findings_is_observed(self):
        self.observe(action="hold", findings=[finding(priority="P2")])
        self.assertEqual(self.report()["themes"][0]["priority_issue_counts"], {"P2": 1})

    def test_unknown_theme_never_proposes_and_no_raw_finding_text_persisted(self):
        for issue in (5, 6):
            self.observe(issue=issue, base="private-branch",
                         findings=[finding("private-summary")])
        text = Path(self.path).read_bytes()
        for raw in (b"private-summary", b"private-filename", b"private-evidence", b"private-branch"):
            self.assertNotIn(raw, text)
        theme = self.report()["themes"][0]
        self.assertEqual(theme["theme"], "unclassified")
        self.assertIsNone(theme["recommendation"])

    def test_multi_label_findings_and_duplicate_priority(self):
        result = learning.categories([finding("Missing tests for retry and authentication"),
                                      finding("Missing tests for retry and authentication")])
        self.assertEqual(result, [("reliability", "P1"), ("security", "P1"), ("testing", "P1")])

    def test_cli_json_is_read_only_and_works_without_project(self):
        self.observe()
        original = learning.report
        with mock.patch.object(cli, "project_env", side_effect=AssertionError("project_env")), \
                mock.patch.object(learning, "report", side_effect=lambda **kwargs: original(self.path, now=NOW, **kwargs)), \
                redirect_stdout(io.StringIO()) as out:
            self.assertEqual(cli.main(["learning", "--repo", "me/app", "--json"]), 0)
        result = json.loads(out.getvalue())
        self.assertEqual(result["version"], 1)
        self.assertEqual(result["reviewed_issues"], 1)

    def test_corrupt_database_fails_visible_not_empty(self):
        Path(self.path).write_bytes(b"not sqlite")
        with redirect_stderr(io.StringIO()) as out:
            self.assertNotEqual(cli.main(["learning"]), 0)
        self.assertIn("not a database", out.getvalue())

    def test_nonfatal_learning_write_error(self):
        item = mock.Mock(id="5", board_id="me/app")
        with mock.patch.object(events, "EventStore", side_effect=sqlite3.OperationalError("locked")), \
                mock.patch.object(coordinator, "log") as log:
            coordinator.record_review_observation(item, review_result.Expected("me/app", 12, HEAD, "dev"),
                                                  review_result.Judgement("pass", "ok", []))
        self.assertIn("Could not record a learning observation", log.call_args[0][0])


if __name__ == "__main__":
    unittest.main()
