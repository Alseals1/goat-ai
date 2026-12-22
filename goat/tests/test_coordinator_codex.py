"""Tests for the Codex review in goat/coordinator.py (codex_reviews, codex_review_item): the pass, return and hold
handoffs, the P2 exception, the re-read of head and base, and the guards. FakeClient stands in for GitHub. The review
itself runs a fake codex process on disk, so the real subprocess path is exercised with no network and no model."""

import json
import os
import shutil
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from goat import autopilot, board as fb
from goat import coordinator, review_result
from goat.board import GoatItem
from goat.github import GitHubError
from goat.tests.fakes import UPDATED, FakeClient, raw_item

PY = sys.executable
SHA = "a" * 40
PATH = "/work/app"
REPO_NAME = "me/app"
ME = "me"


def doc_comment(comment_id, title, markdown):
    return {"id": comment_id, "created_at": UPDATED, "author": ME, "body": fb.render_doc(title, markdown)}


def pr_review(head=SHA, base="main", state="OPEN", comments=(), number=12):
    return {"repo": "me/app", "number": number, "state": state, "head_sha": head, "base": base,
            "diff": "diff --git a/x b/x", "comments": list(comments)}


def open_pr(number=12, branch="goat/5-thing", base="main"):
    return {"number": number, "url": "https://github.com/me/app/pull/%d" % number, "branch": branch, "base": base}


class FakeCodex(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="goat-coord-codex-")
        self.addCleanup(shutil.rmtree, self.dir, True)
        # F22: every Codex decision is written to the event log. Use a temporary one, never the developer's.
        from goat import events
        events_patch = mock.patch.object(events, "EVENTS_FILE", os.path.join(self.dir, "events.sqlite3"))
        events_patch.start()
        self.addCleanup(events_patch.stop)

    def codex(self, mode):
        """A fake codex that answers for the head and base it was given, in the requested mode."""
        body = """
import json, sys
args = sys.argv[1:]
mode = {mode!r}
if mode == "exit":
    sys.exit(7)
material = json.loads(sys.stdin.read())
answer = args[args.index("--output-last-message") + 1]
doc = {{"repo": material["repo"], "pr": material["pr"], "head_sha": material["head_sha"],
        "base": material["base"], "reviewer": "codex", "verdict": "pass", "reviewer_ran_tests": False,
        "findings": []}}
if mode == "return":
    doc["verdict"] = "return"
    doc["findings"] = [{{"id": "F1", "priority": "P1", "file": "goat/x.py", "line": 4,
                         "summary": "Wrong.", "evidence": "Line 4."}}]
if mode == "p2":
    doc["findings"] = [{{"id": "F1", "priority": "P2", "file": "goat/x.py", "line": 9,
                         "summary": "Clumsy.", "evidence": "Line 9."}}]
open(answer, "w").write(json.dumps(doc))
""".format(mode=mode)
        path = os.path.join(self.dir, "codex-" + mode)
        with open(path, "w") as f:
            f.write("#!{}\n{}\n".format(PY, body))
        os.chmod(path, 0o755)
        return path


class CodexReviewTests(FakeCodex):
    def setUp(self):
        super().setUp()
        self.state = {}
        self.evidence = doc_comment(50, "Test evidence", "- `python3 -m unittest`: pass")
        self.spec = doc_comment(51, "Spec and plan", "The spec.")

    def client(self, comments=None, reviews=None, prs=None, assignees=(ME,), stage="review", goat_status="ready",
               claim="", pr_url="https://github.com/me/app/pull/12"):
        if comments is None:
            comments = [self.evidence, self.spec]
        raw = raw_item(5, stage=stage, goat_status=goat_status, assignees=assignees, pr_url=pr_url,
                       comments=comments, body="The issue.", claim=claim,
                       expires=(fb.format_date(datetime.now(timezone.utc) + timedelta(hours=1)) if claim else ""))
        client = FakeClient(raw, user={"id": ME, "name": ME})
        client.open_prs = prs if prs is not None else [open_pr()]
        client.pr_reviews = {12: reviews if reviews is not None else pr_review()}
        for number in (13, 14, 15, 16):
            client.pr_reviews[number] = pr_review(number=number)
        return client

    def turn(self, client, mode="pass", dry_run=False, run_patch=True):
        """One coordinator pass over the client's issue. Returns (log lines, the run mock)."""
        fake = self.codex(mode)
        original = review_result.run_review

        def runner(expected, material, supplied, excepted_ids=(), **kwargs):
            return original(expected, material, supplied, excepted_ids, timeout=20, executable=fake,
                            environ={"PATH": os.environ["PATH"]})

        item = GoatItem.from_github(client.get_item(5))
        boards = [(PATH, {}, client, {}, [])]
        with mock.patch.object(coordinator, "load_shared", return_value={}), \
                mock.patch.object(coordinator, "log") as log, \
                mock.patch.object(review_result, "run_review", side_effect=runner) as run:
            coordinator.codex_reviews({}, [(PATH, item)], ME, boards, dry_run, self.state)
        lines = [call[0][0] for call in log.call_args_list]
        return lines, run

    def labels(self, client):
        return set(client.items[5]["labels"])

    def comments_with(self, client, marker):
        return [c["body"] for c in client.items[5]["comments"] if marker in c["body"]]

    def test_a_pass_moves_to_merge_review_with_high_risk(self):
        client = self.client()
        lines, run = self.turn(client, "pass")
        run.assert_called_once()
        self.assertIn("goat:merge-review", self.labels(client))
        self.assertIn("risk:high", self.labels(client))
        self.assertIn("stage:review", self.labels(client))
        self.assertNotIn("goat:ready", self.labels(client))
        note = self.comments_with(client, review_result.PASS_MARKER)[0]
        self.assertIn("not run by the reviewer", note)
        self.assertIn(SHA, note)
        self.assertIn("Codex passed", lines[0])

    def test_a_return_sends_back_to_implement_with_the_findings(self):
        client = self.client()
        self.turn(client, "return")
        self.assertIn("stage:implement", self.labels(client))
        self.assertIn("goat:ready", self.labels(client))
        note = self.comments_with(client, review_result.RETURN_MARKER)[0]
        self.assertIn("F1", note)

    def test_a_p2_without_an_exception_holds_for_a_person(self):
        client = self.client()
        self.turn(client, "p2")
        self.assertIn("goat:answer-question", self.labels(client))
        self.assertNotIn("goat:ready", self.labels(client))
        note = self.comments_with(client, review_result.HOLD_MARKER)[0]
        self.assertIn("F1", note)
        self.assertIn("goat-exception: <finding id> <head SHA>", note)
        self.assertIn("@me", note)

    def test_the_owners_exception_for_this_sha_lets_the_p2_pass(self):
        client = self.client(reviews=pr_review(comments=[
            {"author": ME, "body": "Accepted.\ngoat-exception: F1 " + SHA}]))
        self.turn(client, "p2")
        self.assertIn("goat:merge-review", self.labels(client))

    def test_another_persons_exception_does_not_count(self):
        client = self.client(reviews=pr_review(comments=[
            {"author": "reviewer", "body": "goat-exception: F1 " + SHA}]))
        self.turn(client, "p2")
        self.assertIn("goat:answer-question", self.labels(client))

    def test_an_exception_for_another_sha_does_not_count(self):
        client = self.client(reviews=pr_review(comments=[
            {"author": ME, "body": "goat-exception: F1 " + "b" * 40}]))
        self.turn(client, "p2")
        self.assertIn("goat:answer-question", self.labels(client))

    def test_no_supplied_test_evidence_holds_and_nothing_runs(self):
        client = self.client(comments=[self.spec])
        _, run = self.turn(client, "pass")
        run.assert_not_called()
        self.assertIn("goat:answer-question", self.labels(client))
        self.assertIn("no supplied test evidence", self.comments_with(client, review_result.HOLD_MARKER)[0])

    def test_a_malformed_evidence_section_holds(self):
        client = self.client(comments=[doc_comment(50, "Test evidence", "- `t`: passed"), self.spec])
        _, run = self.turn(client, "pass")
        run.assert_not_called()
        self.assertIn("malformed", self.comments_with(client, review_result.HOLD_MARKER)[0])

    def test_a_nonzero_codex_exit_holds(self):
        client = self.client()
        self.turn(client, "exit")
        self.assertIn("goat:answer-question", self.labels(client))
        self.assertIn("code 7", self.comments_with(client, review_result.HOLD_MARKER)[0])

    def test_the_head_moving_during_the_review_writes_nothing(self):
        client = self.client()
        fake = self.codex("pass")
        original = review_result.run_review

        def runner(expected, material, supplied, excepted_ids=(), **kwargs):
            result = original(expected, material, supplied, excepted_ids, timeout=20, executable=fake,
                              environ={"PATH": os.environ["PATH"]})
            client.pr_reviews[12]["head_sha"] = "b" * 40  # a push landed while Codex read the diff
            return result

        item = GoatItem.from_github(client.get_item(5))
        with mock.patch.object(coordinator, "load_shared", return_value={}), \
                mock.patch.object(coordinator, "log") as log, \
                mock.patch.object(review_result, "run_review", side_effect=runner):
            before = len(client.writes)
            coordinator.codex_reviews({}, [(PATH, item)], ME, [(PATH, {}, client, {}, [])], False, self.state)
        self.assertEqual(len(client.writes), before)
        self.assertIn("moved during the review", log.call_args[0][0])

    def test_two_returns_already_hold_instead_of_a_third(self):
        returns = [doc_comment(60, "Round", "x"), {"id": 61, "created_at": UPDATED, "author": ME,
                                                   "body": review_result.RETURN_MARKER + "\nold"},
                   {"id": 62, "created_at": UPDATED, "author": ME,
                    "body": review_result.RETURN_MARKER + "\nolder"}]
        client = self.client(comments=[self.evidence, self.spec] + returns[1:])
        self.turn(client, "return")
        self.assertIn("goat:answer-question", self.labels(client))
        self.assertIn("sent back to Implement 2 times", self.comments_with(client, review_result.HOLD_MARKER)[0])

    def test_no_open_pr_holds(self):
        client = self.client(prs=[])
        _, run = self.turn(client, "pass")
        run.assert_not_called()
        self.assertIn("no open PR on its goat/5-* branches", self.comments_with(client, review_result.HOLD_MARKER)[0])

    def test_a_stack_is_reviewed_one_part_per_turn_and_each_part_gets_a_record(self):
        client = self.client(prs=[open_pr(12), open_pr(13, branch="goat/5-part-2", base="goat/5-thing")])
        _, run = self.turn(client, "pass")
        self.assertEqual(run.call_count, 1)
        self.assertNotIn("goat:merge-review", self.labels(client))
        self.assertIn(12, [int(k) for k in self.state["codexReviews"]["me/app#5"]])
        _, run = self.turn(client, "pass")
        self.assertEqual(run.call_count, 1)
        self.assertIn("goat:merge-review", self.labels(client))
        records = autopilot.parse_records(client.items[5]["comments"], ME)
        self.assertEqual(sorted((r["pr"], r["base"]) for r in records), [(12, "main"), (13, "main")])
        self.assertNotIn("me/app#5", self.state["codexReviews"])

    def test_a_four_part_stack_takes_one_review_per_turn_and_survives_a_restart(self):
        prs = [open_pr(n, branch="goat/5-part-%d" % n) for n in range(12, 16)]
        client = self.client(prs=prs)
        for turn_number in range(3):
            _, run = self.turn(client, "pass")
            self.assertEqual(run.call_count, 1, "turn {}".format(turn_number))
            # A restart: the coordinator state goes through its JSON file between turns.
            self.state = json.loads(json.dumps(self.state))
        self.assertNotIn("goat:merge-review", self.labels(client))
        _, run = self.turn(client, "pass")
        self.assertEqual(run.call_count, 1)
        self.assertIn("goat:merge-review", self.labels(client))
        records = autopilot.parse_records(client.items[5]["comments"], ME)
        self.assertEqual(sorted(r["pr"] for r in records), [12, 13, 14, 15])

    def test_a_cached_pass_is_reviewed_again_when_its_head_moves(self):
        client = self.client(prs=[open_pr(12), open_pr(13, branch="goat/5-part-2", base="goat/5-thing")])
        self.turn(client, "pass")
        client.pr_reviews[12]["head_sha"] = "d" * 40
        _, run = self.turn(client, "pass")
        self.assertEqual(run.call_count, 1)
        self.assertEqual(self.state["codexReviews"]["me/app#5"]["12"]["head"], "d" * 40)
        self.assertNotIn("goat:merge-review", self.labels(client))

    def test_a_stack_over_the_limit_holds(self):
        prs = [open_pr(n, branch="goat/5-part-%d" % n) for n in range(12, 21)]
        client = self.client(prs=prs)
        _, run = self.turn(client, "pass")
        run.assert_not_called()
        self.assertIn("one review handles at most", self.comments_with(client, review_result.HOLD_MARKER)[0])

    def test_one_part_holding_holds_the_whole_stack_and_nothing_merges(self):
        client = self.client(prs=[open_pr(12), open_pr(13, branch="goat/5-part-2", base="goat/5-thing")])
        client.pr_reviews[13] = pr_review(number=13, head="b" * 40)
        lines, run = self.turn(client, "p2")
        self.assertIn("goat:answer-question", self.labels(client))
        self.assertNotIn("goat:merge-review", self.labels(client))
        self.assertEqual(autopilot.parse_records(client.items[5]["comments"], ME), [])

    def test_items_that_are_not_waiting_for_review_are_left_alone(self):
        for kwargs in ({"stage": "implement"}, {"goat_status": "working"}, {"assignees": ("someone",)},
                       {"claim": fb.claim_text("review", "s1")}):
            client = self.client(**kwargs)
            before = len(client.writes)
            _, run = self.turn(client, "pass")
            run.assert_not_called()
            self.assertEqual(len(client.writes), before, kwargs)

    def test_only_one_codex_review_runs_per_turn_and_the_other_issue_waits(self):
        """F17: two due issues, one turn. The first gets the Codex call; the second waits, untouched, for the next turn."""
        first = self.client()
        second = self.client()
        boards = [(PATH, {}, first, {}, []), (PATH + "-two", {}, second, {}, [])]
        items = [(PATH, GoatItem.from_github(first.get_item(5))),
                 (PATH + "-two", GoatItem.from_github(second.get_item(5)))]
        fake = self.codex("pass")
        original = review_result.run_review

        def runner(expected, material, supplied, excepted_ids=(), **kwargs):
            return original(expected, material, supplied, excepted_ids, timeout=20, executable=fake,
                            environ={"PATH": os.environ["PATH"]})

        with mock.patch.object(coordinator, "load_shared", return_value={}), \
                mock.patch.object(coordinator, "log") as log, \
                mock.patch.object(review_result, "run_review", side_effect=runner) as run:
            coordinator.codex_reviews({}, items, ME, boards, False, self.state)
        self.assertEqual(run.call_count, 1)
        self.assertIn("goat:merge-review", self.labels(first))
        self.assertNotIn("goat:merge-review", self.labels(second))
        lines = [call[0][0] for call in log.call_args_list]
        self.assertTrue(any("waits for the next turn" in line for line in lines), msg=lines)

    def test_a_dry_run_only_says_what_it_would_do(self):
        client = self.client()
        before = len(client.writes)
        lines, run = self.turn(client, "pass", dry_run=True)
        run.assert_not_called()
        self.assertEqual(len(client.writes), before)
        self.assertIn("Would review #5", lines[0])

    def test_a_github_read_error_is_logged_and_retried_next_turn(self):
        client = self.client()
        with mock.patch.object(client, "pr_review", side_effect=GitHubError("rate limited")):
            lines, run = self.turn_with_client(client)
        run.assert_not_called()
        self.assertIn("waits: rate limited", lines[0])
        self.assertIn("goat:ready", self.labels(client))

    def turn_with_client(self, client):
        item = GoatItem.from_github(client.get_item(5))
        with mock.patch.object(coordinator, "load_shared", return_value={}), \
                mock.patch.object(coordinator, "log") as log, \
                mock.patch.object(review_result, "run_review") as run:
            coordinator.codex_reviews({}, [(PATH, item)], ME, [(PATH, {}, client, {}, [])], False, self.state)
        return [call[0][0] for call in log.call_args_list], run


class ReviewEventTests(CodexReviewTests):
    """T13: every Codex decision a turn makes is written to the event log, once, with its head and run time."""

    def setUp(self):
        super().setUp()
        from goat import events
        self.events_path = os.path.join(self.dir, "events.sqlite3")
        patcher = mock.patch.object(events, "EVENTS_FILE", self.events_path)
        patcher.start()
        self.addCleanup(patcher.stop)

    def stored(self):
        from goat import events
        return events.read_only_recent(path=self.events_path)

    def test_a_pass_is_recorded_per_pr_with_its_head_and_run_time_and_once_per_issue(self):
        client = self.client()
        self.turn(client, "pass")
        rows = self.stored()
        self.assertEqual(sorted(r["decision"] for r in rows), ["pass", "pr-pass"])
        pr_row = next(r for r in rows if r["review_sha"] is not None)
        issue_row = next(r for r in rows if r["review_sha"] is None)
        self.assertEqual((pr_row["repo"], pr_row["issue"], pr_row["role"], pr_row["provider"]),
                         (REPO_NAME, 5, "review", "codex"))
        self.assertEqual(pr_row["review_sha"], client.pr_reviews[12]["head_sha"])
        self.assertIsInstance(pr_row["duration_seconds"], float)
        self.assertIsNone(issue_row["review_sha"])

    def test_a_return_is_recorded_per_pr_and_once_per_issue(self):
        self.turn(self.client(), "return")
        self.assertEqual(sorted(r["decision"] for r in self.stored()), ["pr-return", "return"])

    def test_a_p2_without_an_exception_is_recorded_as_a_pr_hold_only(self):
        self.turn(self.client(), "p2")
        self.assertEqual([r["decision"] for r in self.stored()], ["pr-hold"])

    def test_a_stack_whose_first_part_passes_and_second_returns_hands_off_once_as_a_return(self):
        # F28: PR 12 passes and PR 13 returns. The issue's one stack outcome is "return", never a first-pass "pass".
        client = self.client(prs=[open_pr(12), open_pr(13, branch="goat/5-thing-2")])
        client.pr_reviews[13] = pr_review(number=13)
        verdicts = {12: review_result.Judgement("pass", "Part one is right.", []),
                    13: review_result.Judgement("return", "Fix the off-by-one.", [])}

        def runner(expected, material, supplied, excepted_ids=(), **kwargs):
            return verdicts[expected.pr]

        # A stack is reviewed one PR per turn: turn 1 caches part 1's pass, turn 2 returns part 2.
        boards = [(PATH, {}, client, {}, [])]
        with mock.patch.object(coordinator, "load_shared", return_value={}), \
                mock.patch.object(coordinator, "log"), \
                mock.patch.object(review_result, "run_review", side_effect=runner):
            for _ in range(2):
                item = GoatItem.from_github(client.get_item(5))
                coordinator.codex_reviews({}, [(PATH, item)], ME, [(PATH, {}, client, {}, [])], False, self.state)
        rows = self.stored()
        issue_rows = [r for r in rows if r["review_sha"] is None]
        self.assertEqual([r["decision"] for r in issue_rows], ["return"])
        self.assertEqual(sorted(r["decision"] for r in rows if r["review_sha"] is not None),
                         ["pr-pass", "pr-return"])

    def test_a_turn_with_no_codex_call_records_nothing(self):
        client = self.client(prs=[])
        self.turn(client, "pass")
        self.assertEqual(self.stored(), [])


class RouteTests(unittest.TestCase):
    def test_codex_reviews_are_not_started_as_agents(self):
        launches = [{"role": "review", "label": "#5"}, {"role": "implement", "label": "#6"}]
        with mock.patch.object(coordinator, "log"):
            kept = coordinator.hold_review_launches(launches, {"review": {"provider": "codex"}})
        self.assertEqual([launch["role"] for launch in kept], ["implement"])

    def test_claude_keeps_the_review_agent(self):
        launches = [{"role": "review", "label": "#5"}]
        self.assertEqual(coordinator.hold_review_launches(launches, {}), launches)

    def test_a_review_waiting_for_codex_leaves_the_repo_slot_to_other_issues(self):
        # The stuck case: a review agent's claim expired (goat:working), review.provider is codex, and the repo allows
        # one agent. The review must not take the slot, or the plan and intake issues wait forever.
        now = datetime(2026, 12, 22, 2, 0, tzinfo=timezone.utc)
        def issue(number, stage, status, claim="", expires=None):
            return GoatItem(id=number, board_id=REPO_NAME, name="Issue " + number, url="", updated_at=UPDATED,
                            status=stage, goat_status=status, size="M", priority="next", owner_ids=[ME], claim=claim,
                            claim_expires=expires, stage=stage, labels=["stage:" + stage])
        stale = issue("78", "review", "working", claim="review|s1", expires=now - timedelta(days=4))
        candidates = [(PATH, stale), (PATH, issue("77", "plan", "ready")), (PATH, issue("120", "intake", "ready"))]
        config = {"review": {"provider": "codex"}}
        launches, skipped = coordinator.choose_launches(
            candidates, ME, set(), {}, 4, now, running_per_repo={}, max_per_repo=1, held_roles=coordinator.held_roles(config))
        self.assertEqual([(launch["item"], launch["role"]) for launch in launches], [("77", "plan")])
        self.assertIn(("#78 Issue 78", coordinator.CODEX_REVIEW_HELD), skipped)
        self.assertEqual(coordinator.held_roles({}), {})


if __name__ == "__main__":
    unittest.main()
