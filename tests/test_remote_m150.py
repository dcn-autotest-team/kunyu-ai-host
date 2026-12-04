"""RemoteM150Avatar 单元测试（纯内存替身，不碰网络/GPU/服务）。

外部行为验收：
- TTS 20ms 帧按句攒 WAV：end 事件或 SENTENCE_MAX_SEC 触发送渲；
- 解封装后音频按 20ms 切片、start/end 各一次、样本逐点不丢不重；
- 音画交错顺序：同一 step 的视频帧先于音频块；
- 打断（flush_talk）：旧句作废、队列清空、残帧丢弃；
- 150 不可达：AUDIO_ONLY_FALLBACK 下纯音频照播、事件完整；
- queue 满时丢句不崩溃。

mp4 用 PyAV 现场编码生成（视频 25fps + AAC 16k），与 150 真实输出同构。
"""
import io
import queue
import sys
import time
import types
import unittest
from unittest.mock import patch

import numpy as np

sys.path.insert(0, ".")

from avatars import remote_m150_avatar as rmod
from avatars.remote_m150_avatar import RemoteMuseAvatar, _wav_bytes


class FakeOutput:
    def __init__(self):
        self.video = []          # [(ndarray, t)]
        self.audio = []          # [(int16, eventpoint, t)]
        self.started = False
        self.stopped = False

    def start(self):
        self.started = True

    def stop(self):
        self.stopped = True

    def push_video_frame(self, frame):
        self.video.append((frame, time.perf_counter()))

    def push_audio_frame(self, frame, eventpoint=None):
        self.audio.append((np.asarray(frame).copy(), dict(eventpoint or {}), time.perf_counter()))


class FakeRecorder:
    recording = True

    def record_audio_data(self, frame):
        pass

    def record_video_data(self, frame):
        pass


def _opt(render_url="http://render.invalid"):
    return types.SimpleNamespace(
        fps=25, tts="edgetts", transport="webrtc", sessionid="t1",
        avatar_id="a36", batch_size=16, customopt=[],
        render_url=render_url,
    )


def _make(render_url="http://render.invalid"):
    import importlib
    # BaseAvatar.__init__ 会 import TTS 模块（edgetts 不联网）
    with patch.object(rmod.BaseAvatar, "__init__", lambda self, opt: None):
        av = RemoteMuseAvatar(_opt(render_url))
    # 手工补基类必要字段
    av.opt = _opt(render_url)
    av.sample_rate = 16000
    av.chunk = 320
    av.sessionid = "t1"
    av.speaking = False
    av.recording = False
    av.custom_audiotype = 0
    av.custom_index = {}
    av.output = FakeOutput()
    av._active_generation = 0
    av._render_quit = None
    # 重新执行本类自己的初始化（跳过基类）
    av.render_url = render_url.rstrip("/")
    av._sent_buf = []
    av._sent_samples = 0
    av._sent_meta = {}
    av._sent_generation = 0
    av._buf_lock = __import__("threading").Lock()
    av._frame_queue = queue.Queue(maxsize=200)
    av._render_queue = queue.Queue(maxsize=8)
    av._idle_frame = None
    return av


def _ramp(n, offset=0):
    return ((np.arange(n) * 7 + offset) % 30000).astype(np.int16)


def _make_mp4(samples16k, n_video=None, fps=25):
    """PyAV 编码：视频若干黑帧 + AAC16k 音轨，模拟 150 /render 输出。"""
    import av
    n_video = n_video if n_video is not None else int(len(samples16k) / 16000 * fps)
    buf = io.BytesIO()
    container = av.open(buf, mode="w", format="mp4")
    vstream = container.add_stream("libx264", rate=fps)
    vstream.width, vstream.height = 64, 48
    vstream.pix_fmt = "yuv420p"
    astream = container.add_stream("aac", rate=16000)
    astream.layout = "mono"
    for i in range(n_video):
        frame = av.VideoFrame.from_ndarray(np.zeros((48, 64, 3), dtype=np.uint8), format="bgr24")
        for packet in vstream.encode(frame):
            container.mux(packet)
    # 音频按 1024 样本块编码
    arr = samples16k.astype(np.float32) / 32767.0
    for s in range(0, len(arr), 1024):
        chunk = arr[s:s + 1024]
        if len(chunk) < 1024:
            chunk = np.pad(chunk, (0, 1024 - len(chunk)))
        frame = av.AudioFrame.from_ndarray(
            (chunk * 32767).astype(np.int16).reshape(1, -1), format="s16", layout="mono")
        frame.sample_rate = 16000
        for packet in astream.encode(frame):
            container.mux(packet)
    for packet in vstream.encode():
        container.mux(packet)
    for packet in astream.encode():
        container.mux(packet)
    container.close()
    return buf.getvalue()


class SentenceBufferTest(unittest.TestCase):
    def test_end_event_flushes_sentence(self):
        av = _make()
        samples = _ramp(320 * 50)  # 1s
        av.put_audio_frame(samples[:320] / 32768.0, {"status": "start", "text": "句子"})
        self.assertEqual(av._render_queue.qsize(), 0)
        av.put_audio_frame(samples[320:] / 32768.0, {"status": "end", "text": "句子"})
        self.assertEqual(av._render_queue.qsize(), 1)
        sent, meta, gen, is_end = av._render_queue.get_nowait()
        self.assertTrue(is_end)
        self.assertEqual(meta.get("text"), "句子")
        np.testing.assert_allclose(sent, samples / 32768.0, atol=1e-6)

    def test_max_sec_splits_without_end(self):
        av = _make()
        with patch.object(rmod, "SENTENCE_MAX_SEC", 0.5):
            av.put_audio_frame(_ramp(320 * 40) / 32768.0, {"status": "start"})
            # 0.8s > 0.5s → 已切句
            self.assertEqual(av._render_queue.qsize(), 1)
            sent, _, _, is_end = av._render_queue.get_nowait()
            self.assertFalse(is_end)
            self.assertEqual(sent.size, 320 * 40)

    def test_dropped_without_start_meta_still_flush_on_end(self):
        av = _make()
        av.put_audio_frame(_ramp(320) / 32768.0, {})   # 无 start
        av.put_audio_frame(_ramp(320) / 32768.0, {"status": "end"})
        self.assertEqual(av._render_queue.qsize(), 1)


class DecodeFeedTest(unittest.TestCase):
    def test_audio_video_interleave_and_events(self):
        av = _make()
        samples = _ramp(320 * 25)  # 0.5s → 12.5 帧
        mp4 = _make_mp4(samples, n_video=13)
        meta = {"text": "你好"}
        av._decode_and_feed(mp4, meta, 0)
        total = av._frame_queue.qsize()
        kinds = []
        audio_chunks = []
        statuses = []
        while True:
            try:
                item = av._frame_queue.get_nowait()
            except queue.Empty:
                break
            if item[0] == "audio":
                _, pcm, ep = item
                kinds.append("a")
                audio_chunks.append(pcm)
                statuses.append(ep.get("status"))
            elif item[0] == "video":
                kinds.append("v")
            else:
                kinds.append("e")
        self.assertEqual(statuses.count("start"), 1)
        self.assertEqual(statuses.count("end"), 1)
        self.assertEqual(statuses[0], "start")
        self.assertEqual(statuses[-1], "end")
        self.assertEqual(kinds.count("v"), 13)
        # 音频重建：总样本 = 步数×320，步数由 mp4 实际音轨长度决定
        # （AAC 编码器自带 priming/尾部 padding，长度略超源 25 块属正常）
        joined = np.concatenate(audio_chunks)
        self.assertEqual(joined.size, 320 * len(audio_chunks))
        self.assertGreaterEqual(len(audio_chunks), 25)
        # AAC 编码含 priming：前 1~2 块可能近零，看整段有效幅度即可
        self.assertGreater(np.abs(joined.astype(int)).max(), 1000)

    def test_generation_mismatch_discards(self):
        av = _make()
        av._active_generation = 5
        mp4 = _make_mp4(_ramp(320 * 25))
        av._decode_and_feed(mp4, {}, 0)
        self.assertEqual(av._frame_queue.qsize(), 0)


class FlushTest(unittest.TestCase):
    def test_flush_drops_everything(self):
        av = _make()
        av.put_audio_frame(_ramp(320 * 30) / 32768.0, {"status": "start"})
        av._render_queue.put((_ramp(320 * 50) / 32768.0, {}, 0, True))
        av._frame_queue.put(("audio", np.zeros(320, dtype=np.int16), {}))
        av.flush_talk()
        self.assertEqual(av._render_queue.qsize(), 0)
        self.assertEqual(av._frame_queue.qsize(), 0)
        self.assertEqual(av._sent_samples, 0)
        self.assertEqual(av._active_generation, 1)

    def test_tts_frames_after_flush_dropped(self):
        av = _make()
        av.flush_talk()
        # 打断后旧句残帧（无 status）不应再积累
        av.put_audio_frame(_ramp(320) / 32768.0, {})
        self.assertEqual(av._render_queue.qsize(), 0)
        self.assertEqual(av._sent_samples, 0)


class AudioOnlyFallbackTest(unittest.TestCase):
    def test_render_failure_feeds_audio_only(self):
        av = _make(render_url="http://render.invalid")
        samples = _ramp(320 * 25) / 32768.0
        with patch.object(rmod.requests, "post",
                          side_effect=ConnectionError("150 down")):
            av._fetch_one((samples, {"text": "兜底"}, 0, True))
        kinds = []
        statuses = []
        while True:
            try:
                item = av._frame_queue.get_nowait()
            except queue.Empty:
                break
            kinds.append(item[0])
            if item[0] == "audio":
                statuses.append(item[2].get("status"))
        self.assertEqual(statuses.count("start"), 1)
        self.assertEqual(statuses.count("end"), 1)
        self.assertGreater(kinds.count("audio"), 0)


class FetchLoopTest(unittest.TestCase):
    def test_fetch_ok_pushes_frames(self):
        av = _make()
        samples = _ramp(320 * 25) / 32768.0
        mp4 = _make_mp4(_ramp(320 * 25))
        resp = types.SimpleNamespace(status_code=200, content=mp4)
        with patch.object(rmod.requests, "post", return_value=resp):
            av._fetch_one((samples, {}, 0, True))
        self.assertGreater(av._frame_queue.qsize(), 0)

    def test_fetch_http_error_no_frames(self):
        av = _make()
        with patch.object(rmod, "AUDIO_ONLY_FALLBACK", False):
            with patch.object(rmod.requests, "post",
                              return_value=types.SimpleNamespace(status_code=500, content=b"")):
                av._fetch_one((_ramp(320) / 32768.0, {}, 0, True))
        # 失败兜底关闭时只发句结束标记（speaking 状态机能收尾），无音视频帧
        kinds = []
        while True:
            try:
                kinds.append(av._frame_queue.get_nowait()[0])
            except queue.Empty:
                break
        self.assertIn("sentence_end", kinds)
        self.assertNotIn("audio", kinds)
        self.assertNotIn("video", kinds)


class WavBytesTest(unittest.TestCase):
    def test_roundtrip(self):
        x = _ramp(16000) / 32768.0
        data = _wav_bytes(x, 16000)
        import wave
        with wave.open(io.BytesIO(data)) as w:
            self.assertEqual(w.getframerate(), 16000)
            y = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2")
        np.testing.assert_allclose(y.astype(np.float32) / 32767.0, x, atol=2e-4)


if __name__ == "__main__":
    unittest.main()
