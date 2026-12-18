"""T13: the local event store. Deduplicated, redacted, GitHub-free, and the read-only reader never creates a file."""

import os
import shutil
import sqlite3
import tempfile
import unittest

from goat import events

SHA = "b" * 40
AT = "2026-12-18T09:00:00Z"


def event(**changes):
    base = dict(repo="me/app", issue=12, at=AT, role="review", provider="codex", duration_seconds=41.5,
                review_sha=SHA, decision="pass", reason="No problems found.")
    base.update(changes)
    return events.make_event(**base)


class MakeEventTests(unittest.TestCase):
    def test_only_the_listed_fields_are_kept(self):
        self.assertEqual(set(event()), set(events.FIELDS))

    def test_bad_values_are_refused(self):
        bad = [dict(issue=0), dict(issue=True), dict(issue="12"), dict(at="yesterday"), dict(review_sha="abc"),
               dict(duration_seconds=-1), dict(duration_seconds=True), dict(repo=""), dict(decision="x" * 81)]
        for changes in bad:
            with self.assertRaises(ValueError, msg=changes):
                event(**changes)

    def test_token_shaped_text_never_reaches_the_store(self):
        text = event(reason="Used ghp_" + "a" * 36 + " and OPENAI_API_KEY=sk-live-123 and Bearer abc.def").get("reason")
        self.assertNotIn("ghp_", text)
        self.assertNotIn("sk-live", text)
        self.assertNotIn("abc.def", text)
        self.assertIn("[redacted]", text)

    def test_reasons_are_one_line_and_at_most_200_characters(self):
        text = event(reason="line one\nline two " + "x" * 500)["reason"]
        self.assertNotIn("\n", text)
        self.assertLessEqual(len(text), events.MAX_REASON)


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="goat-events-")
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.path = os.path.join(self.dir, "nested", "events.sqlite3")

    def test_the_store_creates_its_folder_and_schema(self):
        with events.EventStore(self.path) as store:
            self.assertEqual(store.recent(), [])
        self.assertTrue(os.path.exists(self.path))

    def test_the_same_decision_is_stored_once(self):
        with events.EventStore(self.path) as store:
            self.assertTrue(store.record(event()))
            self.assertFalse(store.record(event()))
            self.assertEqual(len(store.recent()), 1)

    def test_a_different_decision_or_revision_is_a_new_event(self):
        with events.EventStore(self.path) as store:
            store.record(event())
            self.assertTrue(store.record(event(decision="return")))
            self.assertTrue(store.record(event(review_sha="c" * 40)))
            self.assertEqual(len(store.recent()), 3)

    def test_newest_first_and_filters_by_repo_and_issue(self):
        with events.EventStore(self.path) as store:
            store.record(event(at="2026-12-18T09:00:00Z", issue=1))
            store.record(event(at="2026-12-18T10:00:00Z", issue=2))
            store.record(event(at="2026-12-18T11:00:00Z", issue=2, repo="other/repo"))
            self.assertEqual([e["issue"] for e in store.recent()], [2, 2, 1])
            self.assertEqual([e["repo"] for e in store.recent(repo="other/repo")], ["other/repo"])
            self.assertEqual(len(store.recent(issue=2)), 2)
            self.assertEqual(len(store.recent(limit=1)), 1)

    def test_the_read_only_reader_returns_nothing_and_creates_no_file_when_there_is_no_store(self):
        self.assertEqual(events.read_only_recent(path=self.path), [])
        self.assertFalse(os.path.exists(self.path))

    def test_the_read_only_reader_reads_an_existing_store(self):
        with events.EventStore(self.path) as store:
            store.record(event())
        rows = events.read_only_recent(path=self.path)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["decision"], "pass")

    def test_a_file_that_is_not_a_store_is_no_events_rather_than_a_crash(self):
        bad = os.path.join(self.dir, "garbage.sqlite3")
        with open(bad, "w") as f:
            f.write("this is not a database\n" * 10)
        self.assertEqual(events.read_only_recent(path=bad), [])

    def test_an_empty_database_without_the_table_is_no_events(self):
        empty = os.path.join(self.dir, "empty.sqlite3")
        sqlite3.connect(empty).close()
        self.assertEqual(events.read_only_recent(path=empty), [])


if __name__ == "__main__":
    unittest.main()


class IsolationGuardTests(unittest.TestCase):
    """F22: no test may write the developer's event log or coordinator state under ~/.goat-ai."""

    def test_the_event_log_and_coordinator_state_are_temporary_during_tests(self):
        from goat import coordinator
        home = os.path.expanduser("~/.goat-ai")
        self.assertFalse(os.path.abspath(events.EVENTS_FILE).startswith(home), msg=events.EVENTS_FILE)
        self.assertFalse(os.path.abspath(coordinator.STATE_FILE).startswith(home), msg=coordinator.STATE_FILE)
