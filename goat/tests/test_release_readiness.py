"""The release audit is a read-only, fail-closed diagnostic; no live GitHub calls."""
import copy
import io
import json
import unittest
from contextlib import redirect_stdout, redirect_stderr
from unittest import mock

from goat import cli, github, release_readiness as readiness

HEAD, BASE = "a" * 40, "b" * 40
CHECKS = ["Tests (Python 3.10)", "Tests (Python 3.14)"]
REVIEWER = "Independent-Reviewer"
REPO = "me/app"


def revision():
    return {"number": 7, "state": "open", "draft": False, "user": {"login": "author"},
            "head": {"sha": HEAD}, "base": {"sha": BASE, "ref": "main", "repo": {"full_name": REPO}}}


def protection():
    return {"required_status_checks": {"strict": True, "contexts": CHECKS.copy()},
            "required_pull_request_reviews": {"required_approving_review_count": 1,
                                              "dismiss_stale_reviews": True, "require_last_push_approval": True},
            "enforce_admins": {"enabled": True}, "allow_force_pushes": {"enabled": False}}


def review(state="APPROVED", head=HEAD, user=REVIEWER, base=BASE):
    return {"user": {"login": user}, "state": state, "commit_id": head, "submitted_at": "2026-12-21T16:00:00Z",
            "body": "Reviewed the code.\ngoat-release-review: {} {} main".format(head, base)}


class FakeAuditClient:
    repo = REPO

    def __init__(self):
        self.revision = revision()
        self.second = None
        self.calls = 0
        self.status = {"head_sha": HEAD, "base": "main", "state": "OPEN", "draft": False, "mergeable": "MERGEABLE",
                       "checks": [{"name": n, "status": "COMPLETED", "conclusion": "SUCCESS"} for n in CHECKS]}
        self.reviews = [review()]
        self.protection = protection()
        self.base_tip = BASE
        self.contains_base = True
        self.tip_calls = 0
        self.moved_tip = None

    def release_revision(self, number):
        self.calls += 1
        return copy.deepcopy(self.second if self.calls > 1 and self.second is not None else self.revision)

    def pr_status(self, number):
        return copy.deepcopy(self.status)

    def release_reviews(self, number):
        return copy.deepcopy(self.reviews)

    def release_base_tip(self, branch):
        self.tip_calls += 1
        return self.moved_tip if self.tip_calls > 1 and self.moved_tip else self.base_tip

    def release_contains_base(self, base, head):
        if isinstance(self.contains_base, Exception):
            raise self.contains_base
        return self.contains_base

    def branch_protection(self, branch):
        if isinstance(self.protection, Exception):
            raise self.protection
        return copy.deepcopy(self.protection)


class ReleaseAuditTests(unittest.TestCase):
    def setUp(self):
        self.client = FakeAuditClient()

    def audit(self, reviewers=None, checks=None):
        return readiness.audit(self.client, 7, reviewers or [REVIEWER], checks or CHECKS)

    def hold(self):
        result = self.audit()
        self.assertEqual(result["status"], "hold")
        self.assertTrue(result["holds"])
        return result

    def test_all_checks_and_exact_independent_approval(self):
        result = self.audit()
        self.assertEqual(result["status"], "checks_passed")
        self.assertEqual(result["version"], 1)
        self.assertEqual(result["approvals"], [REVIEWER.lower()])
        self.assertEqual(self.client.calls, 2)
        self.assertEqual(result["holds"], [])

    def test_author_even_if_allowlisted_does_not_count(self):
        self.client.revision["user"]["login"] = REVIEWER.upper()
        self.assertIn("No trusted independent approval", " ".join(self.hold()["holds"]))

    def test_missing_untrusted_stale_or_wrong_base_approval(self):
        for reviews in ([], [review(user="stranger")], [review(head="c"*40)], [review(base="c"*40)],
                        [dict(review(), body="Reviewed but no pin")], [review("COMMENTED")]):
            self.client.reviews = reviews
            self.assertFalse(self.hold()["approvals"])

    def test_later_request_or_dismissal_revokes_prior_approval(self):
        for state in ("CHANGES_REQUESTED", "DISMISSED"):
            self.client.reviews = [review(), review(state)]
            self.assertFalse(self.hold()["approvals"])

    def test_comment_does_not_revoke_approval(self):
        self.client.reviews.append(review("COMMENTED"))
        self.assertEqual(self.audit()["status"], "checks_passed")

    def test_other_reviewer_request_blocks(self):
        self.client.reviews.append(review("CHANGES_REQUESTED", user="other"))
        self.assertIn("other", " ".join(self.hold()["holds"]))

    def test_bad_checks(self):
        for conclusion in ("SKIPPED", "NEUTRAL", "FAILURE", "CANCELLED", None):
            self.client.status["checks"][0]["conclusion"] = conclusion
            self.assertEqual(self.hold()["checks"][CHECKS[0]], "not successful")

    def test_missing_pending_and_duplicate_check(self):
        self.client.status["checks"][0]["status"] = "IN_PROGRESS"
        self.assertEqual(self.hold()["checks"][CHECKS[0]], "not successful")
        self.client.status["checks"].append(copy.deepcopy(self.client.status["checks"][0]))
        self.assertEqual(self.hold()["checks"][CHECKS[0]], "ambiguous")
        self.client.status["checks"] = self.client.status["checks"][1:2]
        self.assertEqual(self.hold()["checks"][CHECKS[0]], "missing")

    def test_commit_status_success(self):
        self.client.status["checks"][0] = {"context": CHECKS[0], "state": "SUCCESS"}
        self.assertEqual(self.audit()["status"], "checks_passed")

    def test_all_classic_required_checks_and_review_count_are_considered(self):
        self.client.protection["required_status_checks"]["contexts"].append("Lint")
        self.client.protection["required_pull_request_reviews"]["required_approving_review_count"] = 2
        result = self.hold()
        self.assertEqual(result["checks"]["Lint"], "missing")
        self.assertIn("Not enough exact-revision", " ".join(result["holds"]))

    def test_missing_protection_is_not_a_pass(self):
        self.client.protection = github.ItemNotFound("not accessible")
        self.assertIn("unavailable", " ".join(self.hold()["holds"]))

    def test_missing_strict_admin_bypass_or_stale_review_rule(self):
        self.client.protection["required_status_checks"]["strict"] = False
        self.client.protection["required_pull_request_reviews"]["dismiss_stale_reviews"] = False
        self.client.protection["enforce_admins"]["enabled"] = False
        self.client.protection["required_pull_request_reviews"]["bypass_pull_request_allowances"] = {"users": ["owner"]}
        result = self.hold()
        for key in ("up_to_date", "dismiss_stale", "administrators", "no_listed_pr_bypass"):
            self.assertFalse(result["protection"][key])

    def test_race_and_retarget(self):
        for key in ("head", "base"):
            for name in ("sha",):
                self.client.second = revision()
                self.client.second[key][name] = "c" * 40
                self.client.calls = 0
                self.assertIn("changed while reading", " ".join(self.hold()["holds"]))
        self.client.second = revision()
        self.client.second["base"]["ref"] = "dev"
        self.client.calls = 0
        self.assertIn("changed while reading", " ".join(self.hold()["holds"]))

    def test_behind_base_or_unavailable_comparison_holds(self):
        for contains in (False, github.GitHubError("not accessible")):
            self.client.contains_base = contains
            self.assertTrue(any("base" in h for h in self.hold()["holds"]))

    def test_stale_base_and_target_moves_during_audit(self):
        self.client.base_tip = "c" * 40
        self.assertIn("current target branch tip", " ".join(self.hold()["holds"]))
        self.client.base_tip = BASE
        self.client.tip_calls = 0
        self.client.moved_tip = "c" * 40
        self.assertIn("final read", " ".join(self.hold()["holds"]))

    def test_malformed_decisive_review_does_not_reuse_an_old_approval(self):
        self.client.reviews += [dict(review("CHANGES_REQUESTED"), submitted_at=None)]
        self.assertFalse(self.hold()["approvals"])

    def test_closed_draft_conflict_and_unavailable_identity(self):
        self.client.revision["state"] = "closed"
        self.hold()
        self.client.revision["state"] = "open"
        self.client.revision["draft"] = True
        self.hold()
        self.client.revision["draft"] = False
        self.client.status["mergeable"] = "CONFLICTING"
        self.hold()
        self.client.revision["base"]["sha"] = None
        self.assertIn("identity", " ".join(self.hold()["holds"]))

    def test_cli_json_and_exit_codes(self):
        args = ["release-check", "--repo", REPO, "--pr", "7", "--reviewer", REVIEWER,
                "--check", CHECKS[0], "--check", CHECKS[1], "--json"]
        with mock.patch.object(cli, "GitHubClient", return_value=self.client), redirect_stdout(io.StringIO()) as out:
            self.assertEqual(cli.main(args), 0)
        self.assertEqual(json.loads(out.getvalue())["status"], "checks_passed")
        self.client.reviews = []
        with mock.patch.object(cli, "GitHubClient", return_value=self.client), redirect_stdout(io.StringIO()) as out:
            self.assertEqual(cli.main(args), 1)
        self.assertEqual(json.loads(out.getvalue())["status"], "hold")

    def test_invalid_repo_does_not_request_github(self):
        self.client.repo = "bad/../../repo"
        with self.assertRaises(ValueError):
            self.audit()
        self.assertEqual(self.client.calls, 0)

    def test_only_get_endpoints_and_branch_escaping(self):
        calls = []
        def runner(args, body=None):
            calls.append((args, body))
            return "[]" if "--paginate" in args else "{}"
        client = github.GitHubClient(REPO, runner=runner)
        client.release_revision(9)
        client.release_reviews(9)
        client.branch_protection("release/next")
        client.release_base_tip("release/next")
        client.release_contains_base(BASE, HEAD)
        self.assertEqual(calls[0][0], ["api", "-X", "GET", "repos/me/app/pulls/9"])
        self.assertEqual(calls[1][0], ["api", "-X", "GET", "repos/me/app/pulls/9/reviews?per_page=100",
                                      "--paginate", "--slurp"])
        self.assertEqual(calls[2][0], ["api", "-X", "GET", "repos/me/app/branches/release%2Fnext/protection"])
        self.assertEqual(calls[3][0], ["api", "-X", "GET", "repos/me/app/branches/release%2Fnext"])
        self.assertEqual(calls[4][0], ["api", "-X", "GET", "repos/me/app/compare/" + BASE + "..." + HEAD + "?per_page=1"])
        self.assertTrue(all(body is None for _, body in calls))
