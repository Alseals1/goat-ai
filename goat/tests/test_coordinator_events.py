"""F24: the start, stall and merge decisions reach the event log through the coordinator's own call sites. Cycle time
(T17) depends on these rows, so each call site is driven for real, with only the GitHub, worktree and agent calls stubbed.
Every test writes to a temporary event log (F22)."""

import os
import shutil
import tempfile
import unittest
from datetime import datetime, timezone
from unittest import mock

from goat import autopilot, board as fb, coordinator, events, team
from goat.choose import attempt_key
from goat.github import GitHubError
from goat.tests.fakes import FakeClient, raw_item

NOW = datetime(2026, 12, 18, 9, 0, tzinfo=timezone.utc)
PATH = "/work/app"
ME = "me"


class Dirs(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="goat-coord-events-")
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.events_path = os.path.join(self.dir, "events.sqlite3")
        patch = mock.patch.object(events, "EVENTS_FILE", self.events_path)
        patch.start()
        self.addCleanup(patch.stop)
        log_patch = mock.patch.object(coordinator, "log")
        log_patch.start()
        self.addCleanup(log_patch.stop)

    def stored(self):
        return events.read_only_recent(path=self.events_path)


class StartEventTests(Dirs):
    def launch(self, **changes):
        base = {"role": "implement", "label": "5", "model": "sonnet", "repoPath": PATH, "ref": "goat/5-thing",
                "attemptKey": "key-5", "item": "5", "repo": "me/app"}
        base.update(changes)
        return base

    def run_record(self, launch):
        return {"item": launch["item"], "label": launch["label"], "role": launch["role"], "model": launch["model"],
                "pid": 4242, "startedAt": "2026-12-18T09:00:00Z", "log": "/tmp/x.log", "repoPath": PATH,
                "repo": launch["repo"], "url": "", "worktree": PATH}

    def start(self, launch, state=None, dry_run=False):
        state = state if state is not None else {"runs": [], "attempts": {}}
        with mock.patch.object(coordinator, "prepare_worktree", return_value=PATH), \
                mock.patch.object(coordinator, "start_agent", side_effect=lambda l, p: self.run_record(l)):
            coordinator.start_launches([launch], {PATH: {}}, state, dry_run)
        return state

    def test_a_started_agent_is_recorded_as_a_start_for_its_repo_and_issue(self):
        state = self.start(self.launch())
        self.assertEqual(len(state["runs"]), 1)
        row = self.stored()[0]
        self.assertEqual((row["repo"], row["issue"], row["decision"], row["role"]),
                         ("me/app", 5, "start", "implement"))

    def test_a_dry_run_starts_nothing_and_records_nothing(self):
        with mock.patch.object(coordinator, "main_checkout", return_value=PATH):
            state = self.start(self.launch(), dry_run=True)
        self.assertEqual(state["runs"], [])
        self.assertEqual(self.stored(), [])

    def test_a_worktree_that_cannot_be_made_is_not_a_start(self):
        from goat import worktrees
        state = {"runs": [], "attempts": {}}
        with mock.patch.object(coordinator, "prepare_worktree", side_effect=worktrees.WorktreeError("no branch")), \
                mock.patch.object(coordinator, "start_agent", side_effect=AssertionError("started")):
            coordinator.start_launches([self.launch()], {PATH: {}}, state, False)
        self.assertEqual(self.stored(), [])

    def test_a_retro_run_with_no_issue_number_is_not_recorded(self):
        self.start(self.launch(role="retro", item="retro-me-app", repo="me/app", label="retro"))
        self.assertEqual(self.stored(), [])


class StallEventTests(Dirs):
    def setUp(self):
        super().setUp()
        self.item = fb.GoatItem.from_github(raw_item(5, stage="implement", goat_status="ready", assignees=("me",)))
        self.client = FakeClient(raw_item(5, stage="implement", goat_status="ready", assignees=("me",)),
                                 user={"id": ME, "name": ME})
        self.config = {"coordinator": {"notifications": False}}

    def escalate(self, attempts, dry_run=False):
        with mock.patch.object(coordinator, "load_shared", return_value={}), \
                mock.patch.object(team, "owner", return_value={"name": "me"}), \
                mock.patch.object(coordinator, "say"):
            coordinator.escalate_stalled([(PATH, self.item)], ME, [(PATH, {}, self.client, {}, [])], set(),
                                         attempts, NOW, self.config, dry_run)

    def test_a_stalled_issue_is_recorded_with_its_role_and_repo(self):
        self.escalate({attempt_key(self.item): coordinator.MAX_ATTEMPTS})
        self.assertIn("goat:stalled", self.client.items[5]["labels"])
        row = self.stored()[0]
        self.assertEqual((row["repo"], row["issue"], row["decision"], row["role"]),
                         ("me/app", 5, "stalled", "implement"))

    def test_an_issue_below_the_attempt_limit_is_not_recorded(self):
        self.escalate({attempt_key(self.item): coordinator.MAX_ATTEMPTS - 1})
        self.assertEqual(self.stored(), [])
        self.assertNotIn("goat:stalled", self.client.items[5]["labels"])

    def test_a_dry_run_marks_nothing_and_records_nothing(self):
        self.escalate({attempt_key(self.item): coordinator.MAX_ATTEMPTS}, dry_run=True)
        self.assertEqual(self.stored(), [])

    def test_a_label_that_cannot_be_set_records_no_stall(self):
        with mock.patch.object(self.client, "set_labels", side_effect=GitHubError("no such label")):
            self.escalate({attempt_key(self.item): coordinator.MAX_ATTEMPTS})
        self.assertEqual(self.stored(), [])


class MergeEventTests(Dirs):
    """The autopilot's merge callback is the only place a merge is known. run_autopilot is driven with the autopilot's
    gate and merge calls stubbed: merge_ready calls the callback the way a real merge does."""

    def setUp(self):
        super().setUp()
        self.client = FakeClient(raw_item(5, stage="review", goat_status="merge-review", assignees=("me",)),
                                 user={"id": ME, "name": ME})
        self.items = [fb.GoatItem.from_github(self.client.get_item(5))]

    def run_with_merge(self, merges):
        def merge_ready(client, items, user_id, now, settings, shared, dry_run, on_merged, on_red):
            for item, pr in merges:
                on_merged(item, pr)
            return []

        boards = [(PATH, {}, self.client, {"repo": "me/app"}, self.items)]
        config = {"repos": {"me/app": PATH}, "coordinator": {}}
        with mock.patch.object(coordinator, "autopilot_paths", return_value={PATH: "me/app"}), \
                mock.patch.object(coordinator, "load_shared", return_value={}), \
                mock.patch.object(coordinator, "pilot_settings", return_value={}), \
                mock.patch.object(team, "owner", return_value={"name": "me"}), \
                mock.patch.object(coordinator, "say"), \
                mock.patch.object(autopilot, "approve_gates", return_value=[]), \
                mock.patch.object(autopilot, "merge_ready", side_effect=merge_ready):
            coordinator.run_autopilot(config, {"runs": [], "attempts": {}}, boards, ME, NOW, False, None)

    def test_a_merge_is_recorded_for_its_repo_and_issue(self):
        self.run_with_merge([(self.items[0], {"number": 12, "url": "https://github.com/me/app/pull/12"})])
        row = self.stored()[0]
        self.assertEqual((row["repo"], row["issue"], row["decision"], row["role"]),
                         ("me/app", 5, "merged", "autopilot"))
        self.assertEqual(row["reason"], "Autopilot merged PR #12.")

    def test_no_merge_means_no_merged_row(self):
        self.run_with_merge([])
        self.assertEqual(self.stored(), [])

    def test_each_merge_is_its_own_row(self):
        self.run_with_merge([(self.items[0], {"number": 12, "url": "u12"}),
                             (self.items[0], {"number": 13, "url": "u13"})])
        self.assertEqual(sorted(r["reason"] for r in self.stored()),
                         ["Autopilot merged PR #12.", "Autopilot merged PR #13."])


if __name__ == "__main__":
    unittest.main()
