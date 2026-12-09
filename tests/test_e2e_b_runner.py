"""Exercise the isolated E2E launcher, not model performance or the live stage."""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from tests.tools import e2e_b_gate as gate


class IsolatedGateTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.gates = root / "gates"
        self.gates.mkdir()
        self.runtime = root / "runtime"
        self.source = root / "meeting_host/cache/clips/fixture/answer"
        self.source.mkdir(parents=True)
        (self.source / "meta.json").write_text("联调验收定在周三", encoding="utf-8")
        (root / "config.yaml").write_text("avatar_id: fixture\n")
        self.av = gate._load_av_module()
        self.proc = Mock()
        self.proc.poll.return_value = None
        self.av.setup_runtime = Mock(return_value=self.runtime)
        self.av.start_app = Mock(return_value=self.proc)
        self.av.stop_app = Mock()
        for obj, key, value in ((gate, "ROOT", root), (gate, "GATES", self.gates),
                                (gate, "_load_av_module", lambda: self.av)):
            context = patch.object(obj, key, value)
            context.start()
            self.addCleanup(context.stop)

    def run_gate(self, *, mode="hit", report=None, child_rc=0, real_wait=False, write_md=True):
        run = "test-" + mode
        artifact = self.gates / (run + ".json")
        target = "0.5" if mode == "hit" else "3.2"

        def child(args, cwd, env):
            self.assertEqual(args[args.index("--baseline") + 1], "tests/baseline/20261208_t16_30fps")
            self.assertEqual(args[args.index("--target-final-audio") + 1], target)
            self.assertEqual(args[args.index("--target-opening-audio") + 1], "0.5")
            self.assertEqual(env["BENCH_API"], "https://127.0.0.1:19884")
            copied = self.runtime / "meeting_host/cache/clips/fixture/answer"
            self.assertEqual(copied.exists(), mode == "hit")
            if report is not None:
                payload = json.dumps(dict(report, run=report.get("run", run))) if isinstance(report, dict) else report
                artifact.write_text(payload)
                if write_md:
                    (self.gates / (run + ".GATE.md")).write_text("# " + run)
            return child_rc

        if not real_wait:
            self.av.wait_status = Mock(return_value=True)
        argv = ["gate", "--id", run, "--mode", mode, "--port", "19884"]
        with patch.object(sys, "argv", argv), patch.object(gate.subprocess, "call", side_effect=child) as launch:
            rc = gate.main()
        self.assertTrue((self.source / "meta.json").is_file())
        return rc, launch.called

    def test_healthy_child_hit_and_miss(self):
        with patch.object(self.av.requests, "get", return_value=Mock(status_code=200)) as health:
            for mode in ("hit", "miss"):
                with self.subTest(mode=mode):
                    result = self.run_gate(mode=mode, real_wait=True, report={
                        "status": "PASS", "component_status": {"e2e": "PASS"}, "failures": [],
                    })
                    self.assertEqual(result, (0, True))
                    health.assert_called_with("https://127.0.0.1:19884/api/host/status",
                                              verify=False, timeout=2)
                    self.av.stop_app.assert_called_with(self.proc)

    def test_exited_app_is_not_a_healthy_port(self):
        self.proc.poll.return_value = 1
        with patch.object(self.av.requests, "get") as health:
            rc, launched = self.run_gate(real_wait=True)
            self.assertNotEqual(rc, 0)
            self.assertFalse(launched)
            health.assert_not_called()
            self.av.stop_app.assert_called_once_with(self.proc)

    def test_missing_skipped_or_misattributed_evidence_is_not_pass(self):
        good = {"status": "PASS", "component_status": {"e2e": "PASS"}, "failures": []}
        for report, child_rc in ((None, 0), (dict(good, status="SKIP"), 0),
                                 (dict(good, run="other"), 0),
                                 (dict(good, component_status={"e2e": "SKIP"}), 0),
                                 (dict(good, failures=["failed"]), 0), ("not JSON", 0), (good, 1)):
            with self.subTest(report=report, child_rc=child_rc):
                for artifact in self.gates.glob("test-hit.*"):
                    artifact.unlink()
                rc, launched = self.run_gate(report=report, child_rc=child_rc)
                self.assertTrue(launched)
                self.assertNotEqual(rc, 0)

    def test_json_without_the_gate_report_is_not_pass(self):
        ok = {"status": "PASS", "component_status": {"e2e": "PASS"}, "failures": []}
        rc, launched = self.run_gate(report=ok, write_md=False)
        self.assertTrue(launched)
        self.assertNotEqual(rc, 0)

    def test_refuse_reused_run_id_before_starting_app(self):
        path = self.gates / "test-hit.json"
        path.write_text('{"status":"PASS","run":"test-hit","component_status":{"e2e":"PASS"},"failures":[]}')
        before = path.read_bytes()
        rc, launched = self.run_gate()
        self.assertNotEqual(rc, 0)
        self.assertFalse(launched)
        self.av.start_app.assert_not_called()
        self.assertEqual(path.read_bytes(), before)
