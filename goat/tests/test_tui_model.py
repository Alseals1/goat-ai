"""T14-T16: the terminal view, tested as data with no terminal: what each panel says, stale and missing data, narrow
screens, and the key handling (no merge key, pause and resume asked first)."""

import unittest
from datetime import datetime, timedelta, timezone

from goat import tui_model as model

NOW = datetime(2026, 12, 18, 9, 0, tzinfo=timezone.utc)
FRESH = {"rows": [], "fetched_at": NOW, "error": None}


def board_item(number, next_step, stage="implement", name="Make it faster", goat_status="ready", pr_url=None):
    return {"id": str(number), "name": name, "stage": stage, "goat_status": goat_status, "next_step": next_step,
            "pr_url": pr_url}


def snapshot(**changes):
    base = {
        "demo": False,
        "repo": "me/app",
        "heartbeat": {"state": "running", "text": "The coordinator is running (pid 1)."},
        "paused": None,
        "board": dict(FRESH, rows=[board_item(101, "run /goat-implement 101"),
                                   board_item(102, "waits for a person: merge review", stage="review",
                                              goat_status="merge-review",
                                              pr_url="https://github.com/me/app/pull/12")]),
        "agents": [],
        "reviews": [],
        "providers": [{"name": "claude", "status": "ok", "detail": ""},
                      {"name": "codex", "status": "ok", "detail": ""}],
        "events": [],
    }
    base.update(changes)
    return base


def view_of(snap=None, now=NOW):
    return model.build_view(snap if snap is not None else snapshot(), now)


class HeaderAndStaleTests(unittest.TestCase):
    def test_a_fresh_board_says_when_it_was_read(self):
        view = view_of()
        self.assertIn("Board read 0 s ago", view["header"])
        self.assertFalse(view["board_stale"])

    def test_an_old_board_is_marked_stale(self):
        old = dict(FRESH, fetched_at=NOW - timedelta(minutes=12))
        view = view_of(snapshot(board=old))
        self.assertTrue(view["board_stale"])
        self.assertIn("Board STALE: last read 12 min ago", view["header"])

    def test_a_failed_board_read_keeps_the_last_rows_and_says_why(self):
        failed = dict(snapshot()["board"], error="gh: not logged in", fetched_at=NOW - timedelta(minutes=7))
        view = view_of(snapshot(board=failed))
        self.assertTrue(view["board_stale"])
        self.assertTrue(any("Board unavailable: gh: not logged in" in line for line in view["header"]))
        self.assertEqual(len(view["panels"]["board"]), 2)

    def test_a_board_that_was_never_read_says_so(self):
        view = view_of(snapshot(board={"rows": [], "fetched_at": None, "error": None}))
        self.assertIn("Board: not read yet", view["header"])

    def test_the_demo_is_labeled_in_the_header(self):
        view = view_of(snapshot(demo=True))
        self.assertTrue(view["header"][0].startswith("DEMO DATA"))

    def test_a_pause_is_shown_in_the_header(self):
        view = view_of(snapshot(paused="Paused (since 08:00 UTC): no new agent starts."))
        self.assertIn("Paused (since 08:00 UTC): no new agent starts.", view["header"])


class PanelTests(unittest.TestCase):
    def test_an_unavailable_provider_is_shown_with_its_reason(self):
        snap = snapshot(providers=[{"name": "claude", "status": "ok", "detail": ""},
                                   {"name": "codex", "status": "unavailable", "detail": "codex is not on PATH"}])
        rows = view_of(snap)["panels"]["agents"]
        self.assertEqual(rows[0]["text"], "claude: ok")
        self.assertEqual(rows[1]["text"], "codex: unavailable (codex is not on PATH)")

    def test_the_exact_reason_a_pr_waits_is_on_the_board_row_and_in_the_inbox(self):
        view = view_of()
        board_text = view["panels"]["board"][1]["text"]
        self.assertIn("waits for a person: merge review", board_text)
        inbox = view["panels"]["inbox"]
        self.assertEqual([row["issue"] for row in inbox], ["102"])
        self.assertIn("Only a person can act on this", inbox[0]["detail"][-1])

    def test_the_detail_gives_the_pr_link(self):
        detail = view_of()["panels"]["board"][1]["detail"]
        self.assertIn("PR: https://github.com/me/app/pull/12", detail)

    def test_a_codex_review_says_which_pr_and_why(self):
        snap = snapshot(reviews=[{"issue": "102", "pr": 12, "head": "a" * 40,
                                  "status": "Codex passed; waits for the other parts", "reason": "Clean diff."}])
        row = view_of(snap)["panels"]["reviews"][0]
        self.assertIn("PR #12 at aaaaaaa", row["text"])
        self.assertIn("Why: Clean diff.", row["detail"])

    def test_agents_show_their_log_in_the_detail(self):
        snap = snapshot(agents=[{"repo": "/x/app", "role": "implement", "item": "101", "model": "sonnet",
                                 "pid": 7, "since": "08:55", "log": "/tmp/log"}])
        row = view_of(snap)["panels"]["agents"][-1]
        self.assertIn("Log: /tmp/log", row["detail"])

    def test_logs_show_the_decision_and_say_github_is_authoritative(self):
        event = {"repo": "me/app", "issue": 12, "at": "2026-12-18T08:00:00Z", "role": "review", "provider": "codex",
                 "duration_seconds": 40.0, "review_sha": "b" * 40, "decision": "pass", "reason": "Fine."}
        row = view_of(snapshot(events=[event]))["panels"]["logs"][0]
        self.assertIn("me/app#12 review codex pass 40s bbbbbbb - Fine.", row["text"])
        self.assertIn("GitHub is authoritative", row["detail"][-1])

    def test_missing_data_is_said_not_hidden(self):
        empty = snapshot(board={"rows": [], "fetched_at": NOW, "error": None}, agents=[], reviews=[], events=[])
        view = view_of(empty)
        self.assertEqual(view["empty"]["agents"], "No agents running.")
        self.assertEqual(view["panels"]["logs"], [])
        self.assertIn("No events recorded yet", view["empty"]["logs"])
        self.assertEqual(view["panels"]["board"], [])

    def test_a_failed_board_read_is_the_empty_message_of_the_board(self):
        view = view_of(snapshot(board={"rows": [], "fetched_at": None, "error": "no network"}))
        self.assertEqual(view["empty"]["board"], "Board unavailable.")


class RenderTests(unittest.TestCase):
    def test_a_narrow_screen_keeps_every_line_within_the_width(self):
        view = view_of()
        lines = model.render_lines(view, model.new_ui(), width=24, height=8)
        self.assertLessEqual(len(lines), 8)
        self.assertTrue(all(len(line) <= 24 for line in lines), msg=lines)

    def test_an_empty_view_renders_without_error(self):
        empty = view_of(snapshot(board={"rows": [], "fetched_at": None, "error": None}, agents=[], reviews=[],
                                 events=[]))
        for panel in model.PANELS:
            ui = dict(model.new_ui(), panel=model.PANELS.index(panel))
            self.assertTrue(model.render_lines(empty, ui, width=30))

    def test_the_cursor_row_is_marked(self):
        lines = model.render_lines(view_of(), model.new_ui(), width=120)
        self.assertTrue(any(line.startswith("> #101") for line in lines))

    def test_the_help_lists_the_keys_and_says_there_is_no_merge_key(self):
        ui, _ = model.apply_key(model.new_ui(), "?", view_of())
        text = "\n".join(model.render_lines(view_of(), ui, width=120))
        self.assertIn("j / k", text)
        self.assertIn("no merge key", text)


class KeyTests(unittest.TestCase):
    def press(self, ui, key, view=None):
        return model.apply_key(ui, key, view or view_of())

    def test_j_and_k_move_the_cursor_and_stop_at_the_ends(self):
        ui, _ = self.press(model.new_ui(), "k")
        self.assertEqual(ui["cursor"]["board"], 0)
        ui, _ = self.press(ui, "j")
        ui, _ = self.press(ui, "j")
        self.assertEqual(ui["cursor"]["board"], 1)

    def test_tab_and_number_keys_switch_panels(self):
        ui, _ = self.press(model.new_ui(), "\t")
        self.assertEqual(model.PANELS[ui["panel"]], "agents")
        ui, _ = self.press(ui, "4")
        self.assertEqual(model.PANELS[ui["panel"]], "inbox")

    def test_enter_opens_the_detail_and_q_goes_back_without_quitting(self):
        ui, _ = self.press(model.new_ui(), "\n")
        self.assertEqual(ui["mode"], "detail")
        ui, action = self.press(ui, "q")
        self.assertEqual((ui["mode"], action), ("browse", None))

    def test_enter_on_an_empty_panel_does_nothing(self):
        view = view_of(snapshot(agents=[], providers=[]))
        ui = dict(model.new_ui(), panel=1)
        ui, _ = self.press(ui, "\n", view)
        self.assertEqual(ui["mode"], "browse")

    def test_q_quits_from_the_browse_view(self):
        _, action = self.press(model.new_ui(), "q")
        self.assertEqual(action, "quit")

    def test_search_filters_every_row_and_escape_clears_it(self):
        ui, _ = self.press(model.new_ui(), "/")
        for ch in "merge":
            ui, _ = self.press(ui, ch)
        self.assertEqual(ui["query"], "merge")
        self.assertEqual([row["issue"] for row in model.visible_rows(view_of(), "board", "merge")], ["102"])
        ui, _ = self.press(ui, "\x1b")
        self.assertEqual((ui["mode"], ui["query"]), ("browse", ""))

    def test_search_backspace_edits_the_query(self):
        ui, _ = self.press(model.new_ui(), "/")
        ui, _ = self.press(ui, "a")
        ui, _ = self.press(ui, "b")
        ui, _ = self.press(ui, "KEY_BACKSPACE")
        self.assertEqual(ui["query"], "a")

    def test_p_asks_first_and_n_changes_nothing(self):
        ui, action = self.press(model.new_ui(), "p")
        self.assertEqual((ui["mode"], action), ("confirm", None))
        ui, action = self.press(ui, "n")
        self.assertEqual((ui["mode"], action), ("browse", None))
        self.assertIn("Cancelled", ui["message"])

    def test_p_then_y_asks_for_a_pause(self):
        ui, _ = self.press(model.new_ui(), "p")
        _, action = self.press(ui, "y")
        self.assertEqual(action, "pause")

    def test_r_then_y_asks_for_a_resume(self):
        ui, _ = self.press(model.new_ui(), "r")
        _, action = self.press(ui, "y")
        self.assertEqual(action, "resume")

    def test_there_is_no_merge_key(self):
        for key in ("m", "M", "a", "A", "g", "x"):
            ui, action = self.press(model.new_ui(), key)
            self.assertIsNone(action, msg=key)
            self.assertEqual(ui["mode"], "browse", msg=key)

    def test_capital_r_asks_before_any_re_review(self):
        ui, action = self.press(model.new_ui(), "R")
        self.assertIsNone(action)
        self.assertEqual(ui["mode"], "confirm")

    def test_keys_never_change_the_snapshot(self):
        view = view_of()
        before = repr(view)
        ui = model.new_ui()
        for key in ("j", "\t", "/", "x", "\x1b", "?", "q", "p", "n"):
            ui, _ = self.press(ui, key, view)
        self.assertEqual(repr(view), before)


if __name__ == "__main__":
    unittest.main()
