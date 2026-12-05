"""Static guards for the admin profile switch API.

These are intentionally source-level checks: the bug they cover is the argv of
the systemd-run call, which cannot be exercised without root/systemd in unit
tests.  The real switch is covered by the dry-run API smoke and the runner
meeting-state guard.
"""
import re
import unittest
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "server" / "profile_routes.py"


class ProfileRouteStaticTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.src = SRC.read_text(encoding="utf-8")
        start = cls.src.index("async def switch_profile")
        cls.switch_body = cls.src[start:]

    def test_systemd_run_is_non_blocking(self):
        # systemd-run without --no-block waits for the oneshot job to finish;
        # the HTTP handler would then hit its 15s timeout while the switch is
        # still preheating c2w.  The unit must be queued and polled instead.
        self.assertRegex(self.src, r'"systemd-run",\s*"--no-block"')

    def test_meeting_guard_runs_before_systemd_run(self):
        self.assertLess(
            self.switch_body.index("_meeting_state"),
            self.switch_body.index("systemd-run"),
        )

    def test_profile_name_whitelist(self):
        self.assertIn('if name not in ("stable", "c2w", "current")', self.src)


if __name__ == "__main__":
    unittest.main()
