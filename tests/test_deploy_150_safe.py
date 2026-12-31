"""Pure decision + isolated flow tests for scripts/deploy_150_safe.py (no network/systemd)."""
import fcntl
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from scripts import deploy_150_safe as guard  # noqa: E402


def state(running, **extra):
    base = {"running": running, "phase": "discussion" if running else None,
            "started_at": "2026-12-22T10:00:00Z" if running else None,
            "title": "周会", "lease": {"holder": "console"} if running else None}
    base.update(extra)
    return base


class GuardDecisionTest(unittest.TestCase):
    def test_idle_allows(self):
        code, msg = guard.guard_decision(state(False))
        self.assertEqual(code, 0)
        self.assertIn("idle", msg)

    def test_running_blocks_with_details(self):
        code, msg = guard.guard_decision(state(True))
        self.assertEqual(code, 2)
        self.assertIn("RUNNING", msg)
        self.assertIn("discussion", msg)
        self.assertIn("2026-12-22T10:00:00Z", msg)
        self.assertIn("周会", msg)
        self.assertIn("console", msg)

    def test_missing_state_fails_closed(self):
        code, msg = guard.guard_decision(None, error="HTTP 503")
        self.assertEqual(code, 3)
        self.assertIn("HTTP 503", msg)
        self.assertIn("fail-closed", msg)

    def test_malformed_running_fails_closed(self):
        code, _ = guard.guard_decision({"running": "yes"})
        self.assertEqual(code, 3)
        code, _ = guard.guard_decision({})
        self.assertEqual(code, 3)

    def test_force_does_not_override_running(self):
        code, msg = guard.guard_decision(state(True), force=True)
        self.assertEqual(code, 2)
        self.assertIn("RUNNING", msg)
        self.assertIn("force", msg)

    def test_force_does_not_override_unreachable_or_malformed(self):
        code, msg = guard.guard_decision(None, force=True, error="timeout")
        self.assertEqual(code, 3)
        self.assertIn("timeout", msg)
        self.assertIn("force", msg)
        code, msg = guard.guard_decision({"running": "yes"}, force=True)
        self.assertEqual(code, 3)
        self.assertIn("force", msg)


class ParseStateTest(unittest.TestCase):
    def test_extracts_meeting_and_lease(self):
        doc = {"code": 0, "data": {
            "meeting": {"running": True, "phase": "opening",
                        "started_at": "2026-12-22T09:00:00Z", "item_title": "开场"},
            "lease": {"holder": "console"}}}
        st = guard.parse_state(doc)
        self.assertEqual(st["running"], True)
        self.assertEqual(st["phase"], "opening")
        self.assertEqual(st["started_at"], "2026-12-22T09:00:00Z")
        self.assertEqual(st["title"], "开场")
        self.assertEqual(st["lease"], {"holder": "console"})

    def test_rejects_bad_payloads(self):
        with self.assertRaises(ValueError):
            guard.parse_state({"code": 1, "data": {}})
        with self.assertRaises(ValueError):
            guard.parse_state({"code": 0, "data": {}})
        with self.assertRaises(ValueError):
            guard.parse_state({"code": 0, "data": {"meeting": {"running": "true"}}})


class HealthPayloadTest(unittest.TestCase):
    def test_rejects_http200_business_errors_and_empty_payloads(self):
        for doc in ({"code": 500, "data": None}, {"code": 0, "data": None},
                    {"code": 0, "data": {}}, {}, [], {"code": 0, "data": []},
                    {"code": 0, "data": {"running": False}},
                    {"code": 0, "data": {"running": False, "brain": None,
                                         "tts_backend": ""}},
                    {"code": 0, "data": {"running": "false", "brain": None,
                                         "tts_backend": "qwen3"}},
                    {"code": 0, "data": {"running": False, "brain": "bad",
                                         "tts_backend": "qwen3"}}):
            with self.subTest(doc=doc):
                self.assertFalse(guard.health_payload_ok(doc))

    def test_accepts_real_ready_payload(self):
        for doc in (
                {"code": 0, "data": {"running": False, "brain": None,
                                     "tts_backend": "qwen3"}},
                {"code": 0, "data": {"running": True, "brain": {"state": "discussing"},
                                     "tts_backend": "omnitts"}}):
            with self.subTest(doc=doc):
                self.assertTrue(guard.health_payload_ok(doc))

    def test_poll_health_requires_valid_payload_not_only_http_200(self):
        class FakeResp:
            status = 200
            def __init__(self, payload):
                self.payload = payload
            def __enter__(self):
                return self
            def __exit__(self, *exc):
                return False
            def read(self):
                return json.dumps(self.payload).encode("utf-8")

        class FakeOpener:
            def __init__(self, payload):
                self.payload = payload
            def open(self, *args, **kwargs):
                return FakeResp(self.payload)

        bad = FakeOpener({"code": 500, "data": None})
        with patch.object(guard, "_opener", return_value=bad):
            self.assertFalse(guard.poll_health("https://127.0.0.1:8010", timeout=0))
        good = FakeOpener({"code": 0, "data": {
            "running": False, "brain": None, "tts_backend": "qwen3"}})
        with patch.object(guard, "_opener", return_value=good):
            self.assertTrue(guard.poll_health("https://127.0.0.1:8010", timeout=0))


class SplitRemoteTest(unittest.TestCase):
    def test_default_and_bare(self):
        self.assertEqual(guard.split_remote("backup/main"), ("backup", "main"))
        self.assertEqual(guard.split_remote("origin"), ("origin", "main"))
        with self.assertRaises(ValueError):
            guard.split_remote("/main")


class DeployFlowTest(unittest.TestCase):
    """Isolated flow tests: real temp git repo + real temp flock, stubbed effects."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = pathlib.Path(self.tmp.name)
        self.repo = self.root / "app"
        self.remote = self.root / "remote"
        self.release = self.root / "release"
        self.release.mkdir()
        self.hold = self.release / "HOLD"
        self.lock = self.release / "lock"
        self.recovery = self.release / "recovery.json"
        self.repo.mkdir()

        env = {
            "KUNYU_RELEASE_HOLD_FILE": str(self.hold),
            "KUNYU_RELEASE_LOCK_FILE": str(self.lock),
            "KUNYU_DEPLOY_SAFE_RECOVERY_FILE": str(self.recovery),
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "HOME": str(self.root),
            "LC_ALL": "C",
        }
        env_patch = patch.dict(os.environ, env)
        env_patch.start()
        self.addCleanup(env_patch.stop)

        subprocess.run(["git", "init", "-q", "-b", "main", str(self.repo)], check=True)
        (self.repo / "file.txt").write_text("A\n", encoding="utf-8")
        self._git(self.repo, "add", "file.txt")
        self._git(self.repo, "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                  "commit", "-q", "-m", "A")
        self.old_head = self._git(self.repo, "rev-parse", "HEAD").strip()

        subprocess.run(["git", "clone", "-q", str(self.repo), str(self.remote)], check=True)
        (self.remote / "file.txt").write_text("B\n", encoding="utf-8")
        self._git(self.remote, "add", "file.txt")
        self._git(self.remote, "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                  "commit", "-q", "-m", "B")
        self.new_head = self._git(self.remote, "rev-parse", "HEAD").strip()
        self._git(self.repo, "remote", "add", "backup", str(self.remote))

        self.commands = []
        self.restarts = 0
        self.is_active = "active"
        self.restart_rcs = []
        original_run = subprocess.run

        def fake_run(cmd, *args, **kwargs):
            self.commands.append(list(cmd))
            if cmd and cmd[0] == "git":
                return original_run(["git", "-C", str(self.repo), *cmd[1:]],
                                    capture_output=True, text=True, timeout=120)
            if cmd == ["systemctl", "restart", guard.SERVICE]:
                self.restarts += 1
                rc = self.restart_rcs.pop(0) if self.restart_rcs else 0
                return subprocess.CompletedProcess(
                    cmd, rc, "", f"stub restart rc={rc}" if rc else "")
            if cmd == ["systemctl", "is-active", guard.SERVICE]:
                rc = 0 if self.is_active == "active" else 3
                return subprocess.CompletedProcess(cmd, rc, self.is_active + "\n", "")
            raise AssertionError(f"unexpected command: {cmd}")

        run_patch = patch.object(guard, "run_cmd", side_effect=fake_run)
        run_patch.start()
        self.addCleanup(run_patch.stop)
        self.base_run = fake_run

        check_patch = patch.object(guard, "check_guard",
                                   return_value=(0, "[test] meeting idle (phase=None)"))
        self.check_guard = check_patch.start()
        self.addCleanup(check_patch.stop)
        gate_patch = patch.object(guard, "restart_gate_blocker", return_value=None)
        self.gate_blocker = gate_patch.start()
        self.addCleanup(gate_patch.stop)
        health_patch = patch.object(guard, "poll_health", return_value=True)
        self.health = health_patch.start()
        self.addCleanup(health_patch.stop)

    def _git(self, cwd, *args):
        p = subprocess.run(["git", "-C", str(cwd), *args],
                           capture_output=True, text=True, check=True)
        return p.stdout

    def head(self):
        return self._git(self.repo, "rev-parse", "HEAD").strip()

    def test_normal_idle_deploy_fast_forwards_and_restarts(self):
        rc = guard.deploy("https://127.0.0.1:8010", "backup/main", force=False, dry_run=False)
        self.assertEqual(rc, 0)
        self.assertEqual(self.head(), self.new_head)
        self.assertEqual(self.restarts, 1)
        self.assertFalse(self.hold.exists())

    def test_dry_run_fetches_only_and_succeeds_while_lock_held(self):
        self.lock.write_text("")
        with self.lock.open("a") as fp:
            fcntl.flock(fp.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            try:
                rc = guard.deploy("https://127.0.0.1:8010", "backup/main",
                                  force=False, dry_run=True)
            finally:
                fcntl.flock(fp.fileno(), fcntl.LOCK_UN)
        self.assertEqual(rc, 0)
        self.assertEqual(self.head(), self.old_head)
        self.assertEqual(self.restarts, 0)

    def test_initial_hold_blocks_even_with_force(self):
        self.hold.write_text("manual freeze\n", encoding="utf-8")
        rc = guard.deploy("https://127.0.0.1:8010", "backup/main", force=True, dry_run=False)
        self.assertEqual(rc, 2)
        self.assertEqual(self.head(), self.old_head)
        self.assertEqual(self.restarts, 0)
        self.assertEqual(self.hold.read_text(), "manual freeze\n")

    def test_running_meeting_or_unknown_state_blocks_even_with_force(self):
        self.check_guard.return_value = (2, "[pre-deploy] REFUSING deploy: meeting RUNNING")
        rc = guard.deploy("https://127.0.0.1:8010", "backup/main", force=True, dry_run=False)
        self.assertEqual(rc, 2)
        self.assertEqual(self.restarts, 0)
        self.assertEqual(self.head(), self.old_head)

        self.check_guard.return_value = (3, "[pre-deploy] REFUSING deploy: fail-closed")
        rc = guard.deploy("https://127.0.0.1:8010", "backup/main", force=True, dry_run=False)
        self.assertEqual(rc, 3)
        self.assertEqual(self.restarts, 0)
        self.assertEqual(self.head(), self.old_head)

    def test_stage_busy_at_restart_gate_blocks_before_merge(self):
        self.gate_blocker.return_value = "stage page visible"
        rc = guard.deploy("https://127.0.0.1:8010", "backup/main", force=True, dry_run=False)
        self.assertEqual(rc, 2)
        self.assertEqual(self.restarts, 0)
        self.assertEqual(self.head(), self.old_head)

    def test_shared_lock_contention_blocks_merge_and_restart(self):
        with self.lock.open("a") as fp:
            fcntl.flock(fp.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            try:
                rc = guard.deploy("https://127.0.0.1:8010", "backup/main",
                                  force=False, dry_run=False)
            finally:
                fcntl.flock(fp.fileno(), fcntl.LOCK_UN)
        self.assertEqual(rc, 1)
        self.assertEqual(self.head(), self.old_head)
        self.assertEqual(self.restarts, 0)
        self.assertFalse(self.hold.exists())

    def test_hold_created_after_lock_acquisition_blocks_before_fetch(self):
        original_acquire = guard.DeployLock.acquire
        hold = self.hold

        def acquire_while_hold(lock_self):
            ok = original_acquire(lock_self)
            hold.write_text("created while locked\n", encoding="utf-8")
            return ok

        with patch.object(guard.DeployLock, "acquire", acquire_while_hold):
            rc = guard.deploy("https://127.0.0.1:8010", "backup/main",
                              force=True, dry_run=False)
        self.assertEqual(rc, 2)
        self.assertEqual(self.head(), self.old_head)
        self.assertEqual(self.restarts, 0)
        self.assertNotIn(["git", "fetch", "-q", "backup"], self.commands)

    def test_hold_created_during_fetch_blocks_merge(self):
        def fake_run(cmd, *args, **kwargs):
            result = self.base_run(cmd, *args, **kwargs)
            if cmd[:2] == ["git", "fetch"]:
                self.hold.write_text("created during fetch\n", encoding="utf-8")
            return result

        with patch.object(guard, "run_cmd", side_effect=fake_run):
            rc = guard.deploy("https://127.0.0.1:8010", "backup/main",
                              force=False, dry_run=False)
        self.assertEqual(rc, 2)
        self.assertEqual(self.head(), self.old_head)
        self.assertEqual(self.restarts, 0)

    def test_hold_created_during_merge_blocks_restart_and_restores_head(self):
        def fake_run(cmd, *args, **kwargs):
            result = self.base_run(cmd, *args, **kwargs)
            if cmd[:2] == ["git", "merge"]:
                self.hold.write_text("created during merge\n", encoding="utf-8")
            return result

        with patch.object(guard, "run_cmd", side_effect=fake_run):
            rc = guard.deploy("https://127.0.0.1:8010", "backup/main",
                              force=False, dry_run=False)
        self.assertEqual(rc, 2)
        self.assertEqual(self.head(), self.old_head)
        self.assertEqual(self.restarts, 0)
        self.assertEqual(self.hold.read_text(), "created during merge\n")

    def test_restart_command_failure_restores_old_head_and_records_evidence(self):
        self.restart_rcs = [1]
        rc = guard.deploy("https://127.0.0.1:8010", "backup/main",
                          force=False, dry_run=False)
        self.assertEqual(rc, 1)
        self.assertEqual(self.restarts, 1)
        self.assertEqual(self.head(), self.old_head)
        self.assertTrue(self.hold.exists())
        data = json.loads(self.recovery.read_text(encoding="utf-8"))
        self.assertEqual(data["result"], "restart-failed-rolled-back")
        self.assertTrue(data["rollback_reset_ok"])
        self.assertIn("stub restart rc=1", data["detail"])

    def test_meeting_started_before_restart_blocks_and_restores_head(self):
        self.check_guard.side_effect = [
            (0, "[pre-deploy] idle"),
            (2, "[pre-restart] REFUSING deploy: meeting RUNNING"),
        ]
        rc = guard.deploy("https://127.0.0.1:8010", "backup/main",
                          force=True, dry_run=False)
        self.assertEqual(rc, 2)
        self.assertEqual(self.restarts, 0)
        self.assertEqual(self.head(), self.old_head)

    def test_unknown_state_at_restart_blocks_and_restores_head(self):
        self.check_guard.side_effect = [
            (0, "[pre-deploy] idle"),
            (3, "[pre-restart] REFUSING deploy: fail-closed"),
        ]
        rc = guard.deploy("https://127.0.0.1:8010", "backup/main",
                          force=False, dry_run=False)
        self.assertEqual(rc, 3)
        self.assertEqual(self.restarts, 0)
        self.assertEqual(self.head(), self.old_head)

    def test_stage_busy_before_restart_blocks_and_restores_head(self):
        self.gate_blocker.side_effect = [None, "stage page visible"]
        rc = guard.deploy("https://127.0.0.1:8010", "backup/main",
                          force=False, dry_run=False)
        self.assertEqual(rc, 2)
        self.assertEqual(self.restarts, 0)
        self.assertEqual(self.head(), self.old_head)

    def test_health_failure_safe_rolls_back_once_persists_hold_and_evidence(self):
        self.health.side_effect = [False, True]
        rc = guard.deploy("https://127.0.0.1:8010", "backup/main",
                          force=False, dry_run=False)
        self.assertEqual(rc, 1)
        self.assertEqual(self.head(), self.old_head)
        self.assertEqual(self.restarts, 2)
        self.assertTrue(self.hold.exists())
        self.assertIn(self.new_head[:10], self.hold.read_text())
        data = json.loads(self.recovery.read_text(encoding="utf-8"))
        self.assertEqual(data["result"], "rollback-ok")
        self.assertEqual(data["old_head"], self.old_head)
        self.assertEqual(data["new_head"], self.new_head)
        self.assertTrue(data["rollback_reset_ok"])
        self.assertTrue(data["rollback_health_ok"])

    def test_health_failure_meeting_busy_skips_rollback_restart_but_holds(self):
        self.health.return_value = False
        self.check_guard.side_effect = [
            (0, "[pre-deploy] idle"),
            (0, "[pre-restart] idle"),
            (2, "[pre-rollback] REFUSING deploy: meeting RUNNING"),
        ]
        rc = guard.deploy("https://127.0.0.1:8010", "backup/main",
                          force=False, dry_run=False)
        self.assertEqual(rc, 1)
        self.assertEqual(self.restarts, 1)  # only the initial deploy restart
        self.assertEqual(self.head(), self.new_head)  # never overwrite while busy
        self.assertTrue(self.hold.exists())
        data = json.loads(self.recovery.read_text(encoding="utf-8"))
        self.assertEqual(data["result"], "rollback-skipped")
        self.assertFalse(data["rollback_attempted"])
        self.assertIn("meeting RUNNING", data["reason"])

    def test_health_failure_stage_busy_skips_rollback_restart_but_holds(self):
        self.health.return_value = False
        self.gate_blocker.side_effect = [None, None, "stage page visible"]
        rc = guard.deploy("https://127.0.0.1:8010", "backup/main",
                          force=False, dry_run=False)
        self.assertEqual(rc, 1)
        self.assertEqual(self.restarts, 1)
        self.assertEqual(self.head(), self.new_head)
        self.assertTrue(self.hold.exists())
        data = json.loads(self.recovery.read_text(encoding="utf-8"))
        self.assertEqual(data["result"], "rollback-skipped")
        self.assertIn("stage page visible", data["reason"])

    def test_health_failure_unknown_state_with_active_unit_stays_manual(self):
        self.health.return_value = False
        self.is_active = "active"
        self.check_guard.side_effect = [
            (0, "[pre-deploy] idle"),
            (0, "[pre-restart] idle"),
            (3, "[pre-rollback] REFUSING deploy: fail-closed"),
        ]
        rc = guard.deploy("https://127.0.0.1:8010", "backup/main",
                          force=False, dry_run=False)
        self.assertEqual(rc, 1)
        self.assertEqual(self.restarts, 1)
        self.assertEqual(self.head(), self.new_head)
        self.assertTrue(self.hold.exists())
        data = json.loads(self.recovery.read_text(encoding="utf-8"))
        self.assertEqual(data["result"], "rollback-skipped")

    def test_health_failure_unknown_state_but_unit_failed_allows_one_recovery(self):
        self.health.side_effect = [False, True]
        self.is_active = "failed"
        self.check_guard.side_effect = [
            (0, "[pre-deploy] idle"),
            (0, "[pre-restart] idle"),
            (3, "[pre-rollback] REFUSING deploy: fail-closed"),
        ]
        rc = guard.deploy("https://127.0.0.1:8010", "backup/main",
                          force=False, dry_run=False)
        self.assertEqual(rc, 1)
        self.assertEqual(self.restarts, 2)
        self.assertEqual(self.head(), self.old_head)
        data = json.loads(self.recovery.read_text(encoding="utf-8"))
        self.assertEqual(data["result"], "rollback-ok")

    def test_health_failure_never_overwrites_concurrent_worktree_edit(self):
        self.health.return_value = False

        def dirty_then_false(_api_url, timeout=guard.HEALTH_TIMEOUT,
                             interval=guard.HEALTH_INTERVAL):
            (self.repo / "file.txt").write_text("concurrent edit\n", encoding="utf-8")
            return False

        self.health.side_effect = dirty_then_false
        rc = guard.deploy("https://127.0.0.1:8010", "backup/main",
                          force=False, dry_run=False)
        self.assertEqual(rc, 1)
        self.assertEqual(self.restarts, 1)
        self.assertEqual(self.head(), self.new_head)
        self.assertEqual((self.repo / "file.txt").read_text(), "concurrent edit\n")
        data = json.loads(self.recovery.read_text(encoding="utf-8"))
        self.assertEqual(data["result"], "rollback-skipped")
        self.assertIn("worktree", data["reason"])
        self.assertTrue(self.hold.exists())

    def test_health_failure_preserves_existing_hold_and_records_failed_rollback(self):
        self.health.return_value = False
        self.restart_rcs = [0, 1]  # initial restart ok; rollback restart fails
        polls = {"count": 0}

        def create_operator_hold(_api_url, timeout=guard.HEALTH_TIMEOUT,
                                 interval=guard.HEALTH_INTERVAL):
            polls["count"] += 1
            if polls["count"] == 1:
                self.hold.write_text("operator: inspect first\n", encoding="utf-8")
            return False

        self.health.side_effect = create_operator_hold
        rc = guard.deploy("https://127.0.0.1:8010", "backup/main",
                          force=False, dry_run=False)
        self.assertEqual(rc, 1)
        self.assertEqual(self.head(), self.old_head)
        self.assertEqual(self.restarts, 2)
        self.assertEqual(self.hold.read_text(), "operator: inspect first\n")
        data = json.loads(self.recovery.read_text(encoding="utf-8"))
        self.assertEqual(data["result"], "rollback-failed")
        self.assertFalse(data["hold_created"])
        self.assertTrue(data["rollback_reset_ok"])
        self.assertFalse(data["rollback_health_ok"])
        self.assertIn("stub restart rc=1", data["reason"])

    def test_health_failure_rollback_health_still_bad_keeps_evidence(self):
        self.health.return_value = False
        rc = guard.deploy("https://127.0.0.1:8010", "backup/main",
                          force=False, dry_run=False)
        self.assertEqual(rc, 1)
        self.assertEqual(self.restarts, 2)
        self.assertEqual(self.head(), self.old_head)
        data = json.loads(self.recovery.read_text(encoding="utf-8"))
        self.assertEqual(data["result"], "rollback-failed")
        self.assertTrue(data["rollback_reset_ok"])
        self.assertFalse(data["rollback_health_ok"])
        self.assertIn("health check failed", data["reason"])
        self.assertTrue(self.hold.exists())


if __name__ == "__main__":
    unittest.main()
