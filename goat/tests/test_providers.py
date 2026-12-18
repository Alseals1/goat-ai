"""Tests for goat/providers.py and the review routing in goat/coordinator.py. The Codex and Claude programs are small fake
scripts on disk, so the real process handling runs with no network and no model."""

import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from unittest import mock

from goat import coordinator, providers

PY = sys.executable


class FakeDir(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="goat-fake-")
        self.addCleanup(shutil.rmtree, self.dir, True)

    def fake(self, name, body):
        path = os.path.join(self.dir, name)
        with open(path, "w") as f:
            f.write("#!{}\n{}\n".format(PY, body))
        os.chmod(path, 0o755)
        return path


CODEX_RECORDS_ARGS = """
import json, os, sys
args = sys.argv[1:]
answer = args[args.index("--output-last-message") + 1]
cwd = os.getcwd()
data = sys.stdin.read()
with open(answer, "w") as f:
    json.dump({"argv": args, "stdin": data, "cwd": cwd, "listing": sorted(os.listdir(cwd)),
               "env": sorted(os.environ)}, f)
"""


class TimeoutDefaultTests(unittest.TestCase):
    """F25: a bare Codex call defaults to the review's limit, which stays under the heartbeat threshold."""

    def test_the_default_matches_the_review_limit(self):
        from goat import review_result
        self.assertEqual(providers.CODEX_TIMEOUT_SECONDS, review_result.REVIEW_TIMEOUT_SECONDS)
        import inspect
        self.assertEqual(inspect.signature(providers.run_read_only_codex).parameters["timeout"].default,
                         review_result.REVIEW_TIMEOUT_SECONDS)

    def test_the_default_leaves_a_margin_under_the_heartbeat_threshold(self):
        from goat import health
        self.assertLessEqual(providers.CODEX_TIMEOUT_SECONDS, health.STALE_SECONDS - 120)


class CodexTests(FakeDir):
    def test_a_read_only_session_gets_data_on_stdin_and_an_empty_folder(self):
        fake = self.fake("codex", CODEX_RECORDS_ARGS)
        result = providers.run_read_only_codex("MATERIAL", executable=fake, environ={"PATH": os.environ["PATH"]})
        self.assertEqual(result.returncode, 0)
        self.assertFalse(result.timed_out)
        seen = json.loads(result.message)
        self.assertEqual(seen["stdin"], "MATERIAL")
        self.assertEqual(seen["listing"], [])
        self.assertEqual(os.path.basename(seen["cwd"]), "work")
        for flag in ("--sandbox", "read-only", "--ephemeral", "--ignore-user-config", "--ignore-rules"):
            self.assertIn(flag, seen["argv"])
        self.assertEqual(seen["argv"][:2], ["exec", "--cd"])

    def test_only_allowlisted_environment_reaches_codex(self):
        fake = self.fake("codex", CODEX_RECORDS_ARGS)
        environ = {"PATH": os.environ["PATH"], "HOME": "/h", "GH_TOKEN": "secret", "GOAT_HEADLESS": "1",
                   "DISCORD_WEBHOOK_RESEARCH": "https://example.invalid", "ANTHROPIC_API_KEY": "k"}
        self.assertEqual(providers.codex_env(environ), {"PATH": os.environ["PATH"], "HOME": "/h"})
        seen = json.loads(providers.run_read_only_codex("x", executable=fake, environ=environ).message)
        # The Python runtime may add its own locale variables, so check only that nothing secret arrived.
        for name in ("GH_TOKEN", "GOAT_HEADLESS", "DISCORD_WEBHOOK_RESEARCH", "ANTHROPIC_API_KEY"):
            self.assertNotIn(name, seen["env"])

    def test_scratch_folder_is_removed_after_the_run(self):
        fake = self.fake("codex", CODEX_RECORDS_ARGS)
        seen = json.loads(providers.run_read_only_codex("x", executable=fake, environ={"PATH": ""}).message)
        self.assertFalse(os.path.exists(seen["cwd"]))

    def test_timeout_kills_the_whole_group_and_reports_it(self):
        pid_file = os.path.join(self.dir, "child.pid")
        fake = self.fake("codex", """
import subprocess, time
child = subprocess.Popen(["/bin/sleep", "60"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL)
with open({!r}, "w") as f:
    f.write(str(child.pid))
time.sleep(60)
""".format(pid_file))
        started = time.monotonic()
        result = providers.run_read_only_codex("x", timeout=1, executable=fake, environ={"PATH": os.environ["PATH"]})
        self.assertTrue(result.timed_out)
        self.assertIsNone(result.message)
        self.assertLess(time.monotonic() - started, 20)
        with open(pid_file) as f:
            child = int(f.read())
        self.assertTrue(_gone_soon(child), "the child the session started is still running")

    def test_a_missing_executable_is_a_provider_error(self):
        with self.assertRaises(providers.ProviderError):
            providers.run_read_only_codex("x", executable=os.path.join(self.dir, "nope"), environ={"PATH": ""})

    def test_no_answer_file_gives_no_message(self):
        fake = self.fake("codex", "import sys\nsys.stdin.read()\n")
        result = providers.run_read_only_codex("x", executable=fake, environ={"PATH": ""})
        self.assertEqual(result.returncode, 0)
        self.assertIsNone(result.message)


def _gone_soon(pid, seconds=5):
    """True once `pid` no longer exists. A killed child of a dead parent is reaped by init, so poll briefly."""
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.1)
    return False


class ClaudeTests(FakeDir):
    def test_the_claude_agent_command_is_unchanged_and_runs(self):
        fake_bin = os.path.join(self.dir, "bin")
        os.mkdir(fake_bin)
        self.fake(os.path.join("bin", "claude"), "import json, sys\nprint(json.dumps(sys.argv[1:]))")
        logs = os.path.join(self.dir, "logs")
        launch = {"item": "7", "label": "#7", "role": "review", "model": "opus", "ref": "7",
                  "repoPath": self.dir}
        environ = dict(os.environ, PATH=fake_bin + os.pathsep + os.environ["PATH"])
        with mock.patch.dict(os.environ, environ, clear=True), \
                mock.patch.object(coordinator, "LOG_DIR", logs), \
                mock.patch.object(coordinator, "load_shared", return_value={}):
            run = coordinator.start_agent(launch, self.dir)
            coordinator.children[run["pid"]].wait(timeout=20)
        with open(run["log"]) as f:
            argv = json.loads(f.read().strip())
        self.assertIn("/goat-review 7", argv)
        self.assertIn("--permission-mode", argv)
        self.assertIn("auto", argv)
        for flag in coordinator.LEAN_FLAGS:
            self.assertIn(flag, argv)
        self.assertNotIn("--sandbox", argv)


class RoutingTests(unittest.TestCase):
    def launches(self):
        return [{"role": "review", "label": "#1"}, {"role": "implement", "label": "#2"}]

    def test_claude_is_the_default_and_keeps_every_launch(self):
        with mock.patch.object(coordinator, "log") as log:
            kept = coordinator.hold_review_launches(self.launches(), {})
        self.assertEqual([x["role"] for x in kept], ["review", "implement"])
        log.assert_not_called()

    def test_codex_holds_review_and_keeps_other_roles(self):
        config = {"review": {"provider": "codex"}}
        with mock.patch.object(coordinator, "log") as log:
            kept = coordinator.hold_review_launches(self.launches(), config)
        self.assertEqual([x["role"] for x in kept], ["implement"])
        self.assertIn("Not starting #1", log.call_args[0][0])

    def test_an_unknown_provider_is_refused(self):
        with self.assertRaises(providers.ProviderError):
            providers.review_provider({"review": {"provider": "Codex"}})

    def test_a_non_object_review_section_is_refused(self):
        with self.assertRaises(providers.ProviderError):
            providers.review_provider({"review": "codex"})


if __name__ == "__main__":
    unittest.main()
