"""OmniTTS must not fail silent: 4xx/timeout switches to the kuntai fallback chain."""
import types
import unittest
from unittest.mock import patch

import numpy as np


class FakeParent:
    def __init__(self):
        self.frames = []

    def put_audio_frame(self, frame, eventpoint=None):
        self.frames.append((np.shape(frame), eventpoint or {}))


def _opt():
    return types.SimpleNamespace(
        fps=25,
        TTS_SERVER="http://tts.invalid",
        REF_FILE="ref1",
        omni_tts_task_type="Base",
        omni_tts_language="Chinese",
        omni_tts_format="wav",
        omni_tts_src_sr=24000,
    )


class OmniFallbackTest(unittest.TestCase):
    def _make(self):
        from tts.omnitts import OmniTTS

        parent = FakeParent()
        with patch("tts.omnitts.requests.get", return_value=types.SimpleNamespace(
                status_code=200, json=lambda: {"voices": ["ref1"]})):
            tts = OmniTTS(_opt(), parent)
        return tts, parent

    def test_http_400_switches_to_fallback_and_cools_down(self):
        tts, parent = self._make()
        calls = []

        class DummyFallback:
            def txt_to_audio(self, msg):
                calls.append(msg)

        tts.fallback = DummyFallback()
        bad = types.SimpleNamespace(status_code=400, text="bad request")
        with patch("tts.omnitts.requests.post", return_value=bad) as post:
            tts.txt_to_audio(("第一句", {"tts": {"ref_file": "ref1"}}))
            self.assertEqual(len(calls), 1)
            self.assertGreater(tts._omni_down_until, 0)
            # 冷却期内不再打 omnitts，直接走兜底
            tts.txt_to_audio(("第二句", {"tts": {"ref_file": "ref1"}}))
            self.assertEqual(len(calls), 2)
            self.assertEqual(post.call_count, 1)
        # 失败时仍发了 end 事件，画面不会卡在“说话”
        self.assertTrue(any(ep.get("status") == "end" for _, ep in parent.frames))

    def test_connection_error_switches_to_fallback(self):
        tts, parent = self._make()
        calls = []
        tts.fallback = types.SimpleNamespace(txt_to_audio=lambda msg: calls.append(msg))
        with patch("tts.omnitts.requests.post", side_effect=ConnectionError("down")):
            tts.txt_to_audio(("你好", {"tts": {"ref_file": "ref1"}}))
        self.assertEqual(len(calls), 1)


if __name__ == "__main__":
    unittest.main()
