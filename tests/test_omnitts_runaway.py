"""OmniTTS 单句失控生成保护的行为测试。

现场故障（2026-12-08）：12 字文本被 Qwen3-TTS 生成了 321.2 秒音频，
接口按流式把整段送进播放队列，直播里就是持续杂音。保护策略是
按文本长度给出宽松上限，超过即截断本句，但**不**触发兜底/冷却，
避免整句重播或后续 60s 静音。

这里只用外部可观察行为验收：送出的音频总时长、start/end 事件、
正常短句不被改动。
"""
import types
import unittest
from unittest.mock import patch

import numpy as np

from tts import omnitts
from tts.base_tts import State

FPS = 25
CHUNK = 16000 // (FPS * 2)          # 320 samples = 20ms
SR = 16000


class FakeParent:
    def __init__(self):
        self.frames = []
        self.samples = 0
        self.ended = 0

    def put_audio_frame(self, frame, eventpoint=None):
        ep = dict(eventpoint or {})
        if ep.get("status") == "end":
            self.ended += 1
            return
        self.frames.append(np.asarray(frame, dtype=np.float32))
        self.samples += len(frame)


class FakeResponse:
    status_code = 200
    text = ""

    def __init__(self, chunks):
        self.chunks = list(chunks)
        self.closed = False

    def iter_content(self, chunk_size=None):
        for chunk in self.chunks:
            yield chunk

    def close(self):
        self.closed = True


def _opt():
    return types.SimpleNamespace(
        fps=FPS,
        TTS_SERVER="http://tts.invalid",
        REF_FILE="ref1",
        omni_tts_task_type="Base",
        omni_tts_language="Chinese",
        omni_tts_format="wav",
        omni_tts_src_sr=SR,
        omni_tts_prebuffer_sec=0,      # 走边收边喂，样本即时可数
    )


def _make():
    parent = FakeParent()
    with patch("tts.omnitts.requests.get", return_value=types.SimpleNamespace(
            status_code=200, json=lambda: {"voices": ["ref1"]})):
        tts = omnitts.OmniTTS(_opt(), parent)
    tts.state = State.RUNNING
    return tts, parent


def _feed(tts, samples):
    payload = samples.astype(np.int16).tobytes()
    res = FakeResponse([payload[i:i + 3200] for i in range(0, len(payload), 3200)])
    with patch("tts.omnitts.requests.post", return_value=res):
        tts.txt_to_audio(("一句话。", {}))
    return res


class RunawayGuardTest(unittest.TestCase):
    def test_limit_scales_with_text_and_caps(self):
        self.assertEqual(omnitts.max_utterance_sec("一句话。"), 18.0)   # floor
        # 100 字：3 * (0.4*100 + 1.5) = 124.5 -> 硬上限 120
        self.assertEqual(omnitts.max_utterance_sec("字" * 100), 120.0)
        self.assertLess(omnitts.max_utterance_sec("字" * 20),
                        omnitts.max_utterance_sec("字" * 40))

    def test_runaway_stream_is_truncated(self):
        # 4 字文本理论上限 18s；喂 120s 音频，只能送出约 18s。
        tts, parent = _make()
        limit = omnitts.max_utterance_sec("一句话。")
        total = int(120 * SR)
        samples = (np.arange(total, dtype=np.int64) % 20000).astype(np.int16)
        _feed(tts, samples)
        delivered = parent.samples / SR
        self.assertLessEqual(delivered, limit + CHUNK / SR + 1e-6,
                             "overflow audio must be cut at the limit")
        self.assertGreaterEqual(delivered, limit - 0.5,
                                "should still deliver up to the limit")
        self.assertEqual(parent.ended, 1)
        self.assertFalse(tts._omni_failed, "truncation must not trip the fallback/cooldown")

    def test_normal_short_sentence_untouched(self):
        tts, parent = _make()
        total = int(1.0 * SR)
        samples = (np.arange(total, dtype=np.int64) % 20000).astype(np.int16)
        _feed(tts, samples)
        self.assertEqual(parent.samples, total, "normal speech must play in full")
        self.assertEqual(parent.ended, 1)
        self.assertFalse(tts._omni_failed)


if __name__ == "__main__":
    unittest.main()
