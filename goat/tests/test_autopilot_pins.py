"""T08 tests: review records, the exact-head merge, required checks, and the fresh-review rules for the autopilot. Runs
against FakeClient (same methods as goat.github.GitHubClient), so no test touches GitHub."""

import unittest
from unittest import mock

from goat import autopilot
from goat import board as fb
from goat.github import GitHubError
from goat.tests.fakes import FakeClient, raw_item
from goat.tests.test_autopilot import HEAD, NOW, SETTINGS, SHARED, items_of, merge_review_item, pr, record, status

STRICT = dict(SETTINGS, requireReviewRecord=True)

OTHER = "d" * 40


class RecordTests(unittest.TestCase):
    def comment(self, body, cid=1):
        return {"id": cid, "author": "me", "body": body}

    def test_a_record_round_trips(self):
        found = autopilot.parse_records([self.comment(autopilot.record_text(109, HEAD, "dev"))], "me")
        self.assertEqual(found, [{"pr": 109, "head": HEAD, "base": "dev"}])

    def test_malformed_records_count_as_none(self):
        bad = [
            '<!-- goat:review-record {"pr": 109, "head": "abc", "base": "dev"} -->',
            '<!-- goat:review-record {"pr": true, "head": "%s", "base": "dev"} -->' % HEAD,
            '<!-- goat:review-record {"pr": 109, "head": "%s", "base": ""} -->' % HEAD,
            '<!-- goat:review-record {"pr": 109, "head": "%s", "base": "dev", "x": 1} -->' % HEAD,
            '<!-- goat:review-record {not json} -->',
            'a record in prose <!-- goat:review-record {"pr": 109, "head": "%s", "base": "dev"} -->' % HEAD,
        ]
        self.assertEqual(autopilot.parse_records([self.comment(body) for body in bad], "me"), [])

    def test_the_newest_record_for_the_pr_wins(self):
        item = fb.GoatItem.from_github(raw_item(9, stage="review", goat_status="merge-review", comments=[
            self.comment(autopilot.record_text(109, OTHER, "dev"), 1),
            self.comment(autopilot.record_text(119, HEAD, "dev"), 2),
            self.comment(autopilot.record_text(109, HEAD, "dev"), 3)]))
        self.assertEqual(autopilot.latest_record(item, 109, "me")["head"], HEAD)
        self.assertIsNone(autopilot.latest_record(item, 999, "me"))


class RequiredChecksTests(unittest.TestCase):
    def run_check(self, **fields):
        return dict({"__typename": "CheckRun", "name": "test"}, **fields)

    def test_nothing_required_passes(self):
        self.assertEqual(autopilot.required_checks([], []), ("pass", []))

    def test_a_missing_required_check_is_missing(self):
        self.assertEqual(autopilot.required_checks([], ["test"]), ("missing", ["test"]))

    def test_a_required_check_must_succeed_not_just_finish(self):
        skipped = [self.run_check(status="COMPLETED", conclusion="SKIPPED")]
        self.assertEqual(autopilot.required_checks(skipped, ["test"]), ("fail", ["test"]))
        neutral = [self.run_check(status="COMPLETED", conclusion="NEUTRAL")]
        self.assertEqual(autopilot.required_checks(neutral, ["test"]), ("fail", ["test"]))

    def test_running_is_pending_and_success_passes(self):
        self.assertEqual(autopilot.required_checks([self.run_check(status="IN_PROGRESS")], ["test"]),
                         ("pending", ["test"]))
        self.assertEqual(autopilot.required_checks([self.run_check(status="COMPLETED", conclusion="SUCCESS")],
                                                   ["test"]), ("pass", []))

    def test_the_newest_run_decides(self):
        runs = [self.run_check(status="COMPLETED", conclusion="FAILURE"),
                self.run_check(status="COMPLETED", conclusion="SUCCESS")]
        self.assertEqual(autopilot.required_checks(runs, ["test"]), ("pass", []))

    def test_a_commit_status_context_is_read_by_its_state(self):
        context = {"context": "test", "state": "SUCCESS"}
        self.assertEqual(autopilot.required_checks([context], ["test"]), ("pass", []))
        self.assertEqual(autopilot.required_checks([dict(context, state="ERROR")], ["test"]), ("fail", ["test"]))

    def test_settings_refuse_a_bad_required_list(self):
        for bad in ("test", [""], [3]):
            config = {"repos": {"me/app": "~/app"}, "autopilot": {"repos": ["me/app"], "requiredChecks": bad}}
            with self.assertRaises(autopilot.SettingsError):
                autopilot.settings(config)
        found = autopilot.settings({"repos": {"me/app": "~/app"},
                                    "autopilot": {"repos": ["me/app"], "requiredChecks": ["test"]}})
        self.assertEqual(found["requiredChecks"], ["test"])


class FlagTests(unittest.TestCase):
    def config(self, autopilot=None, review=None):
        config = {"repos": {"me/app": "~/app"}, "autopilot": dict({"repos": ["me/app"]}, **(autopilot or {}))}
        if review is not None:
            config["review"] = review
        return config

    def test_legacy_default_is_off(self):
        self.assertFalse(autopilot.settings(self.config())["requireReviewRecord"])
        self.assertFalse(autopilot.settings({"repos": {}})["requireReviewRecord"])

    def test_opting_in_turns_it_on(self):
        self.assertTrue(autopilot.settings(self.config({"requireReviewRecord": True}))["requireReviewRecord"])

    def test_codex_forces_it_on_and_refuses_an_explicit_false(self):
        codex = {"provider": "codex"}
        named = {"requiredChecks": ["test"]}
        self.assertTrue(autopilot.settings(self.config(named, review=codex))["requireReviewRecord"])
        self.assertTrue(autopilot.settings(self.config(dict(named, requireReviewRecord=True), codex))[
            "requireReviewRecord"])
        with self.assertRaises(autopilot.SettingsError):
            autopilot.settings(self.config(dict(named, requireReviewRecord=False), codex))

    def test_a_non_boolean_flag_or_provider_is_refused(self):
        with self.assertRaises(autopilot.SettingsError):
            autopilot.settings(self.config({"requireReviewRecord": "yes"}))
        with self.assertRaises(autopilot.SettingsError):
            autopilot.settings(self.config(review={"provider": "gemini"}))


class LegacyMergeTests(unittest.TestCase):
    """With the flag off (the default), the merge works as it did before review records existed."""

    def client(self, *raws):
        client = FakeClient(*raws)
        client.default = "dev"
        return client

    def test_a_reviewed_pr_without_a_record_still_merges(self):
        client = self.client(raw_item(9, stage="review", goat_status="merge-review", pr_url="https://x/pull/109",
                                      comments=[]))
        client.open_prs = [pr(109, "goat/9-a")]
        client.pr_statuses[109] = status(109)
        autopilot.merge_ready(client, items_of(client), "me", NOW, SETTINGS, SHARED)
        self.assertEqual(client.merged, [(109, "squash")])
        self.assertEqual(client.merged_heads[109], HEAD)

    def test_a_new_head_merges_at_the_head_it_read_without_review(self):
        client = self.client(merge_review_item(9))
        client.open_prs = [pr(109, "goat/9-a")]
        client.pr_statuses[109] = status(109, head=OTHER)
        autopilot.merge_ready(client, items_of(client), "me", NOW, SETTINGS, SHARED)
        self.assertEqual(client.merged_heads[109], OTHER)
        self.assertNotIn(autopilot.REVIEW_AGAIN_MARKER, "".join(client.comment_bodies(9)))

    def test_a_retargeted_stack_part_merges_without_a_new_review(self):
        client = self.client(merge_review_item(9))
        client.open_prs = [pr(119, "goat/9-part-2", base="goat/9-part-1")]
        client.pr_statuses[119] = status(119)
        autopilot.merge_ready(client, items_of(client), "me", NOW, SETTINGS, SHARED)
        self.assertEqual(client.retargeted, [(119, "dev")])
        self.assertEqual(client.merged, [])
        self.assertIn("goat:merge-review", client.items[9]["labels"])
        self.assertNotIn(autopilot.REVIEW_AGAIN_MARKER, "".join(client.comment_bodies(9)))


class TrustTests(unittest.TestCase):
    """F11: only a record written by the owner's login counts."""

    def client(self, *raws):
        client = FakeClient(*raws)
        client.default = "dev"
        return client

    def test_a_record_from_another_commenter_is_ignored(self):
        forged = dict(record(109), author="someone-else", id=77)
        client = self.client(merge_review_item(9, comments=[forged]))
        # merge_review_item already has the owner's record; remove it, so only the forged one is left.
        client.items[9]["comments"] = [c for c in client.items[9]["comments"] if c.get("author") != "me" or
                                       "goat:review-record" not in c.get("body", "")] + [forged]
        client.open_prs = [pr(109, "goat/9-a")]
        client.pr_statuses[109] = status(109)
        autopilot.merge_ready(client, items_of(client), "me", NOW, STRICT, SHARED)
        self.assertEqual(client.merged, [])
        self.assertIn("no review record from me", client.comment_bodies(9)[-1])

    def test_the_owners_record_counts_even_when_a_stranger_posts_a_later_one(self):
        stranger = dict(record(109, head=OTHER), author="someone-else", id=88)
        client = self.client(merge_review_item(9, comments=[stranger]))
        client.open_prs = [pr(109, "goat/9-a")]
        client.pr_statuses[109] = status(109)
        autopilot.merge_ready(client, items_of(client), "me", NOW, STRICT, SHARED)
        self.assertEqual(client.merged, [(109, "squash")])


class MergeTests(unittest.TestCase):
    def client(self, *raws):
        client = FakeClient(*raws)
        client.default = "dev"
        return client

    def ready(self, client, number=9, pr_number=109, **kwargs):
        client.open_prs.append(pr(pr_number, "goat/{}-x".format(number)))
        client.pr_statuses[pr_number] = dict(status(pr_number, **kwargs), updated_at="2026-11-12T11:50:00Z")

    def merge(self, client, settings=STRICT, dry_run=False):
        items = items_of(client)
        return autopilot.merge_ready(client, items, "me", NOW, settings, SHARED, dry_run=dry_run)

    def test_the_merge_names_the_reviewed_head(self):
        client = self.client(merge_review_item(9))
        self.ready(client)
        self.merge(client)
        self.assertEqual(client.merged, [(109, "squash")])
        self.assertEqual(client.merged_heads[109], HEAD)

    def test_no_record_holds_and_nothing_merges(self):
        client = self.client(raw_item(9, stage="review", goat_status="merge-review", pr_url="https://x/pull/109",
                                      comments=[]))
        self.ready(client)
        self.merge(client)
        self.assertEqual(client.merged, [])
        self.assertIn(autopilot.HOLD_MARKER, client.comment_bodies(9)[-1])
        self.assertIn("no review record", client.comment_bodies(9)[-1])

    def test_a_new_head_after_review_goes_back_to_review_and_does_not_merge(self):
        client = self.client(merge_review_item(9))
        self.ready(client, head=OTHER)
        lines = self.merge(client)
        self.assertEqual(client.merged, [])
        self.assertIn(autopilot.REVIEW_AGAIN_MARKER, client.comment_bodies(9)[-1])
        self.assertIn("head", lines[0])
        self.assertIn("stage:review", client.items[9]["labels"])
        self.assertIn("goat:ready", client.items[9]["labels"])
        self.assertNotIn("goat:merge-review", client.items[9]["labels"])

    def test_a_base_change_after_review_goes_back_to_review(self):
        client = self.client(merge_review_item(9))
        self.ready(client, base="feature/other")
        self.merge(client)
        self.assertEqual(client.merged, [])
        self.assertIn("base", client.comment_bodies(9)[-1])
        self.assertIn("goat:ready", client.items[9]["labels"])

    def test_a_head_that_moves_during_the_merge_is_refused_and_held(self):
        client = self.client(merge_review_item(9))
        self.ready(client)
        real = client.merge_pr

        def moved(number, method, head_sha):
            client.pr_statuses[number]["head_sha"] = OTHER  # a push lands between the read and the merge
            return real(number, method, head_sha)

        with mock.patch.object(client, "merge_pr", side_effect=moved):
            self.merge(client)
        self.assertEqual(client.merged, [])
        self.assertIn(autopilot.HOLD_MARKER, client.comment_bodies(9)[-1])
        self.assertIn("changed", client.comment_bodies(9)[-1])

    def test_dry_run_writes_nothing_for_a_stale_review(self):
        client = self.client(merge_review_item(9))
        self.ready(client, head=OTHER)
        before = len(client.writes)
        lines = self.merge(client, dry_run=True)
        self.assertEqual(len(client.writes), before)
        self.assertIn("changed after its review", lines[0])

    def test_a_missing_required_check_waits_then_holds(self):
        settings = dict(STRICT, requiredChecks=["test"])
        client = self.client(merge_review_item(9))
        self.ready(client, checks=[{"__typename": "CheckRun", "name": "lint", "status": "COMPLETED",
                                    "conclusion": "SUCCESS"}])
        lines = self.merge(client, settings)
        self.assertEqual(client.merged, [])
        self.assertIn("waits", lines[0])
        client.pr_statuses[109]["updated_at"] = "2026-11-12T11:00:00Z"
        self.merge(client, settings)
        self.assertIn(autopilot.HOLD_MARKER, client.comment_bodies(9)[-1])
        self.assertIn("never ran", client.comment_bodies(9)[-1])

    def test_a_failing_required_check_sends_back_to_implement(self):
        settings = dict(STRICT, requiredChecks=["test"])
        client = self.client(merge_review_item(9))
        self.ready(client, checks=[{"__typename": "CheckRun", "name": "test", "status": "COMPLETED",
                                    "conclusion": "FAILURE"}])
        self.merge(client, settings)
        self.assertEqual(client.merged, [])
        self.assertIn("has failing checks: test", client.comment_bodies(9)[-1])
        self.assertIn("stage:implement", client.items[9]["labels"])

    def test_a_passing_required_check_lets_the_merge_go(self):
        settings = dict(STRICT, requiredChecks=["test"])
        client = self.client(merge_review_item(9))
        self.ready(client)
        self.merge(client, settings)
        self.assertEqual(client.merged, [(109, "squash")])

    def test_the_main_branch_is_still_never_merged_into(self):
        client = self.client(merge_review_item(9))
        client.default = "main"
        client.open_prs = [pr(109, "goat/9-a", base="main")]
        client.pr_statuses[109] = status(109, base="main")
        self.merge(client)
        self.assertEqual(client.merged, [])
        self.assertIn("never merges into `main`", client.comment_bodies(9)[-1])


if __name__ == "__main__":
    unittest.main()
