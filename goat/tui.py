"""T14-T15: the terminal command center (goat.py tui). Curses only draws and reads keys. What is shown and what a key does
is decided in goat/tui_model.py, and what is read is in goat/tui_sources.py, so both are tested without a terminal.

Pause and resume run the coordinator's own command handlers (goat/coordinator.py command_pause and command_resume), and
their text is shown in the footer. Nothing here merges, approves a gate, or writes to GitHub. curses.wrapper restores
the terminal on every exit, including Ctrl-C and errors, and the coordinator is a separate process that this view never
stops.
"""

import argparse
import contextlib
import curses
import io
import os
import time
from datetime import datetime, timezone

from goat import tui_model

KEYS = {
    curses.KEY_DOWN: "KEY_DOWN",
    curses.KEY_UP: "KEY_UP",
    curses.KEY_LEFT: "KEY_LEFT",
    curses.KEY_RIGHT: "KEY_RIGHT",
    curses.KEY_BTAB: "KEY_BTAB",
    curses.KEY_BACKSPACE: "KEY_BACKSPACE",
    curses.KEY_ENTER: "KEY_ENTER",
}


def read_key(screen):
    """The key as the model names it, or None when there is no key (a timeout, or a resize that only needs a redraw)."""
    code = screen.getch()
    if code == -1 or code == curses.KEY_RESIZE:
        return None
    if code == 27:
        return "\x1b"
    if code in (10, 13):
        return "\n"
    if code == 9:
        return "\t"
    if code in (8, 127):
        return "\x7f"
    if code in KEYS:
        return KEYS[code]
    if 32 <= code < 127:
        return chr(code)
    return None


def run_action(action):
    """Runs the coordinator's own pause or resume handler and returns its first line of output for the footer."""
    from goat import coordinator
    buffer = io.StringIO()
    try:
        with contextlib.redirect_stdout(buffer):
            if action == "pause":
                coordinator.command_pause(argparse.Namespace(stop=False))
            else:
                coordinator.command_resume(argparse.Namespace())
    except SystemExit as error:
        return tui_model.clean(error.code or "Not allowed here.", 120)
    except Exception as error:  # Shown to the person; the view keeps running.
        return tui_model.clean("{} failed: {}".format(action, error), 120)
    lines = [line for line in buffer.getvalue().splitlines() if line.strip()]
    return tui_model.clean(lines[0] if lines else "Done.", 120)


def run_re_review(issue, repo):
    """Asks the coordinator for a fresh Codex review of one issue (goat/coordinator.py request_review)."""
    from goat import coordinator
    if not repo:
        return "No repository is known for this view, so nothing was requested."
    try:
        return tui_model.clean(coordinator.request_review(issue, repo), 120)
    except coordinator.ReviewRequestError as error:
        return tui_model.clean(error, 120)


def perform(action, view):
    """Runs a confirmed action. Demo data never changes the real coordinator, so a demo only says what it would do."""
    if view.get("demo"):
        return "Demo data: nothing was changed."
    if isinstance(action, tuple):
        name, issue = action
        if name == "re-review":
            return run_re_review(issue, view.get("repo"))
        return "Unknown action."
    return run_action(action)


def draw(screen, lines, ui):
    height, width = screen.getmaxyx()
    screen.erase()
    if height < 4 or width < 20:
        screen.addnstr(0, 0, "Terminal too small. Make it larger, or press q.", max(1, width - 1))
        screen.refresh()
        return
    for row, line in enumerate(lines[:height - 1]):
        attribute = curses.A_REVERSE if line.startswith(">") else curses.A_NORMAL
        try:
            screen.addnstr(row, 0, line, width - 1, attribute)
        except curses.error:
            pass  # A row that does not fit is cut by addnstr's width; a curses error only means the edge was hit.
    screen.refresh()


def loop(screen, load, refresh_seconds):
    try:
        curses.curs_set(0)
    except curses.error:
        pass
    screen.keypad(True)
    screen.timeout(1000)
    ui = tui_model.new_ui()
    previous = None
    view = None
    loaded_at = 0.0
    while True:
        if view is None or time.monotonic() - loaded_at >= refresh_seconds:
            now = datetime.now(timezone.utc)
            snapshot = load(now, previous)
            previous = snapshot.get("board")
            view = tui_model.build_view(snapshot, now)
            loaded_at = time.monotonic()
        width = screen.getmaxyx()[1]
        lines = tui_model.render_lines(view, ui, width=max(1, width - 1))
        draw(screen, lines, ui)
        key = read_key(screen)
        if key is None:
            continue
        ui, action = tui_model.apply_key(ui, key, view)
        if action == "quit":
            return 0
        if action is not None:
            ui["message"] = perform(action, view)
            view = None  # Show the new state at once, for example the waiting re-review.


def run(load, refresh_seconds=tui_model.REFRESH_SECONDS):
    """Runs the view until q. `load(now, previous_board)` returns a snapshot (goat/tui_sources.py)."""
    # Esc is read at once, not after curses' default one-second wait for an escape sequence.
    os.environ.setdefault("ESCDELAY", "25")
    try:
        return curses.wrapper(loop, load, refresh_seconds)
    except KeyboardInterrupt:
        return 0
