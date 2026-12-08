"""WebRTC 视频 PTS 必须是精确 ticks，避免长会音画漂移。"""
import unittest

from server import webrtc


class VideoTicksTest(unittest.TestCase):
    def test_ticks_divide_clock_exactly(self):
        self.assertEqual(webrtc.VIDEO_TICKS,
                         webrtc.VIDEO_CLOCK_RATE // webrtc.VIDEO_FPS)
        self.assertEqual(webrtc.VIDEO_TICKS * webrtc.VIDEO_FPS,
                         webrtc.VIDEO_CLOCK_RATE)

    def test_30fps_is_3000_ticks(self):
        if webrtc.VIDEO_FPS == 30:
            self.assertEqual(webrtc.VIDEO_TICKS, 3000)


if __name__ == "__main__":
    unittest.main()
