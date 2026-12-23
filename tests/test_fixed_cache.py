"""Unit tests for the shipped fixed-line cache modules (no app/network)."""
from __future__ import annotations

import io
import json
import os
import queue
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from avatars.fixed_cache_player import (
    CachedClipPlayer, OUTPUT_FPS, clip_steps, plan_clip,
)
from avatars.fixed_cache_store import (
    CHUNK, FPS, SAMPLE_RATE, ClipStore, clip_key, text_sha256,
)


def _make_mp4(n_audio_samples: int, fps: int = None) -> bytes:
    import av
    fps = fps or FPS
    n_frames = max(1, n_audio_samples // SAMPLE_RATE * fps)
    buf = io.BytesIO()
    c = av.open(buf, mode="w", format="mp4")
    v = c.add_stream("libx264", rate=fps)
    v.width, v.height = 32, 24
    v.pix_fmt = "yuv420p"
    a = c.add_stream("aac", rate=SAMPLE_RATE)
    a.layout = "mono"
    for i in range(n_frames):
        frame = av.VideoFrame.from_ndarray(
            np.full((24, 32, 3), i % 255, np.uint8), format="bgr24")
        for p in v.encode(frame):
            c.mux(p)
    arr = (np.sin(np.arange(n_audio_samples, dtype=np.float32) / 50.0) * 0.2)
    for s in range(0, arr.size, 1024):
        chunk = arr[s:s + 1024]
        if chunk.size < 1024:
            chunk = np.pad(chunk, (0, 1024 - chunk.size))
        frame = av.AudioFrame.from_ndarray(
            (chunk * 32767).astype(np.int16).reshape(1, -1),
            format="s16", layout="mono")
        frame.sample_rate = SAMPLE_RATE
        for p in a.encode(frame):
            c.mux(p)
    for p in v.encode():
        c.mux(p)
    for p in a.encode():
        c.mux(p)
    c.close()
    return buf.getvalue()


class FakeAvatar:
    def __init__(self):
        self.sample_rate = SAMPLE_RATE
        self.chunk = CHUNK
        self._active_generation = 0
        self._render_quit = None
        self._buf_lock = threading.Lock()
        self._frame_queue = queue.Queue(maxsize=200)
        self._speech_seq = 0
        self._pending_ids = set()
        self._pending_sentences = 0
        self.speaking = False
        self._sent_generation = 0
        self._sent_buf = []
        self._sent_samples = 0
        self._sent_meta = {}
        self._sent_open = False
        self._sent_first = True
        self._sent_owner = None
        self._sent_from_tts = False
        self.events = []

    def _current(self, generation):
        return generation == self._active_generation

    def _queue_put(self, target, item, generation):
        while self._current(generation):
            try:
                target.put(item, timeout=0.05)
                return True
            except queue.Full:
                pass
        return False

    def notify(self, eventpoint):
        self.events.append(dict(eventpoint or {}))
        if eventpoint and eventpoint.get("status") in ("start", "end"):
            with self._buf_lock:
                sid = eventpoint.get("_remote_speech_id")
                if eventpoint["status"] == "end":
                    self._pending_ids.discard(sid)
                    self._pending_sentences = len(self._pending_ids)
                    self.speaking = bool(self._pending_ids)

    def flush_talk(self):
        with self._buf_lock:
            self._active_generation += 1
            self._pending_ids.clear()
            self._pending_sentences = 0
            self.speaking = False
            self._sent_open = False
            self._sent_buf = []
            self._sent_samples = 0
            self._sent_meta = {}
        while True:
            try:
                self._frame_queue.get_nowait()
            except queue.Empty:
                break


class ClipStoreTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = ClipStore(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_key_covers_voice_text_avatar_kind(self):
        base = dict(kind="opening", text="各位好", avatar_id="a36",
                    voice="zh_female_ref1")
        self.assertNotEqual(clip_key(**base), clip_key(**{**base, "voice": "other"}))
        self.assertNotEqual(clip_key(**base), clip_key(**{**base, "text": "各位好。"}))
        self.assertNotEqual(clip_key(**base), clip_key(**{**base, "avatar_id": "a37"}))
        self.assertNotEqual(clip_key(**base), clip_key(**{**base, "kind": "closing"}))
        self.assertEqual(clip_key(**base), clip_key(**{**base, "text": " 各位好 "}))

    def test_roundtrip_and_misses(self):
        audio = np.zeros(SAMPLE_RATE, dtype=np.float32)
        audio[1000:2000] = 0.3
        clip = self.store.write(kind="opening", text="各位好", avatar_id="a36",
                                voice="v1", audio16k=audio,
                                mp4_bytes=_make_mp4(audio.size))
        self.assertTrue(clip.dir.is_dir())
        self.assertEqual(clip.meta.frames, FPS)
        hit = self.store.lookup(kind="opening", text="各位好", avatar_id="a36",
                                voice="v1", check_video=True)
        self.assertIsNotNone(hit)
        self.assertIsNone(self.store.lookup(kind="opening", text="各位好",
                                            avatar_id="a36", voice="v2"))
        self.assertIsNone(self.store.lookup(kind="closing", text="各位好",
                                            avatar_id="a36", voice="v1"))
        self.assertIsNone(self.store.lookup(kind="opening", text="换一句",
                                            avatar_id="a36", voice="v1"))
        meta_path = clip.dir / "meta.json"
        meta = json.loads(meta_path.read_text("utf-8"))
        meta["text_sha256"] = text_sha256("另一句")
        meta_path.write_text(json.dumps(meta), "utf-8")
        self.assertIsNone(self.store.lookup(kind="opening", text="各位好",
                                            avatar_id="a36", voice="v1"))

    def test_short_audio_rejected(self):
        with self.assertRaises(ValueError):
            self.store.write(kind="opening", text="x", avatar_id="a36",
                             voice="v1", audio16k=np.zeros(1000, np.float32),
                             mp4_bytes=b"xx")

    def test_prune_keeps_newest(self):
        for text in ("a", "b", "c"):
            self.store.write(kind="opening", text=text, avatar_id="a36",
                             voice="v1",
                             audio16k=np.zeros(SAMPLE_RATE, np.float32),
                             mp4_bytes=_make_mp4(SAMPLE_RATE), force=True)
        time.sleep(0.01)
        res = self.store.prune(max_clips=1)
        self.assertEqual(res["remaining"], 1)

    def _fake_clip_dirs(self, count, *, prefix, start_mtime):
        """Metadata-only clip dirs: prune reads meta.json mtime/size, no media."""
        base = self.store.root / "clips" / "a36"
        base.mkdir(parents=True, exist_ok=True)
        made = []
        for i in range(count):
            d = base / f"{prefix}{i:04d}"
            d.mkdir()
            meta = d / "meta.json"
            meta.write_text(json.dumps({"prefix": prefix, "index": i}), "utf-8")
            os.utime(meta, (start_mtime + i, start_mtime + i))
            made.append(str(d))
        return made

    def test_default_max_clips_is_256(self):
        from inspect import signature
        from avatars.fixed_cache_build import _env_max_clips
        saved = os.environ.pop("HOST_FIXED_CACHE_MAX_CLIPS", None)
        try:
            self.assertEqual(_env_max_clips(), 256)
        finally:
            if saved is not None:
                os.environ["HOST_FIXED_CACHE_MAX_CLIPS"] = saved
        self.assertEqual(
            signature(ClipStore.prune).parameters["max_clips"].default, 256)

    def test_prune_at_256_keeps_all_ninety_fixed_lines(self):
        old = self._fake_clip_dirs(167, prefix="old", start_mtime=1_000)
        fixed = self._fake_clip_dirs(90, prefix="fixed", start_mtime=10_000)
        self.assertEqual(len(old) + len(fixed), 257)
        res = self.store.prune(max_clips=256)
        self.assertEqual(res["remaining"], 256)
        self.assertEqual(len(res["removed"]), 1)
        self.assertTrue(res["removed"][0].endswith("old0000"))
        for path in fixed:
            self.assertTrue(Path(path).is_dir())
        # 正好 256 条（90 条固定台词 + 166 条旧条目）：再 prune 一条也不删
        res = self.store.prune(max_clips=256)
        self.assertEqual((res["remaining"], res["removed"]), (256, []))

    def test_prune_boundary_rejects_257th_clip(self):
        made = self._fake_clip_dirs(257, prefix="k", start_mtime=5_000)
        res = self.store.prune(max_clips=256)
        self.assertEqual(res["remaining"], 256)
        self.assertEqual(res["removed"], [made[0]])
        self.assertTrue(all(Path(p).is_dir() for p in made[1:]))


class VoiceAvailabilityTest(unittest.TestCase):
    """缓存 key 含音色：换音色必须有可见的“没有 clip”信号。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = ClipStore(self.tmp.name)
        self.audio = np.zeros(SAMPLE_RATE, dtype=np.float32)
        self.audio[100:SAMPLE_RATE - 100] = 0.2
        self.store.write(kind="opening", text="各位好", avatar_id="a36",
                         voice="v1", audio16k=self.audio,
                         mp4_bytes=_make_mp4(self.audio.size))
        self.store.write(kind="closing", text="散会", avatar_id="a36",
                         voice="v1", audio16k=self.audio,
                         mp4_bytes=_make_mp4(self.audio.size))

    def tearDown(self):
        self.tmp.cleanup()

    def test_voices_lists_cached_voices(self):
        self.assertEqual(self.store.voices("a36").get("v1"), 2)
        self.assertEqual(self.store.voices("a37"), {})

    def test_player_warns_once_for_uncached_voice(self):
        from unittest.mock import patch
        player = CachedClipPlayer(self.store, avatar_id="a36", voice="v2",
                                  kinds=("opening", "closing"))
        av = FakeAvatar()
        with patch("utils.logger.logger") as fake_logger:
            self.assertFalse(player.maybe_play(av, "各位好", {"kind": "opening"}))
            self.assertFalse(player.maybe_play(av, "各位好", {"kind": "opening"}))
        self.assertEqual(len(fake_logger.warning.call_args_list), 1)
        self.assertIn("no clips for voice", fake_logger.warning.call_args.args[0])

    def test_known_voice_does_not_warn_on_text_miss(self):
        from unittest.mock import patch
        player = CachedClipPlayer(self.store, avatar_id="a36", voice="v1",
                                  kinds=("opening", "closing"))
        av = FakeAvatar()
        with patch("utils.logger.logger") as fake_logger:
            self.assertFalse(player.maybe_play(av, "没缓存的句子", {"kind": "opening"}))
        self.assertEqual(fake_logger.warning.call_args_list, [])

    def test_audio_only_clip_has_separate_key_and_no_video(self):
        audio = np.zeros(SAMPLE_RATE, dtype=np.float32)
        audio[100:200] = 0.2
        clip = self.store.write(kind="opening", text="仅音频", avatar_id="a36",
                                voice="v1", audio16k=audio, audio_only=True)
        self.assertTrue(clip.meta.audio_only)
        self.assertFalse(clip.video_path.exists())
        self.assertEqual(clip.meta.frames, 0)
        self.assertEqual(clip.meta.duration_error_frames(), 0.0)
        self.assertIsNotNone(self.store.lookup(
            kind="opening", text="仅音频", avatar_id="a36", voice="v1",
            audio_only=True))
        self.assertIsNone(self.store.lookup(
            kind="opening", text="仅音频", avatar_id="a36", voice="v1"))
        self.assertIsNotNone(self.store.lookup_preferred(
            prefer_audio_only=True, kind="opening", text="仅音频",
            avatar_id="a36", voice="v1"))
        self.assertIsNone(self.store.lookup_preferred(
            prefer_audio_only=False, kind="opening", text="仅音频",
            avatar_id="a36", voice="v1"))
        self.assertEqual(self.store.voices("a36"), {"v1": 3})


class PlanTest(unittest.TestCase):
    def test_video_precedes_audio_and_one_frame_per_two_steps(self):
        plan = plan_clip(6, 3)
        self.assertEqual([v for _, v in plan], [0, None, 1, None, 2, None])
        self.assertEqual(clip_steps(np.zeros(CHUNK * 6)), 6)
        plan = plan_clip(10, 2)
        self.assertEqual([v for _, v in plan][:6], [0, None, 1, None, None, None])


class CachePlayerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = ClipStore(self.tmp.name)
        self.audio = np.sin(np.arange(SAMPLE_RATE, dtype=np.float32) / 40.0) * 0.25
        self.clip = self.store.write(kind="opening", text="各位好",
                                     avatar_id="a36", voice="v1",
                                     audio16k=self.audio,
                                     mp4_bytes=_make_mp4(self.audio.size))
        self.player = CachedClipPlayer(self.store, avatar_id="a36", voice="v1",
                                       kinds=("opening", "closing"))

    def tearDown(self):
        self.tmp.cleanup()

    def _drain(self, av, min_items=0, timeout=2.0):
        deadline = time.monotonic() + timeout
        while av._frame_queue.qsize() < min_items and time.monotonic() < deadline:
            time.sleep(0.01)
        items = []
        while True:
            try:
                items.append(av._frame_queue.get_nowait())
            except queue.Empty:
                break
        return items

    def test_claim_pending_and_exact_events(self):
        av = FakeAvatar()
        self.assertTrue(self.player.maybe_play(av, "各位好", {"kind": "opening"}))
        items = self._drain(av, min_items=76)
        kinds = [i[0] for i in items]
        self.assertEqual(kinds[0], "video")       # first frame before first sound
        self.assertEqual(kinds[-1], "sentence_end")
        audio = [i for i in items if i[0] == "audio"]
        self.assertEqual(len(audio), 50)          # 1 s @20 ms, no sample loss
        self.assertEqual([a[2]["status"] for a in audio if a[2].get("status")],
                         ["start", "end"])
        self.assertEqual(sum(1 for i in items if i[0] == "video"), OUTPUT_FPS)
        self.assertEqual(len(av._pending_ids), 1)  # held until track consumes end
        np.testing.assert_allclose(
            np.concatenate([a[1] for a in audio]).astype(np.float32) / 32767.0,
            np.clip(self.audio, -1, 1).astype(np.float32)[:50 * CHUNK],
            atol=1e-4)
        end = [a[2] for a in audio if a[2].get("status") == "end"][0]
        av.notify(end)
        self.assertEqual(av._pending_ids, set())
        self.assertFalse(av.speaking)

    def test_wrong_kind_or_text_falls_back(self):
        av = FakeAvatar()
        self.assertFalse(self.player.maybe_play(av, "各位好", {"kind": "answer"}))
        self.assertFalse(self.player.maybe_play(av, "另一句", {"kind": "opening"}))
        self.assertEqual(av._speech_seq, 0)
        self.assertFalse(av.speaking)

    def test_per_message_voice_is_part_of_the_key(self):
        av = FakeAvatar()
        self.assertFalse(self.player.maybe_play(av, "各位好", {
            "kind": "opening", "tts": {"ref_file": "other"}}))
        self.assertTrue(self.player.maybe_play(av, "各位好", {
            "kind": "opening", "tts": {"ref_file": "v1"}}))
        av.flush_talk()

    def test_flush_stops_feeder_without_events(self):
        av = FakeAvatar()
        av._frame_queue = queue.Queue(maxsize=4)
        self.assertTrue(self.player.maybe_play(av, "各位好", {"kind": "opening"}))
        time.sleep(0.05)
        av.flush_talk()
        time.sleep(0.3)
        # Feeder may land one in-flight put after the bump; it must not refill.
        self.assertLessEqual(av._frame_queue.qsize(), 2)
        self.assertEqual(av._pending_ids, set())
        self.assertFalse(av.speaking)

    def test_newer_sentence_stops_old_feeder(self):
        av = FakeAvatar()
        # Tiny queue keeps the feeder blocked until the sentence is replaced.
        av._frame_queue = queue.Queue(maxsize=4)
        self.assertTrue(self.player.maybe_play(av, "各位好", {"kind": "opening"}))
        time.sleep(0.1)
        with av._buf_lock:
            av._speech_seq += 1
            av._sent_meta = {"_remote_speech_id": av._speech_seq}
        time.sleep(0.2)
        kinds = []
        while True:
            try:
                kinds.append(av._frame_queue.get_nowait()[0])
            except queue.Empty:
                break
        # The old clip stops promptly and never emits its sentence_end.
        self.assertNotIn("sentence_end", kinds)


    def test_procedural_presenter_skips_video_on_existing_av_clip(self):
        av = FakeAvatar()
        self.assertTrue(self.player.maybe_play(
            av, "各位好", {"kind": "opening"}, presenter="a924-glide-b"))
        items = self._drain(av, min_items=51)
        self.assertNotIn("video", [i[0] for i in items])
        audio = [i for i in items if i[0] == "audio"]
        self.assertEqual(len(audio), 50)
        self.assertEqual([a[2]["status"] for a in audio if a[2].get("status")],
                         ["start", "end"])
        self.assertEqual(items[-1][0], "sentence_end")

    def test_audio_only_clip_plays_only_for_procedural_presenter(self):
        self.store.write(kind="opening", text="小泰开场", avatar_id="a36",
                         voice="v1", audio16k=self.audio, audio_only=True)
        av = FakeAvatar()
        self.assertFalse(self.player.maybe_play(
            av, "小泰开场", {"kind": "opening"}))
        self.assertFalse(self.player.maybe_play(
            av, "小泰开场", {"kind": "opening"}, presenter="native"))
        self.assertTrue(self.player.maybe_play(
            av, "小泰开场", {"kind": "opening"}, presenter="a924-glide-b"))
        items = self._drain(av, min_items=51)
        self.assertNotIn("video", [i[0] for i in items])
        audio = [i for i in items if i[0] == "audio"]
        self.assertEqual(len(audio), 50)
        self.assertEqual([a[2]["status"] for a in audio if a[2].get("status")],
                         ["start", "end"])
        self.assertEqual(items[-1][0], "sentence_end")


if __name__ == "__main__":
    unittest.main()
