"""Read-only owner audit of one PR; never authorizes or performs a merge.

GitHub rulesets, actor bypass and reviewer authorship cannot be proven by this
snapshot. The owner supplies trusted reviewer identities and CI check names.
"""
import re

from goat.github import GitHubError

SHA = re.compile(r"[a-f0-9]{40}")
REPO = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
LOGIN = re.compile(r"[A-Za-z0-9-]+(?:\[bot\])?")
MAX_CHECK_LENGTH = 200


def _obj(value):
    return value if isinstance(value, dict) else {}


def _sha(value):
    return isinstance(value, str) and SHA.fullmatch(value) is not None


def validate(repo, reviewers, names):
    if (not isinstance(repo, str) or not REPO.fullmatch(repo) or
            any(part in (".", "..") for part in repo.split("/"))):
        raise ValueError("provide a repository as owner/name")
    if not reviewers or any(not LOGIN.fullmatch(value) for value in reviewers):
        raise ValueError("provide at least one trusted GitHub reviewer login")
    if not names or any(not name.strip() or len(name) > MAX_CHECK_LENGTH or
                        any(ord(c) < 32 or ord(c) == 127 for c in name) for name in names):
        raise ValueError("provide at least one exact required CI check name")
    if len(set(names)) != len(names) or len({r.lower() for r in reviewers}) != len(reviewers):
        raise ValueError("duplicate reviewer or check name")


def revision(raw):
    raw = _obj(raw)
    head, base, user = (_obj(raw.get(key)) for key in ("head", "base", "user"))
    return {"head": head.get("sha"), "base_sha": base.get("sha"), "base": base.get("ref"),
            "author": user.get("login"), "state": raw.get("state"), "draft": raw.get("draft"),
            "base_repo": _obj(base.get("repo")).get("full_name"), "number": raw.get("number")}


def review_line(rev):
    return "goat-release-review: {} {} {}".format(rev["head"], rev["base_sha"], rev["base"])


def _required_names(checks):
    checks = _obj(checks)
    contexts = checks.get("contexts")
    required = set(c for c in contexts if isinstance(c, str)) if isinstance(contexts, list) else set()
    entries = checks.get("checks")
    for check in entries if isinstance(entries, list) else []:
        ctx = _obj(check).get("context")
        if isinstance(ctx, str):
            required.add(ctx)
    return required


def _protection(raw, names):
    raw = _obj(raw)
    checks = _obj(raw.get("required_status_checks"))
    reviews = _obj(raw.get("required_pull_request_reviews"))
    required = _required_names(checks)
    count = reviews.get("required_approving_review_count")
    bypass = _obj(reviews.get("bypass_pull_request_allowances"))
    return {
        "required_ci": set(names).issubset(required),
        "up_to_date": checks.get("strict") is True,
        "require_approval": type(count) is int and count >= 1,
        "dismiss_stale": reviews.get("dismiss_stale_reviews") is True,
        "last_push_approval": reviews.get("require_last_push_approval") is True,
        "administrators": _obj(raw.get("enforce_admins")).get("enabled") is True,
        "no_listed_pr_bypass": not any(bypass.values()),
        "no_force_push": _obj(raw.get("allow_force_pushes")).get("enabled") is False,
    }


def _checks(rollup, names):
    if not isinstance(rollup, list):
        return {name: "unavailable" for name in names}
    states = {}
    for name in names:
        matches = [c for c in rollup if isinstance(c, dict) and
                   (c.get("name") or c.get("context")) == name]
        if not matches:
            states[name] = "missing"
        elif len(matches) != 1:
            # Do not guess which of duplicate-name runs or providers is authoritative.
            states[name] = "ambiguous"
        else:
            c = matches[0]
            if "context" in c:
                states[name] = "pass" if c.get("state") == "SUCCESS" else "not successful"
            else:
                states[name] = ("pass" if c.get("status") == "COMPLETED" and
                                c.get("conclusion") == "SUCCESS" else "not successful")
    return states


def _approvals(reviews, rev, trusted):
    if not isinstance(reviews, list) or any(not isinstance(r, dict) for r in reviews):
        return [], ["review data unavailable"]
    latest = {}
    for review in reviews:
        login = _obj(review.get("user")).get("login")
        state = review.get("state")
        if state in ("APPROVED", "CHANGES_REQUESTED", "DISMISSED"):
            if not isinstance(login, str) or not login or not review.get("submitted_at"):
                return [], ["decisive review has incomplete identity or timestamp"]
            latest[login.lower()] = review
    author = rev["author"].lower()
    line = review_line(rev)
    approved, blocked = [], []
    for login, review in latest.items():
        if review["state"] == "CHANGES_REQUESTED":
            blocked.append(login)
        if (login in trusted and login != author and review["state"] == "APPROVED" and
                review.get("commit_id") == rev["head"] and
                isinstance(review.get("body"), str) and line in review["body"].splitlines()):
            approved.append(login)
    return sorted(approved), sorted(blocked)


def audit(client, number, reviewers, names):
    """Return a versioned snapshot, with explicit holds for missing or moving evidence."""
    validate(client.repo, reviewers, names)
    rev = revision(client.release_revision(number))
    report = {"version": 1, "repo": client.repo, "pr": number, "revision": rev,
              "checks": {}, "protection": {}, "approvals": [], "expected_review_line": None,
              "holds": [], "status": "hold",
              "note": "Read-only snapshot, not permission to merge. Rulesets and reviewer authorship are not verified."}
    holds = report["holds"]
    if (not _sha(rev["head"]) or not _sha(rev["base_sha"]) or not isinstance(rev["base"], str)
            or not rev["base"] or not isinstance(rev["author"], str) or not rev["author"]
            or not isinstance(rev["base_repo"], str) or rev["base_repo"].lower() != client.repo.lower()
            or rev["number"] != number):
        holds.append("PR identity or exact revision unavailable")
        return report
    if rev["state"] != "open" or rev["draft"] is not False:
        holds.append("PR must be open and not a draft")
    report["expected_review_line"] = review_line(rev)
    try:
        if client.release_base_tip(rev["base"]) != rev["base_sha"]:
            holds.append("PR base commit does not match the current target branch tip")
        if not client.release_contains_base(rev["base_sha"], rev["head"]):
            holds.append("PR head does not include the exact current base commit")
    except GitHubError:
        holds.append("Could not verify base branch freshness and ancestry")
    status = _obj(client.pr_status(number))
    if (status.get("head_sha") != rev["head"] or status.get("base") != rev["base"] or
            status.get("state") != "OPEN" or status.get("draft") is not False):
        holds.append("PR status does not match the open, non-draft revision")
    if status.get("mergeable") != "MERGEABLE":
        holds.append("GitHub does not report the PR as mergeable")
    trusted = {r.lower() for r in reviewers}
    approved, blocked = _approvals(client.release_reviews(number), rev, trusted)
    report["approvals"] = approved
    if not approved:
        holds.append("No trusted independent approval of this exact head and base")
    if blocked:
        holds.append("Changes requested or review evidence unavailable: " + ", ".join(blocked))
    all_names = set(names)
    try:
        protection = client.branch_protection(rev["base"])
    except GitHubError:
        holds.append("Classic branch protection unavailable (check access or rulesets in GitHub)")
    else:
        report["protection"] = _protection(protection, names)
        all_names.update(_required_names(_obj(protection).get("required_status_checks")))
        approval_count = _obj(_obj(protection).get("required_pull_request_reviews")).get("required_approving_review_count")
        if type(approval_count) is int and len(approved) < approval_count:
            holds.append("Not enough exact-revision trusted approvals for the configured review count")
        for key, passed in report["protection"].items():
            if not passed:
                holds.append("Classic branch protection: " + key.replace("_", " ") + " not confirmed")
    report["checks"] = _checks(status.get("checks"), sorted(all_names))
    for name, state in report["checks"].items():
        if state != "pass":
            holds.append("CI {}: {}".format(name, state))
    again = revision(client.release_revision(number))
    if rev != again:
        holds.append("PR changed while reading; rerun the audit")
    try:
        if client.release_base_tip(rev["base"]) != rev["base_sha"]:
            holds.append("Target branch tip differs at final read; rerun the audit")
    except GitHubError:
        holds.append("Target branch tip unavailable at final read")
    if not holds:
        report["status"] = "checks_passed"
    return report


def text_lines(report):
    lines = ["GOAT AI | Release readiness #{} — {}".format(report["pr"], report["status"]),
             "  " + report["repo"]]
    rev = report["revision"]
    lines.append("  Head {} | base {} @ {}".format(rev["head"], rev["base"], rev["base_sha"]))
    lines.extend("  HOLD: " + reason for reason in report["holds"])
    for name, state in report["checks"].items():
        lines.append("  CI {}: {}".format(name, state))
    if report["expected_review_line"]:
        lines.append("  Required line in trusted reviewer approval: " + report["expected_review_line"])
    lines.append(report["note"])
    return lines
