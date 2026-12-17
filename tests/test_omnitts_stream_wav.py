"""OmniTTS 流式 WAV / 静音判定回归（#571 #572）。

现场故障（2026-12-17 12:41:13 150 `app.log`）：
`WARNING OmniTTS produced silent audio (peak=0.0000)`，同一音色/文本直连
8004 却有真声。复现显示这是**首声前被会议插话打断**的句子被当成“服务端
输出静音”：

1. 流式 WAV 的 `data` 长度是 `0xFFFFFFFF`（未知长度，不能按声明值截断）；
2. `_iter_pcm16k` 解码出的原始块是非零真声（stage-1 peak 0.81）；
3. 但 `state=PAUSE` 让 `stream_tts` 在喂帧前 break，`_omni_peak` 恒为 0；
4. 旧 `txt_to_audio` 把“一帧未送”一律记成“静音”，并置错误状态。

本文件验收：
- 未知长度 WAV 头 / 正常头 / 任意短块都能解出真实样本（峰值与时长匹配）；
- 全零/空载荷一帧都不播，按失败降级（不静默、不把静音当有效音频）；
- 首声前被插话既不算静音故障，也不进入 60s 冷却；
- 浮点 PCM（format 3）按 fmt 解码，不按整数误读。
"""
import logging
import struct
import unittest
from unittest.mock import patch

import numpy as np

from tts import omnitts
from tts import status
from tts.base_tts import State
from tests.test_omnitts_buffer import (
    FakeParent, TimedResponse, _concat, _make, _pcm, _ramp,
)

FPS = 25
CHUNK = 16000 // (FPS * 2)
SRC_SR = 24000


def _wav_bytes(samples, rate=SRC_SR, riff_size=0xFFFFFFFF,
               data_size=0xFFFFFFFF, enc=1, channels=1, bits=16):
    """手工拼流式 WAV：可声明 0xFFFFFFFF 长度、可换 fmt 编码。"""
    if enc == 3 and bits == 32:
        payload = np.asarray(samples, dtype=np.float32).tobytes()
    elif enc == 1 and bits == 16:
        payload = np.asarray(samples, dtype=np.int16).tobytes()
    else:
        raise ValueError("test builder supports int16/float32 only")
    width = bits // 8
    block = width * channels
    header = b"RIFF" + riff_size.to_bytes(4, "little") + b"WAVE"
    header += b"fmt " + (16).to_bytes(4, "little")
    header += struct.pack("<HHIIHH", enc, channels, rate, rate * block,
                          block, bits)
    header += b"data" + data_size.to_bytes(4, "little")
    return header + payload


def _feed(tts, chunks, text="一句话。"):
    res = TimedResponse(list(chunks))
    with patch("tts.omnitts.requests.post", return_value=res), \
            patch.object(omnitts, "RENDER_LEAD_SEC", 0.0):
        tts.txt_to_audio((text, {}))
    return res


def _audible_frames(parent):
    return [f for f, ep in parent.frames if ep.get("status") != "end"]


class StreamedWavTest(unittest.TestCase):
    def setUp(self):
        status.mark_ok()
        self.addCleanup(status.mark_ok)

    def test_unknown_data_size_decodes_real_audio(self):
        # 生产实际响应：RIFF size / data size 都是 0xFFFFFFFF。
        tts, parent, calls = _make(src_sr=SRC_SR)
        samples = _ramp(SRC_SR * 3)
        data = _wav_bytes(samples, rate=SRC_SR)
        chunks = [data[i:i + 16384] for i in range(0, len(data), 16384)]
        with self.assertLogs("utils.logger", level="INFO") as logs:
            _feed(tts, chunks)

        msgs = [r.getMessage() for r in logs.records]
        self.assertIn("OmniTTS: WAV streamed", "\n".join(msgs))
        self.assertNotIn("produced silent audio", "\n".join(msgs))
        self.assertNotIn("produced no playable audio", "\n".join(msgs))
        self.assertEqual(calls, [])
        self.assertEqual(parent.statuses().count("start"), 1)
        self.assertEqual(parent.statuses().count("end"), 1)
        fed = _concat(_audible_frames(parent))
        self.assertAlmostEqual(fed.shape[0] / 16000.0,
                               len(samples) / SRC_SR, delta=0.05)
        self.assertGreater(float(np.max(np.abs(fed))), 0.05)
        self.assertIsNone(status.last_error())

    def test_known_data_size_header_same_result(self):
        tts, parent, calls = _make(src_sr=SRC_SR)
        samples = _ramp(SRC_SR * 2)
        payload = samples.astype(np.int16).tobytes()
        data = _wav_bytes(samples, rate=SRC_SR, riff_size=44 + len(payload),
                          data_size=len(payload))
        _feed(tts, [data[i:i + 777] for i in range(0, len(data), 777)])
        self.assertEqual(calls, [])
        self.assertGreater(float(np.max(np.abs(_concat(_audible_frames(parent))))), 0.05)
        self.assertIsNone(status.last_error())

    def test_short_byte_chunks_keep_samples_exactly(self):
        # 3 字节碎块（含 WAV 头拆分）：16k 直通逐点一致，尾部补零不丢。
        tts, parent, calls = _make(src_sr=16000)
        samples = _ramp(8003)
        data = _wav_bytes(samples, rate=16000)
        _feed(tts, [data[i:i + 3] for i in range(0, len(data), 3)])
        self.assertEqual(calls, [])
        fed = _concat(_audible_frames(parent))
        self.assertEqual(fed.shape[0], int(np.ceil(len(samples) / CHUNK)) * CHUNK)
        np.testing.assert_allclose(fed[:len(samples)],
                                   samples.astype(np.float32) / 32768.0, atol=1e-6)

    def test_float32_wav_decodes_by_fmt_not_int16(self):
        # WAVE format 3（IEEE float）：按 fmt 解，不能按 int16 误读。
        tts, parent, calls = _make(src_sr=SRC_SR)
        n = SRC_SR * 2
        tone = (0.8 * np.sin(np.arange(n) * 2 * np.pi * 220 / SRC_SR))
        data = _wav_bytes(tone, rate=SRC_SR, enc=3, bits=32)
        _feed(tts, [data[i:i + 5000] for i in range(0, len(data), 5000)])
        self.assertEqual(calls, [])
        fed = _concat(_audible_frames(parent))
        self.assertAlmostEqual(fed.shape[0] / 16000.0, n / SRC_SR, delta=0.05)
        self.assertGreater(float(np.max(np.abs(fed))), 0.5)
        self.assertIsNone(status.last_error())

    def test_all_zero_payload_never_played(self):
        # 全零载荷：不能当有效帧播出；按失败走兜底，不静默。
        tts, parent, calls = _make(src_sr=SRC_SR)
        zeros = np.zeros(SRC_SR, dtype=np.int16)
        data = _wav_bytes(zeros, rate=SRC_SR)
        with self.assertLogs("utils.logger", level="INFO") as logs:
            _feed(tts, [data[i:i + 4096] for i in range(0, len(data), 4096)])

        msgs = "\n".join(r.getMessage() for r in logs.records)
        self.assertNotIn("produced silent audio", msgs)
        self.assertIn("produced no playable audio", msgs)
        self.assertEqual(parent.frames, [])       # 无 start、无孤立 end
        self.assertEqual(tts._omni_peak, 0.0)
        self.assertEqual(len(calls), 1)           # 整句交兜底
        self.assertIsNotNone(status.last_error())

    def test_header_only_eof_is_failure_not_silence(self):
        # 只有 WAV 头、没有任何样本：降级，不静默、不发孤立 end。
        tts, parent, calls = _make(src_sr=SRC_SR)
        data = _wav_bytes(np.zeros(0, dtype=np.int16), rate=SRC_SR)
        with self.assertLogs("utils.logger", level="INFO") as logs:
            _feed(tts, [data])

        msgs = "\n".join(r.getMessage() for r in logs.records)
        self.assertNotIn("produced silent audio", msgs)
        self.assertIn("produced no playable audio", msgs)
        self.assertEqual(parent.frames, [])
        self.assertEqual(len(calls), 1)
        self.assertIsNotNone(status.last_error())


class InterruptBeforeSoundTest(unittest.TestCase):
    def setUp(self):
        status.mark_ok()
        self.addCleanup(status.mark_ok)

    def test_interrupt_after_first_chunk_is_not_silence_error(self):
        # 生产路径：首块到达时已 state=PAUSE（用户插话），_synthesize 在
        # yield 前 break -> 一帧未送。不能报“静音”，也不能进入 60s 冷却。
        tts, parent, calls = _make(src_sr=SRC_SR)
        samples = _ramp(SRC_SR * 2)
        data = _wav_bytes(samples, rate=SRC_SR)
        chunks = [data[i:i + 16384] for i in range(0, len(data), 16384)]

        def on_chunk(idx):
            if idx == 0:
                tts.flush_talk()          # 会议插话：state -> PAUSE

        res = TimedResponse(chunks, on_chunk=on_chunk)
        with patch("tts.omnitts.requests.post", return_value=res), \
                patch.object(omnitts, "RENDER_LEAD_SEC", 0.0), \
                self.assertLogs("utils.logger", level="INFO") as logs:
            tts.txt_to_audio(("插话句。", {}))

        msgs = "\n".join(r.getMessage() for r in logs.records)
        self.assertNotIn("produced silent audio", msgs)
        self.assertIn("interrupted before first sound", msgs)
        self.assertEqual(parent.frames, [])
        self.assertEqual(calls, ["flush"])     # 打断传到兜底链，但不补播整句
        self.assertIsNone(status.last_error())
        self.assertEqual(tts._omni_down_until, 0.0)
        self.assertTrue(res.closed)

    def test_interrupt_before_first_byte_is_not_failure(self):
        # 首字节前就被打断：零字节不是服务故障，不冷却。
        tts, parent, calls = _make()
        tts.state = State.PAUSE
        res = TimedResponse([])
        with patch("tts.omnitts.requests.post", return_value=res), \
                patch.object(omnitts, "RENDER_LEAD_SEC", 0.0):
            tts.txt_to_audio(("未出字节。", {}))

        self.assertEqual(parent.frames, [])
        self.assertEqual(calls, [])
        self.assertFalse(tts._omni_failed)
        self.assertEqual(tts._omni_down_until, 0.0)
        self.assertIsNone(status.last_error())
        self.assertTrue(res.closed)


if __name__ == "__main__":
    unittest.main()
