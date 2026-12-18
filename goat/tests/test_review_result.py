"""Tests for goat/review_result.py: the schema, supplied evidence, exceptions, the judgement, and full review runs against
fake Codex processes on disk. No network, no model, no GitHub."""

import json
import os
import shutil
import sys
import tempfile
import unittest

from goat import providers, review_result as rr
from goat.providers import CodexResult

PY = sys.executable
SHA = "a" * 40
EXPECTED = rr.Expected(repo="me/app", pr=12, head_sha=SHA, base="main")
PASSED = [{"command": "python3 -m unittest", "result": "pass"}]


def good(**changes):
    doc = {
        "repo": "me/app", "pr": 12, "head_sha": SHA, "base": "main", "reviewer": "codex", "verdict": "pass",
        "reviewer_ran_tests": False, "findings": [],
    }
    doc.update(changes)
    return doc


def finding(fid="F1", priority="P3", line=None):
    return {"id": fid, "priority": priority, "file": "goat/x.py", "line": line, "summary": "A thing.",
            "evidence": "Seen at line 3."}


def outcome(doc=None, text=None, returncode=0, timed_out=False):
    message = text if text is not None else (None if doc is None else json.dumps(doc))
    return CodexResult(returncode, message, timed_out, "")


class SchemaTests(unittest.TestCase):
    def assertInvalid(self, doc):
        with self.assertRaises(rr.ReviewError):
            rr.parse_result(json.dumps(doc))

    def test_a_good_result_parses(self):
        review = rr.parse_result(json.dumps(good(findings=[finding()])))
        self.assertEqual((review.repo, review.pr, review.verdict), ("me/app", 12, "pass"))

    def test_every_field_is_required(self):
        for key in good():
            doc = good()
            del doc[key]
            self.assertInvalid(doc)

    def test_test_results_are_not_a_reviewer_field_any_more(self):
        self.assertInvalid(good(test_evidence=PASSED))

    def test_codex_must_say_it_ran_no_tests(self):
        self.assertInvalid(good(reviewer_ran_tests=True))
        self.assertInvalid(good(reviewer_ran_tests=0))
        self.assertInvalid(good(reviewer_ran_tests="false"))

    def test_unknown_fields_are_refused_at_every_level(self):
        self.assertInvalid(good(extra=1))
        self.assertInvalid(good(findings=[dict(finding(), extra=1)]))

    def test_identity_fields_are_strict(self):
        self.assertInvalid(good(head_sha="A" * 40))
        self.assertInvalid(good(head_sha="a" * 39))
        self.assertInvalid(good(head_sha=SHA + "\n"))
        self.assertInvalid(good(pr=True))
        self.assertInvalid(good(pr="12"))
        self.assertInvalid(good(pr=0))
        self.assertInvalid(good(repo="me"))
        self.assertInvalid(good(repo="me/app\n"))
        self.assertInvalid(good(base="-rm"))
        self.assertInvalid(good(reviewer="Codex"))
        self.assertInvalid(good(verdict="approve"))

    def test_findings_are_strict(self):
        self.assertInvalid(good(findings=[finding(priority="P5")]))
        self.assertInvalid(good(findings=[finding(fid="1")]))
        self.assertInvalid(good(findings=[finding(line=True)]))
        self.assertInvalid(good(findings=[finding(line=0)]))
        self.assertInvalid(good(findings=[dict(finding(), summary="")]))
        self.assertInvalid(good(findings=[finding("F1"), finding("F1")]))
        self.assertInvalid(good(findings=[finding("F%d" % i) for i in range(1, 52)]))

    def test_a_null_line_is_allowed(self):
        rr.parse_result(json.dumps(good(findings=[finding(line=None)])))

    def test_non_json_and_non_objects_are_refused(self):
        for text in ("not json", "[]", "null", "", None):
            with self.assertRaises(rr.ReviewError):
                rr.parse_result(text)


class SuppliedEvidenceTests(unittest.TestCase):
    def test_each_line_is_a_test(self):
        found = rr.parse_supplied_tests("- `python3 -m unittest`: pass\n- `make lint`: not_run\n")
        self.assertEqual(found, [{"command": "python3 -m unittest", "result": "pass"},
                                 {"command": "make lint", "result": "not_run"}])

    def test_an_empty_section_is_no_evidence(self):
        self.assertEqual(rr.parse_supplied_tests(""), [])

    def test_a_malformed_line_is_an_error_not_a_dropped_test(self):
        for text in ("- `t`: passed", "- t: pass", "- `t`: fail extra", "some prose"):
            with self.assertRaises(rr.ReviewError):
                rr.parse_supplied_tests(text)


class ExceptionTests(unittest.TestCase):
    def comment(self, body, author="me"):
        return {"author": author, "body": body}

    def test_the_owners_line_for_this_sha_excepts_the_finding(self):
        found = rr.parse_exceptions([self.comment("goat-exception: F2 " + SHA)], "me", SHA)
        self.assertEqual(found, {"F2"})

    def test_another_author_cannot_excuse_a_finding(self):
        found = rr.parse_exceptions([self.comment("goat-exception: F2 " + SHA, author="reviewer")], "me", SHA)
        self.assertEqual(found, set())

    def test_an_exception_for_another_sha_does_not_carry_over(self):
        found = rr.parse_exceptions([self.comment("goat-exception: F2 " + "b" * 40)], "me", SHA)
        self.assertEqual(found, set())

    def test_the_line_must_stand_alone(self):
        found = rr.parse_exceptions([self.comment("Please goat-exception: F2 " + SHA)], "me", SHA)
        self.assertEqual(found, set())

    def test_several_lines_and_comments_add_up(self):
        found = rr.parse_exceptions([self.comment("goat-exception: F2 " + SHA + "\ngoat-exception: F5 " + SHA),
                                     self.comment("goat-exception: F9 " + SHA)], "me", SHA)
        self.assertEqual(found, {"F2", "F5", "F9"})


class JudgementTests(unittest.TestCase):
    def judge(self, doc, supplied=PASSED, excepted=()):
        return rr.judge(outcome(doc), EXPECTED, supplied, excepted)

    def test_a_clean_pass_with_passing_supplied_tests_is_eligible(self):
        self.assertEqual(self.judge(good()).action, "pass")

    def test_p3_and_p4_are_advisory(self):
        self.assertEqual(self.judge(good(findings=[finding("F1", "P3"), finding("F2", "P4")])).action, "pass")

    def test_p0_or_p1_returns_for_fixes(self):
        for priority in ("P0", "P1"):
            judgement = self.judge(good(verdict="return", findings=[finding("F1", priority)]))
            self.assertEqual(judgement.action, "return")
            self.assertEqual(judgement.findings[0]["priority"], priority)

    def test_a_failed_supplied_test_returns_whatever_codex_says(self):
        failed = [{"command": "t", "result": "fail"}]
        self.assertEqual(self.judge(good(verdict="return"), supplied=failed).action, "return")
        self.assertEqual(self.judge(good(), supplied=failed).action, "return")

    def test_pass_without_supplied_evidence_holds(self):
        judgement = self.judge(good(), supplied=[])
        self.assertEqual(judgement.action, "hold")
        self.assertIn("Test evidence", judgement.reason)

    def test_not_run_or_partial_supplied_evidence_holds(self):
        self.assertEqual(self.judge(good(), supplied=[{"command": "t", "result": "not_run"}]).action, "hold")

    def test_p2_holds_and_names_the_finding_and_the_sha(self):
        judgement = self.judge(good(findings=[finding("F1", "P2")]))
        self.assertEqual(judgement.action, "hold")
        self.assertIn("F1", judgement.reason)
        self.assertIn(SHA, judgement.reason)

    def test_an_excepted_p2_passes(self):
        self.assertEqual(self.judge(good(findings=[finding("F1", "P2")]), excepted={"F1"}).action, "pass")

    def test_an_exception_for_another_p2_does_not_pass_this_one(self):
        doc = good(findings=[finding("F1", "P2"), finding("F2", "P2")])
        judgement = self.judge(doc, excepted={"F1"})
        self.assertEqual(judgement.action, "hold")
        self.assertIn("F2", judgement.reason)
        self.assertNotIn("F1", judgement.reason)

    def test_pass_with_a_blocking_finding_returns_it_for_fixes(self):
        self.assertEqual(self.judge(good(findings=[finding("F1", "P0")])).action, "return")

    def test_return_with_nothing_blocking_holds(self):
        self.assertEqual(self.judge(good(verdict="return", findings=[finding("F1", "P3")])).action, "hold")

    def test_stale_head_or_base_or_pr_holds(self):
        for other in (rr.Expected("me/app", 12, "b" * 40, "main"), rr.Expected("me/app", 12, SHA, "feature/x"),
                      rr.Expected("me/app", 13, SHA, "main")):
            judgement = rr.judge(outcome(good()), other, PASSED)
            self.assertEqual(judgement.action, "hold")
            self.assertIn("stale", judgement.reason)

    def test_timeout_nonzero_and_silence_hold(self):
        self.assertEqual(rr.judge(CodexResult(None, None, True, ""), EXPECTED, PASSED).action, "hold")
        self.assertIn("code 3", rr.judge(outcome(good(), returncode=3), EXPECTED, PASSED).reason)
        self.assertEqual(rr.judge(CodexResult(0, None, False, ""), EXPECTED, PASSED).action, "hold")
        self.assertEqual(rr.judge(CodexResult(0, "  ", False, ""), EXPECTED, PASSED).action, "hold")

    def test_malformed_results_hold_with_a_reason(self):
        judgement = rr.judge(outcome(text="I think it's fine"), EXPECTED, PASSED)
        self.assertEqual(judgement.action, "hold")
        self.assertIn("malformed", judgement.reason)


class MaterialTests(unittest.TestCase):
    def test_material_is_one_json_document_with_the_supplied_evidence_separate(self):
        doc = json.loads(rr.build_material(EXPECTED, "issue", "spec", "", [], "diff", PASSED))
        self.assertEqual((doc["repo"], doc["pr"], doc["head_sha"], doc["base"]), ("me/app", 12, SHA, "main"))
        self.assertEqual(doc["supplied_test_evidence"], PASSED)

    def test_the_prompt_forbids_claiming_tests_were_run(self):
        self.assertIn("cannot run tests", rr.REVIEW_PROMPT)
        self.assertIn("reviewer_ran_tests", rr.REVIEW_PROMPT)


class FakeCodexTests(unittest.TestCase):
    """Runs review_result.run_review against a fake codex script that answers in a chosen way."""

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="goat-review-fake-")
        self.addCleanup(shutil.rmtree, self.dir, True)

    def fake(self, mode, head_sha=SHA):
        body = """
import json, os, sys, time
args = sys.argv[1:]
mode = {mode!r}
if mode == "sleep":
    time.sleep(60)
if mode == "exit":
    sys.exit(7)
if "--output-schema" not in args:
    sys.exit(5)
schema = json.load(open(args[args.index("--output-schema") + 1]))
if schema.get("additionalProperties") is not False or "reviewer_ran_tests" not in schema["required"]:
    sys.exit(6)
if any(k.startswith(("GH_", "GITHUB_")) for k in os.environ):
    sys.exit(3)
material = json.loads(sys.stdin.read())
answer = args[args.index("--output-last-message") + 1]
if mode == "silent":
    sys.exit(0)
if mode == "garbage":
    open(answer, "w").write("looks fine to me")
    sys.exit(0)
doc = {{"repo": material["repo"], "pr": material["pr"], "head_sha": {head!r}, "base": material["base"],
        "reviewer": "codex", "verdict": "pass", "reviewer_ran_tests": False, "findings": []}}
if mode == "return":
    doc["verdict"] = "return"
    doc["findings"] = [{{"id": "F1", "priority": "P1", "file": "goat/x.py", "line": 4,
                         "summary": "Wrong.", "evidence": "Line 4."}}]
open(answer, "w").write(json.dumps(doc))
""".format(mode=mode, head=head_sha)
        path = os.path.join(self.dir, "codex-" + mode)
        with open(path, "w") as f:
            f.write("#!{}\n{}\n".format(PY, body))
        os.chmod(path, 0o755)
        return path

    def review(self, mode, timeout=20, head_sha=SHA, environ=None):
        material = rr.build_material(EXPECTED, "issue", "spec", "", [], "diff", PASSED)
        env = environ if environ is not None else {"PATH": os.environ["PATH"]}
        return rr.run_review(EXPECTED, material, PASSED, (), timeout=timeout, executable=self.fake(mode, head_sha),
                             environ=env)

    def test_a_clean_run_passes(self):
        self.assertEqual(self.review("pass").action, "pass")

    def test_a_return_run_returns_for_fixes(self):
        self.assertEqual(self.review("return").action, "return")

    def test_a_stale_run_holds(self):
        self.assertIn("stale", self.review("pass", head_sha="c" * 40).reason)

    def test_a_nonzero_exit_holds(self):
        self.assertIn("code 7", self.review("exit").reason)

    def test_silence_and_garbage_hold(self):
        self.assertEqual(self.review("silent").action, "hold")
        self.assertIn("malformed", self.review("garbage").reason)

    def test_a_timeout_holds(self):
        judgement = self.review("sleep", timeout=1)
        self.assertEqual(judgement.action, "hold")
        self.assertIn("timed out", judgement.reason)

    def test_github_credentials_never_reach_the_review(self):
        env = {"PATH": os.environ["PATH"], "GH_TOKEN": "x", "GITHUB_TOKEN": "y"}
        # The fake exits 3 if a GH_ or GITHUB_ variable arrives, so a pass proves none did.
        self.assertEqual(self.review("pass", environ=env).action, "pass")

    def test_a_missing_codex_holds_and_does_not_raise(self):
        material = rr.build_material(EXPECTED, "i", "s", "", [], "d", PASSED)
        judgement = rr.run_review(EXPECTED, material, PASSED, (), executable=os.path.join(self.dir, "absent"),
                                  environ={"PATH": ""})
        self.assertEqual(judgement.action, "hold")
        self.assertIn("could not start", judgement.reason)


if __name__ == "__main__":
    unittest.main()
