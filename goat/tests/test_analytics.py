"""T17: the read-only analytics. Numbers come only from the event rows; unknown things are said to be unknown."""

import copy
import os
import shutil
import sys
import tempfile
import unittest

from goat import analytics, events, tui_model, tui_sources


def ev(repo, issue, at, role, decision, duration=None, sha=None):
    return {"repo": repo, "issue": issue, "at": at, "role": role, "provider": None, "duration_seconds": duration,
            "review_sha": sha, "decision": decision, "reason": None}


class SummaryTests(unittest.TestCase):
    def test_no_events_says_not_applicable_rather_than_zero(self):
        summary = analytics.summarize([])
        self.assertEqual((summary["issues"], summary["reviewed"]), (0, 0))
        self.assertIsNone(summary["first_pass_rate"])
        self.assertIsNone(summary["cycle_median_hours"])
        self.assertIn("n/a, no Codex handoffs yet", analytics.summary_lines(summary)[1])
        self.assertTrue(analytics.summary_lines(summary)[1].startswith("Codex first-pass rate"))

    def test_first_pass_rate_uses_the_first_issue_outcome_and_ignores_holds(self):
        rows = [
            ev("me/app", 1, "2026-12-18T09:00:00Z", "review", "pass"),
            ev("me/app", 2, "2026-12-18T09:00:00Z", "review", "return"),
            ev("me/app", 2, "2026-12-18T10:00:00Z", "review", "pass"),
            ev("me/app", 3, "2026-12-18T09:00:00Z", "review", "pr-hold", 12, "d" * 40),
        ]
        summary = analytics.summarize(rows)
        self.assertEqual(summary["reviewed"], 2)
        self.assertEqual(summary["first_pass_rate"], 50.0)

    def test_a_stack_whose_first_part_passes_and_second_part_returns_is_not_a_first_pass(self):
        # F28: PR 12 (part 1) passed and PR 13 (part 2) returned. Only the issue-level "return" counts for the stack.
        rows = [
            ev("me/app", 7, "2026-12-18T09:00:00Z", "review", "pr-pass", 40, "a" * 40),
            ev("me/app", 7, "2026-12-18T09:01:00Z", "review", "pr-return", 55, "b" * 40),
            ev("me/app", 7, "2026-12-18T09:01:30Z", "review", "return"),
        ]
        summary = analytics.summarize(rows)
        self.assertEqual(summary["reviewed"], 1)
        self.assertEqual(summary["first_pass_rate"], 0.0)

    def test_an_all_pass_stack_counts_once_as_a_first_pass(self):
        rows = [
            ev("me/app", 8, "2026-12-18T09:00:00Z", "review", "pr-pass", 40, "a" * 40),
            ev("me/app", 8, "2026-12-18T09:00:50Z", "review", "pr-pass", 42, "b" * 40),
            ev("me/app", 8, "2026-12-18T09:01:00Z", "review", "pass"),
        ]
        summary = analytics.summarize(rows)
        self.assertEqual(summary["reviewed"], 1)
        self.assertEqual(summary["first_pass_rate"], 100.0)

    def test_pr_level_rows_keep_their_durations_for_the_review_median(self):
        rows = [
            ev("me/app", 8, "2026-12-18T09:00:00Z", "review", "pr-pass", 40, "a" * 40),
            ev("me/app", 8, "2026-12-18T09:00:50Z", "review", "pr-return", 60, "b" * 40),
            ev("me/app", 8, "2026-12-18T09:01:00Z", "review", "return"),
        ]
        summary = analytics.summarize(rows)
        self.assertEqual(summary["review_median_seconds"], 50)
        self.assertEqual(summary["reviewed"], 1)

    def test_a_legacy_row_with_a_review_sha_is_not_an_issue_outcome(self):
        rows = [ev("me/app", 9, "2026-12-18T09:00:00Z", "review", "pass", 40, "a" * 40)]
        summary = analytics.summarize(rows)
        self.assertEqual(summary["reviewed"], 0)
        self.assertIsNone(summary["first_pass_rate"])

    def test_rounds_count_implement_starts_for_issues_that_started(self):
        rows = [
            ev("me/app", 1, "2026-12-18T09:00:00Z", "implement", "start"),
            ev("me/app", 2, "2026-12-18T09:00:00Z", "implement", "start"),
            ev("me/app", 2, "2026-12-18T10:00:00Z", "implement", "start"),
            ev("me/app", 3, "2026-12-18T09:00:00Z", "review", "hold", 5, "e" * 40),
        ]
        summary = analytics.summarize(rows)
        self.assertEqual(summary["rounds_average"], 1.5)
        self.assertEqual(summary["rounds_max"], 2)

    def test_cycle_time_is_first_event_to_merge_for_merged_issues_only(self):
        rows = [
            ev("me/app", 1, "2026-12-18T08:00:00Z", "implement", "start"),
            ev("me/app", 1, "2026-12-18T10:00:00Z", "autopilot", "merged"),
            ev("me/app", 2, "2026-12-18T08:00:00Z", "implement", "start"),
            ev("me/app", 2, "2026-12-18T12:00:00Z", "autopilot", "merged"),
            ev("me/app", 3, "2026-12-18T08:00:00Z", "implement", "start"),
        ]
        summary = analytics.summarize(rows)
        self.assertEqual(summary["merged"], 2)
        self.assertEqual(summary["open"], 1)
        self.assertEqual(summary["cycle_median_hours"], 3.0)

    def test_the_same_issue_number_in_two_repos_is_two_issues(self):
        rows = [
            ev("me/app", 5, "2026-12-18T08:00:00Z", "implement", "start"),
            ev("other/app", 5, "2026-12-18T08:00:00Z", "implement", "start"),
            ev("other/app", 5, "2026-12-18T09:00:00Z", "implement", "start"),
        ]
        self.assertEqual(analytics.summarize(rows)["issues"], 2)
        self.assertEqual(analytics.summarize(rows)["rounds_max"], 2)

    def test_a_repo_filter_counts_only_that_repo(self):
        rows = [ev("me/app", 1, "2026-12-18T08:00:00Z", "implement", "start"),
                ev("other/app", 2, "2026-12-18T08:00:00Z", "implement", "start")]
        self.assertEqual(analytics.summarize(rows, "other/app")["issues"], 1)
        self.assertEqual(analytics.summarize(rows, "other/app")["repo"], "other/app")
        self.assertEqual(analytics.summarize(rows)["repo"], "all repos")

    def test_cost_is_always_unknown_and_never_a_number(self):
        rows = [ev("me/app", 1, "2026-12-18T08:00:00Z", "review", "pass", 40, "a" * 40)]
        summary = analytics.summarize(rows)
        self.assertTrue(summary["cost"].startswith("unknown"))
        self.assertIn("Cost: unknown", analytics.summary_lines(summary)[-1])

    def test_the_input_is_not_changed(self):
        rows = [ev("me/app", 1, "2026-12-18T08:00:00Z", "review", "pass", 40, "a" * 40)]
        before = copy.deepcopy(rows)
        analytics.summarize(rows)
        analytics.summarize(rows, "me/app")
        self.assertEqual(rows, before)

    def test_the_module_does_no_io_and_talks_to_no_github(self):
        for name in ("sqlite3", "subprocess", "socket", "urllib", "goat.github", "goat.coordinator"):
            self.assertNotIn(name, analytics.__dict__, msg=name)
            self.assertNotIn(name, [v.__name__ for v in analytics.__dict__.values() if hasattr(v, "__name__")],
                             msg=name)
        with open(analytics.__file__, encoding="utf-8") as handle:
            source = handle.read()
        for forbidden in ("open(", "sqlite3", "subprocess", "os.", "import os"):
            self.assertNotIn(forbidden, source, msg=forbidden)


class ReadOnlyReaderTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="goat-analytics-")
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.path = os.path.join(self.dir, "events.sqlite3")

    def test_read_only_all_returns_every_event_oldest_first(self):
        with events.EventStore(self.path) as store:
            store.record(events.make_event("me/app", 2, "2026-12-18T10:00:00Z", decision="start"))
            store.record(events.make_event("me/app", 1, "2026-12-18T09:00:00Z", decision="start"))
        rows = events.read_only_all(path=self.path)
        self.assertEqual([r["issue"] for r in rows], [1, 2])

    def test_reading_never_creates_or_changes_the_store(self):
        self.assertEqual(events.read_only_all(path=self.path), [])
        self.assertFalse(os.path.exists(self.path))
        with events.EventStore(self.path) as store:
            store.record(events.make_event("me/app", 1, "2026-12-18T09:00:00Z", decision="start"))
        before = os.path.getmtime(self.path)
        events.read_only_all(path=self.path)
        self.assertEqual(os.path.getmtime(self.path), before)


class SummaryPanelTests(unittest.TestCase):
    def view(self):
        from datetime import datetime, timezone
        now = datetime(2026, 12, 18, 9, tzinfo=timezone.utc)
        return tui_model.build_view(tui_sources.demo_snapshot(now), now)

    def test_the_summary_panel_is_key_six_and_shows_the_metrics(self):
        view = self.view()
        ui, _ = tui_model.apply_key(tui_model.new_ui(), "6", view)
        self.assertEqual(tui_model.PANELS[ui["panel"]], "summary")
        texts = [r["text"] for r in tui_model.visible_rows(view, "summary", "", None)]
        self.assertTrue(any(t.startswith("Codex first-pass rate:") for t in texts))
        self.assertFalse(any(t.startswith("First-pass rate") for t in texts))
        self.assertTrue(any(t.startswith("Cycle time") for t in texts))
        self.assertTrue(any(t.startswith("Rounds per issue") for t in texts))
        self.assertTrue(any(t == "Cost: unknown: the event log records no cost" for t in texts))

    def test_f_cycles_the_repo_filter_and_wraps_back_to_all(self):
        view = self.view()
        ui = tui_model.new_ui()
        seen = []
        for _ in range(3):
            ui, _ = tui_model.apply_key(ui, "f", view)
            seen.append(ui["repo_filter"])
        self.assertEqual(seen, ["demo/app", "demo/other", None])

    def test_the_filter_changes_the_numbers_shown(self):
        view = self.view()
        everything = [r["text"] for r in tui_model.visible_rows(view, "summary", "", None)]
        other = [r["text"] for r in tui_model.visible_rows(view, "summary", "", "demo/other")]
        self.assertNotEqual(everything, other)
        self.assertTrue(other[0].startswith("Issues seen: 1"))

    def test_an_empty_snapshot_still_shows_the_summary_rows_with_not_applicable(self):
        from datetime import datetime, timezone
        now = datetime(2026, 12, 18, 9, tzinfo=timezone.utc)
        snap = tui_sources.demo_snapshot(now)
        snap["analytics_events"] = []
        view = tui_model.build_view(snap, now)
        rows = tui_model.visible_rows(view, "summary", "", None)
        self.assertEqual(len(rows), 6)
        self.assertIn("n/a", rows[3]["text"])

    def test_the_summary_panel_has_no_merge_action_and_no_write_key(self):
        view = self.view()
        for key in ("m", "M", "a"):
            ui, action = tui_model.apply_key(tui_model.new_ui(), key, view)
            self.assertIsNone(action)


if __name__ == "__main__":
    unittest.main()
