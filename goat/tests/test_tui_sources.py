"""T14: what the terminal view reads. Read-only; a failed board read keeps the last good rows, marked stale."""

import json
import os
import shutil
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from goat import tui_model, tui_sources
from goat.config import ConfigError

NOW = datetime(2026, 12, 18, 9, 0, tzinfo=timezone.utc)


class DemoTests(unittest.TestCase):
    def test_the_demo_is_labeled_and_reads_nothing(self):
        with mock.patch.object(tui_sources, "project_env", side_effect=AssertionError("read")), \
                mock.patch.object(tui_sources.events, "read_only_recent", side_effect=AssertionError("read")):
            snap = tui_sources.demo_snapshot(NOW)
        self.assertTrue(snap["demo"])
        self.assertTrue(all("DEMO" in row["name"] for row in snap["board"]["rows"]))
        view = tui_model.build_view(snap, NOW)
        self.assertTrue(view["header"][0].startswith("DEMO DATA"))

    def test_the_demo_shows_every_kind_of_state_the_view_handles(self):
        view = tui_model.build_view(tui_sources.demo_snapshot(NOW), NOW)
        self.assertTrue(view["panels"]["inbox"])
        self.assertTrue(any("unavailable" in row["text"] for row in view["panels"]["agents"]))
        self.assertTrue(view["panels"]["reviews"])
        self.assertTrue(view["panels"]["logs"])


class BoardTests(unittest.TestCase):
    def test_a_failed_read_keeps_the_last_rows_and_says_why(self):
        earlier = NOW - timedelta(minutes=9)
        kept_row = {"id": "1", "name": "Kept", "stage": "plan", "goat_status": "ready",
                    "next_step": "run /goat-plan 1", "pr_url": None}
        previous = {"rows": [kept_row], "fetched_at": earlier, "error": None}
        with mock.patch.object(tui_sources, "project_env", side_effect=ConfigError("no .env here")):
            board = tui_sources.live_board(NOW, previous)
        self.assertEqual(board["rows"], [kept_row])
        self.assertEqual(board["fetched_at"], earlier)
        self.assertEqual(board["error"], "no .env here")
        view = tui_model.build_view({"board": board, "providers": [], "agents": [], "reviews": [], "events": []}, NOW)
        self.assertTrue(view["board_stale"])

    def test_a_first_failed_read_has_no_rows_and_no_time(self):
        with mock.patch.object(tui_sources, "project_env", side_effect=ConfigError("missing")):
            board = tui_sources.live_board(NOW, None)
        self.assertEqual((board["rows"], board["fetched_at"], board["error"]), ([], None, "missing"))

    def test_a_good_read_is_stamped_with_its_time(self):
        with mock.patch.object(tui_sources, "project_env", return_value={}), \
                mock.patch.object(tui_sources, "load_board", return_value={"repo": "me/app"}), \
                mock.patch.object(tui_sources, "GitHubClient"), \
                mock.patch.object(tui_sources.views, "goat_items", return_value=[]):
            board = tui_sources.live_board(NOW, None)
        self.assertEqual((board["rows"], board["fetched_at"], board["error"]), ([], NOW, None))
        self.assertEqual(board["repo"], "me/app")


class StateTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="goat-tui-state-")
        self.addCleanup(shutil.rmtree, self.dir, True)

    def test_a_missing_or_broken_state_file_reads_as_empty(self):
        self.assertEqual(tui_sources.read_state(os.path.join(self.dir, "none.json")), {})
        broken = os.path.join(self.dir, "broken.json")
        with open(broken, "w") as f:
            f.write("{not json")
        self.assertEqual(tui_sources.read_state(broken), {})

    def test_the_state_file_is_only_read(self):
        path = os.path.join(self.dir, "state.json")
        with open(path, "w") as f:
            json.dump({"runs": [], "codexReviews": {}}, f)
        before = os.path.getmtime(path)
        tui_sources.read_state(path)
        self.assertEqual(os.path.getmtime(path), before)

    def test_agents_and_reviews_come_from_the_state(self):
        state = {"runs": [{"repoPath": "/x/app", "role": "implement", "item": "7", "model": "sonnet", "pid": 3,
                           "startedAt": "08:00", "log": "/l"}],
                 "codexReviews": {"me/app#5": {"12": {"head": "f" * 40, "base": "main", "reason": "ok", "findings": []}}}}
        agents = tui_sources.agents_from(state)
        self.assertEqual(agents[0]["repo"], "app")
        reviews = tui_sources.reviews_from(state)
        self.assertEqual((reviews[0]["issue"], reviews[0]["pr"], reviews[0]["reason"]), ("5", "12", "ok"))


class ProviderTests(unittest.TestCase):
    def test_a_missing_provider_is_unavailable_with_its_reason(self):
        with mock.patch.object(tui_sources.shutil, "which", return_value=None):
            rows = tui_sources.providers()
        codex = [row for row in rows if row["name"] == "codex"][0]
        self.assertEqual((codex["status"], codex["detail"]), ("unavailable", "codex is not on PATH"))

    def test_an_installed_provider_is_ok(self):
        with mock.patch.object(tui_sources.shutil, "which", return_value="/usr/bin/x"):
            self.assertTrue(all(row["status"] == "ok" for row in tui_sources.providers()))


class LiveSnapshotTests(unittest.TestCase):
    def test_a_machine_that_never_ran_the_coordinator_says_so(self):
        with mock.patch.object(tui_sources.health, "read", return_value=None), \
                mock.patch.object(tui_sources.pause, "read", return_value=None), \
                mock.patch.object(tui_sources, "read_state", return_value={}), \
                mock.patch.object(tui_sources, "live_board", return_value={"rows": [], "fetched_at": None,
                                                                          "error": "x"}), \
                mock.patch.object(tui_sources.events, "read_only_recent", return_value=[]), \
                mock.patch.object(tui_sources, "providers", return_value=[]):
            snap = tui_sources.live_snapshot(NOW, None)
        self.assertEqual(snap["heartbeat"]["state"], "never")
        self.assertIsNone(snap["paused"])
        self.assertFalse(snap["demo"])


if __name__ == "__main__":
    unittest.main()
