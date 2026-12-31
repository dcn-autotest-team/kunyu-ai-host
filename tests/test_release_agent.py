"""发布代理纯逻辑单元测试（不联网、不动生产 git、不起服务）。"""
import json
import logging
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts import release_agent as ra


class VersionBumpTest(unittest.TestCase):
    def test_feature_bumps_minor(self):
        self.assertEqual(ra.bump_version("v0.2.0", ["feat(web): console"]), "v0.3.0")

    def test_fix_bumps_patch(self):
        self.assertEqual(ra.bump_version("v0.2.0", ["fix(asr): timeout"]), "v0.2.1")

    def test_docs_only_is_patch(self):
        self.assertEqual(ra.bump_version("v0.2.0", ["chore: docs"]), "v0.2.1")

    def test_breaking_bumps_major(self):
        self.assertEqual(ra.bump_version("v0.2.0", ["feat(api)!: drop v0"]), "v1.0.0")
        self.assertEqual(
            ra.bump_version("v0.2.0", ["feat(api): x"], ["body\n\nBREAKING CHANGE: yep"]),
            "v1.0.0")

    def test_no_commits_returns_none(self):
        self.assertIsNone(ra.bump_version("v0.2.0", []))

    def test_non_conventional_commit_is_patch(self):
        self.assertEqual(ra.bump_version("v0.2.0", ["random subject"]), "v0.2.1")

    def test_parse_semver(self):
        self.assertEqual(ra.parse_semver("v1.2.3"), (1, 2, 3))
        self.assertEqual(ra.parse_semver("0.2.0"), (0, 2, 0))
        self.assertIsNone(ra.parse_semver("nightly"))


class CommitClassifyTest(unittest.TestCase):
    def test_types(self):
        cases = {
            "feat(web): x": "feat",
            "fix: y": "fix",
            "perf(tts): z": "perf",
            "test(gates): w": "test",
            "Merge branch 'main'": "other",
            "": "other",
        }
        for subject, kind in cases.items():
            self.assertEqual(ra.classify_commit(subject), kind, subject)

    def test_breaking_marker(self):
        self.assertTrue(ra.is_breaking("feat(api)!: drop v0"))
        self.assertFalse(ra.is_breaking("feat(api): add v0"))


class BranchFilterTest(unittest.TestCase):
    def test_blacklist_patterns(self):
        for name in ("release-v0.1.0-main", "deploy-150-20261205", "pre-merge-x",
                     "sync-150-main", "product/v1-hardening", "wip-foo", "backup-x"):
            self.assertTrue(ra.is_blocked_branch(name), name)
        for name in ("pr/console-s1", "feature/foo", "chore/cleanup"):
            self.assertFalse(ra.is_blocked_branch(name), name)

    def test_extra_blacklist_from_env(self):
        self.assertTrue(ra.is_blocked_branch("experiment/x", "experiment/*"))
        self.assertFalse(ra.is_blocked_branch("experiment/y", "other/*"))


class ManagedPathTest(unittest.TestCase):
    def test_managed_surfaces(self):
        self.assertTrue(ra.touches_managed(["tts/omnitts.py"]))
        self.assertTrue(ra.touches_managed(["host/kb/answer.py"]))
        self.assertTrue(ra.touches_managed(["server/host_routes.py"]))
        self.assertTrue(ra.touches_managed(["deploy/docker/render/musetalk_api.py"]))
        self.assertFalse(ra.touches_managed(["web/host.html", "docs/x.md"]))
        self.assertFalse(ra.touches_managed([]))


class SystemdReleaseConfigTest(unittest.TestCase):
    def test_release_service_uses_current_agent_baseline(self):
        service = (REPO_ROOT / "deploy/systemd/kunyu-release-agent.service").read_text()
        active = (line for line in service.splitlines() if line.strip().startswith("Environment="))
        self.assertFalse(
            any("KUNYU_RELEASE_BASELINE=" in line for line in active),
            "The tracked systemd unit must inherit the release agent baseline; "
            "use a site-specific drop-in for intentional overrides.",
        )


class WindowTest(unittest.TestCase):
    def test_parse_hhmm(self):
        self.assertEqual(ra.parse_hhmm("22:00"), 1320)
        self.assertEqual(ra.parse_hhmm("9:05"), 545)
        with self.assertRaises(ValueError):
            ra.parse_hhmm("25:00")

    def test_window_boundary(self):
        day = datetime(2026, 12, 7, tzinfo=timezone(timedelta(hours=8)))
        self.assertFalse(ra.in_release_window(day.replace(hour=21, minute=59)))
        self.assertTrue(ra.in_release_window(day.replace(hour=22, minute=0)))
        self.assertTrue(ra.in_release_window(day.replace(hour=23, minute=59)))

    def test_quiet_period(self):
        now = datetime(2026, 12, 7, 22, 0, tzinfo=timezone(timedelta(hours=8)))
        self.assertFalse(ra.quiet_enough(now, (now - timedelta(minutes=44)).timestamp(), 45))
        self.assertTrue(ra.quiet_enough(now, (now - timedelta(minutes=45)).timestamp(), 45))


class MeetingStateTest(unittest.TestCase):
    def test_meeting_active_variants(self):
        self.assertFalse(ra.meeting_active(None))
        self.assertFalse(ra.meeting_active({"data": {"running": False, "brain": None}}))
        # 空闲时 meeting_id 也可能是 "default"（历史残留），不能当会议中。
        self.assertFalse(ra.meeting_active(
            {"data": {"running": False, "meeting_id": "default",
                      "brain": {"state": "closed"}}}))
        self.assertTrue(ra.meeting_active({"data": {"running": True}}))
        self.assertTrue(ra.meeting_active({"data": {"brain": {"state": "discussing"}}}))
        self.assertTrue(ra.meeting_active({"data": {"brain": {"state": "closing"}}}))


class ReleaseSafetyRecheckTest(unittest.TestCase):
    IDLE = {"code": 0, "data": {"running": False, "brain": None}}

    def run_release(self, statuses, hold_after_gates=False):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            report = SimpleNamespace(data={}, finish=Mock())
            def verify():
                if hold_after_gates:
                    (state / "HOLD").touch()
                return True
            agent = SimpleNamespace(
                release_reason=lambda: None, report=report, dry_run=False,
                integ=SimpleNamespace(out=lambda *args: "fix(av): repair stage"),
                _last_tag=lambda: "v0.2.0",
                gates=SimpleNamespace(release_verify=Mock(side_effect=verify)),
                _deploy=Mock(),
            )
            with (patch.object(ra, "STATE_DIR", state),
                  patch.object(ra, "host_status", side_effect=statuses),
                  patch.object(ra, "git", return_value=SimpleNamespace(stdout="")),
                  patch.object(ra, "git_out", return_value="test-head")):
                ra.Agent.maybe_release(agent)
            return agent

    def test_unreachable_before_gates_never_reaches_release(self):
        agent = self.run_release([None, self.IDLE])
        agent.gates.release_verify.assert_not_called()
        agent._deploy.assert_not_called()

    def test_unreachable_or_malformed_after_gates_does_not_deploy(self):
        for status in (None, {"code": 1, "data": {}}, {"code": 0, "data": {}}):
            with self.subTest(status=status):
                agent = self.run_release([self.IDLE, status])
                agent.gates.release_verify.assert_called_once()
                agent._deploy.assert_not_called()

    def test_hold_added_during_gates_does_not_deploy(self):
        agent = self.run_release([self.IDLE, self.IDLE], hold_after_gates=True)
        agent.gates.release_verify.assert_called_once()
        agent._deploy.assert_not_called()

    def test_verified_idle_still_allows_deploy(self):
        self.run_release([self.IDLE, self.IDLE])._deploy.assert_called_once()


def _gate_json(ts, **overrides):
    data = {
        "schema": "kunyu.optimization_gate.v1",
        "run": ts,
        "status": "PASS",
        "components": [],
        "component_status": {},
        "checks": [],
        "unit_tests": {
            "status": "PASS",
            "tests": [{"module": "tests.example", "status": "PASS", "ran": 2}],
        },
        "failures": [],
        "unit_failures": [],
    }
    data.update(overrides)
    return data


class GateOutcomeTest(unittest.TestCase):
    def test_failing_modules_are_deduped(self):
        text = (
            "FAIL: test_a (tests.test_remote_m150.PrefetchTest)\n"
            "FAIL: test_b (tests.test_remote_m150.FetchLoopTest)\n"
            "ERROR: test_c (tests.kb.test_prefetch.KBTest)\n"
            "FAIL: bare_line_without_module\n"
        )
        self.assertEqual(ra.failing_test_modules(text),
                         ["tests.kb.test_prefetch", "tests.test_remote_m150"])

    def _gate_result(self, data=None, *, ts="t1", rc=0, raw=None, log_text=None,
                     unit_required=False, allow_dry_run_log=False):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            if raw is not None:
                (out / f"{ts}.json").write_text(raw, encoding="utf-8")
            elif data is not None:
                (out / f"{ts}.json").write_text(json.dumps(data), encoding="utf-8")
            log = None
            if log_text is not None:
                log = out / "gate.log"
                log.write_text(log_text, encoding="utf-8")
            return ra.gate_outcome(out, ts, rc, log,
                                   unit_required=unit_required,
                                   allow_dry_run_log=allow_dry_run_log)

    def test_pass_and_fail(self):
        status, _ = self._gate_result(_gate_json("t1"))
        self.assertEqual(status, "PASS")
        status, note = self._gate_result(
            _gate_json("t1", status="FAIL", failures=[{"check": "x"}]), rc=1)
        self.assertEqual(status, "FAIL")
        self.assertIn("failures=1", note)

    def test_missing_json_is_fail_even_with_exit_zero(self):
        self.assertEqual(self._gate_result(None, ts="nope", rc=1)[0], "FAIL")
        status, note = self._gate_result(None, ts="nope", rc=0,
                                     log_text="all good\n")
        self.assertEqual(status, "FAIL")
        self.assertIn("missing", note)

    def test_bad_or_empty_json_is_fail(self):
        for raw in ("{not json", "[]", "{}"):
            with self.subTest(raw=raw):
                self.assertEqual(self._gate_result(raw=raw)[0], "FAIL")
        self.assertEqual(self._gate_result(_gate_json("t1", schema="other"))[0], "FAIL")
        self.assertEqual(self._gate_result(_gate_json("other-run"))[0], "FAIL")

    def test_non_pass_status_is_fail(self):
        for status in ("FAIL", "SKIP", "WARN"):
            with self.subTest(status=status):
                self.assertEqual(
                    self._gate_result(_gate_json("t1", status=status))[0], "FAIL")

    def test_failures_with_pass_status_is_fail(self):
        status, note = self._gate_result(
            _gate_json("t1", failures=[{"check": "render"}]))
        self.assertEqual(status, "FAIL")
        self.assertIn("failures=1", note)

    def test_empty_or_all_skipped_evidence_is_fail(self):
        cases = [
            _gate_json("t1", checks=[], unit_tests=None),
            _gate_json("t1", checks=[{"component": "render", "status": "SKIP"}],
                       unit_tests=None),
            _gate_json("t1", checks=[], unit_tests={
                "status": "SKIP", "tests": [{"module": "tests.x", "status": "SKIP"}]}),
            _gate_json("t1", checks=[], unit_tests={
                "status": "PASS", "tests": [{"module": "tests.x", "status": "SKIP"}]}),
            _gate_json("t1", checks=[], unit_tests={"status": "PASS", "tests": []}),
            _gate_json("t1", checks=[], unit_tests=None),
        ]
        for data in cases:
            with self.subTest(data=data):
                self.assertEqual(self._gate_result(data)[0], "FAIL")

    def test_component_gate_rejects_missing_or_skipped_component(self):
        base = dict(
            components=["asr", "tts"],
            component_status={"asr": "PASS"},
            checks=[{"component": "asr", "status": "PASS"},
                    {"component": "tts", "status": "PASS"}],
            unit_tests=None,
        )
        self.assertEqual(self._gate_result(_gate_json("t1", **base), rc=0)[0], "FAIL")
        base["component_status"] = {"asr": "PASS", "tts": "SKIP"}
        status, note = self._gate_result(_gate_json("t1", **base))
        self.assertEqual(status, "FAIL")
        self.assertIn("tts", note)

    def test_component_warn_is_allowed_when_a_check_passes(self):
        data = _gate_json(
            "t1",
            components=["asr", "tts"],
            component_status={"asr": "PASS", "tts": "WARN"},
            checks=[{"component": "asr", "status": "PASS"},
                    {"component": "tts", "status": "PASS"},
                    {"component": "tts", "status": "WARN"}],
            unit_tests=None,
        )
        self.assertEqual(self._gate_result(data)[0], "PASS")

    def test_component_must_have_checks(self):
        data = _gate_json(
            "t1", components=["render"], component_status={"render": "PASS"},
            checks=[], unit_tests=None)
        self.assertEqual(self._gate_result(data)[0], "FAIL")

    def test_dry_run_log_is_pass(self):
        status, note = self._gate_result(
            None, ts="dry", rc=0, log_text="self-check PASS\nDRY RUN: OK\n",
            allow_dry_run_log=True)
        self.assertEqual(status, "PASS")
        self.assertIn("dry-run", note)
        # A normal unit/component gate must not borrow a dry-run log as proof.
        self.assertEqual(self._gate_result(
            None, ts="unit", rc=0, log_text="self-check PASS\nDRY RUN: OK\n")[0],
            "FAIL")

    def test_unit_required_gate_rejects_missing_or_skipped_unit_tests(self):
        data = _gate_json("t1", checks=[{"component": "x", "status": "PASS"}],
                          unit_tests=None)
        self.assertEqual(self._gate_result(data, unit_required=True)[0], "FAIL")
        all_skip = _gate_json(
            "t1", checks=[],
            unit_tests={"status": "PASS", "tests": [
                {"module": "tests.x", "status": "SKIP", "ran": 1}]})
        self.assertEqual(self._gate_result(all_skip, unit_required=True)[0], "FAIL")
        self.assertEqual(self._gate_result(
            _gate_json("t1"), unit_required=True)[0], "PASS")

    def test_dry_run_failed_log_is_fail(self):
        self.assertEqual(
            self._gate_result(None, ts="dry", rc=2, log_text="DRY RUN: FAILED\n")[0],
            "FAIL")
        self.assertEqual(
            self._gate_result(None, ts="dry", rc=0, log_text="self-check PASS\n")[0],
            "FAIL")

    def test_nonzero_exit_with_pass_json_is_fail(self):
        self.assertEqual(self._gate_result(_gate_json("t1"), rc=1)[0], "FAIL")


class GatesPolicyTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.integ = SimpleNamespace(path=self.root)
        self.report = SimpleNamespace(run_id="run", gate=Mock())
        with patch.object(ra, "STATE_DIR", self.root):
            self.gates = ra.Gates(self.integ, self.report,
                                  logging.getLogger("test-gates"))

    def test_fast_rejects_unit_skip_and_dry_skip(self):
        def fast(statuses, *, managed=False, text=True, rules=True,
                 components=True, e2e=True):
            with patch.object(self.gates, "_gate",
                              side_effect=[{"status": s} for s in statuses]), \
                 patch.object(self.gates, "text_gate", return_value=text), \
                 patch.object(self.gates, "rules_gate", return_value=rules), \
                 patch.object(self.gates, "components", return_value=components), \
                 patch.object(self.gates, "e2e_pair", return_value=e2e), \
                 patch.object(ra, "FULL_UNIT_PER_PR", False):
                return self.gates.fast("pr", managed=managed)

        self.assertTrue(fast(["PASS", "PASS"]))
        self.assertFalse(fast(["PASS", "SKIP"]))
        self.assertFalse(fast(["SKIP", "PASS"]))
        self.assertFalse(fast(["PASS", "PASS"], text=False))
        self.assertFalse(fast(["PASS", "PASS"], rules=False))
        self.assertFalse(fast(["PASS", "PASS"], managed=True, components=False))
        self.assertFalse(fast(["PASS", "PASS"], managed=True, e2e=False))

    def test_components_requires_pass(self):
        with patch.object(self.gates, "_gate", return_value={"status": "SKIP"}):
            self.assertFalse(self.gates.components("pr"))
        with patch.object(self.gates, "_gate", return_value={"status": "PASS"}):
            self.assertTrue(self.gates.components("pr"))

    def _release_verify(self, statuses, *, e2e=True, text=True, rules=True,
                        full="PASS", speech=True, ui=True):
        with patch.object(self.gates, "_gate",
                          side_effect=[{"status": s} for s in statuses]), \
             patch.object(self.gates, "e2e_pair", return_value=e2e), \
             patch.object(self.gates, "text_gate", return_value=text), \
             patch.object(self.gates, "rules_gate", return_value=rules), \
             patch.object(self.gates, "full_unittest", return_value={"status": full}), \
             patch.object(self.gates, "speech", return_value=speech), \
             patch.object(self.gates, "ui", return_value=ui):
            return self.gates.release_verify()

    def test_release_verify_requires_pass_for_all_gates(self):
        self.assertTrue(self._release_verify(["PASS", "PASS", "PASS"]))
        for statuses in (["SKIP", "PASS", "PASS"],
                         ["PASS", "SKIP", "PASS"],
                         ["PASS", "PASS", "SKIP"]):
            with self.subTest(statuses=statuses):
                self.assertFalse(self._release_verify(statuses))
        self.assertFalse(self._release_verify(["PASS", "PASS", "PASS"], e2e=False))
        self.assertFalse(self._release_verify(["PASS", "PASS", "PASS"], text=False))
        self.assertFalse(self._release_verify(["PASS", "PASS", "PASS"], rules=False))
        self.assertFalse(self._release_verify(["PASS", "PASS", "PASS"], full="FAIL"))
        self.assertFalse(self._release_verify(["PASS", "PASS", "PASS"], speech=False))
        self.assertFalse(self._release_verify(["PASS", "PASS", "PASS"], ui=False))

    def test_manual_e2e_skip_is_preserved(self):
        with patch.object(ra, "SKIP_E2E", True), \
             patch.object(self.gates, "_gate") as gate_mock:
            self.assertTrue(self.gates.e2e_pair("pr"))
            gate_mock.assert_not_called()
        self.report.gate.assert_called_with(
            "E2E-A/B", "SKIP", "", "KUNYU_RELEASE_SKIP_E2E=1（人工维护）")

    def test_rules_gate_uses_explicit_root(self):
        log_path = self.root / "rules.log"
        with patch.object(self.gates, "_run",
                          return_value=(0, log_path)) as run_mock:
            self.assertTrue(self.gates.rules_gate("pr"))
        cmd = run_mock.call_args.args[0]
        self.assertIn("--root", cmd)
        self.assertEqual(cmd[cmd.index("--root") + 1], str(self.root))

    def test_protected_gate_changes(self):
        changed = ["host/brain.py", "scripts/rules_gate.py", "tests/baseline/x.json"]
        self.assertEqual(ra.protected_gate_changes(changed),
                         ["scripts/rules_gate.py", "tests/baseline/x.json"])


class RollbackSafetyTest(unittest.TestCase):
    def _run_rollback(self, *, git_results=None, safety=None, restart_status="ok",
                      healthy=True, expected_head="newhead",
                      dirty_status="", reset_result=None):
        git_results = git_results or {}
        report = SimpleNamespace(data={}, finish=Mock(), gate=Mock())
        agent = SimpleNamespace(log=logging.getLogger("test-rollback"),
                                report=report)
        calls = []
        state = {"head": expected_head}

        def fake_git(*args):
            calls.append(args)
            if args[:2] == ("rev-parse", "HEAD"):
                return SimpleNamespace(returncode=0, stdout=state["head"] + "\n",
                                       stderr="")
            if args[0] == "status":
                return SimpleNamespace(returncode=0, stdout=dirty_status, stderr="")
            if args[0] == "reset":
                res = reset_result or SimpleNamespace(returncode=0, stdout="", stderr="")
                if res.returncode == 0:
                    state["head"] = args[-1]
                return res
            if args[0] == "tag":
                return SimpleNamespace(returncode=0, stdout="", stderr="")
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        with tempfile.TemporaryDirectory() as tmp, \
             patch.object(ra, "git", side_effect=fake_git), \
             patch.object(ra, "git_out", return_value=expected_head), \
             patch.object(ra, "ROOT", Path(tmp)), \
             patch.object(ra, "STATE_DIR", Path(tmp)), \
             patch.object(ra, "release_safety_blocker", return_value=safety), \
             patch.object(ra, "wait_healthy", return_value=healthy), \
             patch.object(ra, "RunLock") as lock_cls, \
             patch.object(ra, "restart_gate") as gate:
            lock_cls.return_value.__enter__.return_value = None
            lock_cls.return_value.__exit__.return_value = None
            gate.apply.return_value = {"status": restart_status}
            gate.record = Mock()
            ra.Agent._rollback_local(
                agent, "oldhead", "v0.1.0", "v0.2.0", "health failed",
                restart=True, delete_tag=True, expected_head=expected_head)
        return agent, calls, gate

    def test_reset_failure_preserves_tag_and_does_not_claim_success(self):
        agent, calls, gate = self._run_rollback(reset_result=SimpleNamespace(
            returncode=128, stdout="", stderr="fatal: index.lock exists"))
        self.assertFalse(any(c[:2] == ("tag", "-d") for c in calls))
        gate.apply.assert_not_called()
        reason = agent.report.finish.call_args.args[1]
        self.assertIn("rollback FAILED", reason)
        self.assertNotIn("rolled back to", reason)
        self.assertNotIn("healthy", reason)

    def test_unsafe_hold_or_busy_blocks_rollback_before_git_changes(self):
        for blocker in ("HOLD marker present", "a meeting is active",
                        "8010 /api/host/status unreachable"):
            with self.subTest(blocker=blocker):
                agent, calls, gate = self._run_rollback(safety=blocker)
                self.assertFalse(any(c[0] in ("reset", "tag") for c in calls))
                gate.apply.assert_not_called()
                self.assertIn("rollback SKIPPED",
                              agent.report.finish.call_args.args[1])

    def test_dirty_worktree_blocks_rollback(self):
        agent, calls, gate = self._run_rollback(dirty_status=" M file.txt\n")
        self.assertFalse(any(c[0] in ("reset", "tag") for c in calls))
        gate.apply.assert_not_called()
        self.assertIn("worktree", agent.report.finish.call_args.args[1])

    def test_clean_safe_rollback_verifies_restart_and_health(self):
        agent, calls, gate = self._run_rollback()
        self.assertIn(("reset", "--keep", "oldhead"), calls)
        self.assertIn(("tag", "-d", "v0.2.0"), calls)
        self.assertFalse(gate.apply.call_args.kwargs.get("force"))
        self.assertIn("rolled back to v0.1.0",
                      agent.report.finish.call_args.args[1])


class OptimizationGateUnitClassifyTest(unittest.TestCase):
    def test_import_error_and_all_skipped_classification(self):
        from scripts import optimization_gate as og
        self.assertEqual(
            og._classify_unit_result(0, "Ran 1 test\n\nOK (skipped=1)", 1)[0],
            "FAIL")
        self.assertEqual(
            og._classify_unit_result(
                1,
                "unittest.loader._FailedTest\nModuleNotFoundError: No module named 'host.x'",
                None)[0],
            "FAIL")
        self.assertEqual(
            og._classify_unit_result(
                1,
                "unittest.loader._FailedTest\nModuleNotFoundError: No module named 'requests'",
                None)[0],
            "SKIP")
        self.assertEqual(
            og._classify_unit_result(0, "Ran 2 tests\n\nOK (skipped=1)", 2)[0],
            "PASS")


class CiShGateEvidenceTest(unittest.TestCase):
    """ci.sh must accept only gate JSON evidence, not just producer exit 0."""

    GOOD_GATE = """import json, sys
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
args = sys.argv[1:]
if "--dry-run" in args:
    print("DRY RUN: OK (stub)")
    sys.exit(0)
ts = args[args.index("--timestamp") + 1]
comps = (args[args.index("--components") + 1].split(",")
         if "--components" in args else [])
payload = {
    "schema": "kunyu.optimization_gate.v1", "run": ts, "status": "PASS",
    "components": comps,
    "component_status": {c: "PASS" for c in comps},
    "checks": [{"id": c + ".x", "component": c, "status": "PASS"} for c in comps],
    "unit_tests": {"status": "PASS", "tests": [
        {"module": "tests.x", "status": "PASS", "ran": 1}]},
    "failures": [], "unit_failures": [],
}
out = ROOT / "tests/baseline/gates"
out.mkdir(parents=True, exist_ok=True)
path = out / (ts + ".json")
path.write_text(json.dumps(payload), encoding="utf-8")
(out / (ts + ".GATE.md")).write_text("stub", encoding="utf-8")
print(f"[gate] json: {path}")
"""

    NO_EVIDENCE_GATE = """import sys
if "--dry-run" in sys.argv:
    print("DRY RUN: OK (stub)")
sys.exit(0)
"""

    E2E_STUB = """import json, sys
from pathlib import Path
args = sys.argv[1:]
eid = args[args.index("--id") + 1]
ROOT = Path(__file__).resolve().parents[2]
out = ROOT / "tests/baseline/gates"
out.mkdir(parents=True, exist_ok=True)
path = out / (eid + ".json")
path.write_text(json.dumps({
    "schema": "kunyu.optimization_gate.v1", "run": eid, "status": "PASS",
    "components": ["e2e"], "component_status": {"e2e": "PASS"},
    "checks": [{"id": "e2e.x", "component": "e2e", "status": "PASS"}],
    "unit_tests": None, "failures": [], "unit_failures": [],
}), encoding="utf-8")
(out / (eid + ".GATE.md")).write_text("stub", encoding="utf-8")
"""

    def _run(self, gate_src):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "scripts").mkdir()
            (root / "tests/tools").mkdir(parents=True)
            (root / "tests/baseline/gates").mkdir(parents=True)
            (root / "scripts/ci.sh").write_text(
                (REPO_ROOT / "scripts/ci.sh").read_text(encoding="utf-8"),
                encoding="utf-8")
            (root / "scripts/optimization_gate.py").write_text(gate_src,
                                                               encoding="utf-8")
            (root / "tests/tools/e2e_b_gate.py").write_text(self.E2E_STUB,
                                                             encoding="utf-8")
            env = dict(os.environ)
            env["PYTHON"] = sys.executable
            p = subprocess.run(["bash", str(root / "scripts/ci.sh"), "gates"],
                               cwd=str(root), env=env, capture_output=True,
                               text=True, timeout=60)
            return p.returncode, p.stdout + p.stderr

    def test_complete_json_evidence_passes(self):
        rc, out = self._run(self.GOOD_GATE)
        self.assertEqual(rc, 0, out[-2000:])
        self.assertIn("gate evidence check: PASS", out)

    def test_exit_zero_without_json_evidence_fails(self):
        rc, out = self._run(self.NO_EVIDENCE_GATE)
        self.assertEqual(rc, 1, out[-2000:])
        self.assertIn("missing JSON", out)
        self.assertIn("FAIL  门禁 unit-only", out)


class CacheClipTest(unittest.TestCase):
    def test_remove_miss_clip(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            keep = root / "clips" / "avatar" / "k1"
            drop = root / "clips" / "avatar" / "k2"
            for directory, text in ((keep, "开场白"), (drop, "联调验收定在周三。")):
                directory.mkdir(parents=True)
                (directory / "meta.json").write_text(
                    json.dumps({"text": text}, ensure_ascii=False), encoding="utf-8")
            removed = ra._remove_miss_clips(root, "联调验收定在周三")
            self.assertEqual(removed, 1)
            self.assertTrue(keep.is_dir())
            self.assertFalse(drop.exists())


class NotesTest(unittest.TestCase):
    def test_notes_have_required_sections(self):
        md = ra.render_release_notes(
            version="v0.3.0", date="2026-12-07", base="tests/baseline/20261206_m01",
            head="a" * 40,
            prs=[{"ref": "pr/console", "sha": "b" * 40, "gate": "PASS"}],
            commits=[("1234567", "feat(web): console"), ("89abcde", "fix(asr): fallback")],
            evidence=[{"name": "dry-run", "status": "PASS",
                       "artifact": "tests/baseline/gates/x.GATE.md"}],
            config={"avatar_id": "tpl_stage_man_illustrated", "REF_FILE": "zh_meet_m01",
                    "tts": "omnitts", "llm_model": "qwen4-35b"},
            previous_version="v0.2.0")
        for needle in ("v0.3.0", "本版变更", "新功能", "修复", "发布前验证",
                       "systemctl restart kunyu-app", "v0.2.0", "tpl_stage_man_illustrated"):
            self.assertIn(needle, md)

    def test_slugify(self):
        self.assertEqual(ra.slugify("chore/cleanup-stale-20261205"),
                         "chore-cleanup-stale-20261205")
        self.assertEqual(ra.slugify("///"), "run")
        self.assertLessEqual(len(ra.slugify("x" * 200)), 48)


class ReportTest(unittest.TestCase):
    def test_report_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            old = ra.STATE_DIR
            ra.STATE_DIR = Path(tmp)
            try:
                report = ra.Report("20261207_220000")
                report.gate("dry-run", "PASS", "a.GATE.md")
                report.finish("OK", "no release", "before window")
                out = report.write()
                data = json.loads((out / "report.json").read_text(encoding="utf-8"))
                self.assertEqual(data["result"], "OK")
                self.assertEqual(data["gates"][0]["name"], "dry-run")
                latest = (Path(tmp) / "latest.md").read_text(encoding="utf-8")
                self.assertIn("dry-run", latest)
            finally:
                ra.STATE_DIR = old


class IntegrationGitTest(unittest.TestCase):
    """在临时仓库里验证“扫描 → 合并”的 git 机制（不跑门禁）。"""

    def _git(self, repo: Path, *args: str) -> str:
        p = subprocess.run(["git", *args], cwd=str(repo), capture_output=True,
                           text=True, check=True)
        return p.stdout.strip()

    def test_scan_and_merge_branch(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            state = Path(tmp) / "state"
            repo.mkdir()
            self._git(repo, "init", "-b", "main")
            self._git(repo, "config", "user.name", "test")
            self._git(repo, "config", "user.email", "test@example.com")
            (repo / "README.md").write_text("base\n", encoding="utf-8")
            self._git(repo, "add", "README.md")
            self._git(repo, "commit", "-m", "chore: base")
            self._git(repo, "checkout", "-b", "feature/x")
            (repo / "feature.txt").write_text("feature\n", encoding="utf-8")
            self._git(repo, "add", "feature.txt")
            self._git(repo, "commit", "-m", "feat: new feature")
            self._git(repo, "checkout", "main")
            self._git(repo, "remote", "add", "backup", str(repo))

            saved = (ra.ROOT, ra.STATE_DIR, ra.BRANCH, ra.INTEGRATION_BRANCH, ra.REMOTE)
            ra.ROOT, ra.STATE_DIR = repo, state
            ra.BRANCH, ra.INTEGRATION_BRANCH, ra.REMOTE = (
                "main", "release/integration", "backup")
            try:
                integ = ra.Integration(logging.getLogger("test-release-agent"))
                integ.ensure()
                integ.sync_from_main()
                # 被其它 worktree checkout 的本地分支视为活跃工作，不进队列。
                wt = Path(tmp) / "wt"
                self._git(repo, "worktree", "add", str(wt), "feature/x")
                try:
                    refs0 = [c["ref"] for c in integ.scan()[0]]
                    self.assertNotIn("feature/x", refs0)
                finally:
                    self._git(repo, "worktree", "remove", "--force", str(wt))
                candidates, skipped = integ.scan()
                refs = [c["ref"] for c in candidates]
                self.assertIn("feature/x", refs)
                cand = next(c for c in candidates if c["ref"] == "feature/x")
                ok, note, changed = integ.merge_candidate(cand)
                self.assertTrue(ok, note)
                self.assertIn("feature.txt", changed)
                self.assertEqual(integ.out("log", "-1", "--format=%s"),
                                 "merge(pr): feature/x")
                self.assertEqual(
                    integ.git("merge-base", "--is-ancestor", cand["sha"], "HEAD").returncode, 0)
                # 已合入的分支不应再次出现在队列里
                refs2 = [c["ref"] for c in integ.scan()[0]]
                self.assertNotIn("feature/x", refs2)
            finally:
                ra.ROOT, ra.STATE_DIR, ra.BRANCH, ra.INTEGRATION_BRANCH, ra.REMOTE = saved


if __name__ == "__main__":
    unittest.main()
