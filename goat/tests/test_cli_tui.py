"""T14-T15: the `tui` command: --once and --demo print the view, the terminal is required otherwise, and pause and
resume run the coordinator's own handlers."""

import argparse
import contextlib
import io
import unittest
from unittest import mock

from goat import cli, tui, tui_model, tui_sources
from goat.config import ConfigError


def run_cli(argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            code = cli.main(argv)
        except SystemExit as error:
            code = error.code
    return code, out.getvalue(), err.getvalue()


class TuiCommandTests(unittest.TestCase):
    def test_once_and_demo_print_the_labeled_view_and_exit_zero(self):
        code, out, _ = run_cli(["tui", "--once", "--demo"])
        self.assertEqual(code, 0)
        self.assertTrue(out.startswith("DEMO DATA"))
        self.assertIn("[1:Board]", out)

    def test_once_without_a_project_says_the_board_is_unavailable_and_does_not_crash(self):
        with mock.patch.object(tui_sources, "project_env", side_effect=ConfigError("no project here")):
            code, out, _ = run_cli(["tui", "--once"])
        self.assertEqual(code, 0)
        self.assertIn("Board unavailable: no project here", out)

    def test_the_interactive_view_needs_a_terminal(self):
        with mock.patch.object(tui, "run", side_effect=AssertionError("ran without a terminal")):
            code, _, err = run_cli(["tui", "--demo"])
        self.assertEqual(code, 2)
        self.assertIn("--once", err)

    def test_refresh_and_width_must_be_whole_numbers(self):
        for argv in (["tui", "--refresh", "0"], ["tui", "--width", "wide"]):
            code, _, err = run_cli(argv)
            self.assertEqual(code, 2, msg=argv)

    def test_the_command_is_in_the_parser_as_a_people_only_command(self):
        self.assertIn("tui", cli.build_parser()._subparsers._group_actions[0].choices)


class RunActionTests(unittest.TestCase):
    def test_pause_runs_the_coordinator_handler_and_returns_its_first_line(self):
        def fake_pause(args):
            self.assertFalse(args.stop)
            print("Paused. The coordinator starts no new work.")
            print("second line")
        from goat import coordinator
        with mock.patch.object(coordinator, "command_pause", side_effect=fake_pause):
            self.assertEqual(tui.run_action("pause"), "Paused. The coordinator starts no new work.")

    def test_resume_runs_the_coordinator_handler(self):
        from goat import coordinator
        with mock.patch.object(coordinator, "command_resume", return_value=None) as resume:
            self.assertEqual(tui.run_action("resume"), "Done.")
        resume.assert_called_once()

    def test_a_refusal_from_the_handler_is_shown_not_raised(self):
        from goat import coordinator
        with mock.patch.object(coordinator, "command_pause", side_effect=SystemExit("Agents may not pause.")):
            self.assertEqual(tui.run_action("pause"), "Agents may not pause.")

    def test_the_view_has_no_merge_action_to_run(self):
        self.assertFalse(hasattr(tui, "merge"))
        self.assertNotIn("merge", tui.run_action.__code__.co_names)


class ArgumentTests(unittest.TestCase):
    def test_default_refresh_matches_the_module(self):
        args = cli.build_parser().parse_args(["tui"])
        self.assertEqual(args.refresh, tui_model.REFRESH_SECONDS)
        self.assertFalse(args.demo or args.once)


if __name__ == "__main__":
    unittest.main()
