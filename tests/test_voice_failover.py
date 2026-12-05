"""Regression tests for the 150 -> SenseTime -> local/Edge voice failover."""
import io
import time
import types
import unittest
import wave
from unittest.mock import patch

import numpy as np
import requests

import host.failover_asr as failover
import tts.kuntai as kuntai
from tts.base_tts import State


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


class _StateAwareTTS:
    """Fallback stand-in that only feeds audio while its state is RUNNING."""

    def __init__(self, parent):
        self.parent = parent
        self.state = None
        self.calls = 0

    def txt_to_audio(self, msg):
        self.calls += 1
        if self.state == State.RUNNING:
            self.parent.put_audio_frame(np.zeros(320, dtype=np.float32), {"status": "start"})


def _wav_bytes(samples=4410, sample_rate=44100):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sample_rate)
        w.writeframes(np.full(samples, 1000, dtype=np.int16).tobytes())
    return buf.getvalue()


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

    def test_health_check_is_cached_between_sentences(self):
        t, parent = self._tts()
        calls = []

        def fake_get(url, **kwargs):
            calls.append(url)
            return types.SimpleNamespace(
                status_code=200, json=lambda: {"ok": True, "loaded": True}
            )

        with patch.object(kuntai.requests, "get", side_effect=fake_get):
            self.assertTrue(t._primary_ready())
            self.assertTrue(t._primary_ready())
        # 每句都打一次 /healthz 会白等一次隧道往返。
        self.assertEqual(len(calls), 1)

    def test_single_timeout_retries_without_tripping_breaker(self):
        t, parent = self._tts()
        good = types.SimpleNamespace(status_code=200, content=_wav_bytes())
        with patch("tts.kuntai.requests.post",
                   side_effect=[requests.exceptions.Timeout("slow"), good]) as post, \
             patch("tts.kuntai.time.sleep"):
            audio, sr = t._synth("测试。", 1.0, 0)
        self.assertEqual(post.call_count, 2)
        self.assertEqual(t._fallback_until, 0.0)
        self.assertIsNotNone(audio)
        self.assertEqual(sr, 44100)

    def test_two_timeouts_trip_breaker(self):
        t, parent = self._tts()
        with patch("tts.kuntai.requests.post",
                   side_effect=[requests.exceptions.Timeout("slow"),
                                requests.exceptions.Timeout("slow")]) as post, \
             patch("tts.kuntai.time.sleep"):
            audio, sr = t._synth("测试。", 1.0, 0)
        self.assertEqual(post.call_count, 2)
        self.assertIsNone(audio)
        self.assertGreater(t._fallback_until, time.time())

    def test_barge_in_does_not_speak_through_fallback(self):
        t, parent = self._tts()
        t.state = State.PAUSE  # 用户刚打断
        sense = _StateAwareTTS(parent)
        edge = _StateAwareTTS(parent)
        with patch.object(t, "_primary_ready", return_value=False), \
             patch.object(t, "_sense", return_value=sense), \
             patch.object(t, "_edge", return_value=edge):
            t.txt_to_audio(("测试。", {}))
        self.assertEqual(sense.calls, 0)
        self.assertEqual(edge.calls, 0)
        self.assertEqual(parent.chunks, 0)

    def test_speak_with_honours_pause_state(self):
        t, parent = self._tts()
        t.state = State.PAUSE
        fb = _StateAwareTTS(parent)
        self.assertEqual(t._speak_with(fb, "测试。", {}), 0)
        self.assertEqual(fb.state, State.PAUSE)
        self.assertEqual(parent.chunks, 0)

    def test_punctuation_only_text_skips_tts(self):
        t, parent = self._tts()

        def boom(*args, **kwargs):
            raise AssertionError("punctuation-only text must not reach TTS")

        t._primary_ready = boom
        t._synth = boom
        t.txt_to_audio(("……", {}))
        self.assertEqual(parent.chunks, 0)


if __name__ == "__main__":
    unittest.main()
