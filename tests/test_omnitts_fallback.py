"""OmniTTS must not fail silent: 4xx/timeout switches to the kuntai fallback chain."""
import io
import types
import unittest
import wave
from unittest.mock import patch

import numpy as np
import requests

from tts import omnitts
from tts.base_tts import State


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
        # 首声前失败不能先产生孤立 end；后续事件由兜底链负责。
        self.assertEqual(parent.frames, [])

    def test_connection_error_switches_to_fallback(self):
        tts, parent = self._make()
        calls = []
        tts.fallback = types.SimpleNamespace(txt_to_audio=lambda msg: calls.append(msg))
        with patch("tts.omnitts.requests.post", side_effect=ConnectionError("down")):
            tts.txt_to_audio(("你好", {"tts": {"ref_file": "ref1"}}))
        self.assertEqual(len(calls), 1)


def _wav_bytes(samples=12000, sample_rate=24000):
    # 非零波形：全零音频现在按“静音/坏响应”处理（不播、走兜底），
    # 这些用例要验的是真实音频的送达与不重播，不能用零填充当样本。
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sample_rate)
        wave_data = ((np.arange(samples, dtype=np.int32) * 7) % 30000
                     - 15000).astype(np.int16)
        w.writeframes(wave_data.tobytes())
    return buf.getvalue()


class FakeStreamResponse:
    """requests.Response stand-in with a controllable chunk iterator."""

    def __init__(self, status_code=200, chunks=(), exc_after=None):
        self.status_code = status_code
        self.text = "" if status_code == 200 else "bad request"
        self.chunks = list(chunks)
        self.exc_after = exc_after
        self.closed = False

    def iter_content(self, chunk_size=None):
        for chunk in self.chunks:
            yield chunk
        if self.exc_after is not None:
            raise self.exc_after

    def close(self):
        self.closed = True


class OmniStreamRobustnessTest(unittest.TestCase):
    def _make(self):
        parent = FakeParent()
        with patch("tts.omnitts.requests.get", return_value=types.SimpleNamespace(
                status_code=200, json=lambda: {"voices": ["ref1"]})):
            tts = omnitts.OmniTTS(_opt(), parent)
        tts.state = State.RUNNING
        calls = []
        tts.fallback = types.SimpleNamespace(
            flush_talk=lambda: calls.append("flush"),
            txt_to_audio=lambda msg: calls.append(msg),
        )
        return tts, parent, calls

    def test_first_chunk_timeout_is_bounded_and_falls_back(self):
        tts, parent, calls = self._make()
        with patch("tts.omnitts.requests.post",
                   side_effect=requests.exceptions.Timeout("first byte")) as post:
            tts.txt_to_audio(("第一句。", {}))
        # 旧实现 timeout=120：首包可以静默等两分钟；现在必须是秒级上限。
        self.assertEqual(post.call_args.kwargs["timeout"],
                         (omnitts.CONNECT_TIMEOUT, omnitts.READ_TIMEOUT))
        self.assertLessEqual(omnitts.READ_TIMEOUT, 30)
        self.assertEqual(len(calls), 1)
        self.assertEqual(parent.frames, [])

    def test_partial_stream_failure_does_not_replay_whole_sentence(self):
        # 先收到超过 1.5 秒的音频（48000 @24k → 重采样后 32000 @16k > 24000
        # = 1.5s 预缓冲阈值）：无论预缓冲还是旧流式路径都已出声，再模拟断流。
        tts, parent, calls = self._make()
        wav = _wav_bytes(samples=48000)
        res = FakeStreamResponse(chunks=[wav], exc_after=ConnectionError("net drop"))
        with patch("tts.omnitts.requests.post", return_value=res):
            tts.txt_to_audio(("第一句。", {}))
        # 已出声：不能让兜底把整句重播一遍（用户会听到同一句说两遍）。
        self.assertEqual(calls, [])
        statuses = [ep.get("status") for _, ep in parent.frames]
        self.assertEqual(statuses.count("start"), 1)
        self.assertEqual(statuses.count("end"), 1)
        self.assertTrue(res.closed)

    def test_empty_stream_falls_back_instead_of_silence(self):
        tts, parent, calls = self._make()
        res = FakeStreamResponse(chunks=[])
        with patch("tts.omnitts.requests.post", return_value=res):
            tts.txt_to_audio(("你好。", {}))
        self.assertEqual(len(calls), 1)
        self.assertTrue(res.closed)
        # 首声前失败：一个事件都不发，整句交兜底（不能先发孤立 end）。
        self.assertEqual(parent.frames, [])

    def test_header_only_wav_falls_back_instead_of_silence(self):
        tts, parent, calls = self._make()
        res = FakeStreamResponse(chunks=[_wav_bytes()[:44]])
        with patch("tts.omnitts.requests.post", return_value=res):
            tts.txt_to_audio(("你好。", {}))
        self.assertEqual(len(calls), 1)
        self.assertTrue(res.closed)

    def test_response_closed_on_http_error(self):
        tts, parent, calls = self._make()
        res = FakeStreamResponse(status_code=500)
        with patch("tts.omnitts.requests.post", return_value=res):
            tts.txt_to_audio(("你好。", {}))
        self.assertTrue(res.closed)
        self.assertEqual(len(calls), 1)

    def test_flush_talk_reaches_fallback_and_pause_state_is_honoured(self):
        tts, parent, calls = self._make()
        tts.flush_talk()
        self.assertEqual(calls, ["flush"])
        tts._use_fallback(("不该出声。", {}))
        self.assertEqual(tts.fallback.state, State.PAUSE)

    def test_punctuation_only_text_skips_tts_and_fallback(self):
        tts, parent, calls = self._make()
        with patch("tts.omnitts.requests.post") as post:
            tts.txt_to_audio(("……", {}))
        self.assertEqual(post.call_count, 0)
        self.assertEqual(calls, [])
        self.assertEqual(parent.frames, [])

    def test_wav_header_split_across_chunks_is_decoded(self):
        tts, parent, calls = self._make()
        # 48000 @24k → 16k 重采样后 2.0s：任意分包都送出全部样本。
        wav = _wav_bytes(samples=48000)
        # 头被拆在 2/44 字节处：不能被当成裸 PCM 当噪声播出去。
        for split in (2, 3, 44):
            parent.frames.clear()
            chunks = [wav[i:i + split] for i in range(0, len(wav), split)]
            tts.stream_tts(iter(chunks), ("文本。", {}))
            statuses = [ep.get("status") for _, ep in parent.frames]
            self.assertEqual(statuses.count("start"), 1)
            self.assertEqual(statuses.count("end"), 1)
            # 2.0s 音频 ≈100 个 20ms 帧（重采样取整误差允许 ±2）+ end
            self.assertGreaterEqual(len(parent.frames), 97)
            self.assertLessEqual(len(parent.frames), 103)
            self.assertEqual(calls, [])


if __name__ == "__main__":
    unittest.main()
