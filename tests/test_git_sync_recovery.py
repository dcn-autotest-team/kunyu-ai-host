"""The deployment timer must not report a release or recovery on an unhealthy service."""
import contextlib
import json
import os
import re
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from scripts import git_sync as sync


@unittest.skipUnless(sys.platform.startswith("linux"), "production sync uses systemd/flock")
class RestartRecoveryTest(unittest.TestCase):
    def setUp(self):
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        root = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.repo, self.state = root / "app", root / "state"
        self.repo.mkdir()
        remote = root / "remote.git"
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.email", "test@example.invalid")
        self.git("config", "user.name", "test")
        self.git("config", "commit.gpgsign", "false")
        self.git("init", "-q", "--bare", "-b", "main", str(remote))
        self.git("remote", "add", "backup", str(remote))
        (self.repo / "app.txt").write_text("first\n")
        self.git("add", "app.txt")
        self.git("commit", "-qm", "first")
        self.previous = self.git("rev-parse", "HEAD")
        (self.repo / "app.txt").write_text("second\n")
        self.git("commit", "-qam", "second")
        self.target = self.git("rev-parse", "HEAD")
        self.git("push", "-q", "backup", "main")
        self.git("reset", "-q", "--keep", self.previous)
        self.last_good = self.repo / "VERSION"
        self.last_good.write_text("last-confirmed\n")

        fake_bin = root / "bin"
        fake_bin.mkdir()
        ctl = fake_bin / "systemctl"
        # First restart may fail, or all may fail. No call reaches the real manager.
        ctl.write_text("#!/bin/sh\ncase \"$1\" in\nis-active) exit 0;;\n"
                       "restart) echo restart >> \"$CTL_LOG\"; "
                       "if [ \"$CTL_MODE\" = all ]; then exit 1; fi; "
                       "if [ \"$CTL_MODE\" = first ] && [ \"$(wc -l < \"$CTL_LOG\")\" -eq 1 ]; "
                       "then exit 1; fi; exit 0;;\nesac\nexit 77\n")
        ctl.chmod(0o755)
        self.log = root / "calls"
        self.stack.enter_context(patch.dict(os.environ, {"PATH": str(fake_bin) + os.pathsep + os.environ["PATH"],
                                                         "CTL_LOG": str(self.log), "CTL_MODE": "ok"}))
        self.stack.enter_context(patch.multiple(sync, ROOT=self.repo, STATE_DIR=self.state,
                                               RELEASE_DIR=root, REMOTE="backup", BRANCH="main"))
        self.stack.enter_context(patch.object(sync, "blocker", return_value=None))

    def git(self, *args):
        return subprocess.run(["git", *args], cwd=self.repo, check=True, capture_output=True,
                              text=True).stdout.strip()

    def outcome(self):
        return json.loads((self.state / "last.json").read_text())["result"]

    def test_failed_target_restart_restores_previous_and_checks_it(self):
        with patch.dict(os.environ, {"CTL_MODE": "first"}), patch.object(sync, "health_ok", return_value=True) as h:
            self.assertNotEqual(sync.run(False, False), 0)
        self.assertEqual(self.git("rev-parse", "HEAD"), self.previous)
        self.assertEqual(self.outcome(), "rollback")
        self.assertEqual(self.log.read_text().splitlines(), ["restart", "restart"])
        self.assertEqual(h.call_count, 1)
        self.assertEqual(self.last_good.read_text().strip(), self.previous)

    def test_unhealthy_rollback_is_not_reported_as_recovered(self):
        with patch.object(sync, "health_ok", side_effect=[False, False]) as h:
            self.assertNotEqual(sync.run(False, False), 0)
        self.assertEqual(self.git("rev-parse", "HEAD"), self.previous)
        self.assertEqual(self.outcome(), "rollback-failed")
        self.assertEqual(h.call_count, 2)
        self.assertEqual(self.last_good.read_text().strip(), "last-confirmed")

    def test_failed_rollback_restart_is_not_a_success(self):
        with patch.dict(os.environ, {"CTL_MODE": "all"}), patch.object(sync, "health_ok", return_value=True) as h:
            self.assertNotEqual(sync.run(False, False), 0)
        self.assertEqual(self.outcome(), "rollback-failed")
        h.assert_not_called()
        self.assertEqual(self.last_good.read_text().strip(), "last-confirmed")

    def test_operator_edit_during_failed_health_is_not_discarded(self):
        def health(_deadline):
            (self.repo / "app.txt").write_text("operator edit\n")
            return False
        with patch.object(sync, "health_ok", side_effect=health):
            self.assertNotEqual(sync.run(False, False), 0)
        self.assertEqual(self.outcome(), "rollback-failed")
        self.assertEqual((self.repo / "app.txt").read_text(), "operator edit\n")
        self.assertEqual(self.log.read_text().splitlines(), ["restart"])

    def test_changed_commit_during_failed_health_is_not_rewound(self):
        def health(_deadline):
            (self.repo / "app.txt").write_text("manual release\n")
            self.git("commit", "-qam", "manual release")
            return False
        with patch.object(sync, "health_ok", side_effect=health):
            self.assertNotEqual(sync.run(False, False), 0)
        self.assertEqual(self.outcome(), "rollback-failed")
        self.assertEqual((self.repo / "app.txt").read_text(), "manual release\n")
        self.assertEqual(self.log.read_text().splitlines(), ["restart"])

    def newer_remote(self):
        self.git("switch", "-qc", "next", self.target)
        (self.repo / "app.txt").write_text("third\n")
        self.git("commit", "-qam", "third")
        self.git("push", "-q", "backup", "HEAD:main")
        self.git("switch", "-q", "main")

    def test_verified_rollback_does_not_restart_again_even_with_force(self):
        with patch.object(sync, "health_ok", side_effect=[False, True]):
            self.assertNotEqual(sync.run(False, False), 0)
        with patch.object(sync, "health_ok", return_value=True) as h:
            sync.run(False, True)  # --force never clears a release hold
            self.newer_remote()
            sync.run(False, False)
            h.assert_not_called()
        self.assertEqual(self.log.read_text().splitlines(), ["restart", "restart"])
        result = json.loads((self.state / "last-recovery.json").read_text())
        self.assertEqual(result["result"], "rollback")
        self.assertEqual(result["attempted"], self.target)

    def test_failed_rollback_preserves_operator_hold_reason(self):
        hold = sync.RELEASE_DIR / "HOLD"
        def fail(_deadline):
            if not hold.exists():
                hold.write_text("operations: investigating")
            return False
        with patch.object(sync, "health_ok", side_effect=fail):
            self.assertNotEqual(sync.run(False, False), 0)
        self.assertEqual(hold.read_text(), "operations: investigating")
        self.assertEqual(self.outcome(), "rollback-failed")

    def test_health_rejects_empty_or_invalid_envelope_data(self):
        for value in ({}, {"running": 0}, {"running": False, "brain": "bad"}):
            with self.subTest(value=value), patch.object(sync, "api", return_value=value), \
                    patch.object(sync.time, "time", side_effect=[0, 2]), patch.object(sync.time, "sleep"):
                self.assertFalse(sync.health_ok(1))
        with patch.object(sync, "api", return_value={"running": False, "brain": None}), \
                patch.object(sync.time, "time", return_value=0):
            self.assertTrue(sync.health_ok(1))

    def test_new_hold_while_checking_activity_blocks_merge(self):
        def operator_hold():
            (sync.RELEASE_DIR / "HOLD").write_text("manual freeze")
            return None
        with patch.object(sync, "blocker", side_effect=operator_hold), patch.object(sync, "health_ok") as h:
            self.assertEqual(sync.run(False, False), 0)
            h.assert_not_called()
        self.assertEqual(self.git("rev-parse", "HEAD"), self.previous)
        self.assertFalse(self.log.exists())

    def test_healthy_target_does_not_roll_back(self):
        with patch.object(sync, "health_ok", return_value=True):
            self.assertEqual(sync.run(False, False), 0)
        self.assertEqual(self.outcome(), "updated")
        self.assertEqual(self.git("rev-parse", "HEAD"), self.target)
        self.assertEqual(self.last_good.read_text().strip(), self.target)
        self.assertEqual(self.log.read_text().splitlines(), ["restart"])


class BlockerTest(unittest.TestCase):
    """Defer rules read from host/status + show/state; gates are neutralised."""
    HOST = {"running": False, "brain": {"state": "idle"}}

    def show(self, *, online=True, conn="connected", visible=False,
             desired="connected"):
        return {
            "meeting": {"running": False},
            "stage": {"online": online, "viewport": {"visible": visible}},
            "avatar": {"conn": conn, "desired": desired},
        }

    def run_blocker(self, show, host=None):
        with patch.object(sync, "api", side_effect=[host if host is not None else self.HOST, show]), \
                patch.object(sync, "EXTERNAL_GATES", re.compile(r"(?!)")):
            return sync.blocker()

    def test_connected_stage_media_defers_even_when_viewport_is_not_visible(self):
        self.assertEqual(self.run_blocker(self.show(conn="connected", visible=False)),
                         "stage media connected")

    def test_standby_stage_page_may_deploy(self):
        self.assertIsNone(self.run_blocker(self.show(conn="connecting", visible=False)))

    def test_stale_viewport_flag_may_deploy(self):
        # Page closed 2 minutes ago, viewport flag left true (#309 follow-up).
        self.assertIsNone(self.run_blocker(self.show(online=False, conn="idle",
                                                    visible=True, desired="disconnected")))

    def test_leftover_media_without_intent_may_deploy(self):
        # #309: a tab keeps conn=connected while desired=disconnected; restarting
        # only costs it a 1-3s reconnect, so auto-deploy must not wait forever.
        self.assertIsNone(self.run_blocker(self.show(conn="connected", visible=False,
                                                    desired="disconnected")))

    def test_visible_stage_page_still_defers(self):
        self.assertEqual(self.run_blocker(self.show(conn="connected", visible=True)),
                         "stage page visible")

    def test_unreachable_8010_defers(self):
        with patch.object(sync, "api", side_effect=OSError("connection refused")):
            self.assertIn("8010 status unavailable", sync.blocker())


if __name__ == "__main__":
    unittest.main()
