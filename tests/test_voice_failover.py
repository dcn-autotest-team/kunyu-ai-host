"""Regression tests for the 150 -> SenseTime -> local/Edge voice failover."""
import unittest
from unittest.mock import patch

import numpy as np

import host.failover_asr as failover
import tts.kuntai as kuntai


class _FakePrimary:
    def __init__(self, on_final, on_delta=None, on_error=None):
        self.connected = True
        self.error = None
        self.on_error = on_error

    def start(self):
        pass

    def send_pcm(self, pcm):
        if self.on_error:
            cb = self.on_error
            cb("primary died")

    def finish(self):
        pass

    def close(self):
        self.connected = False


class _FakeSecondary:
    def __init__(self, on_final, on_delta=None, on_error=None):
        self.connected = False
        self.error = "cloud down"
        self.on_error = on_error

    def start(self):
        pass

    def send_pcm(self, pcm):
        pass

    def finish(self):
        pass

    def close(self):
        pass


class _FakeTertiary:
    def __init__(self, on_final, on_delta=None, on_error=None):
        self.connected = True
        self.error = None

    def start(self):
        pass

    def send_pcm(self, pcm):
        pass

    def finish(self):
        pass

    def close(self):
        self.connected = False


class FailoverASRTestCase(unittest.TestCase):
    def test_transient_primary_failure_keeps_primary(self):
        with patch.object(failover, "KuntaiASR", _FakePrimary), \
             patch.object(failover, "RealtimeASR", _FakeSecondary), \
             patch.object(failover, "LocalASR", _FakeTertiary):
            a = failover.FailoverASR(on_final=lambda t: None)
            a.start()
            self.assertEqual(a.backend, "kuntai")
            a.send_pcm(b"x")            # 单次失败不整场降级
            self.assertEqual(a.backend, "kuntai")
            a.send_pcm(b"x")            # 连续第二次才降级
            self.assertEqual(a.backend, "local")
            self.assertTrue(a.connected)
            a.close()

    def test_startup_falls_through_to_local(self):
        class _DeadPrimary(_FakePrimary):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                self.connected = False
                self.error = "150 down"

        with patch.object(failover, "KuntaiASR", _DeadPrimary), \
             patch.object(failover, "RealtimeASR", _FakeSecondary), \
             patch.object(failover, "LocalASR", _FakeTertiary):
            a = failover.FailoverASR(on_final=lambda t: None)
            a.start()
            self.assertEqual(a.backend, "local")
            self.assertTrue(a.connected)
            a.close()


class _FakeParent:
    def __init__(self):
        self.chunks = 0

    def put_audio_frame(self, chunk, ep):
        self.chunks += 1


class _FakeTTS:
    def __init__(self, parent, feed=True):
        self.parent = parent
        self.feed = feed
        self.calls = 0
        self.state = None

    def txt_to_audio(self, msg):
        self.calls += 1
        if self.feed:
            self.parent.put_audio_frame(np.zeros(320, dtype=np.float32), {"status": "start"})


class KuntaiTTSFallbackTestCase(unittest.TestCase):
    class Opt:
        fps = 25
        REF_FILE = "zh_female_lingling_uranus_bigtts"

    def _tts(self):
        parent = _FakeParent()
        return kuntai.KuntaiTTS(self.Opt(), parent), parent

    def test_sensetime_then_edge(self):
        t, parent = self._tts()
        kuntai.BACKEND = "kuntai"
        with patch.object(t, "_primary_ready", return_value=False), \
             patch.object(t, "_sense", return_value=_FakeTTS(parent, feed=False)):
            with patch.object(t, "_edge", return_value=_FakeTTS(parent, feed=True)):
                t.txt_to_audio(("测试。", {}))
        self.assertEqual(kuntai.current_backend(), "edge")
        self.assertGreater(parent.chunks, 0)

    def test_sensetime_success_does_not_reach_edge(self):
        t, parent = self._tts()
        kuntai.BACKEND = "kuntai"
        edge = _FakeTTS(parent, feed=True)
        with patch.object(t, "_primary_ready", return_value=False), \
             patch.object(t, "_sense", return_value=_FakeTTS(parent, feed=True)):
            with patch.object(t, "_edge", return_value=edge):
                t.txt_to_audio(("测试。", {}))
        self.assertEqual(kuntai.current_backend(), "sensetime")
        self.assertEqual(edge.calls, 0)


if __name__ == "__main__":
    unittest.main()
