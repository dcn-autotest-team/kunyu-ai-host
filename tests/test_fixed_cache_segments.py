"""Sentence-level sub-cache fast path for long scripted lines (no TTS/network)."""
from __future__ import annotations

import asyncio
import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np
from aiohttp import web

from server import fixed_cache_routes as routes
from avatars import fixed_cache_admin as admin
from avatars import fixed_cache_build as build
from avatars.fixed_cache_player import CachedClipPlayer
from avatars.fixed_cache_prebuild import load_sources
from avatars.fixed_cache_store import (
    SAMPLE_RATE, ClipStore, clip_key, segment_texts, split_sentences,
)
from tests.test_fixed_cache import FakeAvatar

LONG_TEXT = (
    "第一句测试内容需要足够长才能触发句子级缓存拆分以免整句等待。"
    "第二句测试内容也需要足够长才能触发句子级缓存拆分并后台补齐。"
)


def _tone(seconds: float = 0.3, level: float = 0.2) -> np.ndarray:
    n = int(SAMPLE_RATE * seconds)
    return np.full(n, level, dtype=np.float32)


class SplitSentencesTest(unittest.TestCase):
    def test_splits_at_sentence_punctuation_and_quotes(self):
        text = "第一句在这里？第二句在这里！第三句。"
        parts = split_sentences(text)
        self.assertEqual(parts, ["第一句在这里？", "第二句在这里！", "第三句。"])
        self.assertEqual("".join(parts), text)
        self.assertEqual(split_sentences("“你好。”他说。"), ["“你好。”", "他说。"])

    def test_short_line_is_not_segmented(self):
        self.assertEqual(segment_texts("短句子。", min_chars=60), [])
        self.assertEqual(segment_texts(LONG_TEXT), segment_texts(LONG_TEXT))
        self.assertEqual(len(segment_texts(LONG_TEXT)), 2)


class SegmentStoreTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = ClipStore(Path(self.tmp.name) / "cache")

    def tearDown(self):
        self.tmp.cleanup()

    def test_segment_clips_have_separate_keys_and_skip_sources_and_voices(self):
        segs = segment_texts(LONG_TEXT)
        self.assertGreaterEqual(len(segs), 2)
        full = self.store.write(kind="opening", text=LONG_TEXT, avatar_id="a36",
                                voice="v1", audio16k=_tone(0.5), audio_only=True)
        seg = self.store.write(kind="opening", text=segs[0], avatar_id="a36",
                               voice="v1", audio16k=_tone(0.5), audio_only=True,
                               segment=True)
        self.assertNotEqual(full.meta.key, seg.meta.key)
        self.assertTrue(seg.meta.segment)
        self.assertIsNotNone(self.store.lookup(
            kind="opening", text=segs[0], avatar_id="a36", voice="v1",
            audio_only=True, segment=True))
        self.assertIsNone(self.store.lookup(
            kind="opening", text=segs[0], avatar_id="a36", voice="v1",
            audio_only=True))
        self.assertEqual(self.store.voices("a36"), {"v1": 1})
        sources = load_sources(source="cache", avatar_id="a36",
                               source_dir=str(self.store.root))
        self.assertEqual([item["text"] for item in sources], [LONG_TEXT])


class BuildSegmentedAsyncTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = ClipStore(Path(self.tmp.name) / "cache")
        self.env = mock.patch.dict(os.environ, {
            "HOST_FIXED_CACHE_SEGMENT_MIN_CHARS": "10",
            "HOST_FIXED_CACHE_MAX_CLIPS": "16",
            "HOST_FIXED_CACHE_MAX_BYTES": str(16 << 20),
        }, clear=False)
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def _build(self, text=LONG_TEXT, **kwargs):
        params = {"tts_server": "http://127.0.0.1:9",
                  "render_url": "http://127.0.0.1:9",
                  "allow_live": True, "audio_only": True, "interactive": True}
        params.update(kwargs)
        return build.build_async(self.store, text, "opening", "a36", "v1",
                                 "omnitts", **params)

    def test_first_sentence_returns_before_background_finishes(self):
        release = threading.Event()
        calls = []

        def fake_audio(seg_text, *args, **kwargs):
            calls.append(seg_text)
            if seg_text.startswith("第二句"):
                release.wait(3)
            return _tone(0.5)

        with mock.patch.object(build, "_audio_from_tts", side_effect=fake_audio):
            t0 = time.monotonic()
            result = self._build()
            elapsed = time.monotonic() - t0
            self.assertEqual(result["status"], "partial")
            self.assertEqual((result["segments_total"], result["segments_ready"]),
                             (2, 1))
            self.assertTrue(result["first_ready"])
            self.assertLess(elapsed, 1.0)
            segs = segment_texts(LONG_TEXT)
            self.assertIsNotNone(self.store.lookup(
                kind="opening", text=segs[0], avatar_id="a36", voice="v1",
                audio_only=True, segment=True))
            self.assertIsNone(self.store.lookup(
                kind="opening", text=LONG_TEXT, avatar_id="a36", voice="v1",
                audio_only=True))
            # A second caller joins the same job without re-running TTS.
            joined = self._build(interactive=False)
            self.assertEqual(joined["status"], "partial")
            self.assertTrue(joined["first_ready"])
            self.assertEqual(calls, [segs[0]])
            release.set()
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                if self.store.lookup(kind="opening", text=LONG_TEXT,
                                     avatar_id="a36", voice="v1",
                                     audio_only=True) is not None:
                    break
                time.sleep(0.02)
            full = self.store.lookup(kind="opening", text=LONG_TEXT,
                                     avatar_id="a36", voice="v1",
                                     audio_only=True)
            self.assertIsNotNone(full)
            self.assertAlmostEqual(full.meta.audio_sec, 1.0, places=2)
            self.assertEqual(calls, segs)
            hit = self._build()
        self.assertEqual(hit["status"], "hit")

    def test_superseded_join_retries_build(self):
        wav = Path(self.tmp.name) / "line.wav"
        import wave
        with wave.open(str(wav), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(SAMPLE_RATE)
            w.writeframes((np.zeros(SAMPLE_RATE, dtype=np.int16)).tobytes())
        text = "短句"
        key = (str(self.store.root), "opening", text, "a36", "v1",
               "omnitts", False)
        fake = {"event": threading.Event(), "result": {
            "status": "skipped", "reason": "superseded"}}
        fake["event"].set()
        with build._BUILD_LOCKS_GUARD:
            build._BUILD_INFLIGHT[key] = fake
        try:
            result = build.build_async(
                self.store, text, "opening", "a36", "v1", "omnitts",
                tts_server="http://127.0.0.1:9",
                render_url="http://127.0.0.1:9", wav_path=str(wav),
                allow_live=True, audio_only=True)
        finally:
            with build._BUILD_LOCKS_GUARD:
                if build._BUILD_INFLIGHT.get(key) is fake:
                    build._BUILD_INFLIGHT.pop(key, None)
        self.assertEqual(result["status"], "built")


class SegmentPlayerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = ClipStore(Path(self.tmp.name) / "cache")
        self.text = LONG_TEXT
        self.segs = segment_texts(self.text)
        self.assertGreaterEqual(len(self.segs), 2)
        self.player = CachedClipPlayer(
            self.store, avatar_id="a36", voice="v1", kinds=("opening",))

    def tearDown(self):
        self.tmp.cleanup()

    def _segment(self, seg_text, seconds=0.3):
        return self.store.write(
            kind="opening", text=seg_text, avatar_id="a36", voice="v1",
            audio16k=_tone(seconds), audio_only=True, segment=True)

    def _drain(self, av, min_items=0, timeout=3.0):
        deadline = time.monotonic() + timeout
        while av._frame_queue.qsize() < min_items and time.monotonic() < deadline:
            time.sleep(0.01)
        items = []
        while True:
            try:
                items.append(av._frame_queue.get_nowait())
            except Exception:
                break
        return items

    def test_segment_children_play_as_one_line_without_video(self):
        for seg in self.segs[:2]:
            self._segment(seg)
        av = FakeAvatar()
        self.assertTrue(self.player.maybe_play(
            av, self.text, {"kind": "opening"}, presenter="a924-glide-b"))
        items = self._drain(av, min_items=32)
        self.assertNotIn("video", [item[0] for item in items])
        audio = [item for item in items if item[0] == "audio"]
        self.assertEqual(len(audio), 30)  # two 0.3 s segments at 20 ms
        self.assertEqual([a[2].get("status") for a in audio if a[2].get("status")],
                         ["start", "end"])
        self.assertEqual(items[-1][0], "sentence_end")
        end = [a[2] for a in audio if a[2].get("status") == "end"][0]
        av.notify(end)
        self.assertFalse(av.speaking)

    def test_late_segment_is_waited_for_not_dropped(self):
        self._segment(self.segs[0])
        av = FakeAvatar()
        self.assertTrue(self.player.maybe_play(
            av, self.text, {"kind": "opening"}, presenter="a924-glide-b"))
        time.sleep(0.1)
        self._segment(self.segs[1])
        items = self._drain(av, min_items=32)
        audio = [item for item in items if item[0] == "audio"]
        self.assertEqual(len(audio), 30)
        self.assertEqual([a[2].get("status") for a in audio if a[2].get("status")],
                         ["start", "end"])
        self.assertEqual(items[-1][0], "sentence_end")

    def test_missing_segment_times_out_and_releases_speech(self):
        self._segment(self.segs[0])
        self.player.SEGMENT_WAIT_SEC = 0.15
        av = FakeAvatar()
        self.assertTrue(self.player.maybe_play(
            av, self.text, {"kind": "opening"}, presenter="a924-glide-b"))
        items = self._drain(av, min_items=17)
        audio = [item for item in items if item[0] == "audio"]
        self.assertEqual([a[2].get("status") for a in audio if a[2].get("status")],
                         ["start", "end"])
        self.assertEqual(items[-1][0], "sentence_end")
        end = [a[2] for a in audio if a[2].get("status") == "end"][0]
        av.notify(end)
        self.assertFalse(av.speaking)


class PrewarmServiceKeyTest(unittest.TestCase):
    def test_audio_only_and_av_jobs_do_not_collide(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        service = admin.PrewarmService()
        with mock.patch("avatars.fixed_cache_admin.prebuild",
                        return_value={"built": [], "skipped": [], "failed": []}):
            a = service.start(
                avatar_id="a36", voice="v1", items=[], kinds=("opening",),
                cache_dir=tmp.name, synth_fn=lambda _: None,
                render_fn=lambda _: (b"", 0.0), audio_only=False)
            b = service.start(
                avatar_id="a36", voice="v1", items=[], kinds=("opening",),
                cache_dir=tmp.name, synth_fn=lambda _: None,
                render_fn=lambda _: (b"", 0.0), audio_only=True)
        self.assertNotEqual(a["task_id"], b["task_id"])
        self.assertFalse(b["already_running"])
        self.assertIs(service._job_for("a36", "v1", False),
                      service._jobs[("a36", "v1", False)])
        self.assertIs(service._job_for("a36", "v1", True),
                      service._jobs[("a36", "v1", True)])
        self.assertEqual(
            service._jobs[("a36", "v1", True)].snapshot()["audio_only"], True)




class LineRouteCancelTest(unittest.IsolatedAsyncioTestCase):
    async def test_closed_transport_sets_build_cancel_event(self):
        started = threading.Event()
        seen = {}

        def fake_build(*args, **kwargs):
            event = kwargs.get("cancel_event")
            seen["event"] = event
            started.set()
            event.wait(2)
            return {"status": "skipped", "reason": "superseded"}

        class Transport:
            closing = False

            def is_closing(self):
                return self.closing

        transport = Transport()

        class Request:
            app = web.Application()
            headers = {}

            def __init__(self):
                self.transport = transport

            async def json(self):
                return {"kind": "opening", "text": "断开测试",
                        "avatar": "a36", "voice": "zh_meet_m01"}

        request = Request()
        request.app["opt"] = SimpleNamespace(
            avatar_id="a36", REF_FILE="zh_meet_m01", tts="omnitts",
            TTS_SERVER="http://127.0.0.1:9", render_url="http://127.0.0.1:9",
            omni_tts_language="Auto", omni_tts_task_type="Base",
            omni_tts_initial_codec_chunk_frames=0)
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.dict(os.environ, {
                    "KUNYU_CONTROL_TOKEN": "",
                    "EVENT_CONTROL_TOKEN": "",
                }, clear=False), \
                mock.patch.object(routes, "_live_session_opt", return_value=None), \
                mock.patch.object(routes, "_fixed_cache_runtime",
                                  return_value={"cache_dir": tmp}), \
                mock.patch.object(build, "build_async", side_effect=fake_build):
            task = asyncio.create_task(routes.show_fixed_cache_line_post(request))
            for _ in range(200):
                if started.is_set():
                    break
                await asyncio.sleep(0.01)
            self.assertTrue(started.is_set())
            transport.closing = True
            response = await asyncio.wait_for(task, 3)
        self.assertEqual(response.status, 200)
        self.assertEqual(json.loads(response.text)["data"]["status"], "skipped")
        self.assertTrue(seen["event"].is_set())

if __name__ == "__main__":
    unittest.main()
