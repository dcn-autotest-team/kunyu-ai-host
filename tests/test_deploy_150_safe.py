"""Pure decision tests for scripts/deploy_150_safe.py (no network/systemd)."""
import pathlib
import sys
import unittest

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

    def test_force_overrides_running(self):
        code, msg = guard.guard_decision(state(True), force=True)
        self.assertEqual(code, 0)
        self.assertIn("force", msg)

    def test_force_overrides_unreachable(self):
        code, msg = guard.guard_decision(None, force=True, error="timeout")
        self.assertEqual(code, 0)
        self.assertIn("timeout", msg)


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


class SplitRemoteTest(unittest.TestCase):
    def test_default_and_bare(self):
        self.assertEqual(guard.split_remote("backup/main"), ("backup", "main"))
        self.assertEqual(guard.split_remote("origin"), ("origin", "main"))
        with self.assertRaises(ValueError):
            guard.split_remote("/main")


if __name__ == "__main__":
    unittest.main()
