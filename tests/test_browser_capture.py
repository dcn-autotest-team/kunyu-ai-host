"""浏览器采集通路单元测试：ClientAudioSource 重切帧 + runner.feed_pcm 路由。"""
import unittest
import numpy as np

from host.audio_capture import ClientAudioSource, FRAME_SAMPLES
from host.runner import HostRunner


def _pcm(n, value=1000):
    return np.full(n, value, dtype=np.int16).tobytes()


class ClientAudioSourceTest(unittest.TestCase):
    def test_feed_reframes_to_100ms(self):
        got = []
        src = ClientAudioSource(got.append)
        src.start()
        # 3200 样本 = 2 个 100ms 帧
        src.feed_pcm(_pcm(FRAME_SAMPLES * 2))
        self.assertEqual(len(got), 2)
        self.assertTrue(src.connected)
        self.assertEqual(src.frames, 2)
        for chunk in got:
            self.assertEqual(len(np.frombuffer(chunk, dtype=np.int16)), FRAME_SAMPLES)

    def test_partial_feed_accumulates(self):
        got = []
        src = ClientAudioSource(got.append)
        src.start()
        src.feed_pcm(_pcm(FRAME_SAMPLES // 2))
        self.assertEqual(got, [])
        self.assertEqual(src.frames, 0)
        src.feed_pcm(_pcm(FRAME_SAMPLES // 2))
        self.assertEqual(len(got), 1)

    def test_stop_ignores_later_frames(self):
        got = []
        src = ClientAudioSource(got.append)
        src.start()
        src.stop()
        src.feed_pcm(_pcm(FRAME_SAMPLES * 2))
        self.assertEqual(got, [])

    def test_disconnect_discards_partial_frame_before_reconnect(self):
        got = []
        src = ClientAudioSource(got.append)
        src.start()
        src.feed_pcm(_pcm(FRAME_SAMPLES // 2))
        src.disconnect()
        self.assertFalse(src.connected)
        src.feed_pcm(_pcm(FRAME_SAMPLES // 2))
        self.assertEqual(got, [])
        src.feed_pcm(_pcm(FRAME_SAMPLES // 2))
        self.assertEqual(len(got), 1)

    def test_requires_connection_flag(self):
        src = ClientAudioSource(lambda _: None)
        self.assertTrue(src.requires_connection)
        self.assertFalse(src.connected)


class RunnerFeedTest(unittest.TestCase):
    def test_feed_pcm_routes_to_source(self):
        runner = HostRunner()
        got = []
        runner.source = ClientAudioSource(got.append)
        self.assertTrue(runner.feed_pcm(_pcm(FRAME_SAMPLES)))
        self.assertEqual(len(got), 1)

    def test_feed_pcm_without_source_is_false(self):
        runner = HostRunner()
        self.assertFalse(runner.feed_pcm(_pcm(FRAME_SAMPLES)))


if __name__ == "__main__":
    unittest.main()
