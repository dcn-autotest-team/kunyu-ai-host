"""OmniTTS 预缓冲出声的外部行为测试（配合 Pi 的 TTS 卡顿修复）。

只按可观察的外部行为验收，不绑定实现的内部结构：
- 配置 omni_tts_prebuffer_sec=1.5：攒够 1.5s 音频前一帧不送；
  达到阈值即按到达顺序送帧，之后继续边收边喂；
- 音频不足阈值（短句）：流正常结束后一次性送出，样本不丢；
- 预缓冲禁用（配置 0）：回到原“边收边喂”流式；
- 任意分包下样本不丢、不重、不乱序，start/end 各一次，尾部样本送出；
- 缓冲期间被打断不出声；首声前失败整句走兜底且不先发孤立 end；
  已出声后失败不重播且 end 恰一次；
- 请求体 codec 分片参数按配置透传：配置 8 时请求体含 8，默认/0 时不传。

全部用内存合成的假响应（波形、延迟、分包、错误）模拟网络到达轨迹
（按现场 150 Qwen3-TTS 流式约 0.4 倍实时、每块 160ms 音频的节奏压缩到
测试尺度），不连真实 TTS/网络/GPU，不含敏感数据。阈值换算（1.5s 对应
多少字节）只在测试侧计算，不依赖实现内部常数。
"""
import io
import threading
import time
import types
import unittest
import wave
from unittest.mock import patch

import numpy as np

from tts import omnitts
from tts.base_tts import State


FPS = 25
CHUNK = 16000 // (FPS * 2)          # 320 samples = 20ms
PREBUFFER_SEC = 1.5                 # 修复约定的预缓冲阈值
SRC_BLOCK_24K = 3840                # 现场每网络块 160ms @24k


# ── 测试台替身 ────────────────────────────────────────────────


class FakeParent:
    """avatar 替身：记录每个送出的 20ms 帧及其事件和送出时刻。"""

    def __init__(self):
        self.frames = []            # [(float32 样本, 事件 dict), ...]
        self.feed_times = []
        self._lock = threading.Lock()

    def put_audio_frame(self, frame, eventpoint=None):
        with self._lock:
            self.frames.append((np.asarray(frame, dtype=np.float32), dict(eventpoint or {})))
            self.feed_times.append(time.perf_counter())

    def audio_frames(self):
        return [f for f, ep in self.frames if ep.get("status") != "end"]

    def statuses(self):
        return [ep.get("status") for _, ep in self.frames]


class TimedResponse:
    """requests.Response 替身：控制分块、到达延迟与中途错误。"""

    def __init__(self, chunks, delay=0.0, exc_after=None, on_chunk=None):
        self.status_code = 200
        self.text = ""
        self.chunks = list(chunks)
        self.delay = delay
        self.exc_after = exc_after
        self.on_chunk = on_chunk
        self.done_at = None        # 网络流耗尽的时刻
        self.closed = False

    def iter_content(self, chunk_size=None):
        for idx, chunk in enumerate(self.chunks):
            if self.delay:
                time.sleep(self.delay)
            if self.on_chunk is not None:
                self.on_chunk(idx)
            yield chunk
        self.done_at = time.perf_counter()
        if self.exc_after is not None:
            raise self.exc_after

    def close(self):
        self.closed = True


def _opt(src_sr=16000, prebuffer_sec=None, codec_chunk_frames=None):
    ns = types.SimpleNamespace(
        fps=FPS,
        TTS_SERVER="http://tts.invalid",
        REF_FILE="ref1",
        omni_tts_task_type="Base",
        omni_tts_language="Chinese",
        omni_tts_format="wav",
        omni_tts_src_sr=src_sr,
    )
    if prebuffer_sec is not None:
        ns.omni_tts_prebuffer_sec = prebuffer_sec
    if codec_chunk_frames is not None:
        ns.omni_tts_initial_codec_chunk_frames = codec_chunk_frames
    return ns


def _make(src_sr=16000, prebuffer_sec=PREBUFFER_SEC, codec_chunk_frames=None):
    """默认按修复约定开 1.5s 预缓冲；显式传 0 模拟禁用。"""
    parent = FakeParent()
    with patch("tts.omnitts.requests.get", return_value=types.SimpleNamespace(
            status_code=200, json=lambda: {"voices": ["ref1"]})):
        tts = omnitts.OmniTTS(
            _opt(src_sr, prebuffer_sec, codec_chunk_frames), parent)
    tts.state = State.RUNNING
    calls = []

    class DummyFallback:
        state = State.RUNNING

        def flush_talk(self):
            calls.append("flush")

        def txt_to_audio(self, msg):
            calls.append(msg)

    tts.fallback = DummyFallback()
    return tts, parent, calls


def _ramp(n, offset=0):
    """可区分的 int16 波形（样本级可验证不丢/不重/不乱序）。"""
    return ((np.arange(n, dtype=np.int32) * 7 + offset) % 30000).astype(np.int16)


def _float(samples_int16) -> np.ndarray:
    return samples_int16.astype(np.float32) / 32768.0


def _concat(frames) -> np.ndarray:
    return np.concatenate([f for f in frames]) if frames else np.zeros(0, dtype=np.float32)


def _pcm(samples: np.ndarray) -> bytes:
    return samples.astype(np.int16).tobytes()


def _wav(samples: np.ndarray, sample_rate: int) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sample_rate)
        w.writeframes(samples.astype(np.int16).tobytes())
    return buf.getvalue()


def _feed(tts, samples, text="一句话。", src_sr=16000, delay=0.0,
          split=733, on_chunk=None, wav=False):
    """把合成音频按指定分块/延迟送进替身响应，跑一遍 txt_to_audio。

    这里验收的是基础预缓冲阈值（omni_tts_prebuffer_sec）契约。生产 .env 会
    设 OMNI_TTS_RENDER_LEAD_SEC=0.8（额外渲染前瞻），gate 会加载 .env，若
    不钉住它，本文件的阈值断言就会随部署环境漂移。
    """
    payload = _wav(samples, src_sr) if wav else _pcm(samples)
    chunks = [payload[i:i + split] for i in range(0, len(payload), split)]
    res = TimedResponse(chunks, delay=delay, on_chunk=on_chunk)
    with patch("tts.omnitts.requests.post", return_value=res), \
            patch.object(omnitts, "RENDER_LEAD_SEC", 0.0):
        tts.txt_to_audio((text, {}))
    return res


# ── 预缓冲阶段行为 ───────────────────────────────────────────


class PrebufferStageTest(unittest.TestCase):
    # 这些用例断言的是“攒够阈值才出声”这一样本级契约。替身按需给块
    # （delay=0，消费线程拉一块才产一块），on_chunk(idx) 即“已处理 idx 块”，
    # 因此断言的块数与机器负载无关；若加块间 sleep，慢负载下消费线程会落后
    # 于网络替身，observed[12] 会假失败（2026-12-08 gate 复现）。
    def test_no_frame_fed_before_prebuffer_threshold(self):
        # 每块 160ms @24k。攒够 1.5s 前一帧不送；跨过阈值后必须已经开始送帧。
        tts, parent, calls = _make(src_sr=24000)
        samples = _ramp(SRC_BLOCK_24K * 20)          # 3.2s @24k
        observed = {}

        def on_chunk(idx):
            # idx 从 0 计：此刻消费线程已处理完 idx 块。
            observed[idx] = len(parent.frames)

        res = _feed(tts, samples, src_sr=24000, split=SRC_BLOCK_24K * 2,
                    delay=0.0, on_chunk=on_chunk)

        self.assertIsNotNone(res.done_at)
        self.assertEqual(calls, [])
        # 已交付 8 块 ≈ 1.28s（< 1.5s）时：一个事件都没有。
        self.assertEqual(observed[7], 0)
        # 已交付 9 块 ≈ 1.44s（< 1.5s）时仍为空：不能提前出声。
        self.assertEqual(observed[8], 0)
        # 已交付 13 块 ≈ 2.08s（> 1.5s）时已经在送：达到阈值即送帧。
        self.assertGreater(observed[12], 0)
        # 正常收尾：start/end 各一次且有序。
        statuses = parent.statuses()
        self.assertEqual(statuses.count("start"), 1)
        self.assertEqual(statuses.count("end"), 1)
        self.assertEqual(statuses[0], "start")
        self.assertEqual(statuses[-1], "end")

    def test_frames_flow_after_threshold_and_streaming_continues(self):
        # 3.0s 音频：过阈值后开始按序送帧，且边收边喂（不是攒整句）。
        tts, parent, calls = _make()
        samples = _ramp(48000)
        res = _feed(tts, samples, delay=0.0, split=4000)

        self.assertIsNotNone(res.done_at)
        self.assertEqual(calls, [])
        statuses = parent.statuses()
        self.assertEqual(statuses.count("start"), 1)
        self.assertEqual(statuses.count("end"), 1)
        self.assertEqual(statuses[0], "start")
        self.assertEqual(statuses[-1], "end")
        # “继续流式”：首帧在流耗尽前就送出（不是攒整句）。
        self.assertLess(parent.feed_times[0], res.done_at)
        # 已送样本覆盖阈值本身：至少 1.5s 音频已经出队。
        self.assertGreaterEqual(
            sum(f.shape[0] for f in parent.audio_frames()) / 16000.0,
            PREBUFFER_SEC - 0.2,
        )
        # 样本逐点一致：不丢、不重、不乱序。
        fed = _concat(parent.audio_frames())
        np.testing.assert_allclose(fed, _float(samples), atol=1e-6)

    def test_short_sentence_below_threshold_fed_after_normal_end(self):
        # 0.6s 音频（短句）不足 1.5s：正常结束后一次性送出，不丢样本。
        tts, parent, calls = _make()
        samples = _ramp(9600)
        res = _feed(tts, samples, delay=0.0)

        self.assertIsNotNone(res.done_at)
        self.assertEqual(calls, [])
        self.assertEqual(parent.statuses().count("start"), 1)
        self.assertEqual(parent.statuses().count("end"), 1)
        # 短句在流正常结束后才送出首帧。
        self.assertGreaterEqual(parent.feed_times[0], res.done_at)
        fed = _concat(parent.audio_frames())
        np.testing.assert_allclose(fed, _float(samples), atol=1e-6)
        # 尾部不足 20ms 的样本补零送出（总帧数为整数向上取整）。
        self.assertEqual(fed.shape[0], int(np.ceil(len(samples) / CHUNK)) * CHUNK)


class PrebufferDisabledTest(unittest.TestCase):
    def test_disabled_prebuffer_restores_streaming(self):
        # 预缓冲禁用（配置 0）：不足阈值的音频也照旧边收边喂。
        tts, parent, calls = _make(prebuffer_sec=0)
        samples = _ramp(9600)                         # 0.6s < 1.5s
        res = _feed(tts, samples, delay=0.03)

        self.assertIsNotNone(res.done_at)
        self.assertEqual(calls, [])
        statuses = parent.statuses()
        self.assertEqual(statuses.count("start"), 1)
        self.assertEqual(statuses.count("end"), 1)
        # 旧流式：首帧远早于流耗尽（对照短句“结束后才送”）。
        self.assertLess(parent.feed_times[0], res.done_at)
        fed = _concat(parent.audio_frames())
        np.testing.assert_allclose(fed, _float(samples), atol=1e-6)


class SampleIntegrityTest(unittest.TestCase):
    def test_arbitrary_packetization_24k_keeps_events_and_tail(self):
        # 3.0s @24k、WAV 与裸 PCM 两种封装、多种分块边界：
        # 时长不变、每帧有能量、start/end 各一次、事件有序。
        for wav in (False, True):
            for split in (777, SRC_BLOCK_24K * 2):
                with self.subTest(wav=wav, split=split):
                    tts, parent, calls = _make(src_sr=24000)
                    samples = _ramp(72000)            # 3.0s @24k
                    _feed(tts, samples, src_sr=24000, split=split, wav=wav)
                    self.assertEqual(calls, [])
                    statuses = parent.statuses()
                    self.assertEqual(statuses.count("start"), 1)
                    self.assertEqual(statuses.count("end"), 1)
                    self.assertEqual(statuses[0], "start")
                    self.assertEqual(statuses[-1], "end")
                    # 24k→16k 重采样整体不改变时长（±50ms 取整容差）。
                    fed = _concat(parent.audio_frames())
                    self.assertAlmostEqual(
                        fed.shape[0] / 16000.0,
                        len(samples) / 24000.0,
                        delta=0.05,
                    )
                    frames = parent.audio_frames()
                    for i in (0, len(frames) // 2, len(frames) - 1):
                        self.assertGreater(np.abs(frames[i]).max(), 0.0)

    def test_packetization_exactness_16k_passthrough(self):
        # 16k 直通（无重采样取整）：逐点严格一致，尾部样本补零不丢。
        for split in (1, 3, 320, 641, 5000):
            with self.subTest(split=split):
                tts, parent, calls = _make()
                samples = _ramp(8003)                 # 0.5s + 3 样本尾部
                _feed(tts, samples, split=split)
                self.assertEqual(calls, [])
                statuses = parent.statuses()
                self.assertEqual(statuses.count("start"), 1)
                self.assertEqual(statuses.count("end"), 1)
                fed = _concat(parent.audio_frames())
                self.assertEqual(fed.shape[0], int(np.ceil(len(samples) / CHUNK)) * CHUNK)
                np.testing.assert_allclose(fed[:len(samples)], _float(samples), atol=1e-6)
                np.testing.assert_allclose(
                    fed[len(samples):],
                    np.zeros(fed.shape[0] - len(samples), dtype=np.float32),
                )


class InterruptTest(unittest.TestCase):
    def test_interrupt_during_buffering_sends_no_audio(self):
        # 供应 < 阈值期间被用户打断：不出声（无 start、无音频帧），
        # 未播缓冲被丢弃，远端流被关闭。
        tts, parent, calls = _make()

        def on_chunk(idx):
            if idx == 3:                      # 只交付了 4 块（≈0.19s）时打断
                tts.flush_talk()

        samples = _ramp(48000)                # 意图供应 3.0s
        res = _feed(tts, samples, delay=0.02, on_chunk=on_chunk)

        self.assertTrue(res.closed)
        self.assertNotIn("start", parent.statuses())
        self.assertEqual(parent.audio_frames(), [])
        self.assertEqual(calls, ["flush"])

    def test_interrupt_after_first_sound_does_not_replay(self):
        # 已出声后打断：不重播（兜底不接手整句），事件以 end 收尾恰一次。
        tts, parent, calls = _make()
        samples = _ramp(80000)                # 5.0s

        def on_chunk(idx):
            if idx == 6:                      # 已过阈值并播了一段时间
                tts.state = State.PAUSE

        res = _feed(tts, samples, delay=0.01, split=16000, on_chunk=on_chunk)
        self.assertTrue(res.closed)
        self.assertEqual(calls, [])
        statuses = parent.statuses()
        self.assertEqual(statuses.count("start"), 1)
        self.assertEqual(statuses.count("end"), 1)
        # 打断后不再继续塞帧：送出的音频远少于全部 5.0s。
        fed_sec = sum(f.shape[0] for f in parent.audio_frames()) / 16000.0
        self.assertLess(fed_sec, 4.5)


class FailureTest(unittest.TestCase):
    def test_failure_before_first_sound_falls_back_whole_sentence(self):
        # 攒到 < 阈值就断流：一帧未送，整句走兜底，且不先发孤立 end。
        tts, parent, calls = _make()
        samples = _ramp(20000)                # 1.25s < 1.5s
        res = TimedResponse([_pcm(samples)],
                            exc_after=ConnectionError("early drop"))
        with patch("tts.omnitts.requests.post", return_value=res):
            tts.txt_to_audio(("断流句。", {}))

        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0], ("断流句。", {}))
        # 没有任何事件帧：不能只发 start，也不能先发孤立 end。
        self.assertEqual(parent.frames, [])
        self.assertTrue(res.closed)

    def test_failure_after_first_sound_no_replay_single_end(self):
        # 过阈值已出声、剩余部分断流：不整句重播（兜底不接手），end 恰一次。
        tts, parent, calls = _make()
        samples = _ramp(48000)                # 3.0s
        chunks = [_pcm(samples[i:i + 12000]) for i in range(0, 48000, 12000)]
        res = TimedResponse(chunks, exc_after=ConnectionError("late drop"))
        with patch("tts.omnitts.requests.post", return_value=res):
            tts.txt_to_audio(("晚断句。", {}))

        self.assertEqual(calls, [])
        statuses = parent.statuses()
        self.assertEqual(statuses.count("start"), 1)
        self.assertEqual(statuses.count("end"), 1)
        # “部分失败”前提：确实已经出声。
        self.assertGreater(len(parent.audio_frames()), 0)
        self.assertTrue(res.closed)


class CodecChunkFramesTest(unittest.TestCase):
    def _post_body(self, codec_chunk_frames):
        tts, parent, calls = _make(codec_chunk_frames=codec_chunk_frames)
        res = TimedResponse([_pcm(_ramp(8000))])
        with patch("tts.omnitts.requests.post", return_value=res) as post:
            tts.txt_to_audio(("配置句。", {}))
        return post.call_args.kwargs["json"]

    def test_request_body_contains_initial_codec_chunk_frames_when_set(self):
        # 配置 8：请求体必须带 initial_codec_chunk_frames=8。
        body = self._post_body(8)
        self.assertEqual(body.get("initial_codec_chunk_frames"), 8)

    def test_request_body_omits_initial_codec_chunk_frames_by_default(self):
        # 默认（未配置=0）：请求体不传该键（不能发 0 干扰服务端默认）。
        body = self._post_body(None)
        self.assertNotIn("initial_codec_chunk_frames", body)

    def test_request_body_omits_initial_codec_chunk_frames_when_zero(self):
        # 显式配置 0：同样不传。
        body = self._post_body(0)
        self.assertNotIn("initial_codec_chunk_frames", body)


class ServerTokenCapBodyTest(unittest.TestCase):
    """限长必须在请求体里下发（服务端 token 层直接停）。"""

    def _post_body(self):
        tts, parent, calls = _make()
        res = TimedResponse([_pcm(_ramp(8000))])
        with patch("tts.omnitts.requests.post", return_value=res) as post:
            tts.txt_to_audio(("配置句。", {}))
        return post.call_args.kwargs["json"]

    def test_body_contains_max_new_tokens(self):
        body = self._post_body()
        cap = body.get("max_new_tokens")
        self.assertIsInstance(cap, int)
        self.assertGreaterEqual(cap, 24)
        self.assertEqual(cap, omnitts.server_token_cap("配置句。"))

    def test_body_omits_cap_when_disabled(self):
        # OMNI_TTS_MAX_NEW_TOKENS=-1 时退回旧行为（A/B 对照）。
        with patch.object(omnitts, "TOKEN_CAP_OVERRIDE", -1):
            body = self._post_body()
        self.assertNotIn("max_new_tokens", body)


class AdaptivePrebufferTest(unittest.TestCase):
    """慢供给时 target 要覆盖实测缺口，而不是被首块高估的速率骗过。"""

    def test_fast_supply_keeps_base(self):
        self.assertAlmostEqual(
            omnitts.adaptive_prebuffer_target(2.72, 1.2, 4.0, 20.0), 2.72)

    def test_slow_supply_reserves_measured_deficit(self):
        # 0.59x 时实际可能掉到 0.45x；13.5s 句子的剩余 7.6s 需要约 4.2s。
        target = omnitts.adaptive_prebuffer_target(2.72, 0.59, 5.92, 13.5)
        self.assertGreaterEqual(target, 4.5)

    def test_cap_bounds_first_sound(self):
        target = omnitts.adaptive_prebuffer_target(2.72, 0.4, 2.0, 60.0)
        self.assertAlmostEqual(target, omnitts.ADAPTIVE_PREBUFFER_MAX_SEC)


if __name__ == "__main__":
    unittest.main()
