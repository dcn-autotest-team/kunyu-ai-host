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
import asyncio
import io
import queue
import sys
import threading
import time
import types
import unittest
from unittest.mock import patch

import numpy as np

sys.path.insert(0, ".")

from avatars import remote_m150_avatar as rmod
from avatars.remote_m150_avatar import RemoteMuseAvatar, _wav_bytes

# 全量 discover 的顺序污染：更早的 tests.test_fixed_cache_prebuild 会
# import avatars.fixed_cache_build，后者在 import 时 load_dotenv()，把 150
# 生产 .env 写进 os.environ（REMOTE_RENDER_AUDIO_FIRST=1、首片 1.28s、
# KUNYU_RENDER_FPS=30、HOST_FIXED_CACHE=1…）。之后再 import 本模块（或本模块
# 已被前序模块以生产环境导入）时，AUDIO_FIRST / 分片 / fps 常量都会变成生产
# 值，而本模块断言的是“未配置 .env”的默认通路（事件走 _frame_queue、首片
# 1.6s、25fps）。这里显式钉住这些常量，避免测试结果随 .env 和套件顺序变化。
_LEGACY_DEFAULTS = {
    "AUDIO_ONLY_FALLBACK": True,
    "AUDIO_FIRST": False,
    "AUDIO_FIRST_LOOKAHEAD": 0.25,
    "AUDIO_FIRST_VIDEO": "drop",
    "AUDIO_FIRST_MAX_CHUNK": 2.4,
    "AUDIO_FIRST_STARTUP_RESERVE": 0.0,
    "AUDIO_FIRST_STARTUP_RESERVE_LONG": 0.65,
    "AUDIO_FIRST_DECODE_LEAD": 0.2,
    "AUDIO_FIRST_LONG_DECODE_LEAD": 1.0,
    "AUDIO_FIRST_LONG_MIN_CHARS": 60,
    "SENTENCE_MAX_SEC": 12.0,
    "FIRST_CHUNK_SEC": 2.1,
    "FIRST_CHUNK_MIN_SEC": 1.6,
    "CHUNK_SEC": 1.6,
    "CHUNK_MIN_SEC": 1.2,
    "PREFETCH_ENABLED": True,
    "CONTEXT_MS": 0.0,
    "RENDER_FPS": 25,
    "SOURCE_FPS": 25,
    "HOLD_FRAME": True,
    "FIXED_CACHE_ENABLED": False,
    "FIXED_CACHE_KINDS": ("opening", "closing"),
}
for _name, _value in _LEGACY_DEFAULTS.items():
    setattr(rmod, _name, _value)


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
    av.msgqueues = []
    av.recording = False
    av.custom_audiotype = 0
    av.custom_index = {}
    av.custom_img_cycle = {}
    av.custom_audio_cycle = {}
    av.custom_audio_index = {}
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
            self.assertLessEqual(sent.size, 0.5 * av.sample_rate)
            joined = np.concatenate([sent, *av._sent_buf])
            np.testing.assert_allclose(joined, _ramp(320 * 40) / 32768.0, atol=1e-6)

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
                _, pcm, ep, _ = item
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


class LipSyncTimingTest(unittest.TestCase):
    def test_whole_utterance_visits_all_video_frames_in_their_pcm_slots(self):
        for fps in (25, 30):
            with self.subTest(fps=fps), patch.object(rmod, "RENDER_FPS", fps):
                avatar = _make()
                samples = _ramp(16000).astype(np.float32) / 32768.0
                self.assertTrue(avatar._feed_frames(samples, {}, 0, True, True, list(range(fps))))
                audio = []
                pictures = []
                statuses = []
                while not avatar._frame_queue.empty():
                    kind, data, event, _ = avatar._frame_queue.get_nowait()
                    if kind == "audio":
                        audio.append(data)
                        if event.get("status"):
                            statuses.append(event["status"])
                    elif kind == "video":
                        pictures.append((data, len(audio)))
                self.assertEqual(pictures, [(n, n * 50 // fps) for n in range(fps)])
                self.assertEqual(statuses, ["start", "end"])
                np.testing.assert_array_equal(np.concatenate(audio), (samples * 32767).astype(np.int16))

    def test_short_tail_does_not_play_render_only_zero_padding(self):
        avatar = _make()
        samples = np.zeros(320, np.float32)  # 20 ms; render needs 200 ms
        rendered = _make_mp4(np.zeros(3200, np.int16), n_video=6, fps=30)
        response = {"mp4": rendered}
        with patch.object(rmod, "AUDIO_FIRST", True), patch.object(rmod, "RENDER_FPS", 30):
            avatar._af_sentence_audio_first = True
            avatar._af_fetch_steps = 50
            avatar._fetch_one((samples, {"_remote_m150_start": False}, 0, True),
                              claim_result=response)
            event = threading.Event()
            avatar._render_quit = event
            avatar._af_t0 = time.perf_counter() + 1  # never drop a frame for lateness
            feed = avatar._af_feed_video

            def feed_once(*args, **kwargs):
                try:
                    return feed(*args, **kwargs)
                finally:
                    event.set()

            with patch.object(avatar, "_af_feed_video", side_effect=feed_once):
                avatar._af_video_loop()
        self.assertEqual(avatar._video_queue.qsize(), 1)
        due = avatar._video_queue.get_nowait()[2]
        self.assertAlmostEqual(due, avatar._af_t0 + 1.0)

    def test_idle_frame_does_not_arm_speech_resync(self):
        avatar = _make()
        stop = threading.Event()
        with patch.object(avatar, "_stall_frame", return_value=np.zeros((1, 1, 3), np.uint8)), \
                patch.object(avatar.output, "push_video_frame", side_effect=lambda frame: stop.set()):
            avatar._render_audio_first_loop(stop)
        self.assertFalse(avatar._af_video_started)

    def test_trace_id_is_not_required_for_post_start_video_lookahead(self):
        avatar = _make()
        frame = np.zeros((1, 1, 3), np.uint8)
        avatar._af_trace_id = None
        avatar.width = avatar.height = 1
        avatar._af_pending_video = (frame, 0, 100.0)
        with patch.object(rmod.time, "perf_counter", return_value=100.0), \
                patch.object(rmod, "VIDEO_QUEUE_LEAD", 0.066):
            self.assertTrue(avatar._af_push_due_video(threading.Event()))
            avatar._af_pending_video = (frame, 0, 100.04)
            self.assertTrue(avatar._af_push_due_video(threading.Event()))
        self.assertEqual(len(avatar.output.video), 2)


    def test_late_previous_sentence_cannot_occupy_new_sentence_video_slots(self):
        """Hold the decoder across two real pacer epochs in one interrupt generation."""
        avatar = _make()
        avatar.width = avatar.height = 1
        avatar._render_quit = stop = threading.Event()
        b_started = threading.Event()
        output_push = avatar.output.push_audio_frame
        onsets = {}

        def push(pcm, event):
            if event.get("status") == "start":
                onsets[event["text"]] = avatar._af_t0
                if event["text"] == "B":
                    b_started.set()
            return output_push(pcm, event)

        pcm = np.zeros(3200, np.int16)
        mp4 = _make_mp4(pcm, n_video=6, fps=30)
        def enqueue(text, start, end):
            avatar._fetch_one((pcm.astype(np.float32), {
                "text": text, "_remote_m150_start": start,
            }, 0, end), claim_result={"mp4": mp4})

        with patch.object(rmod, "AUDIO_FIRST", True), patch.object(rmod, "RENDER_FPS", 30), \
                patch.object(rmod, "AUDIO_FIRST_LOOKAHEAD", 0), \
                patch.object(rmod, "AUDIO_FIRST_DECODE_LEAD", 0), \
                patch.object(rmod, "AUDIO_FIRST_STARTUP_RESERVE", 0), \
                patch.object(rmod, "AUDIO_FIRST_VIDEO", "delay"), \
                patch.object(avatar.output, "push_audio_frame", side_effect=push):
            enqueue("A", True, False)
            enqueue("A", False, True)
            enqueue("B", True, True)
            t = threading.Thread(target=avatar._af_pacer_loop, daemon=True)
            t.start()
            try:
                a1, a2, b1 = (avatar._af_video_sources.get_nowait() for _ in range(3))
                self.assertTrue(a1[3].wait(1))
                self.assertTrue(avatar._af_feed_video(*a1))
                self.assertEqual(avatar._video_queue.qsize(), 6)
                self.assertTrue(b_started.wait(2), "new audio sentence did not start")
                self.assertGreater(onsets["B"] - onsets["A"], .3)
                # A's first-chunk raw frames were queued on time, but their
                # output worker was stalled. They must not be sent after B.
                for _ in range(6):
                    avatar._af_push_due_video(stop)
                with self.subTest(stage="already queued"):
                    self.assertEqual(len(avatar.output.video), 0, "stale A pictures over B's voice")
                # Its delayed continuation must not be dated on B's t0 + .2s.
                self.assertTrue(avatar._af_feed_video(*a2))
                with self.subTest(stage="decoded late"):
                    self.assertEqual(avatar._video_queue.qsize(), 0, "A continuation uses B's clock")
                while not avatar._video_queue.empty():
                    avatar._video_queue.get_nowait()
                self.assertTrue(avatar._af_feed_video(*b1))
                self.assertEqual(avatar._video_queue.qsize(), 6)
                self.assertAlmostEqual(avatar._video_queue.get_nowait()[2], onsets["B"])
            finally:
                stop.set()
                t.join(1)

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


class IdleActionTest(unittest.TestCase):
    """空闲动作帧：只在非讲话时循环，动作选择跨 flush 保留。"""

    def _avatar(self):
        av = _make()
        av.custom_img_cycle = {
            2: [
                np.full((2, 2, 3), 10, dtype=np.uint8),
                np.full((2, 2, 3), 20, dtype=np.uint8),
                np.full((2, 2, 3), 30, dtype=np.uint8),
            ]
        }
        av.custom_index = {2: 0}
        return av

    def test_set_custom_state_allows_image_only_and_reset(self):
        av = self._avatar()
        av.set_custom_state(2)
        self.assertEqual(av.custom_audiotype, 2)
        self.assertEqual(av.custom_index[2], 0)
        av.custom_index[2] = 5
        av.set_custom_state(0)
        self.assertEqual(av.custom_audiotype, 0)
        av.set_custom_state(9)  # 未配置的编号不生效
        self.assertEqual(av.custom_audiotype, 0)

    def test_stall_frame_cycles_action_only_when_idle(self):
        av = self._avatar()
        av.set_custom_state(2)
        av.speaking = False

        self.assertIs(av._stall_frame(advance=True), av.custom_img_cycle[2][0])
        self.assertIs(av._stall_frame(advance=True), av.custom_img_cycle[2][1])
        self.assertIs(av._stall_frame(advance=True), av.custom_img_cycle[2][2])
        # 3 帧镜像回放：index=3 -> 2，index=4 -> 1
        self.assertIs(av._stall_frame(advance=True), av.custom_img_cycle[2][2])
        self.assertIs(av._stall_frame(advance=True), av.custom_img_cycle[2][1])

        av.speaking = True
        hold = np.full((2, 2, 3), 99, dtype=np.uint8)
        av._last_video_frame = hold
        if rmod.HOLD_FRAME:
            self.assertIs(av._stall_frame(advance=True), hold)

    def test_flush_talk_keeps_idle_action_selection(self):
        av = self._avatar()
        av.set_custom_state(2)
        av.flush_talk()
        self.assertEqual(av.custom_audiotype, 2)
        self.assertEqual(av.custom_index[2], 0)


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


class AudioOnlyVideoContinuityTest(unittest.TestCase):
    """Audio-only cache/fallback keeps feeding PCM; the video track must not starve.

    A 10s silent video track trips the stage watchdog into rebuilding the
    receiver (standby cover -> raw avatar -> Xiaotai canvas). Keep hold/idle
    frames flowing on the same cadence while audio items fill _frame_queue.
    """

    def _run_loop(self, loop_name):
        av = _make()
        av._idle_frame = np.full((4, 4, 3), 7, dtype=np.uint8)
        stop = threading.Event()
        av._render_quit = stop
        chunks = 50  # 1.0s of 20ms PCM
        with av._buf_lock:
            seq = av._reserve_turn_locked()
            av._turns[seq].has_pcm = True
        meta = {"text": "长台词", "_display_text": "长台词", "kind": "advance",
                "_remote_speech_id": seq}
        pcm = np.full(320, 8000, dtype=np.int16)
        start = time.perf_counter()

        def feed():
            for i in range(chunks):
                ep = dict(meta)
                if i == 0:
                    ep["status"] = "start"
                elif i == chunks - 1:
                    ep["status"] = "end"
                av._queue_put(av._frame_queue, ("audio", pcm, ep, 0), 0)
            av._queue_put(av._frame_queue, ("sentence_end", None, None, 0), 0)

        feeder = threading.Thread(target=feed, daemon=True)
        loop = threading.Thread(target=getattr(av, loop_name), args=(stop,), daemon=True)
        feeder.start()
        loop.start()
        deadline = time.perf_counter() + 4.0
        while time.perf_counter() < deadline:
            if any(ep.get("status") == "end" for _, ep, _ in av.output.audio):
                break
            time.sleep(0.02)
        stop.set()
        loop.join(2)
        feeder.join(1)
        self.assertFalse(loop.is_alive(), f"{loop_name} did not stop")
        frames = [at for _, at in av.output.video]
        self.assertGreaterEqual(len(frames), 15, f"{loop_name}: video starved")
        gaps = [b - a for a, b in zip([start] + frames, frames)]
        self.assertLess(max(gaps), 0.35, f"{loop_name}: long picture gap {max(gaps):.3f}s")
        statuses = [ep.get("status") for _, ep, _ in av.output.audio if ep.get("status")]
        self.assertEqual(statuses, ["start", "end"])
        self.assertGreaterEqual(len(av.output.audio), 45)

    def test_audio_first_loop_keeps_video_alive_during_audio_only_line(self):
        self._run_loop("_render_audio_first_loop")

    def test_legacy_loop_keeps_video_alive_during_audio_only_line(self):
        self._run_loop("_render_legacy_loop")

    def test_stall_frame_records_picture_and_teaches_frame_size(self):
        av = _make()
        frame = np.full((12, 16, 3), 7, dtype=np.uint8)
        av._idle_frame = frame
        self.assertTrue(av._push_stall_video_frame(now=1.0))
        self.assertEqual((av.width, av.height), (16, 12))
        self.assertIs(av._record_last_frame, frame)


class AudioOnlyPacerPacingTest(unittest.TestCase):
    """Cache/fallback audio-only PCM must use the pacer, not the render loop.

    Regression (2026-12-24): CachedClipPlayer._run_audio_only pushed 20ms PCM
    into _frame_queue; the audio-first loop then did ``wait(0.02)`` per frame in
    the same thread as video/stall-frame work. Every extra millisecond added to
    the 20ms slot, so WebRTC packets arrived late and skipped timestamps
    (production: 3.68s clip consumed over 4.99s; choppy "一顿一顿" audio).
    """

    class _SlowVideoOutput(FakeOutput):
        def push_video_frame(self, frame):
            time.sleep(0.012)  # emulate 1080p VideoFrame/frame-tap work
            return super().push_video_frame(frame)

        def queue_depths(self):
            return (0, len(self.video) % 3)

    def test_audio_only_clip_paced_by_dedicated_pacer_despite_slow_video(self):
        from avatars.fixed_cache_player import CachedClipPlayer

        av = _make()
        av.output = self._SlowVideoOutput()
        av._idle_frame = np.zeros((8, 8, 3), dtype=np.uint8)
        stop = threading.Event()
        av._render_quit = stop
        av._active_generation = 0
        player = CachedClipPlayer.__new__(CachedClipPlayer)
        audio = (np.sin(np.arange(16000) * 0.05) * 0.2).astype(np.float32)
        meta = {"text": "长台词", "_display_text": "长台词", "kind": "advance",
                "_remote_speech_id": 1}
        with patch.object(rmod, "AUDIO_FIRST", True):
            pacer = threading.Thread(target=av._af_pacer_loop, daemon=True)
            loop = threading.Thread(
                target=av._render_audio_first_loop, args=(stop,), daemon=True)
            pacer.start()
            loop.start()
            feeder = threading.Thread(
                target=player._run_audio_only,
                args=(av, audio, meta, 0, 1, True), daemon=True)
            feeder.start()
            deadline = time.perf_counter() + 4.0
            while time.perf_counter() < deadline:
                statuses = [ep.get("status") for _, ep, _ in av.output.audio
                            if ep.get("status")]
                if statuses.count("start") == 1 and statuses.count("end") == 1:
                    break
                time.sleep(0.01)
            stop.set()
            pacer.join(1)
            loop.join(1)
            feeder.join(1)
        frames = [(ep, at) for _, ep, at in av.output.audio]
        self.assertEqual(len(frames), 50)
        self.assertEqual(
            [ep.get("status") for ep, _ in frames if ep.get("status")],
            ["start", "end"])
        times = [at for _, at in frames]
        span = times[-1] - times[0]
        # 1.0s audio with 0.25s pacer lookahead: ~50ms prefill + 0.74s tail.
        # Old loop path took >1.0s (render-loop sleep + slow video work).
        self.assertLess(span, 0.90, f"audio-only line paced too slowly: {span:.3f}s")
        gaps = [b - a for a, b in zip(times, times[1:])]
        self.assertLess(max(gaps[15:]), 0.05,
                        f"audio-only cadence gaps: {max(gaps[15:]):.3f}s")



class FirstChunkRetryTest(unittest.TestCase):
    def _drain(self, av):
        items = []
        while True:
            try:
                items.append(av._frame_queue.get_nowait())
            except queue.Empty:
                break
        return items

    def test_first_chunk_timeout_retries_once_then_decodes(self):
        av = _make()
        samples = _ramp(320 * 25) / 32768.0
        mp4 = _make_mp4(_ramp(320 * 25))
        calls = []

        def post(*args, **kwargs):
            calls.append(kwargs.get("timeout"))
            if len(calls) == 1:
                raise rmod.requests.exceptions.ReadTimeout("read timed out")
            return types.SimpleNamespace(status_code=200, content=mp4)

        with patch.object(rmod.requests, "post", side_effect=post):
            av._fetch_one((samples, {"text": "重试"}, 0, True))
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0][1], rmod.REMOTE_TIMEOUT_READ_FIRST)
        self.assertLessEqual(calls[1][1], rmod.REMOTE_TIMEOUT_READ)
        self.assertFalse(av._audio_only)
        self.assertIsNone(av._render_error)
        items = self._drain(av)
        audio = [i for i in items if i[0] == "audio"]
        self.assertEqual(len(audio), 25)  # 重试不额外排队音频
        self.assertEqual([i[2].get("status") for i in audio if i[2].get("status")],
                         ["start", "end"])
        self.assertTrue(any(i[0] == "video" for i in items))

    def test_first_chunk_retry_both_fail_preserves_audio_only_fallback(self):
        av = _make()
        samples = _ramp(320 * 25) / 32768.0
        calls = []

        def post(*args, **kwargs):
            calls.append(kwargs.get("timeout"))
            raise rmod.requests.exceptions.ReadTimeout("still timed out")

        with patch.object(rmod.requests, "post", side_effect=post):
            av._fetch_one((samples, {"text": "保底"}, 0, True))
        self.assertEqual(len(calls), 2)
        self.assertTrue(av._audio_only)
        self.assertIn("render failed:", av._render_error)
        items = self._drain(av)
        audio = [i for i in items if i[0] == "audio"]
        self.assertEqual(len(audio), 25)
        self.assertEqual([i[2].get("status") for i in audio if i[2].get("status")],
                         ["start", "end"])
        self.assertFalse(any(i[0] == "video" for i in items))

    def test_first_chunk_4xx_is_not_retried(self):
        av = _make()
        samples = _ramp(320 * 25) / 32768.0
        resp = types.SimpleNamespace(status_code=400, content=b"")
        with patch.object(rmod.requests, "post", return_value=resp) as post:
            av._fetch_one((samples, {"text": "坏请求"}, 0, True))
        self.assertEqual(post.call_count, 1)
        self.assertTrue(av._audio_only)
        self.assertEqual(av._render_error, "render HTTP 400")
        audio = [i for i in self._drain(av) if i[0] == "audio"]
        self.assertEqual([i[2].get("status") for i in audio if i[2].get("status")],
                         ["start", "end"])

    def test_first_chunk_flush_cancels_retry(self):
        av = _make()
        samples = _ramp(320 * 25) / 32768.0
        calls = []

        def post(*args, **kwargs):
            calls.append(kwargs.get("timeout"))
            av.flush_talk()
            raise rmod.requests.exceptions.ReadTimeout("cancelled")

        with patch.object(rmod.requests, "post", side_effect=post):
            av._fetch_one((samples, {"text": "打断"}, 0, True))
        self.assertEqual(len(calls), 1)
        self.assertEqual(av._frame_queue.qsize(), 0)
        self.assertTrue(av._request_slots.acquire(blocking=False))
        self.assertTrue(av._request_slots.acquire(blocking=False))
        self.assertFalse(av._request_slots.acquire(blocking=False))
        av._request_slots.release()
        av._request_slots.release()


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
        # 禁用音频兜底仍送静音终态，保证音轨消费后释放 speaking。
        items = []
        while True:
            try:
                items.append(av._frame_queue.get_nowait())
            except queue.Empty:
                break
        self.assertIn("sentence_end", [i[0] for i in items])
        self.assertNotIn("video", [i[0] for i in items])
        self.assertTrue(all(np.all(i[1] == 0) for i in items if i[0] == "audio"))
        self.assertEqual([i[2].get("status") for i in items if i[0] == "audio"],
                         ["start", "end"])


class PrefetchTest(unittest.TestCase):
    def test_lookahead_peek_is_non_destructive(self):
        q = rmod._LookaheadQueue(maxsize=2)
        sentinel = (np.zeros(320), {}, 0, True)
        q.put(sentinel)
        self.assertIs(q.peek(), sentinel)
        got = q.get_nowait()
        self.assertIs(got, sentinel)
        self.assertIsNone(q.peek())

    def test_prefetch_result_is_used_once(self):
        av = _make()
        av._render_queue = rmod._LookaheadQueue(maxsize=8)
        av._render_quit = threading.Event()
        av._prefetch_context_ok = True
        samples = _ramp(320 * 25) / 32768.0
        mp4 = _make_mp4(_ramp(320 * 25))
        piece = (samples, {"text": "预取"}, 0, True)
        calls = []

        def post(*args, **kwargs):
            calls.append(kwargs.get("headers"))
            return types.SimpleNamespace(status_code=200, content=mp4)

        with patch.object(rmod.requests, "post", side_effect=post):
            av._render_queue.put(piece)
            worker = threading.Thread(target=av._prefetch_loop, daemon=True)
            worker.start()
            deadline = time.monotonic() + 2
            while id(piece) not in av._prefetch_ready and time.monotonic() < deadline:
                time.sleep(.01)
            self.assertIn(id(piece), av._prefetch_ready)
            # 真实流程由 _fetch_loop 先 get 再 _fetch_one，队列头随之移除。
            self.assertIs(av._render_queue.get_nowait()[0], samples)
            av._fetch_one(piece)
            av._render_quit.set()
            worker.join(1)
        # 预取只发一次请求，_fetch_one 复用结果而不是再 POST。
        self.assertEqual(len(calls), 1)
        items = []
        while not av._frame_queue.empty():
            items.append(av._frame_queue.get_nowait())
        audio = [i for i in items if i[0] == "audio"]
        self.assertEqual([i[2].get("status") for i in audio if i[2].get("status")],
                         ["start", "end"])
        self.assertEqual(audio[0][2].get("text"), "预取")

    def test_inflight_prefetch_is_not_duplicated(self):
        av = _make()
        av._render_queue = rmod._LookaheadQueue(maxsize=8)
        av._render_quit = threading.Event()
        av._prefetch_context_ok = True
        samples = _ramp(320 * 25) / 32768.0
        mp4 = _make_mp4(_ramp(320 * 25))
        piece = (samples, {"text": "预取"}, 0, True)
        entered, release = threading.Event(), threading.Event()
        calls = []

        def post(*args, **kwargs):
            calls.append(1)
            entered.set()
            release.wait(2)
            return types.SimpleNamespace(status_code=200, content=mp4)

        results = []
        with patch.object(rmod.requests, "post", side_effect=post):
            av._render_queue.put(piece)
            worker = threading.Thread(target=av._prefetch_loop, daemon=True)
            worker.start()
            self.assertTrue(entered.wait(1))
            self.assertIs(av._render_queue.get_nowait()[0], samples)
            consumer = threading.Thread(target=lambda: results.append(av._fetch_one(piece)),
                                        daemon=True)
            consumer.start()
            time.sleep(.1)
            self.assertEqual(len(calls), 1)   # 等待预取，不能再发第二个请求
            self.assertTrue(consumer.is_alive())
            release.set()
            consumer.join(1)
            av._render_quit.set()
            worker.join(1)
        self.assertFalse(consumer.is_alive())
        self.assertEqual(len(calls), 1)
        items = []
        while not av._frame_queue.empty():
            items.append(av._frame_queue.get_nowait())
        self.assertEqual([i[2].get("status") for i in items
                          if i[0] == "audio" and i[2].get("status")],
                         ["start", "end"])

    def test_flush_during_prefetch_discards_and_next_sentence_works(self):
        av = _make()
        av._render_queue = rmod._LookaheadQueue(maxsize=8)
        av._render_quit = threading.Event()
        av._prefetch_context_ok = True
        old = (_ramp(320 * 25) / 32768.0, {"text": "旧"}, 0, True)
        new = (_ramp(320 * 25) / 32768.0, {"text": "新"}, 1, True)
        mp4 = _make_mp4(_ramp(320 * 25))
        entered, release = threading.Event(), threading.Event()

        def post(*args, **kwargs):
            if not entered.is_set():
                entered.set()
                release.wait(2)
            return types.SimpleNamespace(status_code=200, content=mp4)

        with patch.object(rmod.requests, "post", side_effect=post):
            av._render_queue.put(old)
            worker = threading.Thread(target=av._prefetch_loop, daemon=True)
            worker.start()
            self.assertTrue(entered.wait(1))
            av.flush_talk()
            release.set()
            worker.join(1)
            av._fetch_one(new)
            av._render_quit.set()
            worker.join(1)
        self.assertFalse(worker.is_alive())
        # 旧句结果不能出现在新 generation 的帧里。
        items = []
        while not av._frame_queue.empty():
            items.append(av._frame_queue.get_nowait())
        audio = [i for i in items if i[0] == "audio"]
        self.assertTrue(audio)
        self.assertTrue(all(i[3] == 1 and i[2].get("text") == "新" for i in audio))
        self.assertEqual([i[2].get("status") for i in audio if i[2].get("status")],
                         ["start", "end"])

    def test_audio_first_fetch_hands_audio_to_pacer_once(self):
        av = _make()
        samples = _ramp(320 * 25) / 32768.0
        mp4 = _make_mp4(_ramp(320 * 25))
        piece = (samples, {"text": "AF"}, 0, True)
        with patch.object(rmod, "AUDIO_FIRST", True), \
                patch.object(rmod, "AUDIO_FIRST_MAX_CHUNK", 2.4):
            with patch.object(rmod.requests, "post",
                              return_value=types.SimpleNamespace(status_code=200, content=mp4)):
                av._fetch_one(piece)
        # PCM 只进 pacer，不再走 _frame_queue；MP4 交给异步视频解码。
        item = av._af_audio_queue.get_nowait()
        self.assertEqual(item[3:6], (True, True, 0))
        self.assertIsNotNone(item[6])  # pacer 开时钟后唤醒首片解码
        np.testing.assert_allclose(item[0], samples, atol=1e-6)
        self.assertEqual(av._af_video_sources.qsize(), 1)
        self.assertEqual(av._frame_queue.qsize(), 0)
        self.assertFalse(av._af_sentence_audio_first)

    def test_first_chunk_audio_waits_for_render(self):
        """首片未 render 完成前，pacer 不能先拿到 PCM（否则嘴型追不上）。"""
        av = _make()
        samples = _ramp(320 * 25) / 32768.0
        mp4 = _make_mp4(_ramp(320 * 25))
        piece = (samples, {"text": "short"}, 0, True)
        gate = threading.Event()

        def slow_post(*args, **kwargs):
            gate.wait(3)
            return types.SimpleNamespace(status_code=200, content=mp4)

        with patch.object(rmod, "AUDIO_FIRST", True), \
                patch.object(rmod, "AUDIO_FIRST_MAX_CHUNK", 2.4), \
                patch.object(rmod.requests, "post", side_effect=slow_post):
            worker = threading.Thread(target=av._fetch_one, args=(piece,))
            worker.start()
            time.sleep(0.2)
            self.assertTrue(av._af_audio_queue.empty())
            gate.set()
            worker.join(3)
        item = av._af_audio_queue.get_nowait()
        self.assertEqual(item[3:6], (True, True, 0))
        self.assertIsNotNone(item[6])
        self.assertEqual(av._af_video_sources.qsize(), 1)
        self.assertEqual(av._frame_queue.qsize(), 0)


class ChunkPipelineTest(unittest.TestCase):
    def test_chunks_keep_pcm_order_and_one_pair_of_events(self):
        avatar = _make()
        # 非静音覆盖强制切分；尾部短于渲染器的 0.2 秒下限。
        samples = (_ramp(320 * 153).astype(np.float32) / 32768.0)
        for i in range(153):
            status = "start" if i == 0 else "end" if i == 152 else None
            avatar.put_audio_frame(samples[i*320:(i+1)*320],
                                   {"status": status, "text": "一句测试"})
        self.assertTrue(avatar.is_speaking())
        pieces = []
        while not avatar._render_queue.empty():
            pieces.append(avatar._render_queue.get_nowait())
        self.assertGreaterEqual(len(pieces), 2)
        np.testing.assert_array_equal(np.concatenate([p[0] for p in pieces]), samples)
        self.assertEqual([p[1]["_remote_m150_start"] for p in pieces],
                         [True] + [False] * (len(pieces)-1))
        self.assertEqual([p[3] for p in pieces], [False] * (len(pieces)-1) + [True])
        items = []
        with patch.object(rmod.requests, "post", side_effect=ConnectionError("offline")):
            for piece in pieces:
                avatar._fetch_one(piece)
                while not avatar._frame_queue.empty():
                    items.append(avatar._frame_queue.get_nowait())
        audio = [i for i in items if i[0] == "audio"]
        statuses = [i[2].get("status") for i in audio if i[2].get("status")]
        self.assertEqual(statuses, ["start", "end"])
        actual = np.concatenate([i[1] for i in audio])
        expected = (np.clip(samples, -1, 1) * 32767).astype(np.int16)
        np.testing.assert_array_equal(actual, expected)
        self.assertEqual(sum(i[0] == "sentence_end" for i in items), 1)

    def test_prefers_silence_and_preserves_samples(self):
        avatar = _make()
        samples = np.concatenate((np.full(12800, .2, dtype=np.float32),
                                  np.zeros(3200, dtype=np.float32),
                                  np.full(3200, .3, dtype=np.float32),
                                  np.zeros(64000, dtype=np.float32)))
        for i in range(0, len(samples), 320):
            status = "start" if i == 0 else "end" if i + 320 == len(samples) else None
            avatar.put_audio_frame(samples[i:i+320], {"status": status})
        pieces = []
        while not avatar._render_queue.empty():
            pieces.append(avatar._render_queue.get_nowait())
        self.assertGreaterEqual(len(pieces), 2)
        first = pieces[0][0]
        # 现场供应约 0.4x 实时：首片至少 1.6s 才能覆盖下一片的攒满时间。
        self.assertGreaterEqual(len(first), int(1.6 * avatar.sample_rate / 640) * 640)
        np.testing.assert_array_equal(np.concatenate([p[0] for p in pieces]), samples)

    def test_original_pcm_used_instead_of_padded_aac(self):
        avatar = _make()
        samples = _ramp(320 * 25).astype(np.float32) / 32768.0
        mp4 = _make_mp4(_ramp(320 * 25), n_video=13)
        self.assertTrue(avatar._decode_and_feed(mp4, {"text": "测试"}, 0, samples))
        items = []
        while not avatar._frame_queue.empty():
            items.append(avatar._frame_queue.get_nowait())
        audio = [i for i in items if i[0] == "audio"]
        video = [i for i in items if i[0] == "video"]
        self.assertEqual(len(video), 13)
        self.assertEqual(len(audio), 25)
        np.testing.assert_array_equal(np.concatenate([i[1] for i in audio]),
                                      (samples * 32767).astype(np.int16))
        self.assertEqual([i[2].get("status") for i in audio if i[2].get("status")],
                         ["start", "end"])

    def test_interrupt_stale_request_success_or_failure_and_new_sentence(self):
        for stale_fails in (False, True):
            with self.subTest(stale_fails=stale_fails):
                avatar = _make()
                avatar._render_quit = threading.Event()
                entered = threading.Event()
                release = threading.Event()
                calls = []
                mp4 = _make_mp4(_ramp(320 * 10), n_video=5)

                def post(*args, **kwargs):
                    calls.append(1)
                    if len(calls) == 1:
                        entered.set()
                        release.wait(3)
                        if stale_fails:
                            raise ConnectionError("old request failed")
                    return types.SimpleNamespace(status_code=200, content=mp4)

                with patch.object(rmod.requests, "post", side_effect=post):
                    worker = threading.Thread(target=avatar._fetch_loop, daemon=True)
                    worker.start()
                    old = np.full(320 * 10, .1, dtype=np.float32)
                    avatar._render_queue.put((old, {"text": "旧句"}, 0, True))
                    self.assertTrue(entered.wait(1))
                    avatar.flush_talk()
                    avatar.put_audio_frame(np.full(320, .2, dtype=np.float32),
                                           {"status": "start", "text": "新句"})
                    avatar.put_audio_frame(np.full(320, .2, dtype=np.float32),
                                           {"status": "end", "text": "新句"})
                    deadline = time.monotonic() + 2
                    while avatar._frame_queue.qsize() < 4 and time.monotonic() < deadline:
                        time.sleep(.01)
                    release.set()
                    time.sleep(.1)
                    avatar._render_quit.set()
                    worker.join(1)
                items = []
                while not avatar._frame_queue.empty():
                    items.append(avatar._frame_queue.get_nowait())
                audio = [i for i in items if i[0] == "audio"]
                self.assertEqual([i[2].get("status") for i in audio], ["start", "end"])
                self.assertTrue(all(i[3] == 1 and i[2].get("text") == "新句" for i in audio))
                self.assertTrue(all(np.all(i[1] == int(.2 * 32767)) for i in audio))

    def test_full_queue_unblocks_on_interrupt(self):
        avatar = _make()
        avatar._render_queue = queue.Queue(maxsize=1)
        avatar._render_queue.put((np.zeros(320), {}, 0, False))
        # 首片 2.1s：2 秒 start 不会切分，改用 end 一次送达强制产生多片，
        # 第二片因队列满在 _queue_put 阻塞。
        producer = threading.Thread(
            target=avatar.put_audio_frame,
            args=(np.full(32000, .2, dtype=np.float32), {"status": "end", "text": "句"}), daemon=True)
        producer.start()
        deadline = time.monotonic() + 2
        while producer.is_alive() and time.monotonic() < deadline:
            time.sleep(.05)
        self.assertTrue(producer.is_alive())
        avatar.flush_talk()
        producer.join(1)
        self.assertFalse(producer.is_alive())
        # An already blocked put may have inserted an old item after flush;
        # drain it as the real consumer would before enqueueing the next sentence.
        while not avatar._render_queue.empty():
            avatar._render_queue.get_nowait()
        avatar.put_audio_frame(np.ones(320, dtype=np.float32) * .3, {"status": "start"})
        avatar.put_audio_frame(np.ones(320, dtype=np.float32) * .3, {"status": "end"})
        item = avatar._render_queue.get_nowait()
        self.assertEqual((item[2], item[3]), (1, True))


class SpeechCompletionTest(unittest.TestCase):
    def _consume_all(self, avatar):
        observed = []
        with patch.object(rmod.requests, "post", side_effect=ConnectionError("offline")):
            while not avatar._render_queue.empty():
                avatar._fetch_one(avatar._render_queue.get_nowait())
                while not avatar._frame_queue.empty():
                    item = avatar._frame_queue.get_nowait()
                    if item[0] == "audio" and item[2].get("status"):
                        observed.append(item[2])
                        avatar.notify(item[2])
        return observed

    def test_pending_until_audio_consumed_and_two_sentences(self):
        avatar = _make()
        for text in ("第一句", "第二句"):
            avatar.put_audio_frame(np.full(320, .2, dtype=np.float32), {"status": "start", "text": text})
            avatar.put_audio_frame(np.full(320, .2, dtype=np.float32), {"status": "end", "text": text})
            self.assertTrue(avatar.is_speaking())
            item = avatar._render_queue.get_nowait()
            with patch.object(rmod.requests, "post", side_effect=ConnectionError("offline")):
                avatar._fetch_one(item)
            audio = [i for i in list(avatar._frame_queue.queue) if i[0] == "audio"]
            self.assertTrue(avatar.is_speaking())  # 排队不算已播
            for frame in audio:
                if frame[2].get("status"):
                    avatar.notify(frame[2])
            self.assertFalse(avatar.is_speaking())
            while not avatar._frame_queue.empty():
                avatar._frame_queue.get_nowait()
        self.assertEqual(avatar._pending_ids, set())

    def test_overlapping_starts_close_both_sentences(self):
        avatar = _make()
        avatar.put_audio_frame(np.full(320, .1, dtype=np.float32), {"status": "start", "text": "甲"})
        avatar.put_audio_frame(np.full(320, .2, dtype=np.float32), {"status": "start", "text": "乙"})
        avatar.put_audio_frame(np.full(320, .2, dtype=np.float32), {"status": "end", "text": "乙"})
        events = self._consume_all(avatar)
        self.assertEqual([e["status"] for e in events], ["start", "end", "start", "end"])
        self.assertEqual([e["text"] for e in events], ["甲", "甲", "乙", "乙"])
        self.assertFalse(avatar.is_speaking())
        self.assertEqual(avatar._pending_ids, set())

    def test_repeated_interrupt_only_sends_cancel_after_consumed_start(self):
        avatar = _make()
        messages = queue.Queue()
        avatar.msgqueues.append(messages)
        for index in range(3):
            avatar.put_audio_frame(np.zeros(320, dtype=np.float32), {"status": "start", "text": str(index)})
            if index == 1:
                avatar.notify({"status": "start", "text": str(index),
                               "_remote_speech_id": avatar._speech_seq})
            avatar.flush_talk()
            self.assertFalse(avatar.is_speaking())
            self.assertFalse(avatar._pending_ids)
        import json
        events = []
        while not messages.empty():
            events.append(json.loads(messages.get_nowait()))
        self.assertEqual([(e["status"], e.get("cancelled")) for e in events],
                         [("start", None), ("end", True)])

    def test_old_tts_start_cannot_enter_new_generation(self):
        from tts.base_tts import BaseTTS
        avatar = _make()
        entered, release, quit_event = threading.Event(), threading.Event(), threading.Event()

        class DelayedTTS(BaseTTS):
            def txt_to_audio(self, msg):
                text, event = msg
                if text == "旧句":
                    entered.set()
                    release.wait(2)
                self.parent.put_audio_frame(np.full(320, .2, dtype=np.float32),
                                            {**event, "status": "start", "text": text})
                self.parent.put_audio_frame(np.full(320, .2, dtype=np.float32),
                                            {**event, "status": "end", "text": text})

        avatar.tts = DelayedTTS(types.SimpleNamespace(fps=25), avatar)
        thread = threading.Thread(target=avatar.tts.process_tts, args=(quit_event,), daemon=True)
        thread.start()
        avatar.tts.put_msg_txt("旧句")
        self.assertTrue(entered.wait(1))
        avatar.flush_talk()
        avatar.tts.put_msg_txt("新句")
        release.set()
        deadline = time.monotonic() + 2
        while avatar._render_queue.empty() and time.monotonic() < deadline:
            time.sleep(.01)
        quit_event.set()
        thread.join(2)
        pieces = list(avatar._render_queue.queue)
        self.assertEqual(len(pieces), 1)
        self.assertEqual(pieces[0][1]["text"], "新句")
        self.assertEqual(pieces[0][2], 1)

    def test_omni_kuntai_sensetime_partial_failure_closes_sentence(self):
        from tts.omnitts import OmniTTS
        from tts.kuntai import KuntaiTTS
        from tts.sensetime import SenseTimeTTS
        from tts import voice_switch
        # 本用例验证“部分失败也要收句”，不是操作者换音色确认；把降级闸放到 auto，
        # 否则 ask 策略会等 8 秒审批窗口，超过用例的 2 秒等待。
        voice_switch.reset_gate_for_tests(voice_switch.VoiceSwitchGate(policy="auto"))
        self.addCleanup(voice_switch.reset_gate_for_tests, None)
        avatar = _make()
        opt = types.SimpleNamespace(fps=25, TTS_SERVER="http://invalid", REF_FILE="ref")
        with patch("tts.omnitts.requests.get", side_effect=ConnectionError("offline")):
            omni = OmniTTS(opt, avatar)
        avatar.tts = omni
        kuntai = KuntaiTTS(opt, avatar)
        sense = SenseTimeTTS(opt, avatar)
        kuntai._primary_ready = lambda: False
        kuntai._sense = lambda: sense
        omni.fallback = kuntai
        omni._omni_down_until = time.time() + 30
        class Partial:
            status_code = 200
            def iter_content(self, size):
                yield np.full(320, 1000, dtype=np.int16).tobytes()
                raise ConnectionError("partial stream")
            def close(self):
                pass
        stop = threading.Event()
        with patch("tts.sensetime.tts_stream", return_value=Partial()):
            thread = threading.Thread(target=omni.process_tts, args=(stop,), daemon=True)
            thread.start()
            omni.put_msg_txt("测试兜底")
            deadline = time.monotonic() + 2
            while avatar._render_queue.empty() and time.monotonic() < deadline:
                time.sleep(.01)
            stop.set()
            thread.join(2)
        events = self._consume_all(avatar)
        self.assertEqual([e["status"] for e in events], ["start", "end"])
        self.assertFalse(avatar.is_speaking())

    def test_full_audio_track_unblocks_on_interrupt_and_disconnect(self):
        for disconnect in (False, True):
            with self.subTest(disconnect=disconnect):
                avatar = _make()
                attempted = threading.Event()
                class BlockedOutput(FakeOutput):
                    def push_audio_frame(self, frame, eventpoint=None):
                        attempted.set()
                        return False  # consumer never resumes
                    def flush_pending(self):
                        pass
                avatar.output = BlockedOutput()
                avatar.init_customindex = lambda: None
                avatar.record_audio_data = lambda frame: None
                avatar.record_video_data = lambda frame: None
                class IdleTTS:
                    def render(self, quit): pass
                    def flush_talk(self): pass
                avatar.tts = IdleTTS()
                quit_event = threading.Event()
                with patch.object(rmod.requests, "post", side_effect=ConnectionError("offline")):
                    render = threading.Thread(target=avatar.render, args=(quit_event,), daemon=True)
                    render.start()
                    avatar.put_audio_frame(np.ones(320, dtype=np.float32), {"status": "start", "text": "测试"})
                    avatar.put_audio_frame(np.ones(320, dtype=np.float32), {"status": "end", "text": "测试"})
                    self.assertTrue(attempted.wait(2))
                    self.assertTrue(avatar.is_speaking())
                    started = time.monotonic()
                    if disconnect:
                        quit_event.set()
                        render.join(1)
                        self.assertFalse(render.is_alive())
                    else:
                        avatar.flush_talk()
                        self.assertLess(time.monotonic() - started, .5)
                        quit_event.set()
                        render.join(1)
                    self.assertFalse(avatar.is_speaking())
                    self.assertFalse(avatar._pending_ids)

    def test_generation_tag_works_across_callback_threads(self):
        avatar = _make()
        event = {"_remote_tts_generation": 0, "_remote_source_token": "callback-1", "text": "回调"}
        first = threading.Thread(target=avatar.put_audio_frame,
                                 args=(np.ones(320, dtype=np.float32), {**event, "status": "start"}))
        first.start(); first.join()
        second = threading.Thread(target=avatar.put_audio_frame,
                                  args=(np.ones(320, dtype=np.float32), {**event, "status": "end"}))
        second.start(); second.join()
        self.assertEqual(len(self._consume_all(avatar)), 2)
        self.assertFalse(avatar.is_speaking())

    def test_unverified_callback_backends_use_whole_sentence(self):
        for name in ("qwentts", "azuretts"):
            opt = _opt()
            opt.tts = name
            with patch.object(rmod.BaseAvatar, "__init__", lambda self, opt: None):
                avatar = RemoteMuseAvatar(opt)
            self.assertFalse(avatar._chunking_enabled)
            avatar.sample_rate, avatar.chunk = 16000, 320
            avatar.put_audio_frame(np.full(32000, .2, dtype=np.float32), {"status": "start"})
            self.assertTrue(avatar._render_queue.empty())
            avatar.put_audio_frame(np.zeros(320, dtype=np.float32), {"status": "end"})
            self.assertEqual(avatar._render_queue.qsize(), 1)

    def test_queued_upload_generation_is_not_rebound_after_flush(self):
        avatar = _make()
        old_context = avatar.capture_audio_context()
        avatar.flush_talk()
        avatar.put_audio_frame(np.ones(320, dtype=np.float32), {**old_context, "status": "start"})
        avatar.put_audio_frame(np.ones(320, dtype=np.float32), {**old_context, "status": "end"})
        self.assertTrue(avatar._render_queue.empty())
        self.assertFalse(avatar.is_speaking())


class TrackTimingTest(unittest.IsolatedAsyncioTestCase):
    async def test_gap_advances_audio_and_video_timestamps(self):
        from server.webrtc import PlayerStreamTrack
        for kind, rate in (("audio", 16000), ("video", 90000)):
            track = PlayerStreamTrack(object(), kind)
            await track.next_timestamp()
            track._start -= 2.0  # 模拟分片间等待，而非快速补发旧时间戳
            pts, _ = await track.next_timestamp()
            self.assertGreaterEqual(pts / rate, 1.98)

    async def test_track_drops_inflight_frame_after_flush(self):
        from server.webrtc import PlayerStreamTrack
        from av import AudioFrame
        from fractions import Fraction
        class Player:
            def __init__(self): self.events = []
            def _start(self, track): pass
            def notify(self, event): self.events.append(event)
        player = Player()
        track = PlayerStreamTrack(player, "audio")
        waiting, resume = asyncio.Event(), asyncio.Event()
        calls = 0
        async def timestamp():
            nonlocal calls
            calls += 1
            if calls == 1:
                waiting.set()
                await resume.wait()
            return calls * 320, Fraction(1, 16000)
        track.next_timestamp = timestamp
        self.assertTrue(track.enqueue(AudioFrame(format="s16", layout="mono", samples=320),
                                      {"status": "start", "text": "旧"}))
        recv = asyncio.create_task(track.recv())
        await waiting.wait()
        track.flush_pending()
        self.assertTrue(track.enqueue(AudioFrame(format="s16", layout="mono", samples=320),
                                      {"status": "start", "text": "新"}))
        resume.set()
        await asyncio.wait_for(recv, 1)
        self.assertEqual([e["text"] for e in player.events], ["新"])

    async def test_full_track_reports_backpressure(self):
        from server.webrtc import PlayerStreamTrack
        track = PlayerStreamTrack(object(), "audio")
        for _ in range(100):
            self.assertTrue(track.enqueue(object()))
        self.assertFalse(track.enqueue(object(), {"status": "end"}))
        track.flush_pending()
        self.assertTrue(track.enqueue(object(), {"status": "end"}))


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
