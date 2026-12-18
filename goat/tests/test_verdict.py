"""T11: the structured test verdict. Only a valid result for exactly this head commit with exit 0 is a success. Anything
else, including a successful command with a missing, malformed or foreign result, is a failure with a reason."""

import contextlib
import io
import json
import os
import shutil
import tempfile
import unittest
from datetime import datetime, timezone

from goat import verdict

HEAD = "a" * 40
NOW = datetime(2026, 12, 18, 9, 0, tzinfo=timezone.utc)


def doc(**changes):
    base = {"schema": 1, "head_sha": HEAD, "command": "python3 -m unittest", "exit_code": 0,
            "ran_at": "2026-12-18T09:00:00Z"}
    base.update(changes)
    return json.dumps(base)


class WriteTests(unittest.TestCase):
    def test_the_job_writes_a_result_the_reporter_accepts(self):
        text = verdict.write_result(HEAD, "python3 -m unittest", 0, now=NOW)
        self.assertEqual(verdict.judge(text, HEAD), ("success", "Tests passed on aaaaaaa."))

    def test_bad_inputs_are_refused_at_write_time(self):
        for head, command, code in ((HEAD.upper(), "t", 0), ("abc", "t", 0), (HEAD, "", 0), (HEAD, "x" * 301, 0),
                                    (HEAD, "t", True), (HEAD, "t", 256), (HEAD, "t", -1), (HEAD, "t", "0")):
            with self.assertRaises(ValueError, msg=repr((head, command, code))):
                verdict.write_result(head, command, code)


class JudgeTests(unittest.TestCase):
    def test_a_green_result_for_this_head_is_a_success(self):
        self.assertEqual(verdict.judge(doc(), HEAD)[0], "success")

    def test_a_failing_command_is_a_failure_with_its_exit_code(self):
        state, description = verdict.judge(doc(exit_code=1), HEAD)
        self.assertEqual(state, "failure")
        self.assertIn("exit 1", description)

    def test_no_result_is_a_failure(self):
        state, description = verdict.judge(None, HEAD)
        self.assertEqual(state, "failure")
        self.assertIn("No structured test result", description)

    def test_malformed_or_foreign_results_never_count(self):
        cases = [
            "not json",
            "[]",
            json.dumps({"schema": 1}),                                     # missing fields
            doc(extra=True),                                               # unknown field
            doc(schema=2),
            doc(schema=True),
            doc(head_sha="b" * 40),                                        # another commit
            doc(head_sha="A" * 40),
            doc(command=""),
            doc(command=3),
            doc(exit_code=True),
            doc(exit_code="0"),
            doc(exit_code=300),
        ]
        for text in cases:
            self.assertEqual(verdict.judge(text, HEAD)[0], "failure", text)

    def test_a_successful_command_with_a_missing_result_is_still_a_failure(self):
        self.assertEqual(verdict.judge("", HEAD)[0], "failure")

    def test_the_description_is_one_clean_line(self):
        description = verdict.describe("Tests\nfailed\x00 badly " + "x" * 300)
        self.assertNotIn("\n", description)
        self.assertNotIn("\x00", description)
        self.assertLessEqual(len(description), verdict.MAX_DESCRIPTION)


class CliTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="goat-verdict-")
        self.addCleanup(shutil.rmtree, self.dir, True)

    def test_write_then_report_round_trip_writes_the_github_output(self):
        result = os.path.join(self.dir, "result.json")
        output = os.path.join(self.dir, "github-output")
        self.assertEqual(verdict.main(["write", "--head", HEAD, "--command", "make test", "--exit-code", "0",
                                       "--out", result]), 0)
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(verdict.main(["report", "--head", HEAD, "--file", result, "--run-conclusion", "success",
                                             "--github-output", output]), 0)
        with open(output) as f:
            self.assertEqual(f.read(), "state=success\ndescription=Tests passed on aaaaaaa.\n")

    def test_report_with_no_file_is_a_failure_not_a_crash(self):
        output = os.path.join(self.dir, "github-output")
        with contextlib.redirect_stdout(io.StringIO()):
            verdict.main(["report", "--head", HEAD, "--file", os.path.join(self.dir, "missing.json"),
                          "--run-conclusion", "success", "--github-output", output])
        with open(output) as f:
            self.assertTrue(f.read().startswith("state=failure\n"))

    def test_write_refuses_bad_input_with_exit_2(self):
        self.assertEqual(verdict.main(["write", "--head", "nope", "--command", "t", "--exit-code", "0",
                                       "--out", os.path.join(self.dir, "x.json")]), 2)


class RunConclusionTests(unittest.TestCase):
    """F16: the reporter trusts the artifact only when the test run itself succeeded. A file from a run that failed,
    was cancelled or was skipped says nothing about the code, even when it says exit 0 for this head."""

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="goat-verdict-conclusion-")
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.path = os.path.join(self.dir, "result.json")
        with open(self.path, "w") as f:
            f.write(doc(exit_code=0))

    def test_a_green_result_under_a_successful_run_is_a_success(self):
        self.assertEqual(verdict.report(HEAD, self.path, "success")[0], "success")

    def test_a_green_result_from_a_run_that_did_not_succeed_is_a_failure(self):
        for conclusion in ("failure", "cancelled", "skipped", "timed_out", "action_required", "neutral", "stale", "",
                           None):
            state, description = verdict.report(HEAD, self.path, conclusion)
            self.assertEqual(state, "failure", msg=conclusion)
            self.assertIn("so it does not count", description, msg=conclusion)

    def test_the_failure_names_the_conclusion(self):
        self.assertIn("'cancelled'", verdict.report(HEAD, self.path, "cancelled")[1])
        self.assertIn("'skipped'", verdict.report(HEAD, self.path, "skipped")[1])

    def test_a_cancelled_run_that_left_a_result_is_refused(self):
        state, _ = verdict.report(HEAD, self.path, "cancelled")
        self.assertEqual(state, "failure")

    def test_the_reporter_cannot_be_run_without_the_conclusion(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as caught:
            verdict.main(["report", "--head", HEAD, "--file", self.path])
        self.assertEqual(caught.exception.code, 2)

    def test_the_command_line_refuses_a_cancelled_run_with_a_green_file(self):
        output = os.path.join(self.dir, "github-output")
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(verdict.main(["report", "--head", HEAD, "--file", self.path, "--run-conclusion",
                                           "cancelled", "--github-output", output]), 0)
        with open(output) as f:
            self.assertTrue(f.read().startswith("state=failure\n"))


class WorkflowSplitTests(unittest.TestCase):
    """T11 guard: the untrusted test job and the privileged report stay apart (docs/workflows)."""

    ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "docs", "workflows")

    def read(self, name):
        with open(os.path.join(self.ROOT, name)) as f:
            return f.read()

    def test_the_test_job_has_no_secrets_and_read_only_permissions(self):
        text = self.read("goat-pr-tests.yml")
        self.assertNotIn("${{ secrets", text)
        self.assertNotIn("statuses: write", text)
        self.assertIn("permissions:\n  contents: read\n", text)
        self.assertNotIn("pull_request_target", text)

    def test_the_report_runs_the_default_branch_and_never_the_pull_request_head(self):
        text = self.read("goat-pr-report.yml")
        self.assertIn("github.event.repository.default_branch", text)
        self.assertNotIn("head.sha", text)
        self.assertNotIn("pull_request_target", text)
        self.assertIn("statuses: write", text)

    def test_the_report_passes_the_run_conclusion_to_the_verdict(self):
        """F16 guard: the privileged reporter must not trust an artifact without the run's own conclusion."""
        text = self.read("goat-pr-report.yml")
        self.assertIn("github.event.workflow_run.conclusion", text)
        self.assertIn("--run-conclusion", text)

    def test_the_test_job_says_it_tests_the_head_only_not_the_merged_base(self):
        """F18 guard: the head-only limit is documented where the checkout is, so nobody reads the status as a merge test."""
        text = self.read("goat-pr-tests.yml")
        self.assertIn("head only", text)
        self.assertIn("merged", text)

    def test_the_report_posts_only_the_goat_tests_context(self):
        self.assertIn("context=goat/tests", self.read("goat-pr-report.yml"))


if __name__ == "__main__":
    unittest.main()
