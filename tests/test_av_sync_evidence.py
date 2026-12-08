"""Offline regressions for the browser-measurement verdict (no device or network)."""
import contextlib
import io
import random
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent / "tools"))
from av_sync_gate import analyze, build_checks, gate_exit, summarize  # noqa: E402


def probe(lag=0, period=None, frozen=False, missing=False, step=50):
    """Render timestamps are aligned even if the video pixels are delayed."""
    rng = random.Random(443)
    # Vary pulse widths and the pauses, unlike a repeating metronome.
    n = 320
    envelope = [0.0] * n
    if period:
        envelope = [0.12 if i % period < 4 else 0.0 for i in range(n)]
    else:
        i = 16
        while i < n - 16:
            w = rng.randrange(2, 7)
            envelope[i:i + w] = [rng.uniform(0.08, 0.22)] * w
            i += w + rng.randrange(4, 14)
    shift = round(lag / step)
    rows, frames = [], []
    for i, amp in enumerate(envelope):
        now = i * step + (3 if i % 2 else 0)
        at = 1 + now / 1000
        j = i - shift
        mouth = (envelope[j] if 0 <= j < n else 0) * 12
        rows.append(dict(now=now, at=at, vt=at, vf=round(30 * at),
                         rms=amp, imgDiff=0.5, mouthDiff=(
                             None if missing else 0 if frozen else mouth)))
        frames.append(dict(now=now, at=at, media=at, pres=now))
    return dict(samples=rows, frames=frames,
                marks=[dict(name="content_start", now=0),
                       dict(name="content_end", now=rows[-1]["now"])])


def evaluate(data):
    info = analyze(data, "", {}, 16)
    bundle = {"browser": {"connected": True, "say": {"code": 0},
                          "content_say": {"code": 0}},
              "analysis": info, "env": {}, "environment": {"content_phase": True}}
    with contextlib.redirect_stdout(io.StringIO()):
        checks = build_checks(bundle)
    return {c["name"]: c for c in checks}, summarize(checks)


class AvSyncEvidence(unittest.TestCase):
    def test_true_alignment(self):
        checks, summary = evaluate(probe())
        self.assertEqual(checks["av.mouth_envelope"]["status"], "PASS")
        self.assertEqual((summary["FAIL"], summary["REVIEW"]), (0, 0))

    def test_content_shift_despite_perfect_transport(self):
        for lag in (-300, 350):
            with self.subTest(lag=lag):
                checks, summary = evaluate(probe(lag=lag))
                self.assertEqual(checks["av.frame_media_offset"]["status"], "PASS")
                self.assertEqual(checks["av.video_motion_active"]["status"], "PASS")
                self.assertEqual(checks["av.mouth_envelope"]["status"], "FAIL")
                self.assertAlmostEqual(checks["av.mouth_envelope"]["metrics"]["lag_ms"],
                                       lag, delta=50)
                self.assertGreater(summary["FAIL"], 0)

    def test_actual_elapsed_time_not_sample_count(self):
        checks, _ = evaluate(probe(lag=400, step=100))
        self.assertEqual(checks["av.mouth_envelope"]["status"], "FAIL")
        self.assertAlmostEqual(checks["av.mouth_envelope"]["metrics"]["lag_ms"],
                               400, delta=50)

    def test_frozen_mouth_with_other_movement_fails(self):
        checks, _ = evaluate(probe(frozen=True))
        self.assertEqual(checks["av.video_motion_active"]["status"], "PASS")
        self.assertEqual(checks["av.mouth_envelope"]["status"], "FAIL")

    def test_no_roi_or_aliased_probe_is_not_a_pass(self):
        for data in [probe(missing=True), probe(period=8)]:
            with self.subTest():
                checks, summary = evaluate(data)
                self.assertEqual(checks["av.mouth_envelope"]["status"], "REVIEW")
                self.assertGreater(summary["REVIEW"], 0)

    def test_missing_timing_or_wrong_measurement_window(self):
        data = probe()
        data["frames"] = []
        checks, _ = evaluate(data)
        self.assertEqual(checks["av.frame_media_offset"]["status"], "REVIEW")
        data["marks"] = []
        checks, _ = evaluate(data)
        self.assertEqual(checks["av.mouth_envelope"]["status"], "REVIEW")

    def test_inconclusive_report_vs_automation_exit(self):
        _, summary = evaluate(probe(missing=True))
        self.assertEqual(gate_exit(summary, require_evidence=False), 0)
        self.assertEqual(gate_exit(summary, require_evidence=True), 3)
        _, summary = evaluate(probe(lag=350))
        self.assertEqual(gate_exit(summary, require_evidence=False), 1)


if __name__ == "__main__":
    unittest.main()
