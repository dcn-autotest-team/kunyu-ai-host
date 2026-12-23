"""TTS line tiers, streaming-playback gate and live-activity tests (2026-12-23)."""
from __future__ import annotations

import os

import threading
import time
import unittest

from tts import activity, line_policy


class TierAndStrategyTest(unittest.TestCase):
    def test_tiers_boundaries(self):
        self.assertEqual(line_policy.text_tier("短" * 40), "short")
        self.assertEqual(line_policy.text_tier("中" * 41), "medium")
        self.assertEqual(line_policy.text_tier("中" * 150), "medium")
        self.assertEqual(line_policy.text_tier("长" * 151), "long")
        self.assertEqual(line_policy.text_tier(""), "short")

    def test_short_always_direct_whole_synthesis(self):
        for audio_only in (False, True):
            for stream_render in (False, True):
                self.assertEqual(
                    line_policy.select_build_strategy(
                        "短" * 29, audio_only=audio_only,
                        stream_render=stream_render, split_workers=6),
                    "direct")

    def test_long_uses_pipeline_or_split_parallel(self):
        text = "长" * 124
        self.assertEqual(
            line_policy.select_build_strategy(
                text, stream_render=True, split_workers=0),
            "pipeline")
        self.assertEqual(
            line_policy.select_build_strategy(
                text, stream_render=True, split_workers=6),
            "split_parallel")
        self.assertEqual(
            line_policy.select_build_strategy(
                text, stream_render=False, split_workers=6),
            "direct")

    def test_long_audio_only_uses_split_audio_when_workers(self):
        text = "长" * 124
        self.assertEqual(
            line_policy.select_build_strategy(
                text, audio_only=True, stream_render=True, split_workers=6),
            "split_audio")
        self.assertEqual(
            line_policy.select_build_strategy(
                text, audio_only=True, stream_render=True, split_workers=0),
            "direct")

    def test_use_live_stream_boundary(self):
        self.assertFalse(line_policy.use_live_stream("短" * 40))
        self.assertTrue(line_policy.use_live_stream("长" * 41))
        self.assertTrue(line_policy.use_live_stream("长" * 310))
        self.assertFalse(line_policy.use_live_stream(""))

    def test_live_stream_first_sound_estimate(self):
        self.assertGreaterEqual(
            line_policy.live_stream_first_sound_seconds(), 2.5)

    def test_long_line_prebuffer_extra_and_max_chars(self):
        from tts import omnitts
        self.assertEqual(omnitts.long_stream_prebuffer_extra("短" * 40), 0.0)
        self.assertAlmostEqual(
            omnitts.long_stream_prebuffer_extra("长" * 41),
            omnitts.LONG_STREAM_PREBUFFER_EXTRA_SEC)
        self.assertGreaterEqual(omnitts.MAX_INPUT_CHARS, 800)


class EstimateTest(unittest.TestCase):
    def test_estimates_match_measured_scale(self):
        short = line_policy.estimate_generation_seconds("短" * 29)
        mid = line_policy.estimate_generation_seconds(
            "长" * 124, split_workers=6, render_endpoints=2)
        long = line_policy.estimate_generation_seconds(
            "长" * 310, split_workers=6, render_endpoints=2)
        # Measured on 150: short 7.0 s, mid 10.9 s, long 20.2 s.
        self.assertAlmostEqual(short, 7.0, delta=1.2)
        self.assertAlmostEqual(mid, 10.9, delta=1.2)
        self.assertAlmostEqual(long, 20.2, delta=2.5)
        self.assertLess(short, mid)
        self.assertLess(mid, long)

    def test_single_renderer_estimate_is_slower(self):
        two = line_policy.estimate_generation_seconds(
            "长" * 124, split_workers=6, render_endpoints=2)
        one = line_policy.estimate_generation_seconds(
            "长" * 124, split_workers=6, render_endpoints=1)
        self.assertGreater(one, two)

    def test_audio_only_skips_render_and_is_faster(self):
        text = "长" * 124
        av = line_policy.estimate_generation_seconds(
            text, split_workers=6, render_endpoints=2)
        audio = line_policy.estimate_generation_seconds(
            text, audio_only=True, split_workers=6, render_endpoints=2)
        self.assertLess(audio, av)

    def test_first_sound_cached_vs_remaining(self):
        self.assertEqual(
            line_policy.estimate_first_sound_seconds(cached=True), 0.3)
        self.assertEqual(
            line_policy.estimate_first_sound_seconds(
                cached=False, remaining_s=5.0, play_latency_s=0.25), 5.3)
        self.assertGreater(
            line_policy.estimate_first_sound_seconds(
                cached=False, text="中" * 124, split_workers=6,
                render_endpoints=2), 0.5)


class StreamingGateTest(unittest.TestCase):
    def test_measured_idle_long_line_passes_math_gate(self):
        self.assertTrue(line_policy.streaming_playback_safe(
            supply_ratio=1.575, max_chunk_gap_s=1.515,
            prebuffer_s=2.72, underruns=0))

    def test_concurrent_load_and_short_fail_gate(self):
        self.assertFalse(line_policy.streaming_playback_safe(
            supply_ratio=1.353, max_chunk_gap_s=3.305,
            prebuffer_s=2.72, underruns=0))
        self.assertFalse(line_policy.streaming_playback_safe(
            supply_ratio=1.33, max_chunk_gap_s=1.415,
            prebuffer_s=2.72, underruns=0))

    def test_exact_threshold_and_missing_measurement_fail_closed(self):
        self.assertFalse(line_policy.streaming_playback_safe(
            supply_ratio=1.5, max_chunk_gap_s=1.0, prebuffer_s=2.72))
        self.assertFalse(line_policy.streaming_playback_safe(
            supply_ratio=1.6, max_chunk_gap_s=3.0, prebuffer_s=2.72))
        self.assertFalse(line_policy.streaming_playback_safe(
            supply_ratio=1.6, max_chunk_gap_s=1.0, prebuffer_s=2.72,
            underruns=1))
        self.assertFalse(line_policy.streaming_playback_safe(
            supply_ratio=None, max_chunk_gap_s=None, prebuffer_s=0.0))


class LiveActivityTest(unittest.TestCase):
    def setUp(self):
        activity.reset_for_tests()
        self.addCleanup(activity.reset_for_tests)

    def test_live_context_marks_active_and_clears_on_exception(self):
        self.assertFalse(activity.live_tts_active())
        with activity.live_tts():
            self.assertTrue(activity.live_tts_active())
        self.assertFalse(activity.live_tts_active())
        with self.assertRaises(RuntimeError):
            with activity.live_tts():
                self.assertTrue(activity.live_tts_active())
                raise RuntimeError("boom")
        self.assertFalse(activity.live_tts_active())

    def test_wait_for_live_idle_blocks_then_releases(self):
        entered = threading.Event()
        result = []

        def waiter():
            entered.set()
            result.append(activity.wait_for_live_idle(timeout=2.0))

        with activity.live_tts():
            t = threading.Thread(target=waiter)
            t.start()
            self.assertTrue(entered.wait(1.0))
            time.sleep(0.1)
            self.assertEqual(result, [])
        t.join(2.0)
        self.assertEqual(result, [True])

    def test_cancel_event_wakes_wait(self):
        cancel = threading.Event()
        with activity.live_tts():
            cancel.set()
            t0 = time.perf_counter()
            self.assertFalse(activity.wait_for_live_idle(cancel_event=cancel))
            self.assertLess(time.perf_counter() - t0, 0.5)


class SlowSupplyFallbackTest(unittest.TestCase):
    def test_projected_underrun_uses_remaining_deficit(self):
        from tts import omnitts
        self.assertTrue(omnitts.projected_underrun(
            0.53, produced_sec=3.0, expected_sec=63.0, buffer_sec=3.52))
        self.assertFalse(omnitts.projected_underrun(
            1.35, produced_sec=3.0, expected_sec=63.0, buffer_sec=3.52))
        self.assertFalse(omnitts.projected_underrun(
            0.53, produced_sec=4.0, expected_sec=6.2, buffer_sec=3.52))

    def test_slow_stream_degrades_before_first_sound(self):
        from unittest import mock
        from tts import omnitts
        from tests.test_omnitts_buffer import TimedResponse, _make, _pcm, _ramp

        tts, parent, calls = _make(prebuffer_sec=1.5)
        samples = _ramp(16000)  # 1.0 s @16k per chunk, 1.5 s apart => ~0.67x
        res = TimedResponse([_pcm(samples), _pcm(samples)], delay=1.5)
        with mock.patch("tts.omnitts.requests.post", return_value=res), \
                mock.patch.object(omnitts, "RENDER_LEAD_SEC", 0.0), \
                mock.patch.object(omnitts.voice_switch, "get_gate") as get_gate:
            get_gate.return_value.allow.return_value = True
            tts.txt_to_audio(("长" * 310, {}))
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0], "长" * 310)
        # 首声前降级：主链不能留下孤立 start/end 或已送帧。
        self.assertEqual(parent.frames, [])
        self.assertTrue(res.closed)

    def test_slow_stream_prefers_zipvoice_before_cloud_gate(self):
        from unittest import mock
        from tts import omnitts, zipvoice
        from tests.test_omnitts_buffer import TimedResponse, _make, _pcm, _ramp

        tts, parent, calls = _make(prebuffer_sec=1.5)
        samples = _ramp(16000)
        res = TimedResponse([_pcm(samples), _pcm(samples)], delay=1.5)
        with mock.patch("tts.omnitts.requests.post", return_value=res), \
                mock.patch.object(omnitts, "RENDER_LEAD_SEC", 0.0), \
                mock.patch.dict(os.environ, {"KUNYU_TTS_ZIPVOICE_URL": "http://zv.invalid"}), \
                mock.patch.object(zipvoice, "speak", return_value="done") as speak, \
                mock.patch.object(omnitts.voice_switch, "get_gate") as get_gate:
            tts.txt_to_audio(("长" * 310, {}))
        speak.assert_called_once()
        self.assertEqual(speak.call_args.args[1][0], "长" * 310)
        # 同声线 ZipVoice 成功后不再走改音色的云端兜底。
        self.assertEqual(calls, [])
        get_gate.assert_not_called()

    def test_zipvoice_unavailable_still_falls_back_to_cloud(self):
        from unittest import mock
        from tts import omnitts, zipvoice
        from tests.test_omnitts_buffer import TimedResponse, _make, _pcm, _ramp

        tts, parent, calls = _make(prebuffer_sec=1.5)
        samples = _ramp(16000)
        res = TimedResponse([_pcm(samples), _pcm(samples)], delay=1.5)
        with mock.patch("tts.omnitts.requests.post", return_value=res), \
                mock.patch.object(omnitts, "RENDER_LEAD_SEC", 0.0), \
                mock.patch.dict(os.environ, {"KUNYU_TTS_ZIPVOICE_URL": "http://zv.invalid"}), \
                mock.patch.object(zipvoice, "speak", return_value="unavailable"), \
                mock.patch.object(omnitts.voice_switch, "get_gate") as get_gate:
            get_gate.return_value.allow.return_value = True
            tts.txt_to_audio(("长" * 310, {}))
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0], "长" * 310)
        self.assertEqual(parent.frames, [])


if __name__ == "__main__":
    unittest.main()
