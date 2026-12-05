"""Gate E2E latency must fall back to client-received audio for cache hits."""
import unittest

from scripts.optimization_gate import evaluate_e2e


REQUIRED_KINDS = ["opening", "answer", "advance", "closing"]


def _meas(**over):
    base = {
        "transcript_count": 15,
        "host_actions": [{"kind": k, "text": k} for k in REQUIRED_KINDS],
        "asr": {"cer": 0.03},
        "host_speech": {},
        "response": {"final_to_first_audio_s": {"p50": 0.616}},
        "host_audio": {"opening_first_audio": {"first_audio_s": 1.116}},
    }
    base.update(over)
    return base


def _checks(meas, targets):
    return {c["id"]: c for c in evaluate_e2e(
        meas, {}, None, targets, allow_missing_evidence=True)}


class E2eLatencyFallbackTest(unittest.TestCase):
    def test_cache_hit_uses_client_audio(self):
        checks = _checks(_meas(), {"final_audio": 0.5, "opening_audio": 0.5})
        final = checks["e2e.final_to_audio_p50"]
        opening = checks["e2e.opening_audio"]
        self.assertEqual(final["measured"], 0.616)
        self.assertIn("client_audio", final["detail"])
        self.assertEqual(opening["measured"], 1.116)
        self.assertIn("client_audio", opening["detail"])

    def test_no_evidence_still_fails_instead_of_silently_skipping(self):
        meas = _meas(response={}, host_audio={})
        checks = _checks(meas, {"final_audio": 0.5, "opening_audio": 0.5})
        self.assertIsNone(checks["e2e.final_to_audio_p50"]["measured"])
        self.assertEqual(checks["e2e.final_to_audio_p50"]["status"], "FAIL")
        self.assertIn("no client audio evidence", checks["e2e.final_to_audio_p50"]["detail"])


if __name__ == "__main__":
    unittest.main()
