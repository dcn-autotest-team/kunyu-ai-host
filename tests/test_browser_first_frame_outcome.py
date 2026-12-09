import unittest

from tests.tools.perf_e2e_20261206.browser_connect_bench import first_frame_outcome


class BrowserFirstFrameOutcome(unittest.TestCase):
    def test_zero_runs_is_not_evidence(self):
        self.assertFalse(first_frame_outcome([])["passed"])

    def test_signaling_or_decoding_cannot_hide_a_missing_presented_frame(self):
        rows = [
            {"run": 1, "firstFrameMs": 120},
            {"run": 2, "offerMs": 40, "trackMs": 45, "ready2Ms": 110, "firstFrameMs": None},
        ]
        self.assertEqual(first_frame_outcome(rows), {
            "attempted": 2, "presented": 1, "missing_runs": [2], "passed": False})

    def test_every_run_presented(self):
        rows = [{"run": 1, "firstFrameMs": 0}, {"run": 2, "firstFrameMs": 105}]
        self.assertEqual(first_frame_outcome(rows), {
            "attempted": 2, "presented": 2, "missing_runs": [], "passed": True})
