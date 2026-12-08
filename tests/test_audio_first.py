"""Audio-first env parsing and video catch-up policy (no app imports)."""
from __future__ import annotations

import unittest

from avatars.audio_first import (
    AUDIO_STEP, VIDEO_STEP, AudioFirstSettings, frame_due_at, should_drop_due,
    should_resync_due, startup_reserve_sec,
)


class SettingsTest(unittest.TestCase):
    def test_default_is_old_path(self):
        s = AudioFirstSettings.from_env({})
        self.assertFalse(s.enabled)
        self.assertEqual(s.video, "drop")
        self.assertEqual(s.lookahead_sec, 0.25)
        self.assertEqual(s.max_chunk_sec, 2.4)

    def test_enabled_values(self):
        s = AudioFirstSettings.from_env({
            "REMOTE_RENDER_AUDIO_FIRST": "1",
            "REMOTE_RENDER_AUDIO_FIRST_LOOKAHEAD": "0.3",
            "REMOTE_RENDER_AUDIO_FIRST_VIDEO": "delay",
            "REMOTE_RENDER_AUDIO_FIRST_MAX_CHUNK": "2.0",
        })
        self.assertTrue(s.enabled)
        self.assertEqual(s.video, "delay")
        self.assertAlmostEqual(s.lookahead_sec, 0.3)
        self.assertAlmostEqual(s.max_chunk_sec, 2.0)

    def test_off_values_and_bad_policy(self):
        for value in ("0", "false", "off", "no", ""):
            self.assertFalse(AudioFirstSettings.from_env({
                "REMOTE_RENDER_AUDIO_FIRST": value}).enabled)
        s = AudioFirstSettings.from_env({
            "REMOTE_RENDER_AUDIO_FIRST": "1",
            "REMOTE_RENDER_AUDIO_FIRST_VIDEO": "sideways",
            "REMOTE_RENDER_AUDIO_FIRST_LOOKAHEAD": "bad",
        })
        self.assertEqual(s.video, "drop")
        self.assertEqual(s.lookahead_sec, 0.25)


class CatchUpTest(unittest.TestCase):
    def test_drop_mode_skips_only_late_frames(self):
        now = 1.0
        self.assertTrue(should_drop_due(0.80, now, "drop"))
        self.assertFalse(should_drop_due(0.97, now, "drop"))
        self.assertFalse(should_drop_due(1.10, now, "drop"))
        self.assertFalse(should_drop_due(0.80, now, "delay"))

    def test_frame_due_time_is_relative_to_audio_clock(self):
        self.assertEqual(frame_due_at(None, 0, 5, 2.0), 2.0)
        due0 = frame_due_at(2.0, 10, 0, 2.0)
        due1 = frame_due_at(2.0, 10, 1, 2.0)
        self.assertAlmostEqual(due0, 2.0 + 10 * AUDIO_STEP)
        self.assertAlmostEqual(due1 - due0, VIDEO_STEP)

    def test_30fps_frame_spacing(self):
        due0 = frame_due_at(5.0, 10, 0, 5.0, fps=30)
        due1 = frame_due_at(5.0, 10, 1, 5.0, fps=30)
        self.assertAlmostEqual(due1 - due0, 1.0 / 30.0)


class StartupReserveTest(unittest.TestCase):
    """长句先等 render 跑一片，短回答保持小延迟。"""

    def test_short_answer_keeps_small_lead(self):
        self.assertAlmostEqual(
            startup_reserve_sec(0.1, 0.2, 1.0, {"text": "联调验收定在周三。"}),
            0.2)

    def test_long_text_uses_long_lead(self):
        text = "这是一段超过六十个字符的长句，用来检查首片渲染前瞻。" * 3
        self.assertAlmostEqual(
            startup_reserve_sec(0.1, 0.2, 1.0, {"text": text}), 1.0)

    def test_kind_opening_uses_long_lead(self):
        self.assertAlmostEqual(
            startup_reserve_sec(0.1, 0.2, 1.0, {"kind": "opening", "text": "短"},
                                long_kinds=("opening", "closing", "advance")),
            1.0)

    def test_env_values_are_floored(self):
        self.assertAlmostEqual(
            startup_reserve_sec(-1, 0.2, -1.0, {"text": "x" * 80}), 0.2)


class ResyncTest(unittest.TestCase):
    """delay 策略的有界追帧：起播前不丢，起播后只丢明显过期的帧。"""

    def test_no_drop_before_playback_starts(self):
        # 首片渲染超出音频起点时，帧都“过期”，但此时不能丢，否则整句冻住。
        self.assertFalse(should_resync_due(0.0, 5.0, started=False,
                                           max_lag_sec=0.35))

    def test_drop_only_beyond_lag_threshold(self):
        now = 10.0
        self.assertFalse(should_resync_due(9.80, now, started=True,
                                           max_lag_sec=0.35))
        self.assertFalse(should_resync_due(9.66, now, started=True,
                                           max_lag_sec=0.35))
        self.assertTrue(should_resync_due(9.60, now, started=True,
                                          max_lag_sec=0.35))
        self.assertTrue(should_resync_due(5.0, now, started=True,
                                          max_lag_sec=0.35))

    def test_zero_threshold_disables_resync(self):
        self.assertFalse(should_resync_due(0.0, 10.0, started=True,
                                           max_lag_sec=0.0))

    def test_future_frames_never_drop(self):
        self.assertFalse(should_resync_due(10.2, 10.0, started=True,
                                           max_lag_sec=0.35))


if __name__ == "__main__":
    unittest.main()
