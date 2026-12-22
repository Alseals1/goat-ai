"""Read-only dashboard contracts, source isolation, cache and HTTP boundaries."""
import http.client
import json
import threading
import unittest
from datetime import datetime, timezone
from unittest import mock

from dashboard import server
from goat import events, health
from goat.tests.fakes import FakeClient, raw_item

NOW = datetime(2026, 12, 21, 19, tzinfo=timezone.utc)


class DashboardTests(unittest.TestCase):
    def test_demo_uses_only_fixtures(self):
        with mock.patch.object(server, "read_config", side_effect=AssertionError("config read")), \
                mock.patch.object(server.events, "read_only_all", side_effect=AssertionError("DB read")), \
                mock.patch.object(server.learning, "report", side_effect=AssertionError("DB read")):
            report = server.SnapshotCache(True, clock=lambda: NOW).get()
        self.assertTrue(report["demo"])
        self.assertEqual(report["version"], 1)
        self.assertEqual(report["boards"][0]["repo"], "demo/calendar")
        self.assertEqual(report["scorecards"]["data"]["totals"]["first_pass_rate"], 75)
        self.assertEqual(report["learning"]["data"]["reviewed_issues"], 2)

    def test_cache_coalesces_reads_and_passes_previous_snapshot(self):
        clock = mock.Mock(side_effect=(0, 1, 31, 31))
        source = mock.Mock(side_effect=({"first": True}, {"first": False}))
        cache = server.SnapshotCache(clock=lambda: NOW, monotonic=clock, source=source)
        self.assertEqual(cache.get(), {"first": True})
        self.assertEqual(cache.get(), {"first": True})
        self.assertEqual(cache.get(), {"first": False})
        self.assertEqual(source.call_args_list[-1], mock.call(NOW, {"first": True}))
        self.assertEqual(source.call_count, 2)

    def test_board_uses_existing_stage_logic(self):
        client = FakeClient(raw_item(3, stage="review", goat_status="merge-review"))
        rows = server.read_board("me/app", NOW, lambda repo: client)
        self.assertEqual(rows[0]["id"], "3")
        self.assertTrue(rows[0]["next_step"].startswith("waits for a person"))
        self.assertEqual(client.writes, [])

    def test_safe_error_is_not_raw_error(self):
        def bad():
            raise ValueError("PRIVATE_FILE_TOKEN")
        self.assertEqual(server.safe(bad)["data"], None)
        self.assertNotIn("PRIVATE_FILE_TOKEN", json.dumps(server.safe(bad)))

    def test_failed_board_keeps_old_rows_but_marks_error(self):
        previous = {"boards":[{"repo":"me/app","rows":[{"id":"1"}],"fetched_at":"old","error":None}]}
        cfg = {"repos":{"me/app":"/secret/checkout"},"review":{"provider":"codex"}}
        with mock.patch.object(server, "read_config", return_value=cfg), \
             mock.patch.object(server, "read_board", side_effect=ValueError("secret error")), \
             mock.patch.object(server.health, "read", return_value=None), \
             mock.patch.object(server.pause, "read", return_value=None), \
             mock.patch.object(server.tui_sources, "read_state", return_value={}), \
             mock.patch.object(server.coordinator, "list_review_requests", return_value=[]), \
             mock.patch.object(server.events, "read_only_all", return_value=[]), \
             mock.patch.object(server.operations, "read_runs", return_value=[]), \
             mock.patch.object(server.learning, "report", return_value={"data_status":"no database"}), \
             mock.patch.object(server.improvements, "report", return_value={"improvements":[]}):
            result = server.live(NOW, previous)
        self.assertFalse(result["demo"])
        self.assertEqual(result["boards"][0]["rows"], [{"id":"1"}])
        self.assertEqual(result["boards"][0]["fetched_at"], "old")
        self.assertTrue(result["boards"][0]["error"])
        self.assertFalse(result["budgets"]["data"]["enabled"])
        self.assertIsNone(result["scorecards"]["data"]["totals"]["first_pass_rate"])
        self.assertNotIn("/secret/checkout", json.dumps(result))
        self.assertNotIn("secret error", json.dumps(result))

    def test_agents_do_not_export_paths_or_pids(self):
        state = {"runs":[{"repo":"me/app","role":"review","item":"8","model":"codex",
                         "log":"/secret/log","pid":123,"resumedSession":"secret"}]}
        self.assertEqual(server.safe_agents(state), [{"repo":"me/app","role":"review","item":"8","model":"codex","startedAt":None}])


class HTTPTests(unittest.TestCase):
    def setUp(self):
        self.http = server.ThreadingHTTPServer(("127.0.0.1", 0), server.handler(server.SnapshotCache(True, clock=lambda: NOW)))
        self.thread = threading.Thread(target=self.http.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.http.shutdown()
        self.http.server_close()
        self.thread.join()

    def request(self, method, path, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.http.server_port, timeout=3)
        try:
            conn.request(method, path, headers=headers or {})
            r = conn.getresponse()
            return r.status, dict(r.getheaders()), r.read()
        finally:
            conn.close()

    def test_static_and_json_content(self):
        code, headers, body = self.request("GET", "/")
        self.assertEqual(code, 200)
        self.assertIn(b"Factory overview", body)
        self.assertIn("frame-ancestors 'none'", headers["Content-Security-Policy"])
        code, headers, body = self.request("GET", "/api/snapshot")
        self.assertEqual(code, 200)
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertTrue(json.loads(body)["demo"])
        self.assertNotIn("Access-Control-Allow-Origin", headers)
        code, headers, body = self.request("GET", "/grain.svg")
        self.assertEqual(code, 200)
        self.assertEqual(headers["Content-Type"], "image/svg+xml")
        self.assertTrue(body.startswith(b"<svg"))

    def test_reject_cross_origin_and_host(self):
        self.assertEqual(self.request("GET", "/api/snapshot", {"Host":"attacker.test"})[0], 403)
        self.assertEqual(self.request("GET", "/api/snapshot", {"Origin":"https://attacker.test"})[0], 403)

    def test_no_arbitrary_paths_or_mutation(self):
        for path in ("/../goat-config.json", "/api/snapshot?file=/etc/passwd", "/api/pause"):
            self.assertEqual(self.request("GET", path)[0], 404)
        self.assertEqual(self.request("POST", "/api/snapshot")[0], 405)


if __name__ == "__main__":
    unittest.main()
