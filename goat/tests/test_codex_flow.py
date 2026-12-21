"""End to end, with FakeClient for GitHub and fake codex processes for the review: the Codex review (coordinator) writes its
verdict and records, and the autopilot merges only on a record that matches the PR's head and base. Covers rejection,
correction, renewed approval, a stale head, a missing result, a new push after a pass, and a stack retarget."""

import json
import os
import shutil
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from unittest import mock

from goat import autopilot, board as fb, coordinator, learning, operations, review_result
from goat.board import GoatItem
from goat.tests.fakes import UPDATED, FakeClient, raw_item
from goat.tests.test_autopilot import NOW, SHARED, items_of, pr, status

PY = sys.executable
ME = "me"
PATH = "/work/app"
H1 = "1" * 40
H2 = "2" * 40
H3 = "3" * 40
CODEX = autopilot.settings({"repos": {"me/app": "~/app"},
                            "autopilot": {"repos": ["me/app"], "requiredChecks": ["test"]},
                            "review": {"provider": "codex"}})


def evidence(lines, comment_id=50):
    return {"id": comment_id, "created_at": UPDATED, "author": ME,
            "body": fb.render_doc("Test evidence", lines)}


def spec(comment_id=51):
    return {"id": comment_id, "created_at": UPDATED, "author": ME,
            "body": fb.render_doc("Spec and plan", "The spec.")}


class Flow(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="goat-flow-")
        self.addCleanup(shutil.rmtree, self.dir, True)
        # F22: this flow writes decisions to the event log. Use a temporary one, never the developer's.
        from goat import events
        events_patch = mock.patch.object(events, "EVENTS_FILE", os.path.join(self.dir, "events.sqlite3"))
        events_patch.start()
        self.addCleanup(events_patch.stop)
        self.state = {}

    def fake(self, mode):
        """A codex that answers for the head and base it was sent, in `mode`: pass, return, or exit (nonzero)."""
        body = """
import json, sys
args = sys.argv[1:]
if {mode!r} == "exit":
    sys.exit(7)
material = json.loads(sys.stdin.read())
answer = args[args.index("--output-last-message") + 1]
doc = {{"repo": material["repo"], "pr": material["pr"], "head_sha": material["head_sha"],
        "base": material["base"], "reviewer": "codex", "verdict": "pass", "reviewer_ran_tests": False,
        "findings": []}}
if {mode!r} == "return":
    doc["verdict"] = "return"
    doc["findings"] = [{{"id": "F1", "priority": "P1", "file": "goat/x.py", "line": 4,
                         "summary": "Wrong.", "evidence": "Line 4."}}]
open(answer, "w").write(json.dumps(doc))
print(json.dumps({{"type":"turn.completed","usage":{{"input_tokens":10,"output_tokens":2,"cached_input_tokens":3}}}}))
""".format(mode=mode)
        path = os.path.join(self.dir, "codex-" + mode)
        with open(path, "w") as f:
            f.write("#!{}\n{}\n".format(PY, body))
        os.chmod(path, 0o755)
        return path

    def make(self, head=H1, base="dev", comments=None, prs=None, reviews=None):
        comments = comments if comments is not None else [evidence("- `python3 -m unittest`: pass"), spec()]
        raw = raw_item(5, stage="review", goat_status="ready", assignees=(ME,),
                       pr_url="https://github.com/me/app/pull/12", comments=comments, body="The issue.")
        client = FakeClient(raw, user={"id": ME, "name": ME})
        client.default = "dev"
        client.open_prs = prs if prs is not None else [pr(12, "goat/5-thing", base=base)]
        client.pr_reviews = reviews if reviews is not None else {
            12: self.read(12, head, base)}
        for number, read in client.pr_reviews.items():
            client.pr_statuses[number] = status(number, head=read["head_sha"], base=read["base"])
        return client

    def read(self, number, head, base, comments=()):
        return {"repo": "me/app", "number": number, "state": "OPEN", "head_sha": head, "base": base,
                "diff": "diff --git a/x b/x", "comments": list(comments)}

    def review(self, client, mode, hook=None):
        """One coordinator review of the client's issue, running the fake codex for real."""
        fake = self.fake(mode)
        original = review_result.run_review

        def runner(expected, material, supplied, excepted_ids=(), **kwargs):
            result = original(expected, material, supplied, excepted_ids, timeout=20, executable=fake,
                              environ={"PATH": os.environ["PATH"]})
            if hook:
                hook(client)
            return result

        item = GoatItem.from_github(client.get_item(5))
        with mock.patch.object(coordinator, "load_shared", return_value={}), \
                mock.patch.object(coordinator, "log") as log, \
                mock.patch.object(review_result, "run_review", side_effect=runner):
            coordinator.codex_reviews({}, [(PATH, item)], ME, [(PATH, {}, client, {}, [])], False, self.state)
        return [call[0][0] for call in log.call_args_list]

    def merge_turn(self, client):
        return autopilot.merge_ready(client, items_of(client), ME, NOW, CODEX, SHARED)

    def labels(self, client):
        return set(client.items[5]["labels"])

    def notes(self, client, marker):
        return [c["body"] for c in client.items[5]["comments"] if marker in c["body"]]

    def correct(self, client, head, lines="- `python3 -m unittest`: pass"):
        """What Implement does after a return: a new head, fresh evidence, back to review."""
        client.pr_reviews[12]["head_sha"] = head
        client.pr_statuses[12]["head_sha"] = head
        client.items[5]["comments"] = [c for c in client.items[5]["comments"]
                                       if "Test evidence" not in c["body"]] + [evidence(lines, comment_id=70)]
        client.set_labels(5, add=["stage:review", "goat:ready"], remove=["stage:implement"])


class RejectionAndRenewedApproval(Flow):
    def test_rejection_then_correction_then_renewed_approval_merges_the_new_head(self):
        client = self.make()
        self.review(client, "return")
        self.assertIn("stage:implement", self.labels(client))
        self.assertIn("goat:ready", self.labels(client))
        self.assertEqual(self.merge_turn(client), [])
        self.assertEqual(client.merged, [])
        self.assertEqual(learning.report()["reviewed_revisions"], 1)
        self.assertEqual(learning.report()["themes"][0]["theme"], "unclassified")

        self.correct(client, H2)
        self.review(client, "pass")
        self.assertIn("goat:merge-review", self.labels(client))
        records = autopilot.parse_records(client.items[5]["comments"], ME)
        self.assertEqual(records[-1], {"pr": 12, "head": H2, "base": "dev"})

        self.merge_turn(client)
        self.assertEqual(client.merged, [(12, "squash")])
        self.assertEqual(client.merged_heads[12], H2)
        self.assertEqual(learning.report()["reviewed_revisions"], 2)
        rows = operations.read_runs()
        self.assertEqual(len(rows), 2)
        self.assertEqual(sum(r["input_tokens"] for r in rows), 20)
        self.assertTrue(all(r["reported"] is None for r in rows))

    def test_a_failing_test_in_the_evidence_returns_even_when_codex_passes(self):
        client = self.make(comments=[evidence("- `python3 -m unittest`: fail"), spec()])
        self.review(client, "pass")
        self.assertIn("stage:implement", self.labels(client))
        self.assertEqual(self.merge_turn(client), [])
        self.assertEqual(client.merged, [])


class StaleAndMissing(Flow):
    def test_a_head_that_moves_during_the_review_writes_nothing_and_the_next_review_passes(self):
        client = self.make()

        def push(c):
            c.pr_reviews[12]["head_sha"] = H2
            c.pr_statuses[12]["head_sha"] = H2

        before = len(client.writes)
        lines = self.review(client, "pass", hook=push)
        self.assertEqual(len(client.writes), before)
        self.assertIn("moved during the review", lines[0])
        self.assertEqual(learning.report()["reviewed_revisions"], 0)
        self.assertIn("goat:ready", self.labels(client))

        self.review(client, "pass")
        self.assertIn("goat:merge-review", self.labels(client))
        self.merge_turn(client)
        self.assertEqual(client.merged_heads[12], H2)

    def test_budget_holds_codex_without_running_or_writing(self):
        client = self.make()
        item = GoatItem.from_github(client.get_item(5))
        config = {"budgets": {"dailyUsd": 0, "reservationUsd": {"codex": 1, "claude": 1}}}
        before = len(client.writes)
        with mock.patch.object(review_result, "run_review") as run:
            result = coordinator.codex_review_item(client, item, ME, {}, self.state, config=config)
        run.assert_not_called()
        self.assertIn("budget", result)
        self.assertEqual(before, len(client.writes))
        self.assertEqual(operations.read_runs(), [])

    def test_a_missing_result_never_reaches_the_merge(self):
        client = self.make()
        self.review(client, "exit")
        self.assertEqual(learning.report()["reviewed_revisions"], 0)
        self.assertIn("goat:answer-question", self.labels(client))
        self.assertNotIn("goat:merge-review", self.labels(client))
        self.assertEqual(autopilot.parse_records(client.items[5]["comments"], ME), [])
        self.merge_turn(client)
        self.assertEqual(client.merged, [])

    def test_a_new_push_after_a_pass_is_refused_and_sent_back_to_review(self):
        client = self.make()
        self.review(client, "pass")
        self.assertIn("goat:merge-review", self.labels(client))
        # A push lands on the PR with no review of it.
        client.pr_reviews[12]["head_sha"] = H3
        client.pr_statuses[12]["head_sha"] = H3
        self.merge_turn(client)
        self.assertEqual(client.merged, [])
        self.assertIn(autopilot.REVIEW_AGAIN_MARKER, client.items[5]["comments"][-1]["body"])
        self.assertIn("goat:ready", self.labels(client))
        self.assertIn("stage:review", self.labels(client))
        # Review runs on the new head, and only then does it merge.
        self.review(client, "pass")
        self.merge_turn(client)
        self.assertEqual(client.merged_heads[12], H3)


class StackRetarget(Flow):
    def test_a_stack_is_reviewed_per_part_and_a_retarget_needs_a_fresh_review(self):
        upper = pr(13, "goat/5-part-2", base="goat/5-thing")
        client = self.make(prs=[pr(12, "goat/5-thing", base="dev"), upper], reviews={
            12: self.read(12, H1, "dev"), 13: self.read(13, H3, "goat/5-thing")})
        client.pr_statuses[13] = status(13, head=H3, base="goat/5-thing")
        self.review(client, "pass")
        self.assertNotIn("goat:merge-review", self.labels(client))  # one part per turn
        self.review(client, "pass")
        self.assertIn("goat:merge-review", self.labels(client))
        records = autopilot.parse_records(client.items[5]["comments"], ME)
        self.assertEqual({(r["pr"], r["head"]) for r in records}, {(12, H1), (13, H3)})

        self.merge_turn(client)
        self.assertEqual(client.merged, [(12, "merge")])

        # The part below is in: the upper part is re-targeted to dev, and that sends it back to review.
        client.merged_prs = [dict(pr(12, "goat/5-thing"), merge_commit="abc")]
        self.merge_turn(client)
        self.assertEqual(client.retargeted, [(13, "dev")])
        self.assertIn("goat:ready", self.labels(client))
        self.assertIn("stage:review", self.labels(client))
        self.assertEqual(client.merged, [(12, "merge")])

        # Review of the re-targeted part runs on its new base, and only then does it merge.
        client.pr_reviews[13]["base"] = "dev"
        client.pr_statuses[13]["base"] = "dev"
        self.review(client, "pass")
        self.assertIn("goat:merge-review", self.labels(client))
        self.merge_turn(client)
        self.assertEqual(client.merged, [(12, "merge"), (13, "merge")])
        self.assertEqual(client.merged_heads[13], H3)


if __name__ == "__main__":
    unittest.main()
