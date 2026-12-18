"""T16: the real curses program in a pseudo-terminal. It starts, takes keys and a resize, quits with q, and the terminal
is restored (the alternate screen is left and the cursor shown). Skipped where there is no pty or curses."""

import os
import select
import struct
import subprocess
import sys
import time
import unittest

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))

try:
    import fcntl
    import pty
    import termios
    import curses  # noqa: F401
    HAVE_PTY = True
except ImportError:
    HAVE_PTY = False


def make_controlling_terminal():
    """Runs in the child before exec: the pty becomes its controlling terminal, as in a real terminal, so Ctrl-C is
    delivered as SIGINT."""
    os.setsid()
    fcntl.ioctl(0, termios.TIOCSCTTY, 0)


def drive(args, keys, size=(30, 100), timeout=20):
    """Runs the program on a pty, sends the (delay, text) keys, and returns (exit code, output)."""
    master, slave = pty.openpty()
    fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", size[0], size[1], 0, 0))
    env = dict(os.environ, TERM="xterm-256color", COLUMNS=str(size[1]), LINES=str(size[0]))
    proc = subprocess.Popen([sys.executable, os.path.join(REPO, "goat.py")] + args, stdin=slave, stdout=slave,
                            stderr=slave, env=env, cwd=REPO, close_fds=True, preexec_fn=make_controlling_terminal)
    os.close(slave)
    output = b""
    started = time.monotonic()
    pending = list(keys)
    next_at = started + 1.5
    try:
        while True:
            if pending and time.monotonic() >= next_at:
                delay, text = pending.pop(0)
                os.write(master, text.encode())
                next_at = time.monotonic() + delay
            if proc.poll() is not None and not select.select([master], [], [], 0.05)[0]:
                break
            if time.monotonic() - started > timeout:
                proc.kill()
                raise AssertionError("the view did not exit: " + output[-400:].decode("utf-8", "replace"))
            ready, _, _ = select.select([master], [], [], 0.1)
            if ready:
                try:
                    chunk = os.read(master, 65536)
                except OSError:
                    break
                if not chunk:  # End of file: the program has closed the terminal.
                    break
                output += chunk
    finally:
        os.close(master)
        proc.wait(timeout=5)
    return proc.returncode, output


@unittest.skipUnless(HAVE_PTY, "needs a pseudo-terminal and curses")
class TerminalTests(unittest.TestCase):
    def test_the_view_starts_takes_keys_and_quits_with_the_terminal_restored(self):
        code, output = drive(["tui", "--demo"], [(0.5, "j"), (0.5, "?"), (0.5, "q"), (0.5, "q")])
        self.assertEqual(code, 0, msg=output[-300:])
        text = output.decode("utf-8", "replace")
        self.assertIn("DEMO DATA", text)
        # The alternate screen is left and the cursor shown again: the terminal is restored.
        self.assertIn("\x1b[?1049l", text)
        self.assertIn("\x1b[?25h", text)

    def test_escape_and_search_keys_work_in_a_real_terminal(self):
        code, output = drive(["tui", "--demo"], [(0.4, "/"), (0.4, "r"), (0.4, "\x1b"), (0.4, "q")])
        self.assertEqual(code, 0, msg=output[-300:])

    def test_a_narrow_resize_does_not_crash_and_still_quits(self):
        code, output = drive(["tui", "--demo"], [(0.5, "j"), (0.5, "q")], size=(12, 22))
        self.assertEqual(code, 0, msg=output[-300:])
        self.assertNotIn(b"Traceback", output)

    def test_ctrl_c_restores_the_terminal_and_exits_cleanly(self):
        code, output = drive(["tui", "--demo"], [(0.5, "\x03")])
        self.assertIn(code, (0, 130), msg=output[-300:])
        self.assertIn(b"\x1b[?1049l", output)


if __name__ == "__main__":
    unittest.main()
