"""Synthetic E2E evidence fixtures and standalone validator tests."""
import contextlib
import copy
import io
import json
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.tools import experience_evidence as evidence

_CLOCK_ID = "synthetic-test-clock"
_FEED_START = 1_000_000_000
_WAV_START = 2_000_000_000
_FEED_COMPLETE = _WAV_START + 166_500_000_000
_CAPTURE_END = _FEED_COMPLETE + 1_000_000_000


def synthetic_evidence(profile="a", *, opening_ns=150_000_000,
                       response_ns=220_000_000, miss_ns=2_800_000_000):
    """Create an explicitly synthetic example with silent PCM prefixes."""
    transcripts = []
    for segment, (_, end, reference) in enumerate(evidence._SEGMENTS):
        end_ns = _WAV_START + end * 1_000_000
        parts = [(end_ns, reference)]
        if segment == 0:
            parts = [(end_ns, reference.replace("百分之八十", "８０％"))]
        if segment == 1:
            first, second = reference.split("？", 1)
            parts = [(end_ns - 300_000_000, first + "？"), (end_ns, second)]
        for when, text in parts:
            transcripts.append({"clock_id": _CLOCK_ID, "id": f"final-{len(transcripts) + 1}",
                                "t_ns": when, "segment_index": segment, "text": text})
    finals = {row["segment_index"]: row for row in transcripts}
    actions = []
    cache_events = []
    blocks = []
    for index, (kind, segment) in enumerate(evidence._ACTIONS):
        final = finals.get(segment)
        start = final["t_ns"] if final else _FEED_START
        action_id = f"action-{index + 1}"
        is_kb = segment == 8
        actions.append({"clock_id": _CLOCK_ID, "id": action_id,
                        "t_ns": start + 10_000_000, "kind": kind,
                        "text": evidence.KB_MISS_TEXT if is_kb else f"Synthetic {kind} {index}",
                        "final_id": final["id"] if final else None})
        if kind in ("yield", "interrupt"):
            continue
        live = profile == "b" and is_kb
        cache_events.append({"clock_id": _CLOCK_ID, "action_id": action_id,
                             "t_ns": start + 20_000_000,
                             "key": evidence.KB_MISS_KEY if is_kb else f"{index:020x}",
                             "outcome": "miss" if live else "hit"})
        elapsed = opening_ns if kind == "opening" else miss_ns if live else response_ns
        first_sample = start + elapsed
        common = {"clock_id": _CLOCK_ID, "action_id": action_id,
                  "source": "live_tts" if live else "cache"}
        # At 16 kHz each sample occupies 62,500 ns. The first effective sample
        # is the fourth sample of the line in the second block.
        blocks.append({**common, "t_ns": first_sample - 187_500, "offset": 0, "samples": [0, 0]})
        blocks.append({**common, "t_ns": first_sample - 62_500, "offset": 2, "samples": [0, -512, 1024]})
    return {
        "schema_version": 1, "evidence_kind": "synthetic", "run_id": f"synthetic-profile-{profile}",
        "clock": {"kind": "monotonic_ns", "id": _CLOCK_ID}, "capture_end_ns": _CAPTURE_END,
        "feed": {"clock_id": _CLOCK_ID, "start_ns": _FEED_START,
                 "wav_start_ns": _WAV_START, "http_status": 200},
        "transcripts": transcripts, "actions": actions, "cache_events": cache_events,
        "pcm": {"boundary": "webrtc_egress_after_duck", "sample_rate_hz": 16000, "blocks": blocks},
        "server_log": {"clock_id": _CLOCK_ID, "start_ns": 0, "end_ns": _CAPTURE_END,
                       "session_established_ns": 200_000_000, "offer_id": "synthetic-offer",
                       "events": [
                           {"kind": "wav_feeder_completed", "t_ns": _FEED_COMPLETE, "frames": 1665},
                           {"kind": "runner_stopped", "t_ns": _FEED_COMPLETE + 100_000_000},
                       ]},
    }


class ExperienceEvidenceTest(unittest.TestCase):
    def validate(self, payload, profile="a"):
        result = evidence.validate_evidence(payload, profile, allow_synthetic=True)
        json.dumps(result, allow_nan=False)
        return result

    def assert_failure(self, payload, check, profile="a"):
        result = self.validate(payload, profile)
        self.assertFalse(result["ok"])
        self.assertFalse(result["qualifies_as_measured"])
        self.assertIn(check, [row["id"] for row in result["checks"] if row["status"] == "FAIL"])
        return result

    def test_a_uses_eight_finals_and_one_sample_accurate_opening(self):
        payload = synthetic_evidence()
        original = copy.deepcopy(payload)
        result = self.validate(payload)
        self.assertTrue(result["ok"], result["checks"])
        self.assertEqual("SYNTHETIC_PASS", result["status"])
        self.assertFalse(result["qualifies_as_measured"])
        self.assertEqual(original, payload)
        metrics = result["metrics"]
        self.assertEqual(15, metrics["transcript_count"])
        self.assertEqual(11, metrics["action_count"])
        self.assertEqual(9, metrics["cache_hits"])
        self.assertEqual(1665, metrics["frames"])
        self.assertAlmostEqual(0.0368, metrics["asr_cer"], places=4)
        self.assertEqual(0.15, metrics["opening_audio_s"])
        self.assertEqual({"n": 8, "p50": 0.22, "p90": 0.22}, metrics["final_to_audio_s"])
        opening = metrics["per_utterance"][0]
        self.assertEqual(_FEED_START, opening["start_ns"])
        self.assertEqual(1, opening["first_sample_in_block"])
        self.assertEqual(3, opening["first_sample_offset"])
        self.assertEqual(-512, opening["first_sample_value"])
        self.assertEqual([], metrics["live_misses"])

    def test_b_includes_live_in_percentiles_and_reports_it_separately(self):
        result = self.validate(synthetic_evidence("b"), "b")
        self.assertTrue(result["ok"], result["checks"])
        metrics = result["metrics"]
        self.assertEqual(8, metrics["cache_hits"])
        self.assertEqual(1, metrics["cache_misses"])
        self.assertEqual({"n": 8, "p50": 0.22, "p90": 0.994}, metrics["final_to_audio_s"])
        miss, = metrics["live_misses"]
        self.assertEqual(evidence.KB_MISS_TEXT, miss["text"])
        self.assertEqual(evidence.KB_MISS_KEY, miss["cache_key"])
        self.assertEqual(2.8, miss["latency_s"])
        self.assertEqual("final-10", miss["final_id"])

    def test_measured_evidence_required_by_default(self):
        result = evidence.validate_evidence(synthetic_evidence(), "a")
        self.assertFalse(result["ok"])
        self.assertEqual("synthetic", result["evidence_kind"])
        self.assertEqual("FAIL", result["status"])
        self.assertEqual("FAIL", result["checks"][0]["status"])

    def test_missing_evidence_and_empty_sections_fail(self):
        for field in ("evidence_kind", "clock", "feed", "transcripts", "actions", "cache_events", "pcm", "server_log"):
            with self.subTest(missing=field):
                payload = synthetic_evidence()
                del payload[field]
                self.assert_failure(payload, "evidence")
        for field in ("transcripts", "actions", "cache_events"):
            with self.subTest(empty=field):
                payload = synthetic_evidence()
                payload[field] = []
                self.assert_failure(payload, "evidence")
        payload = synthetic_evidence()
        payload["pcm"]["blocks"] = []
        payload["avatar_rms_per_sec"] = [{"sec": 0, "rms": 1.0}]
        self.assert_failure(payload, "evidence")
        payload = synthetic_evidence()
        payload["server_log"]["events"] = []
        self.assert_failure(payload, "evidence")

    def test_nonfinite_wrong_types_and_silence_fail(self):
        for samples in ([0, float("nan")], [float("inf")], [True], [], [0, 0]):
            with self.subTest(samples=samples):
                payload = synthetic_evidence()
                payload["pcm"]["blocks"][1]["samples"] = samples
                self.assert_failure(payload, "evidence")
        payload = synthetic_evidence()
        payload["actions"][1]["t_ns"] = float("inf")
        self.assert_failure(payload, "evidence")
        payload = synthetic_evidence()
        payload["transcripts"][0]["text"] = "。！？"
        self.assert_failure(payload, "evidence")

    def test_mismatched_clock_and_reused_evidence_fail(self):
        mutations = (
            ("mismatched clock", lambda p: p["pcm"]["blocks"][0].update(clock_id="other")),
            ("duplicate final", lambda p: p["transcripts"][1].update(id=p["transcripts"][0]["id"])),
            ("duplicate action", lambda p: p["actions"][1].update(id=p["actions"][0]["id"])),
            ("reused final", lambda p: p["actions"][3].update(final_id=p["actions"][1]["final_id"])),
            ("wrong segment", lambda p: p["actions"][4].update(final_id=p["transcripts"][0]["id"])),
            ("duplicate route", lambda p: p["cache_events"].append(p["cache_events"][0])),
            ("silent action PCM", lambda p: p["pcm"]["blocks"][0].update(action_id=p["actions"][2]["id"])),
            ("missing PCM prefix", lambda p: p["pcm"]["blocks"].pop(0)),
            ("reused block timestamp", lambda p: p["pcm"]["blocks"][1].update(t_ns=p["pcm"]["blocks"][0]["t_ns"])),
        )
        for label, mutate in mutations:
            with self.subTest(label=label):
                payload = synthetic_evidence()
                mutate(payload)
                self.assert_failure(payload, "evidence")

    def test_b_requires_exact_key_text_and_actual_live_pcm(self):
        payload = synthetic_evidence()
        self.assert_failure(payload, "cache_misses", "b")
        payload = synthetic_evidence("b")
        miss = next(row for row in payload["cache_events"] if row["outcome"] == "miss")
        miss["key"] = "b" * 20
        self.assert_failure(payload, "kb_live_miss", "b")
        miss["key"] = evidence.KB_MISS_KEY
        action = next(row for row in payload["actions"] if row["id"] == miss["action_id"])
        action["text"] = "联调验收定在周三。"
        self.assert_failure(payload, "kb_live_miss", "b")
        action["text"] = evidence.KB_MISS_TEXT
        block = next(row for row in payload["pcm"]["blocks"] if row["action_id"] == miss["action_id"])
        block["source"] = "cache"
        self.assert_failure(payload, "evidence", "b")

    def test_thresholds_use_subsample_arithmetic_without_rounding(self):
        self.assertTrue(self.validate(synthetic_evidence(opening_ns=500_000_000,
                                                        response_ns=500_000_000))["ok"])
        self.assert_failure(synthetic_evidence(opening_ns=500_000_001), "opening_audio_s")
        self.assert_failure(synthetic_evidence(response_ns=500_000_001), "final_to_audio_p50_s")
        self.assertTrue(self.validate(synthetic_evidence("b", response_ns=3_200_000_000), "b")["ok"])
        self.assert_failure(synthetic_evidence("b", response_ns=3_200_000_001), "final_to_audio_p50_s", "b")
        payload = synthetic_evidence()
        payload["transcripts"][0]["text"] = "原始转写出现大量错字"
        self.assert_failure(payload, "asr_cer")

    def test_feed_completion_errors_and_offer_policy(self):
        payload = synthetic_evidence()
        payload["feed"]["http_status"] = 500
        self.assert_failure(payload, "feed_status")
        payload = synthetic_evidence()
        payload["server_log"]["events"][0]["frames"] = 1664
        self.assert_failure(payload, "frames")
        payload = synthetic_evidence()
        payload["server_log"]["events"][1]["t_ns"] = _FEED_COMPLETE - 1
        self.assert_failure(payload, "early_stops")
        payload = synthetic_evidence()
        payload["server_log"]["events"].append({"kind": "ERROR", "t_ns": _CAPTURE_END - 1})
        self.assert_failure(payload, "errors")
        payload = synthetic_evidence()
        rejection = {"kind": "rejecting_offer", "t_ns": 50_000_000, "offer_id": "previous-offer"}
        payload["server_log"]["events"].insert(0, rejection)
        self.assertTrue(self.validate(payload)["ok"])
        rejection["offer_id"] = "synthetic-offer"
        self.assert_failure(payload, "blocking_rejecting_offers")
        rejection.update(offer_id="previous-offer", t_ns=_FEED_START)
        self.assert_failure(payload, "blocking_rejecting_offers")

    def test_cli_requires_opt_in_and_strict_json(self):
        argv = ["--profile", "a", "--evidence", "synthetic.json"]
        with patch.object(Path, "read_text", return_value=json.dumps(synthetic_evidence())):
            with contextlib.redirect_stdout(io.StringIO()) as stdout:
                self.assertEqual(0, evidence.main([*argv, "--allow-synthetic"]))
            self.assertEqual("SYNTHETIC_PASS", json.loads(stdout.getvalue())["status"])
            with contextlib.redirect_stdout(io.StringIO()) as stdout:
                self.assertEqual(1, evidence.main(argv))
            self.assertFalse(json.loads(stdout.getvalue())["ok"])
        for invalid in ('{"schema_version":1,"schema_version":2}', '{"t_ns":NaN}', '{"t_ns":1e999}'):
            with patch.object(Path, "read_text", return_value=invalid):
                with contextlib.redirect_stderr(io.StringIO()):
                    self.assertEqual(2, evidence.main(argv))


if __name__ == "__main__":
    unittest.main()
