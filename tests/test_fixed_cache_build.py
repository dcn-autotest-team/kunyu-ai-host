"""Offline tests for interactive fixed-cache building (no TTS/render service)."""
from __future__ import annotations

import tempfile
import threading
import time
import unittest
import wave
from pathlib import Path
from unittest import mock

import numpy as np

from avatars import fixed_cache_build as build
from avatars.fixed_cache_store import ClipStore, SAMPLE_RATE


def _wav(path: Path, seconds: float = 1.0) -> str:
    pcm = (np.zeros(int(SAMPLE_RATE * seconds), dtype=np.float32) * 32767).astype(np.int16)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SAMPLE_RATE)
        w.writeframes(pcm.tobytes())
    return str(path)


class _Response:
    def __init__(self, chunks):
        self.chunks = list(chunks)
        self.headers = {"Content-Type": "audio/wav"}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def raise_for_status(self):
        return None

    def iter_content(self, chunk_size=None):
        for chunk in self.chunks:
            if chunk:
                yield chunk


class SynthTtsTest(unittest.TestCase):
    def test_placeholder_voice_is_rejected_before_http(self):
        with mock.patch("requests.post") as post:
            with self.assertRaises(ValueError):
                build.synth_tts("你好", "http://tts", "vivian", "Chinese", "Base", 8)
        post.assert_not_called()

    def test_sends_token_cap_and_stops_on_cancel(self):
        from tts.omnitts import server_token_cap
        cancel = threading.Event()
        calls = []

        def fake_post(url, json=None, **kwargs):
            calls.append((url, dict(json or {})))
            cancel.set()
            return _Response([b"a", b"b"])

        with mock.patch("requests.post", side_effect=fake_post):
            with self.assertRaises(build.BuildCancelled):
                build.synth_tts("这是一句测试文本。", "http://tts", "zh_meet_m01",
                                "Chinese", "Base", 8, cancel_event=cancel)
        self.assertEqual(len(calls), 1)
        body = calls[0][1]
        self.assertEqual(body["voice"], "zh_meet_m01")
        self.assertEqual(body["max_new_tokens"], server_token_cap("这是一句测试文本。"))


class BuildAsyncTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.cache = str(self.root / "cache")
        self.store = ClipStore(self.cache)
        self.wav = _wav(self.root / "line.wav")
        self.env = mock.patch.dict("os.environ", {
            "HOST_FIXED_CACHE_MAX_CLIPS": "8",
            "HOST_FIXED_CACHE_MAX_BYTES": str(32 << 20),
        }, clear=False)
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def _build(self, text="固定台词", **kwargs):
        params = dict(
            tts_server="http://127.0.0.1:9", render_url="http://127.0.0.1:9",
            wav_path=self.wav, allow_live=True, audio_only=True,
        )
        params.update(kwargs)
        return build.build_async(self.store, text, "opening", "a36", "v1",
                                 "omnitts", **params)

    def test_audio_only_skips_render_and_prunes(self):
        with mock.patch.object(build, "render_mp4",
                               side_effect=AssertionError("render called")):
            first = self._build("第一句")
            time.sleep(0.01)
            second = self._build("第二句", max_clips=1)
        self.assertEqual(first["status"], "built")
        self.assertTrue(first["audio_only"])
        self.assertEqual(second["status"], "built")
        self.assertEqual(second["prune"]["remaining"], 1)
        self.assertEqual(self.store.stats()["clips"], 1)
        clip = self.store.lookup(kind="opening", text="第二句",
                                 avatar_id="a36", voice="v1", audio_only=True)
        self.assertIsNotNone(clip)
        self.assertFalse(clip.video_path.exists())

    def test_same_key_concurrent_builds_only_synth_once(self):
        calls = []
        gate = threading.Event()

        def fake_audio(text, *args, **kwargs):
            calls.append(text)
            gate.wait(2)
            return np.zeros(SAMPLE_RATE, dtype=np.float32)

        results = []
        with mock.patch.object(build, "_audio_from_tts", side_effect=fake_audio):
            threads = [threading.Thread(target=lambda: results.append(
                self._build("并发句", wav_path=None))) for _ in range(2)]
            for thread in threads:
                thread.start()
            time.sleep(0.05)
            gate.set()
            for thread in threads:
                thread.join(3)
        self.assertEqual(calls, ["并发句"])
        self.assertEqual(len(results), 2)
        self.assertEqual({r["status"] for r in results}, {"built"})

    def test_interactive_new_text_supersedes_old_line(self):
        old_started = threading.Event()
        old_result = []
        cancel = threading.Event()

        def fake_audio(text, *args, cancel_event=None, **kwargs):
            if text == "旧台词":
                old_started.set()
                if cancel_event is not None:
                    cancel_event.wait(2)
                    if cancel_event.is_set():
                        raise build.BuildCancelled("superseded")
                return np.zeros(SAMPLE_RATE, dtype=np.float32)
            return np.zeros(SAMPLE_RATE, dtype=np.float32)

        with mock.patch.object(build, "_audio_from_tts", side_effect=fake_audio):
            thread = threading.Thread(target=lambda: old_result.append(self._build(
                "旧台词", wav_path=None, interactive=True, cancel_event=cancel)))
            thread.start()
            self.assertTrue(old_started.wait(2))
            new_result = self._build("新台词", wav_path=None, interactive=True)
            thread.join(3)
        self.assertEqual(old_result[0]["status"], "skipped")
        self.assertEqual(new_result["status"], "built")
        self.assertIsNotNone(self.store.lookup(
            kind="opening", text="新台词", avatar_id="a36", voice="v1",
            audio_only=True))
        self.assertIsNone(self.store.lookup(
            kind="opening", text="旧台词", avatar_id="a36", voice="v1",
            audio_only=True))

    def test_audio_only_reuses_existing_av_clip(self):
        from tests.test_fixed_cache import _make_mp4
        mp4 = _make_mp4(SAMPLE_RATE)
        with mock.patch.object(build, "render_mp4", return_value=(mp4, 0.0)):
            av = self._build("已有视频", audio_only=False)
        self.assertEqual(av["status"], "built", av)
        self.assertFalse(av["audio_only"])
        with mock.patch.object(build, "_audio_from_tts",
                               side_effect=AssertionError("tts called")):
            reused = self._build("已有视频", audio_only=True, wav_path=None)
        self.assertEqual(reused["status"], "hit")
        self.assertFalse(reused["audio_only"])


if __name__ == "__main__":
    unittest.main()
