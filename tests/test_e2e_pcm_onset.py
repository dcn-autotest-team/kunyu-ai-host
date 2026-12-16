"""Receiver onset attribution for E2E final_to_audio (#483).

The previous line's tail drain (20 x 20 ms digital silence) stays queued in
aiortc's receiver and is replayed at the head of the next sentence: its RTP pts
still belongs to the previous grid and its rms is exactly 0. The response
metric must start at the first audible frame and report that stale head apart,
never charge the previous line's silence to this response.
"""
import unittest

from scripts import bench_baseline as bench

NS = 10**9


def frame(t, rms, cross=None, pts=None, samples=960, rate=48000):
    return dict(received_ns=round(t * NS), rms=rms, first_above_threshold_sample=cross,
                pts=pts, samples=samples, sample_rate=rate)


def audible(t, pts=None):
    return frame(t, 0.05, cross=0, pts=pts)


def stale(t, pts):
    return frame(t, 0.0, cross=None, pts=pts)


def markers(tid, kind, a, b):
    return [dict(_trace_id=tid, kind=kind, status=status, received_ns=round(t * NS))
            for status, t in (("start", a), ("end", b))]


def capture(frames, marks):
    return dict(feed_sent_ns=0, frames=frames, speech_events=marks)


class OnsetAttribution(unittest.TestCase):
    def test_six_stale_frames_then_audible_starts_at_seventh(self):
        frames = [stale(1.02 + i * 0.02, i * 960) for i in range(6)]
        frames.append(audible(1.14, pts=2_000_000))
        info = bench._receiver_onset(frames, round(1.0 * NS), round(2.0 * NS))
        self.assertEqual(info["head_frames"], 6)
        self.assertEqual(info["head_pts"], "previous_grid")
        self.assertEqual(info["head_ns"], round(0.14 * NS))
        self.assertEqual(info["onset_ns"], round(1.14 * NS))

    def test_stale_head_is_reported_and_not_charged_to_the_response(self):
        frames = [stale(2.0 + i * 0.02, i * 960) for i in range(6)]
        frames.append(audible(2.12, pts=2_000_000))
        m = bench._pcm_response_evidence(
            capture(frames, markers("a", "answer", 2.0, 2.5)),
            100.0, [{"kind": "answer", "t": 102.0, "_trace_id": "a"}],
            [{"t": 101.9, "text": "q"}])
        row = m["per_action"][0]
        self.assertEqual(row["stale_head_s"], 0.12)
        self.assertEqual(row["stale_head_frames"], 6)
        self.assertEqual(row["stale_head_pts"], "previous_grid")
        # Raw interval keeps the stale playout; the response metric removes it.
        self.assertEqual(row["speech_start_to_first_audible_s"], 0.12)
        self.assertEqual(row["speech_start_to_audio_s"], 0.0)
        self.assertEqual(row["final_to_speech_start_s"], 0.1)
        self.assertEqual(row["final_to_audio_s"], 0.1)

    def test_no_stale_head_matches_the_plain_interval(self):
        frames = [audible(2.02, pts=960), audible(2.04, pts=1920)]
        info = bench._receiver_onset(frames, round(2.0 * NS), round(2.5 * NS))
        self.assertEqual(info["head_frames"], 0)
        self.assertEqual(info["head_ns"], 0)
        self.assertEqual(info["onset_ns"], round(2.02 * NS))

    def test_all_silent_interval_fails_loudly(self):
        frames = [stale(2.0 + i * 0.02, i * 960) for i in range(5)]
        info = bench._receiver_onset(frames, round(2.0 * NS), round(2.5 * NS))
        self.assertIsNone(info["onset_ns"])
        self.assertEqual(info["head_pts"], "current_grid")
        m = bench._pcm_response_evidence(
            capture(frames, markers("a", "answer", 2.0, 2.5)),
            100.0, [{"kind": "answer", "t": 102.0, "_trace_id": "a"}],
            [{"t": 101.9, "text": "q"}])
        self.assertEqual(m["missing_onset"], 1)
        self.assertIsNone(m["per_action"][0]["final_to_audio_s"])
        self.assertEqual(m["final_to_audio_s"]["n"], 0)

    def test_silent_frame_without_rms_uses_the_contiguous_prefix_fallback(self):
        # Older captures carry no rms; contiguous silence before the audible
        # frame is still the previous line's drain (pts unknown here).
        frames = [dict(received_ns=round(2.0 * NS), first_above_threshold_sample=None,
                       samples=960, sample_rate=48000),
                  audible(2.02)]
        info = bench._receiver_onset(frames, round(2.0 * NS), round(2.5 * NS))
        self.assertEqual(info["head_frames"], 1)
        self.assertEqual(info["head_pts"], "unknown")
        self.assertEqual(info["onset_ns"], round(2.02 * NS))

    def test_pts_wrap_is_not_read_as_a_grid_jump(self):
        frames = [stale(2.0, (1 << 32) - 960), audible(2.02, pts=0)]
        info = bench._receiver_onset(frames, round(2.0 * NS), round(2.5 * NS))
        self.assertEqual(info["head_pts"], "current_grid")


if __name__ == "__main__":
    unittest.main()
