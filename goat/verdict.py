"""The structured test verdict for a pull request (T11): written by the untrusted test job, read by the privileged reporter.

Two commands, standard library only, so a target repo can copy this one file to `.github/goat/verdict.py`:

- `write --head SHA --command CMD --exit-code N --out PATH`: the test job records what it ran. Only the untrusted job
  calls this. The file it writes is DATA. A pull request can change the test job, so this file proves only what the
  job said, not that the code is good.
- `report --head SHA --file PATH --run-conclusion CONCLUSION [--github-output PATH]`: the reporter, which runs from the
  default branch and never runs PR code. It decides the commit status: "success" only when the test run that produced
  the file ended with the conclusion "success" (GitHub's workflow_run conclusion), and the file is a valid result for
  exactly this head commit with the command's exit 0. Anything else is "failure", with the reason in the description.
  A file from a run that failed, was cancelled or was skipped never counts, even when it says exit 0 (F16).

A commit status with the context "goat/tests" is the one authoritative verdict for a revision: the reporter posts it for
the head SHA of each run, and a newer run for the same SHA replaces the older one (see the workflow concurrency).
"""

import argparse
import json
import os
import re
import sys
from datetime import datetime, timezone

SCHEMA = 1
CONTEXT = "goat/tests"
FIELDS = {"schema", "head_sha", "command", "exit_code", "ran_at"}
SHA = re.compile(r"^[0-9a-f]{40}$")
MAX_COMMAND = 300
MAX_DESCRIPTION = 140


def write_result(head_sha, command, exit_code, now=None):
    """The JSON document the test job saves. Raises ValueError on values the reporter would refuse anyway."""
    if not SHA.match(head_sha or ""):
        raise ValueError("the head commit must be 40 lowercase hex characters")
    if not command or len(command) > MAX_COMMAND:
        raise ValueError("the command must be 1 to {} characters".format(MAX_COMMAND))
    if isinstance(exit_code, bool) or not isinstance(exit_code, int) or not 0 <= exit_code <= 255:
        raise ValueError("the exit code must be a whole number from 0 to 255")
    stamp = (now or datetime.now(timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ")
    return json.dumps({"schema": SCHEMA, "head_sha": head_sha, "command": command, "exit_code": exit_code,
                       "ran_at": stamp}, sort_keys=True, indent=2) + "\n"


def judge(text, head_sha):
    """(state, description) for the result file's text. state is "success" or "failure". Never raises."""
    if text is None:
        return "failure", "No structured test result for this commit: the test job did not finish or did not save one."
    try:
        doc = json.loads(text)
    except ValueError:
        return "failure", "The test result is not valid JSON, so it does not count."
    if not isinstance(doc, dict) or set(doc) != FIELDS:
        return "failure", "The test result does not have exactly the expected fields, so it does not count."
    if doc["schema"] != SCHEMA or isinstance(doc["schema"], bool):
        return "failure", "The test result has an unknown schema, so it does not count."
    if doc["head_sha"] != head_sha or not SHA.match(head_sha or ""):
        return "failure", "The test result is for another commit, so it does not count for this one."
    command, code = doc["command"], doc["exit_code"]
    if not isinstance(command, str) or not command or len(command) > MAX_COMMAND:
        return "failure", "The test result names no valid command, so it does not count."
    if isinstance(code, bool) or not isinstance(code, int) or not 0 <= code <= 255:
        return "failure", "The test result has no valid exit code, so it does not count."
    if code != 0:
        return "failure", "Tests failed (exit {}) on {}.".format(code, head_sha[:7])
    return "success", "Tests passed on {}.".format(head_sha[:7])


def describe(text):
    """One short line: no newlines, no control characters, cut to what a commit status accepts."""
    cleaned = re.sub(r"[\x00-\x1f\x7f]+", " ", text).strip()
    return cleaned[:MAX_DESCRIPTION]


PASSING_CONCLUSION = "success"


def report(head_sha, path, run_conclusion):
    """(state, description) for the test run's conclusion and its artifact at `path`. The conclusion is GitHub's
    workflow_run conclusion. Anything but "success" is a failure whatever the file says. A None or missing file means
    there is no result."""
    if run_conclusion != PASSING_CONCLUSION:
        return "failure", describe("The test run ended as {!r}, so it does not count.".format(run_conclusion or ""))
    text = None
    if path and os.path.isfile(path):
        with open(path, encoding="utf-8", errors="replace") as f:
            text = f.read(65536)
    state, description = judge(text, head_sha)
    return state, describe(description)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="verdict", description=__doc__.split("\n")[0])
    commands = parser.add_subparsers(dest="action", required=True)
    write = commands.add_parser("write", help="record what the test job ran")
    write.add_argument("--head", required=True)
    write.add_argument("--command", required=True)
    write.add_argument("--exit-code", type=int, required=True)
    write.add_argument("--out", required=True)
    rep = commands.add_parser("report", help="decide the commit status from the test job's result")
    rep.add_argument("--head", required=True)
    rep.add_argument("--file")
    rep.add_argument("--run-conclusion", required=True,
                     help="the test run's workflow_run conclusion: only \"success\" can pass")
    rep.add_argument("--github-output")
    args = parser.parse_args(argv)
    if args.action == "write":
        try:
            text = write_result(args.head, args.command, args.exit_code)
        except ValueError as error:
            print("verdict: {}".format(error), file=sys.stderr)
            return 2
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(text)
        return 0
    state, description = report(args.head, args.file, args.run_conclusion)
    if args.github_output:
        with open(args.github_output, "a", encoding="utf-8") as f:
            f.write("state={}\ndescription={}\n".format(state, description))
    print("{}: {}".format(state, description))
    return 0


if __name__ == "__main__":
    sys.exit(main())
