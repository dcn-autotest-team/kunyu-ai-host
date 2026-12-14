"""#190 regression: one idle predicate, queue, rate limit, restart history."""
import json
import re
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from scripts import restart_gate as gate


def fake_api(host=None, show=None):
    host = host or {"running": False, "brain": {"state": "idle"}}
    show = show or {"meeting": {"running": False},
                    "stage": {"online": True, "viewport": {"visible": False}},
                    "avatar": {"conn": "connecting"}}

    def call(path):
        if path.endswith("host/status"):
            return host
        if path.endswith("show/state"):
            return show
        raise AssertionError(path)

    return call


class BusyPredicateTest(unittest.TestCase):
    def reason(self, host=None, show=None):
        return gate.busy_reason(api_fn=fake_api(host, show), gates=re.compile("(?!)"))

    def test_idle_standby_page_allows_restart(self):
        self.assertIsNone(self.reason())

    def test_recording_meeting_states_defer(self):
        self.assertEqual(self.reason(host={"running": True}), "meeting active")
        self.assertEqual(self.reason(host={"running": False,
                                           "brain": {"state": "discussing"}}),
                         "brain discussing")
        show = {"meeting": {"running": True},
                "stage": {"online": True, "viewport": {"visible": False}},
                "avatar": {"conn": "connecting"}}
        self.assertEqual(self.reason(show=show), "show meeting active")

    def test_visible_or_connected_stage_defers(self):
        base = {"meeting": {"running": False},
                "stage": {"online": True, "viewport": {"visible": True}},
                "avatar": {"conn": "connecting"}}
        self.assertEqual(self.reason(show=base), "stage page visible")
        show = {"meeting": {"running": False},
                "stage": {"online": True, "viewport": {"visible": False}},
                "avatar": {"conn": "connected", "desired": "connected"}}
        self.assertEqual(self.reason(show=show), "stage media connected")
        # Nobody asked for the avatar: a leftover tab holding the session is not
        # a viewer we must protect (#309 — it used to defer every deploy tick).
        show["avatar"] = {"conn": "connected", "desired": "disconnected"}
        self.assertIsNone(self.reason(show=show))
        # Connected media on an offline stage is a teardown window, not a viewer.
        show["stage"]["online"] = False
        self.assertIsNone(self.reason(show=show))
        # A closed page leaves viewport.visible=true behind (mobile 390x844 seen
        # 2026-12-14 with 120s-old heartbeat); that is not a live viewer either.
        stale = {"meeting": {"running": False},
                 "stage": {"online": False, "viewport": {"visible": True}},
                 "avatar": {"conn": "idle", "desired": "disconnected"}}
        self.assertIsNone(self.reason(show=stale))

    def test_unreachable_8010_defers(self):
        def down(_path):
            raise OSError("connection refused")
        self.assertIn("8010 status unavailable",
                      gate.busy_reason(api_fn=down, gates=re.compile("(?!)")))

    def test_gate_process_defers_but_self_is_ignored(self):
        lines = "python3 -I /root/kunyu-app/tests/tools/stage_acceptance_gate.py"
        fake = SimpleNamespace(stdout=lines)
        with patch.object(gate.subprocess, "run", return_value=fake):
            reason = gate.busy_reason(api_fn=fake_api(), gates=gate.EXTERNAL_GATES)
        self.assertTrue(reason.startswith("gate running: "), reason)


class QueueTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.queue = self.root / "queue"

    def test_duplicate_source_reason_is_not_queued_twice(self):
        first = gate.request("branch-watch", "new branch pr/x", queue_dir=self.queue)
        self.assertIsNotNone(first)
        self.assertIsNone(gate.request("branch-watch", "new branch pr/x",
                                       queue_dir=self.queue))
        items = gate.pending(queue_dir=self.queue)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["source"], "branch-watch")

    def test_queue_is_ordered_by_time(self):
        gate.request("a", "first", queue_dir=self.queue, now=100)
        gate.request("b", "second", queue_dir=self.queue, now=200)
        self.assertEqual([i["reason"] for i in gate.pending(queue_dir=self.queue)],
                         ["first", "second"])

    def test_clear_only_matching_reason(self):
        gate.request("s", "new branch pr/x", queue_dir=self.queue)
        gate.request("s", "keep me", queue_dir=self.queue)
        self.assertEqual(gate.clear_pending(queue_dir=self.queue, reason="pr/x"), 1)
        self.assertEqual([i["reason"] for i in gate.pending(queue_dir=self.queue)],
                         ["keep me"])


class ApplyAndReportTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.log = self.root / "restarts.jsonl"
        self.queue = self.root / "queue"
        # apply()/consume() use the shared gate list; keep them independent of
        # whatever optimization_gate run happens to be live on this host.
        patcher = patch.object(gate, "EXTERNAL_GATES", re.compile("(?!)"))
        patcher.start()
        self.addCleanup(patcher.stop)

    def ok_runner(self):
        return SimpleNamespace(returncode=0)

    def test_idle_apply_restarts_records_and_checks_health(self):
        result = gate.apply(source="branch-watch", reason="new branch pr/x",
                            api_fn=fake_api(), runner=self.ok_runner,
                            health=lambda _deadline: True,
                            lock_dir=self.root, log_path=self.log)
        self.assertEqual(result["status"], "ok")
        entry = json.loads(self.log.read_text().splitlines()[0])
        self.assertTrue(entry["ok"])
        self.assertEqual(entry["source"], "branch-watch")

    def test_busy_apply_is_deferred_without_record_or_restart(self):
        def must_not_run():
            raise AssertionError("restart ran while busy")

        show = {"meeting": {"running": False},
                "stage": {"online": True, "viewport": {"visible": True}},
                "avatar": {"conn": "connecting"}}
        result = gate.apply(source="branch-watch", reason="x",
                            api_fn=fake_api(show=show), runner=must_not_run,
                            lock_dir=self.root, log_path=self.log)
        self.assertEqual(result["status"], "deferred")
        self.assertFalse(self.log.exists())

    def test_unhealthy_restart_is_recorded_as_failure(self):
        result = gate.apply(source="git-sync", reason="deploy",
                            api_fn=fake_api(), runner=self.ok_runner,
                            health=lambda _deadline: False,
                            lock_dir=self.root, log_path=self.log)
        self.assertEqual(result["status"], "failed")
        self.assertFalse(json.loads(self.log.read_text().splitlines()[0])["ok"])

    def test_consume_applies_oldest_request_only_when_idle(self):
        gate.request("branch-watch", "new branch pr/x", queue_dir=self.queue,
                     now=1000)
        gate.request("branch-watch", "new branch pr/y", queue_dir=self.queue,
                     now=1001)
        with patch.object(gate, "MIN_INTERVAL_SEC", 0):
            result = gate.consume(queue_dir=self.queue, lock_dir=self.root,
                                  log_path=self.log, api_fn=fake_api(),
                                  runner=self.ok_runner,
                                  health=lambda _deadline: True, now=2000)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["request"]["reason"], "new branch pr/x")
        remaining = gate.pending(queue_dir=self.queue)
        self.assertEqual([i["reason"] for i in remaining], ["new branch pr/y"])

    def test_consume_respects_min_interval(self):
        gate.record(source="git-sync", reason="deploy", ok=True,
                    log_path=self.log, now=1000)
        gate.request("branch-watch", "new branch pr/x", queue_dir=self.queue,
                     now=1001)
        result = gate.consume(queue_dir=self.queue, lock_dir=self.root,
                              log_path=self.log, api_fn=fake_api(),
                              runner=self.ok_runner, min_interval=1800, now=1100)
        self.assertIsNone(result)
        self.assertEqual(len(gate.pending(queue_dir=self.queue)), 1)

    def test_report_counts_window_and_flags_threshold(self):
        for ts in (100, 200, 5000):
            gate.record(source="git-sync", reason="deploy", ok=True,
                        log_path=self.log, now=ts)
        data = gate.report(hours=1, threshold=2, log_path=self.log, now=5000 + 3600)
        self.assertEqual(data["count"], 1)  # ts=5000 sits exactly on the window edge
        self.assertFalse(data["over_threshold"])


if __name__ == "__main__":
    unittest.main()
