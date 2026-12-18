"""F13: with review.provider codex, an autopilot repo must name a CI check, and the autopilot merges only on that check's
success. Covers the startup error, and merge outcomes for a missing, skipped, inconclusive, pending and green check.
FakeClient stands in for GitHub."""

import unittest

from goat import autopilot
from goat.tests.fakes import FakeClient, raw_item
from goat.tests.test_autopilot import NOW, SHARED, items_of, merge_review_item, pr, status

CODEX_CONFIG = {"repos": {"me/app": "~/app"}, "review": {"provider": "codex"}}


def config(required=None, provider=True, repos=("me/app",)):
    section = {"repos": list(repos)}
    if required is not None:
        section["requiredChecks"] = required
    found = dict(CODEX_CONFIG) if provider else {"repos": {"me/app": "~/app"}}
    found["autopilot"] = section
    return found


def check(name="test", **fields):
    """A check run as statusCheckRollup lists it."""
    return dict({"__typename": "CheckRun", "name": name, "status": "COMPLETED", "conclusion": "SUCCESS"}, **fields)


class StartupTests(unittest.TestCase):
    def test_codex_without_a_named_check_is_a_startup_error(self):
        for section_required in (None, []):
            with self.assertRaises(autopilot.SettingsError) as raised:
                autopilot.settings(config(section_required))
            self.assertIn("requiredChecks must name at least one CI check", str(raised.exception))

    def test_codex_with_a_named_check_starts(self):
        self.assertEqual(autopilot.settings(config(["test"]))["requiredChecks"], ["test"])

    def test_codex_with_no_autopilot_repos_needs_nothing(self):
        self.assertEqual(autopilot.settings(config(None, repos=()))["repos"], [])

    def test_legacy_review_needs_no_named_check(self):
        self.assertEqual(autopilot.settings(config(None, provider=False))["requiredChecks"], [])


class MergeOutcomeTests(unittest.TestCase):
    def client(self, checks, ci=("pass", "run-url")):
        client = FakeClient(merge_review_item(9))
        client.default = "dev"
        client.ci = ci
        client.open_prs = [pr(109, "goat/9-a")]
        client.pr_statuses[109] = dict(status(109, checks=checks), updated_at="2026-11-12T11:50:00Z")
        return client

    def merge(self, client, required=("test",), now=NOW):
        settings = dict(autopilot.settings(config(list(required))))
        return autopilot.merge_ready(client, items_of(client), "me", now, settings, SHARED)

    def test_green_merges(self):
        client = self.client([check()])
        self.merge(client)
        self.assertEqual(client.merged, [(109, "squash")])

    def test_a_missing_check_never_merges_even_with_no_ci_on_the_branch(self):
        client = self.client([], ci=("none", None))
        lines = self.merge(client)
        self.assertEqual(client.merged, [])
        self.assertIn("required check(s) test", lines[0])

    def test_a_missing_check_holds_after_thirty_minutes(self):
        client = self.client([], ci=("none", None))
        client.pr_statuses[109]["updated_at"] = "2026-11-12T11:00:00Z"
        self.merge(client)
        self.assertEqual(client.merged, [])
        self.assertIn(autopilot.HOLD_MARKER, client.comment_bodies(9)[-1])
        self.assertIn("never ran", client.comment_bodies(9)[-1])

    def test_a_skipped_check_never_merges(self):
        client = self.client([check(conclusion="SKIPPED")])
        self.merge(client)
        self.assertEqual(client.merged, [])
        self.assertIn("failing required checks: test", client.comment_bodies(9)[-1])

    def test_inconclusive_conclusions_never_merge(self):
        for conclusion in ("CANCELLED", "TIMED_OUT", "ACTION_REQUIRED", "STALE", "NEUTRAL", ""):
            client = self.client([check(conclusion=conclusion)])
            self.merge(client)
            self.assertEqual(client.merged, [], conclusion)

    def test_a_pending_check_waits(self):
        client = self.client([check(status="IN_PROGRESS", conclusion=None)])
        lines = self.merge(client)
        self.assertEqual(client.merged, [])
        self.assertIn("required check(s) test on PR #109 not finished", lines[0])

    def test_a_pending_commit_status_waits_and_a_failed_one_sends_back(self):
        client = self.client([{"context": "test", "state": "PENDING"}])
        self.merge(client)
        self.assertEqual(client.merged, [])
        client = self.client([{"context": "test", "state": "FAILURE"}])
        self.merge(client)
        self.assertEqual(client.merged, [])
        self.assertIn("stage:implement", client.items[9]["labels"])

    def test_a_green_commit_status_merges(self):
        client = self.client([{"context": "test", "state": "SUCCESS"}])
        self.merge(client)
        self.assertEqual(client.merged, [(109, "squash")])

    def test_a_check_with_another_name_does_not_satisfy_the_required_one(self):
        client = self.client([check(name="lint")], ci=("none", None))
        self.merge(client)
        self.assertEqual(client.merged, [])


if __name__ == "__main__":
    unittest.main()
