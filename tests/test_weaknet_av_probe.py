"""Timing-only fixtures. No live microphone, production model or stage access."""
import json
from pathlib import Path
import random
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).parent / "tools"))
from weaknet_av_probe import browser_report, pcm_report  # noqa: E402


def receiver():
    # 16 kHz PCM, 20 ms blocks, while PTS is intentionally on a 48 kHz clock.
    return dict(clock="receiver_monotonic_ns", feed_sent_ns=20_000_000,
                frames=[dict(received_ns=i*20_000_000, pts=i*960, time_base="1/48000",
                             samples=320, sample_rate=16000,
                             first_above_threshold_sample=80 if i == 12 else None)
                        for i in range(50)])


def presentation(lag=0):
    rng = random.Random(443)
    levels = [rng.uniform(.015, .2) for _ in range(240)]
    samples, frames = [], []
    for i, rms in enumerate(levels):
        now, play = i * 50, 1 + i / 20
        # Short callback outage; receiver audio clock continues during the gap.
        stalled = 30 < i < 39
        samples.append(dict(now=now, at=play, vf=30 if stalled else i,
                            rms=rms, imgDiff=2, mouthDiff=(
                                0 if stalled else levels[i-lag] * 6 if i >= lag else 0)))
        if not stalled:
            frames.append(dict(now=now, media=play, at=play))
    marks = [dict(name="content_start", now=0),
             dict(name="content_end", now=samples[-1]["now"])]
    return samples, frames, marks


class WeaknetAvProbe(unittest.TestCase):
    def test_latency_and_jitter_not_misreported_as_lost_or_duplicated_audio(self):
        cap = receiver()
        for i, f in enumerate(cap["frames"]):
            if i % 2:
                f["received_ns"] += 7_000_000
        result = pcm_report(cap)
        self.assertEqual(result["feed_to_first_receiver_energy_ms"], 225)
        self.assertEqual(result["arrival_spacing_error_ms"]["p95"], 7)
        self.assertEqual((result["pts_gap_count"], result["pts_overlap_count"]), (0, 0))
        self.assertIn("unmeasured", result["content_replay"])

    def test_a_repeat_can_hide_a_lost_block_in_the_average_clock(self):
        cap = receiver()
        cap["frames"][14]["pts"] = cap["frames"][13]["pts"]
        result = pcm_report(cap)
        self.assertEqual((result["pts_gap_count"], result["pts_overlap_count"]), (1, 1))
        self.assertEqual(result["largest_pts_gap_ms"], 20)
        self.assertEqual(result["largest_pts_overlap_ms"], 20)

    def test_short_receipt_stall_not_assumed_to_be_a_source_gap(self):
        cap = receiver()
        for row in cap["frames"][20:]:
            row["received_ns"] += 400_000_000
        result = pcm_report(cap)
        self.assertEqual(result["arrival_spacing_error_ms"]["max"], 400)
        self.assertEqual(result["pts_gap_count"], 0)

    def test_silence_is_not_a_zero_latency_result(self):
        cap = receiver()
        cap["frames"][12]["first_above_threshold_sample"] = None
        self.assertIsNone(pcm_report(cap)["feed_to_first_receiver_energy_ms"])

    def test_reject_unusable_samples(self):
        for field, value in (("received_ns", 1), ("sample_rate", 0), ("time_base", "0/1"),
                             ("first_above_threshold_sample", 320), ("pts", True),
                             ("samples", float("nan"))):
            with self.subTest(field=field):
                cap = receiver()
                cap["frames"][12][field] = value
                with self.assertRaises(ValueError):
                    pcm_report(cap)

    def test_p99_can_miss_a_short_freeze_and_recovery_is_not_one_frame(self):
        result = browser_report(*presentation())
        self.assertEqual(result["callback_spacing_ms"]["p99"], 50)
        self.assertEqual(len(result["episodes"]), 1)
        gap = result["episodes"][0]
        self.assertTrue(gap["voice_observed"])
        self.assertEqual(gap["callback_gap_ms"], 450)
        self.assertEqual(gap["three_fresh_frames_from_last_good_ms"], 550)
        self.assertEqual(result["mouth_after_last_gap"]["status"], "PASS")

    def test_fresh_frames_are_not_evidence_of_lip_sync(self):
        sampled = presentation(lag=6)
        result = browser_report(*sampled)
        self.assertEqual(result["mouth_after_last_gap"]["status"], "FAIL")
        self.assertEqual(result["mouth_after_last_gap"]["lag_ms"], 300)
        for row in sampled[0]:
            row["mouthDiff"] = 0
        result = browser_report(*sampled)
        self.assertEqual(result["mouth_after_last_gap"]["status"], "FAIL")

    def test_suspended_sampler_does_not_claim_preserved_audio(self):
        samples, frames, marks = presentation()
        del samples[31:39]
        result = browser_report(samples, frames, marks)
        self.assertIsNone(result["episodes"][0]["voice_observed"])
        self.assertIsNone(result["episodes"][0]["video_counter_delta"])
        self.assertEqual(result["mouth_envelope"]["status"], "REVIEW")

    def test_do_not_use_before_gap_or_unmeasured_free_prose_for_recovery(self):
        samples, frames, marks = presentation()
        marks[1]["now"] = 1400
        result = browser_report(samples, frames, marks)
        self.assertEqual(result["mouth_after_last_gap"]["status"], "REVIEW")

    def test_an_isolated_fresh_callback_is_not_recovery(self):
        samples, frames, marks = presentation()
        result = browser_report(samples, frames[:32], marks)
        self.assertIsNone(result["episodes"][0]["three_fresh_frames_from_last_good_ms"])
        self.assertGreater(result["tail_without_callback_ms"], 1000)
        self.assertEqual(result["mouth_after_last_gap"]["status"], "REVIEW")

    def test_cli_does_not_echo_private_speech_or_issue_a_release_verdict(self):
        script = Path(__file__).parent / "tools" / "weaknet_av_probe.py"
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "result.json"
            path.write_text(json.dumps(dict(pcm_capture=receiver(), minutes="never print these")),
                            encoding="utf-8")
            result = subprocess.run([sys.executable, str(script), "--pcm", str(path)],
                                    text=True, capture_output=True, check=True)
            self.assertNotIn("never print these", result.stdout + result.stderr)
            self.assertFalse(json.loads(result.stdout)["release_approved"])
            path.write_text("{}", encoding="utf-8")
            result = subprocess.run([sys.executable, str(script), "--pcm", str(path)],
                                    text=True, capture_output=True)
            self.assertEqual(result.returncode, 2)


if __name__ == "__main__":
    unittest.main()
