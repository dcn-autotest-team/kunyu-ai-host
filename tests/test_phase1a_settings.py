"""Phase 1a: host/brain.py env-overridable constants (defaults unchanged)."""
from __future__ import annotations

import os
import unittest

import host.brain as brain

class Phase1aConstantsTest(unittest.TestCase):
    def test_defaults_are_todays_behaviour(self):
        self.assertEqual(
            brain.phase1a_constants({}),
            {"TURN_GAP": 1.2, "SETTLE_SECONDS": 2.5,
             "POLL_INTERVAL_SECONDS": 0.5, "END_CONFIRM_POLLS": 2},
        )

    def test_phase1a_env_values(self):
        env = {
            "HOST_TURN_GAP": "0.2",
            "HOST_SETTLE_SECONDS": "0.5",
            "HOST_POLL_INTERVAL": "0.2",
            "HOST_END_CONFIRM_POLLS": "1",
        }
        self.assertEqual(
            brain.phase1a_constants(env),
            {"TURN_GAP": 0.2, "SETTLE_SECONDS": 0.5,
             "POLL_INTERVAL_SECONDS": 0.2, "END_CONFIRM_POLLS": 1},
        )

    def test_partial_override_keeps_other_defaults(self):
        c = brain.phase1a_constants({"HOST_TURN_GAP": "0.2"})
        self.assertEqual(c["TURN_GAP"], 0.2)
        self.assertEqual(c["SETTLE_SECONDS"], 2.5)
        self.assertEqual(c["POLL_INTERVAL_SECONDS"], 0.5)
        self.assertEqual(c["END_CONFIRM_POLLS"], 2)

    def test_invalid_values_keep_defaults(self):
        c = brain.phase1a_constants({
            "HOST_TURN_GAP": "fast",
            "HOST_SETTLE_SECONDS": "",
            "HOST_POLL_INTERVAL": "1.x",
            "HOST_END_CONFIRM_POLLS": "two",
        })
        self.assertEqual(c, {"TURN_GAP": 1.2, "SETTLE_SECONDS": 2.5,
                             "POLL_INTERVAL_SECONDS": 0.5,
                             "END_CONFIRM_POLLS": 2})

    def test_module_constants_come_from_the_same_parser(self):
        expected = brain.phase1a_constants(brain._ENV_AT_IMPORT)
        self.assertEqual(brain.TURN_GAP, expected["TURN_GAP"])
        self.assertEqual(brain.SETTLE_SECONDS, expected["SETTLE_SECONDS"])
        self.assertEqual(brain.POLL_INTERVAL_SECONDS,
                         expected["POLL_INTERVAL_SECONDS"])
        self.assertEqual(brain.END_CONFIRM_POLLS, expected["END_CONFIRM_POLLS"])

    def test_fixed_cache_hint_is_off_unless_enabled(self):
        # The /human payload stays legacy unless HOST_FIXED_CACHE is on.
        expected = brain._ENV_AT_IMPORT.get("HOST_FIXED_CACHE", "0").strip().lower() not in (
            "", "0", "false", "off", "no",
        )
        self.assertEqual(brain.FIXED_CACHE_HINT, expected)


if __name__ == "__main__":
    unittest.main()
