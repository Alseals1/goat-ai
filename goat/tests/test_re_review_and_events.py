"""T13 and T15 gaps: the coordinator-owned event writer, the re-review request handler and its processing, the TUI
action that asks first, and the timeout margin under the 300-second heartbeat. No live GitHub, no coordinator process."""

import json
import os
import shutil
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from goat import board as fb, coordinator, events, health, review_result, tui, tui_model
from goat.github import GitHubError, ItemNotFound
from goat.tests.fakes import FakeClient, raw_item

NOW = datetime(2026, 12, 18, 9, 0, tzinfo=timezone.utc)
SHA = "d" * 40


class Dirs(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="goat-rr-")
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.requests = os.path.join(self.dir, "review-requests")
        self.events_path = os.path.join(self.dir, "events.sqlite3")
        patcher = mock.patch.object(events, "EVENTS_FILE", self.events_path)
        patcher.start()
        self.addCleanup(patcher.stop)

    def stored(self):
        return events.read_only_recent(path=self.events_path)


class TimeoutMarginTests(unittest.TestCase):
    def test_one_review_plus_the_rest_of_a_turn_stays_under_the_heartbeat_threshold(self):
        # The turn blocks during a Codex run, so the heartbeat cannot report then. Leave at least two minutes for
        # everything else in the turn, so a single review never makes the coordinator look stale.
        self.assertLessEqual(review_result.REVIEW_TIMEOUT_SECONDS, health.STALE_SECONDS - 120)

    def test_one_codex_call_per_turn(self):
        self.assertEqual(coordinator.CODEX_REVIEWS_PER_TURN, 1)


class EventWriterTests(Dirs):
    def test_a_decision_is_written_once_even_when_retried(self):
        for _ in range(2):
            coordinator.record_event("me/app", "5", "pass", "Clean.", role="review", provider="codex",
                                     duration_seconds=3.5, review_sha=SHA, at="2026-12-18T09:00:00Z",
                                     path=self.events_path)
        rows = self.stored()
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]["repo"], rows[0]["issue"], rows[0]["decision"]), ("me/app", 5, "pass"))
        self.assertEqual(rows[0]["duration_seconds"], 3.5)

    def test_a_secret_in_a_reason_is_never_stored(self):
        coordinator.record_event("me/app", "5", "hold", "Token ghp_" + "x" * 30 + " leaked", role="review",
                                 path=self.events_path)
        self.assertNotIn("ghp_", self.stored()[0]["reason"])

    def test_a_failed_write_is_logged_and_never_raises(self):
        with mock.patch.object(events, "EventStore", side_effect=sqlite3.OperationalError("locked")), \
                mock.patch.object(coordinator, "log") as log:
            coordinator.record_event("me/app", "5", "pass", "Clean.", path=self.events_path)
        self.assertIn("Could not record an event for #5", log.call_args[0][0])

    def test_a_review_decision_records_its_head_and_duration(self):
        item = mock.Mock(id="5", board_id="me/app")
        expected = review_result.Expected("me/app", 12, SHA, "main")
        judgement = review_result.Judgement("return", "Wrong.", [])
        coordinator.record_review_decision(item, expected, judgement, 12.25, path=self.events_path)
        row = self.stored()[0]
        self.assertEqual((row["role"], row["provider"], row["decision"], row["review_sha"]),
                         ("review", "codex", "pr-return", SHA))
        self.assertEqual(row["duration_seconds"], 12.25)


class RequestHandlerTests(Dirs):
    def test_a_request_writes_one_file_for_the_issue(self):
        text = coordinator.request_review("5", "me/app", now=NOW, directory=self.requests)
        self.assertIn("#5", text)
        requests = coordinator.list_review_requests(self.requests)
        self.assertEqual([(r["issue"], r["repo"]) for r in requests], [(5, "me/app")])

    def test_a_second_request_for_the_same_issue_is_refused_and_writes_nothing_new(self):
        coordinator.request_review("5", "me/app", now=NOW, directory=self.requests)
        with self.assertRaises(coordinator.ReviewRequestError):
            coordinator.request_review("5", "me/app", now=NOW, directory=self.requests)
        self.assertEqual(len(coordinator.list_review_requests(self.requests)), 1)

    def test_bad_input_is_refused(self):
        for issue, repo in (("0", "me/app"), ("x", "me/app"), ("5", ""), (-3, "me/app")):
            with self.assertRaises(coordinator.ReviewRequestError, msg=(issue, repo)):
                coordinator.request_review(issue, repo, directory=self.requests)

    def test_agents_may_not_ask(self):
        with mock.patch.dict(os.environ, {"GOAT_HEADLESS": "1"}):
            with self.assertRaises(coordinator.ReviewRequestError):
                coordinator.request_review("5", "me/app", directory=self.requests)
        self.assertEqual(coordinator.list_review_requests(self.requests), [])

    def test_the_queue_has_a_limit(self):
        with mock.patch.object(coordinator, "REVIEW_REQUEST_LIMIT", 2):
            coordinator.request_review("1", "me/app", directory=self.requests)
            coordinator.request_review("2", "me/app", directory=self.requests)
            with self.assertRaises(coordinator.ReviewRequestError):
                coordinator.request_review("3", "me/app", directory=self.requests)

    def test_an_invalid_file_is_not_listed(self):
        os.makedirs(self.requests)
        with open(os.path.join(self.requests, "review-9.json"), "w") as f:
            f.write("{not json")
        self.assertEqual(coordinator.list_review_requests(self.requests), [])


class ProcessingTests(Dirs):
    """F19: a re-review re-reads the issue, validates it, notes it, and sets goat:ready through label_changes."""

    def setUp(self):
        super().setUp()
        self.client = FakeClient(raw_item(5, stage="review", goat_status="merge-review", assignees=("me",)),
                                 user={"id": "me", "name": "me"})
        self.clients = {"me/app": self.client}
        self.state = {"codexReviews": {"me/app#5": {"12": {"head": SHA, "base": "main", "reason": "ok",
                                                           "findings": []}}}}

    def request(self, issue="5", repo="me/app"):
        coordinator.request_review(issue, repo, now=NOW, directory=self.requests)

    def process(self, clients=None):
        return coordinator.process_review_requests(self.state, "me", self.clients if clients is None else clients,
                                                   shared_loader=lambda: {}, directory=self.requests,
                                                   path=self.events_path, now=NOW)

    def labels(self, client=None, number=5):
        return set((client or self.client).items[number]["labels"])

    def notes(self, client=None, number=5):
        return [c["body"] for c in (client or self.client).items[number]["comments"]
                if "re-review was requested" in c["body"]]

    def test_a_merge_review_issue_gets_a_note_goat_ready_and_a_cleared_cache(self):
        self.request()
        lines = self.process()
        self.assertIn("goat:ready", self.labels())
        self.assertNotIn("goat:merge-review", self.labels())
        self.assertEqual(len(self.notes()), 1)
        self.assertNotIn("me/app#5", self.state["codexReviews"])
        self.assertEqual(os.listdir(self.requests), [])
        self.assertTrue(any("is ready" in line for line in lines))
        self.assertEqual(self.stored()[0]["decision"], "re-review")

    def test_an_answer_question_issue_is_set_ready_too(self):
        client = FakeClient(raw_item(5, stage="review", goat_status="answer-question", assignees=("me",)),
                            user={"id": "me", "name": "me"})
        self.request()
        self.process({"me/app": client})
        self.assertIn("goat:ready", self.labels(client))
        self.assertNotIn("goat:answer-question", self.labels(client))

    def test_an_issue_already_ready_gets_no_note_but_its_cache_is_cleared(self):
        client = FakeClient(raw_item(5, stage="review", goat_status="ready", assignees=("me",)),
                            user={"id": "me", "name": "me"})
        self.request()
        self.process({"me/app": client})
        self.assertEqual(self.notes(client), [])
        self.assertNotIn("me/app#5", self.state["codexReviews"])

    def test_someone_elses_issue_is_refused_and_nothing_changes(self):
        client = FakeClient(raw_item(5, stage="review", goat_status="merge-review", assignees=("other",)),
                            user={"id": "me", "name": "me"})
        self.request()
        lines = self.process({"me/app": client})
        self.assertIn("goat:merge-review", self.labels(client))
        self.assertIn("me/app#5", self.state["codexReviews"])
        self.assertEqual(os.listdir(self.requests), [])
        self.assertEqual(self.stored()[0]["decision"], "re-review-refused")
        self.assertTrue(any("not assigned to you" in line for line in lines))

    def test_an_issue_not_at_the_review_stage_is_refused(self):
        client = FakeClient(raw_item(5, stage="implement", goat_status="ready", assignees=("me",)),
                            user={"id": "me", "name": "me"})
        self.request()
        self.process({"me/app": client})
        self.assertEqual(self.stored()[0]["decision"], "re-review-refused")
        self.assertEqual(self.notes(client), [])

    def test_a_missing_issue_is_refused(self):
        self.request(issue="99")
        self.process()
        self.assertEqual(os.listdir(self.requests), [])
        self.assertEqual(self.stored()[0]["decision"], "re-review-refused")

    def test_a_live_claim_waits_and_keeps_the_request(self):
        client = FakeClient(raw_item(5, stage="review", goat_status="merge-review", assignees=("me",),
                                     claim="review", expires=fb.format_date(NOW + timedelta(hours=1))),
                            user={"id": "me", "name": "me"})
        self.request()
        lines = self.process({"me/app": client})
        self.assertEqual(os.listdir(self.requests), ["review-5.json"])
        self.assertIn("me/app#5", self.state["codexReviews"])
        self.assertTrue(any("holds its claim" in line for line in lines))

    def test_a_repo_not_in_this_turns_boards_waits(self):
        self.request()
        lines = self.process({})
        self.assertEqual(os.listdir(self.requests), ["review-5.json"])
        self.assertTrue(any("waits" in line for line in lines))

    def test_a_failed_github_write_waits_and_keeps_the_cache_and_the_request(self):
        self.request()
        with mock.patch.object(self.client, "set_labels", side_effect=GitHubError("rate limited")):
            lines = self.process()
        self.assertEqual(os.listdir(self.requests), ["review-5.json"])
        self.assertIn("me/app#5", self.state["codexReviews"])
        self.assertEqual(self.stored(), [])
        self.assertTrue(any("GitHub write failed" in line for line in lines))

    def test_the_request_never_merges(self):
        self.request()
        self.process()
        self.assertEqual(self.client.merged_prs, [])

    def test_two_repos_with_the_same_issue_number_are_independent(self):
        """F20: issue 5 in two repos. A request for one clears only that repo's cache and changes only its labels."""
        other = FakeClient(raw_item(5, stage="review", goat_status="merge-review", assignees=("me",)),
                           user={"id": "me", "name": "me"})
        self.state["codexReviews"]["other/app#5"] = {"7": {"head": "e" * 40, "base": "main", "reason": "ok",
                                                           "findings": []}}
        clients = {"me/app": self.client, "other/app": other}
        self.request(repo="other/app")
        self.process(clients)
        self.assertIn("me/app#5", self.state["codexReviews"])
        self.assertNotIn("other/app#5", self.state["codexReviews"])
        self.assertIn("goat:ready", self.labels(other))
        self.assertIn("goat:merge-review", self.labels(self.client))
        self.assertEqual(self.notes(self.client), [])

    def test_no_queue_directory_is_nothing_to_do(self):
        self.assertEqual(coordinator.process_review_requests(self.state, "me", self.clients,
                                                             directory=self.requests), [])

    def test_an_invalid_request_file_is_dropped_and_logged(self):
        os.makedirs(self.requests)
        bad = os.path.join(self.requests, "review-4.json")
        with open(bad, "w") as f:
            json.dump({"schema": 1, "issue": "4"}, f)
        lines = self.process()
        self.assertFalse(os.path.exists(bad))
        self.assertTrue(any("not valid" in line for line in lines))

    def test_a_request_is_processed_once(self):
        self.request()
        self.process()
        self.assertEqual(self.process(), [])
        self.assertEqual(len(self.notes()), 1)


class MigrationTests(Dirs):
    """F20: the cache is keyed by repo and issue. Old bare-number entries cannot say which repo they belong to, so they go."""

    def test_legacy_entries_are_discarded_and_repo_keyed_entries_are_kept(self):
        state = {"codexReviews": {"5": {"12": {}}, "me/app#5": {"12": {}}}}
        self.assertEqual(coordinator.migrate_codex_reviews(state), 1)
        self.assertEqual(state["codexReviews"], {"me/app#5": {"12": {}}})

    def test_a_malformed_cache_becomes_an_empty_one(self):
        state = {"codexReviews": ["not", "a", "dict"]}
        coordinator.migrate_codex_reviews(state)
        self.assertEqual(state["codexReviews"], {})

    def test_load_state_migrates_the_saved_file(self):
        path = os.path.join(self.dir, "state.json")
        with open(path, "w") as f:
            json.dump({"runs": [], "attempts": {}, "codexReviews": {"5": {"12": {}}}}, f)
        with mock.patch.object(coordinator, "STATE_FILE", path), mock.patch.object(coordinator, "log"):
            state = coordinator.load_state()
        self.assertEqual(state["codexReviews"], {})

    def test_two_repos_have_separate_caches(self):
        state = {}
        coordinator.codex_cache(state, "a/one", 5)["12"] = {"head": "x"}
        self.assertEqual(coordinator.codex_cache(state, "b/two", 5), {})


class TuiReReviewTests(unittest.TestCase):
    """R asks first. The action runs the coordinator's handler, and demo data changes nothing real."""

    def view(self, demo=False):
        row = {"id": "5", "name": "x", "stage": "review", "goat_status": "ready", "next_step": "run",
               "pr_url": None}
        return tui_model.build_view({"board": {"rows": [row], "fetched_at": NOW, "error": None}, "demo": demo,
                                     "repo": "me/app", "providers": [], "agents": [], "reviews": [], "events": []},
                                    NOW)

    def test_r_asks_for_the_selected_issue_and_y_returns_the_action(self):
        view = self.view()
        ui, action = tui_model.apply_key(tui_model.new_ui(), "R", view)
        self.assertEqual((ui["mode"], action), ("confirm", None))
        self.assertIn("#5", ui["message"])
        ui, action = tui_model.apply_key(ui, "y", view)
        self.assertEqual(action, ("re-review", "5"))

    def test_r_then_n_changes_nothing(self):
        view = self.view()
        ui, _ = tui_model.apply_key(tui_model.new_ui(), "R", view)
        ui, action = tui_model.apply_key(ui, "n", view)
        self.assertEqual((ui["mode"], action), ("browse", None))

    def test_r_with_no_issue_selected_asks_nothing(self):
        view = tui_model.build_view({"board": {"rows": [], "fetched_at": NOW, "error": None}, "providers": [],
                                     "agents": [], "reviews": [], "events": []}, NOW)
        ui, action = tui_model.apply_key(tui_model.new_ui(), "R", view)
        self.assertEqual((ui["mode"], action), ("browse", None))
        self.assertIn("Select an issue", ui["message"])

    def test_a_waiting_request_is_visible_in_the_reviews_panel(self):
        snap = {"board": {"rows": [], "fetched_at": NOW, "error": None}, "providers": [], "agents": [],
                "reviews": [], "events": [],
                "review_requests": [{"issue": 5, "repo": "me/app", "requestedAt": "2026-12-18T08:58:00Z",
                                     "by": "a terminal"}]}
        rows = tui_model.build_view(snap, NOW)["panels"]["reviews"]
        self.assertEqual(len(rows), 1)
        self.assertIn("#5 re-review waits for the coordinator (asked 08:58 UTC)", rows[0]["text"])
        self.assertEqual(rows[0]["issue"], "5")

    def test_the_confirmed_action_calls_the_coordinator_handler_with_the_repo(self):
        with mock.patch.object(coordinator, "request_review", return_value="Asked.") as handler:
            self.assertEqual(tui.perform(("re-review", "5"), self.view()), "Asked.")
        handler.assert_called_once_with("5", "me/app")

    def test_a_refused_request_is_shown_as_the_reason(self):
        with mock.patch.object(coordinator, "request_review",
                               side_effect=coordinator.ReviewRequestError("#5 already has one waiting.")):
            self.assertEqual(tui.perform(("re-review", "5"), self.view()), "#5 already has one waiting.")

    def test_demo_data_never_reaches_the_coordinator(self):
        with mock.patch.object(coordinator, "request_review", side_effect=AssertionError("ran")), \
                mock.patch.object(coordinator, "command_pause", side_effect=AssertionError("ran")):
            self.assertIn("nothing was changed", tui.perform(("re-review", "5"), self.view(demo=True)))
            self.assertIn("nothing was changed", tui.perform("pause", self.view(demo=True)))

    def test_pause_and_resume_still_use_the_coordinator_handlers(self):
        with mock.patch.object(coordinator, "command_resume", return_value=None) as resume:
            tui.perform("resume", self.view())
        resume.assert_called_once()


if __name__ == "__main__":
    unittest.main()


class IssueDecisionTests(Dirs):
    """F21: ordinary issue decisions reach the event log with their durations, and never a half-written row."""

    def test_a_finished_run_is_recorded_with_its_duration_and_exit_code(self):
        started = (NOW - timedelta(minutes=3)).strftime("%Y-%m-%dT%H:%M:%SZ")
        run = {"item": "5", "role": "implement", "repo": "me/app", "pid": 1, "log": "/tmp/x.log",
               "startedAt": started}
        with mock.patch.object(coordinator, "is_alive", return_value=False), \
                mock.patch.object(coordinator, "children", {}), mock.patch.object(coordinator, "log"):
            coordinator.prune_finished({"runs": [run]})
        row = self.stored()[0]
        self.assertEqual((row["repo"], row["issue"], row["decision"], row["role"]),
                         ("me/app", 5, "finished", "implement"))
        self.assertIsNotNone(row["duration_seconds"])

    def test_a_run_without_a_repo_or_issue_number_is_not_recorded(self):
        coordinator.record_issue_event("", "5", "start", "x")
        coordinator.record_issue_event("me/app", "retro-aggregate", "start", "x")
        self.assertEqual(self.stored(), [])

    def test_run_seconds_handles_a_missing_start_time(self):
        self.assertIsNone(coordinator.run_seconds({"startedAt": ""}, NOW))
        self.assertEqual(coordinator.run_seconds({"startedAt": "2026-12-18T08:58:00Z"}, NOW), 120.0)

    def test_the_reasons_carry_no_prompt_or_credential(self):
        coordinator.record_issue_event("me/app", "5", "start", "implement agent started.", role="implement",
                                       path=self.events_path)
        text = repr(self.stored()[0])
        self.assertNotIn("prompt", text.lower())
        self.assertNotIn("token", text.lower())
