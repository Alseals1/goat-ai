# PR test verdict: installation guide

G.O.A.T. decides on a pull request from one commit status, `goat/tests`. A person or the autopilot can only trust a
PR when that status is green for the PR's current head commit. This guide installs it in a target repo (T10), and
explains why it is split in two (T11).

## What it gives you

- **One verdict per revision.** The status is posted for the head commit of each run. A re-run for the same commit
  replaces the older one, and a new push cancels the run it supersedes.
- **Runs on every change that matters:** opened, a new commit, reopened, ready for review, and a base change (`edited`).
- **A structured result, not just a command.** The status is `success` only when the test job saved a valid result for
  exactly that head commit with exit code 0. A missing, malformed or foreign result is `failure`, with the reason in the
  status description.

## Files to install

Copy three files into the target repo, on the default branch:

| From this repo | To the target repo |
| --- | --- |
| `goat/verdict.py` | `.github/goat/verdict.py` |
| `docs/workflows/goat-pr-tests.yml` | `.github/workflows/goat-pr-tests.yml` |
| `docs/workflows/goat-pr-report.yml` | `.github/workflows/goat-pr-report.yml` |

Then:

1. Set the repository variable `GOAT_TEST_COMMAND` (Settings, Variables), to the command that runs the project's tests,
   for example `python3 -m unittest discover -s tests -t .`. It is not a secret. If it is unset, the test job fails
   and the status is `failure`.
2. Change `python-version` in `goat-pr-tests.yml` to the project's runtime, or replace that step.
3. In branch protection for the default branch, require the status check **`goat/tests`**.
4. If the repo uses the autopilot with `review.provider` set to `codex`, add `"requiredChecks": ["goat/tests"]` to the
   autopilot section of the local config. Startup refuses without it. A required check must succeed, and skipped or
   inconclusive results never merge.

## How it works

1. **The test job** (`goat-pr-tests.yml`) checks out the PR's head commit, runs `GOAT_TEST_COMMAND`, and writes
   `result/result.json` with the head SHA, the command and the exit code (`verdict.py write`). It uploads the file as
   the artifact `goat-tests-result`. It has read-only permissions and no secrets.
2. **The report** (`goat-pr-report.yml`) runs after the test job ends. It checks out the **default branch**, never the
   PR, downloads the artifact, and runs `verdict.py report` with the test run's own conclusion. It decides `success` or
   `failure`. A run that failed, was cancelled or was skipped is a failure even when its artifact says exit 0 (F16). Then it posts
   `goat/tests` for the head SHA. This job holds the `statuses: write` permission and no PR code runs in it.

## What the status does not test (F18)

- **The head only, not the merged base.** The test job checks out `pull_request.head.sha`: the pull request's own commit.
  A `pull_request` run by default uses a merge ref (the head merged into the base), but this workflow deliberately does
  not. So "goat/tests" green does not show that the merged result passes. A change can pass here and still fail after
  it lands on a base that has moved. If that matters, require branches to be up to date in branch protection, or add a
  separate test of the merge result.

## Trust boundary (read this)

- **The test job runs the PR's code.** A PR can change the workflow, the verdict script or the test command in its own
  branch, so the result file is data it can write. The status proves what the test job *recorded*, not that the code is
  good. Protect `.github/workflows/` and `.github/goat/` with CODEOWNERS and require a human review of changes to them.
- **The report runs the default branch's copy of `verdict.py`.** Changing that copy is a change to the default branch,
  which branch protection gates.
- **Forks.** A fork's PR runs its test job with no secrets and a read-only token. The report still runs in the base
  repository, on the default branch, and posts the status for the fork's head SHA. No fork code runs in the report.
- **Missing credentials.** None are needed. If the artifact cannot be downloaded, the report says "No structured test
  result" and posts `failure`. A missing `verdict.py` fails the test job.
- **Limit of G.O.A.T.'s own review.** The Codex reviewer cannot run tests (its folder is empty), so for autopilot repos
  this status is the only independent test evidence. Require it.

## Disabling

- Remove `goat/tests` from branch protection, and from `requiredChecks` if the repo uses autopilot. With
  `review.provider` set to `codex`, autopilot then refuses to start until a check is named.
- Or disable the two workflows in the Actions settings. The status then stops being posted.

## Rollback

Delete the three files and the `goat/tests` requirement. Nothing else in the repo depends on them. G.O.A.T. itself
never calls the workflows.

## Re-running

Re-run the test job from the Actions page. The new run replaces the status for the same commit. To re-run after a
change to the test command, change the variable and push a new commit or re-run the job.

## Local and hosted enforcement

| Rule | Enforced where | Notes |
| --- | --- | --- |
| Merge only after a Review pass | Local: the coordinator (autopilot) | Needs a `goat:merge-review` label and a review record for each PR. |
| Merge only at the reviewed head | Local: `gh pr merge --match-head-commit` | A new push after the review stops the merge. |
| Required checks green, including `goat/tests` | Hosted: branch protection, plus `autopilot.requiredChecks` locally | Skipped, cancelled and missing checks never merge. |
| Only a valid test result counts | Hosted: the report workflow on the default branch | `success` needs a successful test run and a result for this commit. |
| Workflow files cannot be changed by a PR alone | Hosted: CODEOWNERS on `.github/workflows` and `.github/goat` | Not set by these templates. Add it yourself. |
| Autopilot never merges into `main` or `master` | Local: `NEVER_MERGE_INTO` in `goat/autopilot.py` | Point the default branch at an integration branch. |

Local enforcement works only while the coordinator runs on a machine whose `gh` login has the rights. Hosted enforcement works without the coordinator, but only if branch protection requires the checks. A repo with neither is not protected.

## Troubleshooting

- **The `goat/tests` status never appears.** `workflow_run` runs the report from the copy of `goat-pr-report.yml` on the default branch. Install the report there first, and make sure the test workflow's name matches `G.O.A.T. tests` exactly.
- **Status is `failure`: "No structured test result".** The test job did not finish, or the artifact is gone (kept seven days). Re-run the test job.
- **Status is `failure`: "ended as 'cancelled'".** A newer push or a re-run cancelled the older run. The newer run decides, so wait for it.
- **Status is `failure`: "ended as 'failure'".** The tests failed, or the test job could not run. Read the test job's log. The report does not repeat the test output.
- **Status is `failure`: "for another commit".** The result belongs to a different head. Re-run the test job on the current head.
- **The test job fails at once.** `GOAT_TEST_COMMAND` is unset or empty. Set the repository variable.
- **A fork's PR shows `goat/tests` but nothing ran.** Fork test jobs get no secrets and a read-only token. The report still runs in the base repository on the default branch, so the status appears on the fork's head commit.
- **Branch protection does not list `goat/tests`.** The status must have posted at least once before it can be required. Let one run finish, then add it.

Rollback is in the section above: remove the two workflow files, and remove the requirement from branch protection and from `autopilot.requiredChecks`.

## Owner release-readiness audit

The factory's own CI uses two checks, `Tests (Python 3.10)` and `Tests (Python 3.14)`.
For a target app, use its own named CI checks (including `goat/tests` if installed).
The release audit works for ordinary PRs, not just issues managed by the factory:

```sh
python3 ~/.goat-ai/goat.py release-check --repo owner/name --pr 42 \
  --reviewer independent-reviewer \
  --check 'Tests (Python 3.10)' --check 'Tests (Python 3.14)' --json
```

Replace the example reviewer with a trusted GitHub login that **did not implement the change**.
The owner chooses the independent reviewer, not the implementing agent. Use a distinct fresh Codex
session and reviewer identity, and retain the reviewed diff and real test evidence. The local
coordinator's Codex review records do not automatically become GitHub review approvals.

The audit checks the PR's current head commit, target branch and base commit, requires an open,
non-draft, mergeable PR, inspects each named CI check and all additional checks in readable classic
branch protection, and looks for submitted GitHub **APPROVED** reviews from allowlisted non-author
logins. The latest decisive review per login counts; a later changes-requested or dismissal revokes
a pass. A reviewed commit alone is not enough: after independently inspecting the exact head and
base, the reviewer includes the audit's `expected_review_line` as a standalone line in their
approval body. A comment or approval from a stale revision does not count. If either revision
moves, ask for a new review. The audit independently checks the target branch tip and confirms the
head includes the current base commit; an inaccessible comparison holds. It re-reads both the PR
identity and the target branch tip at the end.

The report requires classic protection with the named checks required, branches up to date,
at least one approval, stale approvals dismissed, latest-push approval, administrators included,
no listed PR bypass allowance and force pushes disabled. It requires the configured minimum approval
count to be met by the supplied trusted reviewers, each pinned to the exact revision. Missing,
failed, skipped, pending and ambiguous duplicate-name checks hold. Missing access to classic
protection also holds; the owner needs Administration read access to query it.

**This is a conservative read-only diagnostic, not a hosted gate or a merge authorization.**
It writes no files, issues, statuses or settings and calls no models. A zero exit code and
`checks_passed` mean the inspected conditions passed at that instant; `hold` exits 1.
GitHub errors exit nonzero. The command cannot establish who wrote code, whether another agent used
the reviewer's credentials, required CODEOWNERS approval, check source trust, ruleset-only policies
or all bypass paths. Confirm those in GitHub, including the expected app as status-check source.
A reviewer must really inspect the changes before recording the pinned approval. The audit does
not generate approvals. A reviewer's login alone is not evidence of model identity.
GitHub's required checks and reviews must still enforce the gate at merge time.

### Live acceptance checklist (owner action required)

Keep unattended merging disabled until this is proven. On each target branch, in GitHub:

1. Require PRs, the named CI checks (from the intended app), up-to-date branches, and approval
   from an independent reviewer. Dismiss stale approvals, require approval of the latest push
   by another reviewer, and disallow bypass, including for administrators. Protect the workflow,
   check scripts and CODEOWNERS itself with required owner review. If using rulesets, inspect
   their effective enforcement and bypass lists separately.
2. Open an owner-authorized disposable PR; assert a missing review and pending/failed CI hold.
3. Have the designated independent reviewer review the exact revision and submit the pinned
   approval. Wait for real CI and run the audit. Confirm GitHub itself blocks any missing requirement.
4. Add a harmless new commit without merging. Assert the old approval no longer counts, test CI
   reruns, and the audit holds. Repeat with a retargeted/base-changed PR.
5. Obtain new review and green CI, rerun the audit, and let the owner decide whether to merge
   or close the disposable PR. Record PR, commit, reviewer and workflow links.
6. Repeat with a factory-agent-authored PR and a human-authored PR.

This is not complete until the live checks above pass. Local fixture tests cannot establish hosted
branch enforcement or that Codex authenticated to the target project.
