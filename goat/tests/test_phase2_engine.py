"""Offline integration tests for the intelligence engine and budget controls."""
import io
import json
import os
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from goat import cli, coordinator, events, improvements, learning, operations, providers, review_result

NOW = datetime(2026, 12, 21, 12, tzinfo=timezone.utc)
SHA = "a" * 40
CONFIG = {"budgets": {"dailyUsd": 2, "monthlyUsd": 4, "repoDailyUsd": {"me/app": 1},
                      "reservationUsd": {"claude": 0.5, "codex": 0.5}}}


class EngineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, "events.sqlite3")
        patch = mock.patch.object(events, "EVENTS_FILE", self.path)
        patch.start()
        self.addCleanup(patch.stop)

    def reserve(self, config=CONFIG, repo="me/app", provider="claude", issue=1, now=NOW):
        return operations.reserve(config, repo, issue, "implement" if provider == "claude" else "review",
                                  provider, "sonnet" if provider == "claude" else "cli-default", now=now)

    def test_budget_accounts_reservations_and_provider_reported_estimates(self):
        one, reason = self.reserve()
        self.assertIsNone(reason)
        two, reason = self.reserve(provider="codex")
        self.assertIsNotNone(two)
        self.assertIsNone(reason)
        self.assertIn("repository daily", self.reserve()[1])
        status = operations.budget_status(CONFIG, operations.read_runs(), now=NOW)
        self.assertEqual(status["repositories"]["me/app"]["remaining_usd"], 0)
        operations.finish(one, "0", {"reported": operations.money(0.1)}, now=NOW)
        self.assertIn("repository daily", self.reserve()[1])  # .1 + .5 + .5
        self.assertIsNotNone(self.reserve(repo="me/other")[0])
        self.assertIsNotNone(self.reserve(repo="me/other")[0])
        self.assertIn("daily", self.reserve(repo="me/other")[1])
        self.assertIsNotNone(self.reserve(now=NOW + timedelta(days=1))[0])

    def test_monthly_cap_and_unknown_history(self):
        config = {"budgets": {"monthlyUsd": 1, "reservationUsd": {"claude": 0.5, "codex": 0.5}}}
        self.reserve(config={})  # unknown estimate from before budgets enabled
        self.assertIsNotNone(self.reserve(config=config, provider="codex")[0])
        self.assertIn("monthly", self.reserve(config=config, now=NOW + timedelta(days=1))[1])
        self.assertIsNotNone(self.reserve(config=config, now=NOW + timedelta(days=31))[0])

    def test_invalid_config_and_zero_cap(self):
        for raw in ({"dailyUsd": True}, {"dailyUsd": -1}, {"dailyUsd": 1}, {"bogus": 1}):
            with self.assertRaises(ValueError):
                operations.settings({"budgets": raw})
        cfg = {"budgets": {"dailyUsd": 0, "reservationUsd": {"claude": 1, "codex": 1}}}
        self.assertIn("daily", self.reserve(cfg)[1])

    def test_corrupt_ledger_holds_only_when_budget_enabled(self):
        Path(self.path).write_bytes(b"corrupt")
        self.assertIn("unavailable", self.reserve()[1])
        self.assertEqual(self.reserve({}), (None, None))

    def test_finish_idempotent_and_unknown_costs_stay_unknown(self):
        one, _ = self.reserve()
        two, _ = self.reserve(provider="codex")
        operations.finish(one, "0", {"reported": 100000, "input_tokens": 8, "output_tokens": 3}, now=NOW)
        operations.finish(one, "different", {"reported": 999999}, now=NOW)
        operations.finish(two, "pass", {"input_tokens": 7, "output_tokens": 2}, now=NOW)
        report = operations.scorecards(operations.read_runs(), now=NOW)
        self.assertEqual(report["totals"]["input_tokens"]["known"], 15)
        self.assertEqual(report["totals"]["reported_usd"], 0.1)
        self.assertEqual(report["totals"]["accounted_usd"], 0.6)
        self.assertEqual(report["totals"]["unpriced_runs"], 1)
        self.assertEqual(report["totals"]["outcomes"], {"0": 1, "pass": 1})

    def test_scorecard_links_a_single_implementation_to_first_review_and_merge(self):
        one, _ = self.reserve(issue=1)
        operations.finish(one, "0", {"reported": 200000}, now=NOW+timedelta(seconds=1))
        history = [events.make_event("me/app", 1, events.now_text(NOW), role="implement", decision="start"),
                   events.make_event("me/app", 1, events.now_text(NOW+timedelta(seconds=2)), role="review", decision="pass"),
                   events.make_event("me/app", 1, events.now_text(NOW+timedelta(seconds=3)), role="autopilot", decision="merged")]
        result = operations.scorecards(operations.read_runs(), now=NOW+timedelta(seconds=4),
                                       decisions=[history[1]], history=history)
        self.assertEqual(result["agents"][0]["first_pass_rate"], 100.0)
        self.assertEqual(result["pipeline"]["accounted_usd_per_priced_merged_issue"], 0.2)
        self.assertIsNone(result["pipeline"]["post_merge_defect_rate"])

    def test_claude_usage_excludes_text_and_handles_missing(self):
        path = Path(self.tmp.name) / "agent.json"
        path.write_text(json.dumps({"type": "result", "result": "secret text", "total_cost_usd": 0.23,
                                    "usage": {"input_tokens": 40, "output_tokens": 10, "cache_read_input_tokens": 7}}))
        result = operations.claude_usage(path)
        self.assertEqual(result["reported"], 230000)
        self.assertEqual(result["cached_tokens"], 7)
        self.assertNotIn("secret", repr(result))
        self.assertEqual(operations.claude_usage(path.with_suffix(".missing")), {})
        path.write_text('{"type":"result","usage":{"input_tokens":true,"output_tokens":-2}}')
        self.assertIsNone(operations.claude_usage(path)["input_tokens"])

    def test_codex_usage_only_from_completed_turn(self):
        stream = b'{"type":"item.completed","item":{"text":"private"}}\n{"type":"turn.completed","usage":{"input_tokens":7,"output_tokens":2,"cached_input_tokens":3}}'
        self.assertEqual(providers.usage_from_jsonl(stream), {"input_tokens": 7, "output_tokens": 2, "cached_tokens": 3})
        self.assertIsNone(providers.usage_from_jsonl(b'{"type":"turn.failed"}'))
        self.assertIsNone(providers.usage_from_jsonl(stream+b'\n'+stream))

    def test_adaptive_routing_only_escalates(self):
        cfg = {"routing": {"adaptive": True, "implementationBySize": {"S": "haiku"}}}
        launch = {"role": "implement", "model": "sonnet", "repo": "me/app", "item": "9"}
        rows, decisions = [], []
        for i in range(5):
            rows.append({"repo": "me/app", "issue": i+1, "role": "implement", "model": "haiku", "id": str(i),
                         "started": "2026-12-21T00:00:00Z", "finished": "2026-12-21T00:01:00Z", "outcome": "0"})
            decisions.append({"repo": "me/app", "issue": i+1, "decision": "return", "at": "2026-12-21T00:02:00Z"})
        self.assertEqual(operations.route(cfg, launch, "S", rows[:4], decisions), "haiku")
        self.assertEqual(operations.route(cfg, launch, "S", rows, decisions), "opus")
        self.assertEqual(operations.route(cfg, dict(launch, item="1"), "S", [], decisions), "opus")
        self.assertEqual(operations.route(cfg, {"role": "review", "model": "opus"}, history=[], decisions=[]), "opus")
        with self.assertRaises(ValueError):
            operations.routing_settings({"routing": {"implementationBySize": {"L": "haiku"}}})

    def test_dry_run_does_not_record_usage_or_start_agent(self):
        launch = {"item": "1", "role": "implement", "model": "sonnet", "repoPath": "/tmp/app",
                  "ref": "1", "label": "issue", "repo": "me/app", "attemptKey": "1"}
        with mock.patch.object(coordinator, "main_checkout", return_value="/tmp/app"), \
                mock.patch.object(coordinator, "start_agent") as start:
            coordinator.start_launches([launch], {}, {"runs": [], "attempts": {}}, True, config=CONFIG)
        start.assert_not_called()
        self.assertFalse(os.path.exists(self.path))

    def test_finished_claude_run_records_result_without_prompt(self):
        log = Path(self.tmp.name) / "claude.json"
        log.write_text(json.dumps({"type": "result", "total_cost_usd": 0.25, "usage": {"input_tokens": 10,
                                  "output_tokens": 2}, "result": "private prompt"}))
        launch = {"item": "1", "role": "implement", "model": "sonnet", "repoPath": "/tmp/app",
                  "ref": "1", "label": "issue", "repo": "me/app", "attemptKey": "1"}
        run = {"item": "1", "role": "implement", "model": "sonnet", "repo": "me/app", "pid": 4242,
               "startedAt": events.now_text(), "log": str(log)}
        state = {"runs": [], "attempts": {}}
        with mock.patch.object(coordinator, "prepare_worktree", return_value="/tmp/app"), \
                mock.patch.object(coordinator, "start_agent", return_value=run):
            coordinator.start_launches([launch], {"/tmp/app": {}}, state, False)
        with mock.patch.object(coordinator, "is_alive", return_value=False), \
                mock.patch.dict(coordinator.children, {4242: mock.Mock(returncode=0)}):
            coordinator.prune_finished(state)
        record = operations.read_runs()[0]
        self.assertEqual(record["reported"], 250000)
        self.assertEqual(record["input_tokens"], 10)
        self.assertEqual(record["outcome"], "0")
        self.assertNotIn(b"private prompt", Path(self.path).read_bytes())

    def test_budget_hold_does_not_start_or_count_attempt(self):
        cfg = {"budgets": {"dailyUsd": 0, "reservationUsd": {"claude": 1, "codex": 1}}}
        launch = {"item": "1", "role": "implement", "model": "sonnet", "repoPath": "/tmp/app",
                  "ref": "1", "label": "issue", "repo": "me/app", "attemptKey": "1"}
        state = {"runs": [], "attempts": {}}
        with mock.patch.object(coordinator, "prepare_worktree", return_value="/tmp/app"), \
                mock.patch.object(coordinator, "start_agent") as start:
            coordinator.start_launches([launch], {"/tmp/app": {}}, state, False, config=cfg)
        start.assert_not_called()
        self.assertEqual(state, {"runs": [], "attempts": {}})

    def observe(self, issue, days_before=1, finding=True):
        expected = review_result.Expected("me/app", issue, SHA, "dev")
        judgement = review_result.Judgement("return" if finding else "pass", "reason",
                                           [{"summary": "Missing regression tests", "priority": "P1"}] if finding else [])
        with events.EventStore() as store:
            learning.record(store, "me/app", issue, expected, judgement,
                            at=events.now_text(NOW-timedelta(days=days_before)))

    def test_owner_approval_measurement_and_deduplication(self):
        self.observe(1)
        self.observe(2)
        self.observe(3, finding=False)
        ident = improvements.decide("testing", repo="me/app", now=NOW, environ={})
        proposal = improvements.proposal_markdown(ident, now=NOW)
        self.assertIn("https://github.com/me/app/issues/1", proposal)
        self.assertIn("independent review and CI", proposal)
        self.assertIn("\n## Acceptance criteria", proposal)
        with self.assertRaises(ValueError):
            improvements.decide("testing", repo="me/app", now=NOW, environ={})
        with self.assertRaises(ValueError):
            improvements.implemented(ident, "bad", now=NOW, environ={})
        improvements.implemented(ident, SHA, now=NOW, environ={})
        self.observe(4, days_before=-1, finding=False)
        self.observe(5, days_before=-1, finding=True)
        report = improvements.report(now=NOW+timedelta(days=2))["improvements"][0]
        self.assertEqual(report["baseline"]["affected"], 2)
        self.assertEqual(report["baseline"]["reviewed_issues"], 3)
        self.assertEqual(report["after"]["reviewed_issues"], 2)
        self.assertEqual(report["after"]["rate_percent"], 50)
        self.assertFalse(report["after"]["window_complete"])

    def test_headless_cannot_approve_or_attest(self):
        self.observe(1)
        self.observe(2)
        with self.assertRaisesRegex(ValueError, "only the owner"):
            improvements.decide("testing", now=NOW, environ={"GOAT_HEADLESS": "1"})
        with self.assertRaisesRegex(ValueError, "only the owner"):
            improvements.implemented("x", SHA, environ={"GOAT_HEADLESS": "1"})
        self.assertEqual(improvements.report()["improvements"], [])

    def test_rejection_cannot_be_marked_implemented(self):
        self.observe(1)
        self.observe(2)
        ident = improvements.decide("testing", approve=False, now=NOW, environ={})
        with self.assertRaises(ValueError):
            improvements.implemented(ident, SHA, now=NOW, environ={})

    def test_cli_reports_read_only(self):
        with redirect_stdout(io.StringIO()) as stdout:
            self.assertEqual(cli.main(["scorecards", "--json"]), 0)
        self.assertEqual(json.loads(stdout.getvalue())["totals"]["runs"], 0)
        with redirect_stdout(io.StringIO()) as stdout:
            self.assertEqual(cli.main(["improvements", "--json"]), 0)
        self.assertEqual(json.loads(stdout.getvalue())["improvements"], [])
        self.assertFalse(os.path.exists(self.path))


if __name__ == "__main__":
    unittest.main()
