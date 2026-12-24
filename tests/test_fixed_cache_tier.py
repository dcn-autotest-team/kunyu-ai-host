"""Fixed-cache tiering, live-TTS yield, estimate payload and pipeline tail tests."""
from __future__ import annotations

import io
import json
import os
import tempfile
import threading
import time
import unittest
import wave
from pathlib import Path
from unittest import mock

import numpy as np

from avatars import fixed_cache_build as build
from avatars import fixed_cache_pipeline as fp
from avatars import fixed_cache_prebuild as prebuild_mod
from avatars.fixed_cache_store import SAMPLE_RATE, ClipStore
from server import fixed_cache_routes as routes
from tts import activity


def _wav(path: Path, seconds: float = 1.0) -> str:
    pcm = (np.zeros(int(SAMPLE_RATE * seconds), dtype=np.float32) * 32767).astype(np.int16)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SAMPLE_RATE)
        w.writeframes(pcm.tobytes())
    return str(path)


def _mp4(n_audio_samples: int = SAMPLE_RATE) -> bytes:
    from tests.test_fixed_cache import _make_mp4
    return _make_mp4(n_audio_samples)


class TierBuildTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = ClipStore(str(Path(self.tmp.name) / "cache"))
        activity.reset_for_tests()
        self.addCleanup(activity.reset_for_tests)
        self.env = mock.patch.dict(os.environ, {
            "HOST_FIXED_CACHE_MAX_CLIPS": "8",
            "HOST_FIXED_CACHE_MAX_BYTES": str(32 << 20),
            "KUNYU_FIXED_CACHE_SPLIT_WORKERS": "6",
            "KUNYU_FIXED_CACHE_RENDER_URLS": "http://r1,http://r2",
        }, clear=False)
        self.env.start()
        self.addCleanup(self.env.stop)

    def _build(self, text, **kwargs):
        params = dict(
            tts_server="http://127.0.0.1:9", render_url="http://127.0.0.1:9",
            allow_live=True, audio_only=True)
        params.update(kwargs)
        return build.build_async(self.store, text, "advance", "a36", "v1",
                                 "omnitts", **params)

    def test_short_line_direct_whole_synthesis(self):
        audio = np.zeros(SAMPLE_RATE, dtype=np.float32)
        with mock.patch.object(build, "_stream_render_enabled", return_value=True), \
                mock.patch.object(build, "_audio_from_tts", return_value=audio) as direct, \
                mock.patch.object(build, "render_mp4", return_value=(_mp4(), 0.1)), \
                mock.patch.object(build, "_tts_and_render_pipelined",
                                  side_effect=AssertionError("pipeline called")):
            res = self._build("短句" * 10, audio_only=False)
        self.assertEqual(res["status"], "built", res)
        self.assertEqual(res["strategy"], "direct")
        self.assertEqual(res["tier"], "short")
        direct.assert_called_once()

    def test_long_line_uses_split_parallel_pipeline(self):
        text = "长" * 120
        audio = np.zeros(SAMPLE_RATE * 2, dtype=np.float32)
        with mock.patch.object(build, "_stream_render_enabled", return_value=True), \
                mock.patch.object(build, "_audio_from_tts",
                                  side_effect=AssertionError("direct called")), \
                mock.patch.object(build, "_tts_and_render_pipelined",
                                  return_value=(audio, _mp4(2 * SAMPLE_RATE),
                                                {"pipelined": True})) as pipe:
            res = self._build(text, audio_only=False)
        self.assertEqual(res["status"], "built", res)
        self.assertEqual(res["strategy"], "split_parallel")
        self.assertEqual(res["tier"], "medium")
        pipe.assert_called_once()

    def test_long_audio_only_uses_split_audio(self):
        text = "长" * 120
        audio = np.zeros(SAMPLE_RATE * 2, dtype=np.float32)
        with mock.patch.object(build, "_stream_render_enabled", return_value=True), \
                mock.patch.object(build, "_audio_from_tts",
                                  side_effect=AssertionError("direct called")), \
                mock.patch.object(build, "_split_audio",
                                  return_value=(audio, {"pipelined": True})) as split:
            res = self._build(text, audio_only=True)
        self.assertEqual(res["status"], "built", res)
        self.assertEqual(res["strategy"], "split_audio")
        split.assert_called_once()

    def test_build_waits_for_live_tts_before_synthesizing(self):
        audio = np.zeros(SAMPLE_RATE, dtype=np.float32)
        called = threading.Event()
        results = []

        def fake_audio(*args, **kwargs):
            called.set()
            return audio

        with mock.patch.object(build, "_stream_render_enabled", return_value=True), \
                mock.patch.object(build, "_audio_from_tts", side_effect=fake_audio):
            with activity.live_tts():
                t = threading.Thread(target=lambda: results.append(
                    self._build("短句", audio_only=True)))
                t.start()
                time.sleep(0.15)
                self.assertFalse(called.is_set())
            t.join(3.0)
        self.assertTrue(called.is_set())
        self.assertEqual(results[0]["status"], "built", results)

    def test_cancelled_while_live_tts_waiting_skips(self):
        cancel = threading.Event()
        with activity.live_tts():
            cancel.set()
            res = self._build("短句", audio_only=True, interactive=True,
                              cancel_event=cancel)
        self.assertEqual(res, {"status": "skipped", "reason": "superseded"})


class EstimatePayloadTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cache = str(Path(self.tmp.name) / "cache")
        self.env = mock.patch.dict(os.environ, {
            "KUNYU_FIXED_CACHE_SPLIT_WORKERS": "6",
            "KUNYU_FIXED_CACHE_RENDER_URLS": "http://r1,http://r2",
        }, clear=False)
        self.env.start()
        self.addCleanup(self.env.stop)

    def _payload(self, text, audio_only=False):
        with mock.patch.object(build, "_stream_render_enabled", return_value=True):
            return routes._fixed_cache_estimate_payload(
                kind="advance", text=text, avatar_id="a36", voice="v1",
                audio_only=audio_only, cache_dir=self.cache, tts_engine="omnitts")

    def test_uncached_long_line_streams_live(self):
        data = self._payload("长" * 310)
        self.assertFalse(data["cached"])
        self.assertTrue(data["streaming_playback"])
        self.assertEqual(data["playback"], "live_stream")
        self.assertEqual(data["tier"], "long")
        self.assertEqual(data["strategy"], "live_stream")
        self.assertEqual(data["estimated_ready_s"], 0.0)
        self.assertGreaterEqual(data["estimated_first_sound_s"], 2.5)
        self.assertIn("边生成边播", data["message"])

    def test_uncached_short_line_keeps_whole_clip_estimate(self):
        data = self._payload("短句")
        self.assertFalse(data["cached"])
        self.assertFalse(data["streaming_playback"])
        self.assertEqual(data["playback"], "whole_clip")
        self.assertEqual(data["tier"], "short")
        self.assertGreater(data["estimated_ready_s"], 1.0)
        self.assertIn("预计生成", data["message"])

    def test_cached_long_line_reports_ready_without_streaming(self):
        text = "长" * 310
        store = ClipStore(self.cache)
        store.write(kind="advance", text=text, avatar_id="a36", voice="v1",
                    audio16k=np.zeros(SAMPLE_RATE, dtype=np.float32),
                    mp4_bytes=None, tts_engine="omnitts", audio_only=True,
                    verify_video=False)
        data = self._payload(text, audio_only=True)
        self.assertTrue(data["cached"])
        self.assertFalse(data["streaming_playback"])
        self.assertEqual(data["playback"], "whole_clip")
        self.assertEqual(data["strategy"], "cache_hit")
        self.assertEqual(data["estimated_ready_s"], 0.0)
        self.assertIn("已就绪", data["message"])

    def test_cached_line_reports_ready(self):
        text = "短句"
        store = ClipStore(self.cache)
        store.write(kind="advance", text=text, avatar_id="a36", voice="v1",
                    audio16k=np.zeros(SAMPLE_RATE, dtype=np.float32),
                    mp4_bytes=None, tts_engine="omnitts", audio_only=True,
                    verify_video=False)
        data = self._payload(text, audio_only=True)
        self.assertTrue(data["cached"])
        self.assertEqual(data["estimated_ready_s"], 0.0)
        self.assertEqual(data["estimated_first_sound_s"], 0.3)
        self.assertIn("已就绪", data["message"])


class LineRouteLiveStreamTest(unittest.IsolatedAsyncioTestCase):
    class _Request:
        headers = {}
        transport = None

        def __init__(self, body):
            self._body = body
            self.app = mock.MagicMock()

        async def json(self):
            return self._body

    async def test_long_line_returns_stream_live_without_building(self):
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(routes, "_authorized", return_value=True), \
                mock.patch.object(routes, "_fixed_cache_kinds", return_value=("advance",)), \
                mock.patch.object(routes, "_fixed_cache_target", return_value=("a36", "v1")), \
                mock.patch.object(routes, "_fixed_cache_audio_only", return_value=False), \
                mock.patch.object(routes, "_fixed_cache_runtime", return_value={"cache_dir": tmp}), \
                mock.patch.object(routes, "_fixed_cache_engine", return_value="omnitts"), \
                mock.patch.object(activity, "live_tts_active", return_value=False), \
                mock.patch.object(build, "build_async", side_effect=AssertionError("build called")):
            resp = await routes.show_fixed_cache_line_post(
                self._Request({"kind": "advance", "text": "长" * 310}))
        data = json.loads(resp.body)["data"]
        self.assertEqual(data["status"], "stream_live")
        self.assertEqual(data["strategy"], "live_stream")
        self.assertTrue(data["streaming_playback"])
        self.assertFalse(data["cached"])

    async def test_short_line_still_builds_cache(self):
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(routes, "_authorized", return_value=True), \
                mock.patch.object(routes, "_fixed_cache_kinds", return_value=("advance",)), \
                mock.patch.object(routes, "_fixed_cache_target", return_value=("a36", "v1")), \
                mock.patch.object(routes, "_fixed_cache_audio_only", return_value=True), \
                mock.patch.object(routes, "_fixed_cache_engine", return_value="omnitts"), \
                mock.patch.object(routes, "_fixed_cache_runtime", return_value={
                    "cache_dir": tmp, "tts_server": "http://tts", "render_url": "http://r",
                    "language": "Chinese", "task_type": "Base", "initial_frames": 8}), \
                mock.patch.object(activity, "live_tts_active", return_value=False), \
                mock.patch.object(build, "build_async", return_value={
                    "status": "built", "strategy": "direct"}) as built:
            resp = await routes.show_fixed_cache_line_post(
                self._Request({"kind": "advance", "text": "短句"}))
        data = json.loads(resp.body)["data"]
        self.assertEqual(data["status"], "built")
        self.assertFalse(data["streaming_playback"])
        built.assert_called_once()

    async def test_short_line_while_live_tts_active_streams_live(self):
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(routes, "_authorized", return_value=True), \
                mock.patch.object(routes, "_fixed_cache_kinds", return_value=("advance",)), \
                mock.patch.object(routes, "_fixed_cache_target", return_value=("a36", "v1")), \
                mock.patch.object(routes, "_fixed_cache_audio_only", return_value=False), \
                mock.patch.object(routes, "_fixed_cache_engine", return_value="omnitts"), \
                mock.patch.object(routes, "_fixed_cache_runtime", return_value={"cache_dir": tmp}), \
                mock.patch.object(activity, "live_tts_active", return_value=True), \
                mock.patch.object(build, "build_async", side_effect=AssertionError("build called")):
            resp = await routes.show_fixed_cache_line_post(
                self._Request({"kind": "advance", "text": "短句"}))
        data = json.loads(resp.body)["data"]
        self.assertEqual(data["status"], "stream_live")
        self.assertEqual(data["tier"], "short")
        self.assertFalse(data["cached"])



class PipelineGateTest(unittest.TestCase):
    def test_live_tts_active_blocks_tts_post_until_idle(self):
        posted = threading.Event()
        entered = threading.Event()

        class Resp:
            status_code = 200
            headers = {"Content-Type": "audio/wav"}
            text = ""
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False
            def raise_for_status(self):
                return None
            def iter_content(self, chunk_size=None):
                yield b"\x00" * 44

        def fake_post(*a, **k):
            posted.set()
            return Resp()

        def worker():
            entered.set()
            fp.stream_tts_16k("测试", "http://tts.invalid", "v1", "Chinese",
                              "Base", 12, 10, on_chunk=None)

        with mock.patch("requests.post", side_effect=fake_post):
            with activity.live_tts():
                t = threading.Thread(target=worker)
                t.start()
                self.assertTrue(entered.wait(1.0))
                time.sleep(0.15)
                self.assertFalse(posted.is_set())
            t.join(2.0)
        self.assertTrue(posted.is_set())

    def test_cancelled_gate_raises_pipeline_cancelled(self):
        cancel = threading.Event()
        cancel.set()
        with activity.live_tts():
            with self.assertRaises(fp.PipelineCancelled):
                fp.stream_tts_16k("测试", "http://tts.invalid", "v1", "Chinese",
                                  "Base", 12, 10, cancel_event=cancel)


@unittest.skipUnless(
    __import__("importlib").util.find_spec("numpy") is not None, "numpy missing")
class StreamHoldbackTest(unittest.TestCase):
    def test_stream_tts_holds_back_min_tail(self):
        import numpy as np
        sr = fp.SRC_SR
        n = int(4.2 * sr)
        pcm = (np.zeros(n, dtype="<i2")).tobytes()
        raw = b"RIFF" + b"\x00" * 36 + b"data" + pcm

        class Resp:
            status_code = 200
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False
            def raise_for_status(self):
                return None
            def iter_content(self, chunk_size=None):
                for i in range(0, len(raw), 8000):
                    yield raw[i:i + 8000]

        def fake_resample(samples, sr_in, sr_out=fp.SAMPLE_RATE):
            if sr_in == sr_out:
                return samples
            m = max(1, int(len(samples) * sr_out / sr_in))
            idx = np.linspace(0, len(samples) - 1, m).astype(int)
            return np.asarray(samples, dtype=np.float32)[idx]

        spans = []

        def on_chunk(start16, end16, seg, ctx):
            spans.append((end16 - start16) / float(fp.SAMPLE_RATE))

        with mock.patch("requests.post", return_value=Resp()), \
                mock.patch.object(fp, "resample", side_effect=fake_resample):
            fp.stream_tts_16k("测试", "http://tts.invalid", "v1", "Chinese",
                              "Base", 12, 10, on_chunk=on_chunk)
        self.assertGreaterEqual(len(spans), 1)
        self.assertGreaterEqual(min(spans), fp.MIN_TAIL_SEC)


class SplitTailHoldbackTest(unittest.TestCase):
    def test_no_tiny_tail_chunk_sent_to_render(self):
        # 4.1 s total: old code emitted 4.0 s + 0.1 s (render 500 on <0.2 s).
        parts = ["甲" * 10, "乙" * 10]
        audio = [np.full(int(4.0 * SAMPLE_RATE), 0.1, dtype=np.float32),
                 np.full(int(0.1 * SAMPLE_RATE), 0.1, dtype=np.float32)]
        posted = []

        class Resp:
            status_code = 200
            content = b"mp4"
            text = ""

        def fake_post(url, data=None, headers=None, timeout=None, **kw):
            if url.endswith("/render"):
                posted.append((data, dict(headers or {})))
            return Resp()

        def fake_concat(paths, audio16k, out_path):
            Path(out_path).write_bytes(b"final-mp4")
            return len(paths)

        with mock.patch.object(fp, "split_sentences", return_value=parts), \
                mock.patch.object(fp, "_sentence_audio",
                                  side_effect=lambda *a, **k: audio.pop(0)), \
                mock.patch.object(fp, "render_urls", return_value=["http://r1"]), \
                mock.patch("requests.post", side_effect=fake_post), \
                mock.patch.object(fp, "concat_chunks", side_effect=fake_concat):
            res = fp.synth_and_render_split(
                "".join(parts), tts_server="http://tts.invalid", voice="v1",
                workers=2)
        self.assertTrue(res["stats"]["pipelined"], res["stats"])
        self.assertEqual(len(posted), 1)
        durations = []
        for data, _headers in posted:
            with wave.open(io.BytesIO(data), "rb") as w:
                durations.append(w.getnframes() / float(w.getframerate()))
        self.assertGreaterEqual(min(durations), fp.MIN_TAIL_SEC)


class PrebuildLiveGateTest(unittest.TestCase):
    def test_prebuild_wait_rechecks_guard_so_cancel_stops_promptly(self):
        with tempfile.TemporaryDirectory() as tmp:
            calls = []
            synth_called = []

            def guard(app_url, allow_unknown):
                calls.append((app_url, allow_unknown))
                if len(calls) >= 2:
                    raise RuntimeError("cancelled")
                return {"ok": True}

            def synth(_text):
                synth_called.append(_text)
                raise AssertionError("synth called during cancelled wait")

            activity.reset_for_tests()
            self.addCleanup(activity.reset_for_tests)
            with activity.live_tts():
                with self.assertRaises(RuntimeError):
                    prebuild_mod.prebuild(
                        avatar_id="a36", voice="v1",
                        items=[{"kind": "advance", "text": "长句"}],
                        cache_dir=tmp, synth_fn=synth,
                        render_fn=lambda a: (b"", 0.0),
                        guard_fn=guard, app_url="http://x",
                        no_idle_guard=False, dry_run=False, prune=False,
                        audio_only=True)
        self.assertGreaterEqual(len(calls), 2)
        self.assertEqual(synth_called, [])


if __name__ == "__main__":
    unittest.main()
