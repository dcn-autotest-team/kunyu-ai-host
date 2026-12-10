"""Synthetic 30-fps playback: render admission is not WebRTC consumption.

Uses the actual avatar.render workers, a local in-memory MP4 renderer, and a
manually drained audio track. Nothing contacts a model, GPU or network service.
"""
from collections import deque
from contextlib import ExitStack, contextmanager
import io
import itertools
import json
import queue
import threading
import types
import unittest
import wave
from unittest.mock import patch

import av
import numpy as np

from avatars import fixed_cache_player as cache
from avatars import remote_m150_avatar as remote
from tests.test_remote_m150 import _make


# All durations are multiples of 100 ms: both 50-Hz PCM and 30-Hz frames end
# exactly on their grids. The configured .15 s threshold exercises both paths.
STEPS = {"live": 5, "whole": 10, "cache": 10}
LEVEL = {"A": .125, "B": .375, "C": .625}
COLOR = {"A": 40, "B": 120, "C": 200}
TIMEOUT = 3


def video_bytes(label):
    buffer = io.BytesIO()
    with av.open(buffer, mode="w", format="mp4") as container:
        stream = container.add_stream("libx264", rate=30)
        stream.width, stream.height, stream.pix_fmt = 32, 24, "yuv420p"
        for _ in range(6):
            image = np.full((24, 32, 3), COLOR[label], np.uint8)
            frame = av.VideoFrame.from_ndarray(image, format="bgr24")
            for packet in stream.encode(frame):
                container.mux(packet)
        for packet in stream.encode():
            container.mux(packet)
    return buffer.getvalue()


class Track:
    """One producer-facing queue, separate from recv()/avatar.notify()."""
    def __init__(self):
        self.cond = threading.Condition()
        self.pending = deque()
        self.sent = []
        self.video = []
        self.closed = threading.Event()

    def start(self):
        pass

    def stop(self):
        self.closed.set()

    def flush_pending(self):
        with self.cond:
            self.pending.clear()

    def push_audio_frame(self, pcm, event):
        with self.cond:
            row = (pcm.copy(), dict(event))
            self.sent.append(row)
            self.pending.append(row)
            self.cond.notify_all()
        return True

    def push_video_frame(self, frame):
        brightness = int(frame[0, 0, 0])
        with self.cond:
            self.video.append(min(COLOR, key=lambda k: abs(brightness - COLOR[k])))
            self.cond.notify_all()

    def wait_audio(self, label, status, timeout=TIMEOUT):
        with self.cond:
            return self.cond.wait_for(lambda: any(
                e.get("text") == label and e.get("status") == status for _, e in self.sent),
                timeout)

    def consume_through(self, avatar, label, status):
        while True:
            with self.cond:
                if not self.cond.wait_for(lambda: self.pending, TIMEOUT):
                    raise AssertionError(f"timeout awaiting {label}/{status}")
                _, event = self.pending.popleft()
            avatar.notify(event)  # PlayerStreamTrack.recv callback, not a producer ACK.
            if (event.get("text"), event.get("status")) == (label, status):
                return event


class PlaybackFIFOTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.movies = {k: video_bytes(k) for k in LEVEL}

    @contextmanager
    def session(self, tts_factory=None):
        avatar = _make()
        track = avatar.output = Track()
        avatar.width, avatar.height = 32, 24
        avatar.tts = (tts_factory(avatar) if tts_factory else
                      types.SimpleNamespace(render=lambda stop: None))
        clip = lambda text: types.SimpleNamespace(
            read_audio=lambda: np.full(320 * STEPS["cache"], LEVEL[text], np.float32),
            open_video=lambda: av.open(io.BytesIO(self.movies[text])),
            meta=types.SimpleNamespace(fps=30))
        store = types.SimpleNamespace(lookup=lambda **kw: clip(kw["text"]))
        # 显式 kinds：本用例只把 opening 当可缓存固定话术，kind=answer 必须走
        # 实时 TTS。不能读环境里的 HOST_FIXED_CACHE_KINDS——150 生产 .env 把它
        # 扩到了 answer，全量套件会被更早模块的 load_dotenv() 带进来。
        avatar._fixed_cache = cache.CachedClipPlayer(
            store, avatar_id="a", voice="v", kinds=("opening", "closing"))

        def render(_url, *, data, **_kwargs):
            with wave.open(io.BytesIO(data)) as wav:
                first = int.from_bytes(wav.readframes(1), "little", signed=True)
            label = min(LEVEL, key=lambda k: abs(first - 32767 * LEVEL[k]))
            return types.SimpleNamespace(status_code=200, content=self.movies[label],
                                         headers={"X-Start-Frame": "0"})

        with ExitStack() as stack:
            for key, val in {
                "AUDIO_FIRST": True, "AUDIO_FIRST_MAX_CHUNK": .15,
                "AUDIO_FIRST_LOOKAHEAD": 0, "AUDIO_FIRST_DECODE_LEAD": .06,
                "AUDIO_FIRST_STARTUP_RESERVE": .06, "AUDIO_FIRST_VIDEO": "delay",
                "RENDER_FPS": 30, "VIDEO_STEP_SEC": 1 / 30,
                "CONTINUITY": False, "PREFETCH_ENABLED": False,
                "FIRST_CHUNK_SEC": 2, "FIRST_CHUNK_MIN_SEC": 2,
            }.items():
                stack.enter_context(patch.object(remote, key, val))
            stack.enter_context(patch.object(cache, "OUTPUT_FPS", 30))
            stack.enter_context(patch.object(remote.requests, "post", side_effect=render))
            # Count speech picture frames, not optional filler repeats.
            stack.enter_context(patch.object(avatar, "_stall_frame", return_value=None))
            stop = threading.Event()
            worker = threading.Thread(target=avatar.render, args=(stop,), daemon=True)
            worker.start()
            try:
                yield avatar, track
            finally:
                stop.set()
                worker.join(TIMEOUT)
                self.assertFalse(worker.is_alive(), "render did not stop during admission")

    def submit(self, avatar, label, route, *, begin=True, finish=True):
        if route == "cache":
            avatar.put_msg_txt(label, {"kind": "opening"})
            return
        count = STEPS[route]
        for i in range(0 if begin else 1, count if finish else 1):
            event = {"text": label, "_remote_source_token": label}
            if i in (0, count - 1):
                event["status"] = "start" if i == 0 else "end"
            avatar.put_audio_frame(np.full(320, LEVEL[label], np.float32), event)

    def assert_media(self, track, expected):
        labels = [e.get("text") for _, e in track.sent]
        self.assertEqual(labels, [k for k, route in expected for _ in range(STEPS[route])])
        events = [(e["text"], e["status"], e["_remote_speech_id"])
                  for _, e in track.sent if e.get("status")]
        self.assertEqual([(k, s) for k, s, _ in events],
                         [(k, s) for k, _ in expected for s in ("start", "end")])
        ids = [i for _, _, i in events]
        self.assertEqual(ids[::2], ids[1::2])
        self.assertEqual(len(set(ids)), len(expected))
        for pcm, event in track.sent:
            np.testing.assert_array_equal(pcm, np.full(320, int(LEVEL[event["text"]] * 32767), np.int16))
        # Prove both sources really supplied pictures at the configured 30 fps,
        # not just that the app emitted two caption events in sequence.
        pictures = [k for k, route in expected for _ in range(STEPS[route] * 30 // 50)]
        with track.cond:
            self.assertTrue(track.cond.wait_for(lambda: len(track.video) >= len(pictures), TIMEOUT),
                            f"missing speech pictures: {track.video}")
            self.assertEqual(track.video, pictures)

    def test_switches_wait_for_the_consumed_end_not_the_queued_end(self):
        for first, second in itertools.permutations(STEPS, 2):
            with self.subTest(first=first, second=second), self.session() as (avatar, track):
                self.submit(avatar, "A", first)
                self.assertTrue(track.wait_audio("A", "start"))
                track.consume_through(avatar, "A", "start")
                self.submit(avatar, "B", second)
                self.assertTrue(track.wait_audio("A", "end"))
                self.assertFalse(track.wait_audio("B", "start", .25),
                                 "B reached transport before A/end was consumed")
                self.assertNotIn("B", track.video)
                self.assertTrue(avatar.is_speaking())
                track.consume_through(avatar, "A", "end")
                track.consume_through(avatar, "B", "end")
                self.assertFalse(avatar.is_speaking())
                self.assert_media(track, [("A", first), ("B", second)])

    def test_cache_admission_does_not_replace_unfinished_tts(self):
        with self.session() as (avatar, track):
            self.submit(avatar, "A", "live", finish=False)
            self.submit(avatar, "B", "cache")
            self.assertFalse(track.wait_audio("B", "start", .25),
                             "cache stole the unfinished live buffer")
            self.submit(avatar, "A", "live", begin=False)
            track.consume_through(avatar, "A", "end")
            track.consume_through(avatar, "B", "end")
            self.assertFalse(avatar.is_speaking())
            self.assert_media(track, [("A", "live"), ("B", "cache")])

    def test_late_end_does_not_release_the_next_owner(self):
        with self.session() as (avatar, track):
            self.submit(avatar, "A", "live")
            a_end = track.consume_through(avatar, "A", "end")
            self.submit(avatar, "B", "whole")
            track.consume_through(avatar, "B", "start")
            self.submit(avatar, "C", "cache")
            self.assertTrue(track.wait_audio("B", "end"))
            avatar.notify(dict(a_end, _remote_speech_id=-1))
            avatar.notify(a_end)
            self.assertFalse(track.wait_audio("C", "start", .25))
            track.consume_through(avatar, "B", "end")
            track.consume_through(avatar, "C", "end")
            self.assertFalse(avatar.is_speaking())
            self.assert_media(track, [("A", "live"), ("B", "whole"), ("C", "cache")])

    def test_explicit_interrupt_drops_queued_work_and_reports_one_cancel(self):
        with self.session() as (avatar, track):
            messages = queue.Queue()
            avatar.add_msgqueue(messages)
            self.submit(avatar, "A", "whole")
            first = track.consume_through(avatar, "A", "start")
            self.submit(avatar, "B", "cache")
            self.assertTrue(track.wait_audio("A", "end"))  # Still on the track.
            avatar.flush_talk()
            avatar.flush_talk()
            self.assertFalse(avatar.is_speaking())
            self.submit(avatar, "C", "live")
            track.consume_through(avatar, "C", "end")
            self.assertFalse(avatar.is_speaking())
            events = []
            while not messages.empty():
                events.append(json.loads(messages.get_nowait()))
            self.assertEqual([(e["text"], e["status"], e.get("cancelled", False)) for e in events],
                             [("A", "start", False), ("A", "end", True),
                              ("C", "start", False), ("C", "end", False)])
            ids = [e["_remote_speech_id"] for e in events]
            self.assertEqual(ids[:2], [first["_remote_speech_id"]] * 2)
            self.assertEqual(ids[2], ids[3])
            self.assertNotEqual(ids[0], ids[2])
            self.assertFalse(any(e.get("text") == "B" for _, e in track.sent))

    def test_one_audio_packet_gets_a_consumed_end_before_cached_follower(self):
        with self.session() as (avatar, track):
            # A lone final PCM packet opens and closes the same audio-first piece.
            avatar.put_audio_frame(np.full(320, LEVEL["A"], np.float32),
                                   {"text": "A", "status": "end", "_remote_source_token": "A"})
            track.consume_through(avatar, "A", "start")
            self.submit(avatar, "B", "cache")
            self.assertTrue(track.wait_audio("A", "end"), "one-packet head has no terminal event")
            self.assertFalse(track.wait_audio("B", "start", .25))
            track.consume_through(avatar, "A", "end")
            track.consume_through(avatar, "B", "end")
            self.assertFalse(avatar.is_speaking())
            first = [(pcm, e) for pcm, e in track.sent if e.get("text") == "A"]
            self.assertEqual([e.get("status") for _, e in first], ["start", "end"])
            self.assertEqual(first[0][1]["_remote_speech_id"], first[1][1]["_remote_speech_id"])
            np.testing.assert_equal(first[0][0], np.full(320, int(LEVEL["A"] * 32767), np.int16))
            self.assertFalse(np.any(first[1][0]), "terminal marker replayed the content packet")

    def test_failed_tts_before_first_pcm_releases_cached_follower(self):
        from tts.base_tts import BaseTTS

        entered, fail_now = threading.Event(), threading.Event()

        class FailedTTS(BaseTTS):
            def txt_to_audio(self, msg):
                entered.set()
                if not fail_now.wait(TIMEOUT):
                    raise AssertionError("test did not release TTS")
                raise RuntimeError("synthetic upstream failure before first PCM")

        with self.session(tts_factory=lambda a: FailedTTS(a.opt, a)) as (avatar, track):
            try:
                avatar.put_msg_txt("A", {"kind": "answer"})
                self.assertTrue(entered.wait(TIMEOUT))
                self.submit(avatar, "B", "cache")
                self.assertFalse(track.wait_audio("B", "start", .25),
                                 "cache jumped an accepted text still waiting for TTS")
            finally:
                fail_now.set()
            track.consume_through(avatar, "B", "end")
            self.assertFalse(avatar.is_speaking(), "zero-PCM failure left a phantom owner")
            self.assert_media(track, [("B", "cache")])
