"""Review regression tests for fixed-cache keys, supersede retry and cancellation."""
from __future__ import annotations

import asyncio
import json
import os
import tempfile
import threading
import time
import unittest
import wave
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np
from aiohttp import web

from avatars import fixed_cache_admin as admin
from avatars import fixed_cache_build as build
from avatars.fixed_cache_store import SAMPLE_RATE, ClipStore
from server import fixed_cache_routes as routes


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


class BuildSupersedeRetryTest(unittest.TestCase):
    def test_superseded_join_retries_build(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = ClipStore(Path(tmp) / "cache")
            wav = Path(tmp) / "line.wav"
            with wave.open(str(wav), "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(SAMPLE_RATE)
                w.writeframes(np.zeros(SAMPLE_RATE, dtype=np.int16).tobytes())
            text = "短句"
            key = (str(store.root), "opening", text, "a36", "v1",
                   "omnitts", store.pipeline, False)
            fake = {"event": threading.Event(), "result": {
                "status": "skipped", "reason": "superseded"}}
            fake["event"].set()
            with build._BUILD_LOCKS_GUARD:
                build._BUILD_INFLIGHT[key] = fake
            try:
                result = build.build_async(
                    store, text, "opening", "a36", "v1", "omnitts",
                    tts_server="http://127.0.0.1:9",
                    render_url="http://127.0.0.1:9", wav_path=str(wav),
                    allow_live=True, audio_only=True)
            finally:
                with build._BUILD_LOCKS_GUARD:
                    if build._BUILD_INFLIGHT.get(key) is fake:
                        build._BUILD_INFLIGHT.pop(key, None)
            self.assertEqual(result["status"], "built")


class BuildBudgetTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = ClipStore(Path(self.tmp.name) / "cache")
        self.env = mock.patch.dict(os.environ, {
            "HOST_FIXED_CACHE_MAX_CLIPS": "16",
            "HOST_FIXED_CACHE_MAX_BYTES": str(32 << 20),
        }, clear=False)
        self.env.start()
        self.addCleanup(self.env.stop)
        from tts import activity
        activity.reset_for_tests()
        self.addCleanup(activity.reset_for_tests)
        self.audio = np.zeros(SAMPLE_RATE, dtype=np.float32)

    def _build(self, text="并发句", *, store=None, interactive=False,
               cancel_event=None, kind="advance", voice="v1"):
        return build.build_async(
            store or self.store, text, kind, "a36", voice, "omnitts",
            tts_server="http://127.0.0.1:9", render_url="http://127.0.0.1:9",
            allow_live=True, audio_only=True, interactive=interactive,
            cancel_event=cancel_event)

    def _run_many(self, specs):
        results = [None] * len(specs)

        def worker(i, kwargs):
            results[i] = self._build(**kwargs)

        threads = [threading.Thread(target=worker, args=(i, spec))
                   for i, spec in enumerate(specs)]
        for thread in threads:
            thread.start()
        return threads, results

    def test_different_scopes_share_single_slot_and_reject_extra_work(self):
        gate = threading.Event()
        started = threading.Event()
        active = {"n": 0, "peak": 0}
        lock = threading.Lock()

        def fake_audio(text, *args, **kwargs):
            with lock:
                active["n"] += 1
                active["peak"] = max(active["peak"], active["n"])
            started.set()
            gate.wait(3)
            with lock:
                active["n"] -= 1
            return self.audio

        with mock.patch.object(build, "_audio_from_tts", side_effect=fake_audio):
            threads, results = self._run_many(
                [dict(text=f"跨稿{i}", kind=f"kind{i}") for i in range(8)])
            self.assertTrue(started.wait(2))
            deadline = time.monotonic() + 2
            while time.monotonic() < deadline and sum(
                    1 for r in results if r and r.get("reason") == "busy") < 7:
                time.sleep(0.02)
            self.assertEqual(sum(
                1 for r in results if r and r.get("reason") == "busy"), 7)
            self.assertEqual(active["peak"], 1)
            gate.set()
            for thread in threads:
                thread.join(3)
        self.assertEqual(active["peak"], 1)
        statuses = sorted((r or {}).get("status") for r in results)
        self.assertEqual(statuses.count("built"), 1)
        self.assertEqual(statuses.count("skipped"), 7)

    def test_same_scope_eight_interactive_drafts_keep_one_build(self):
        gate = threading.Event()
        started = threading.Event()
        active = {"n": 0, "peak": 0}
        lock = threading.Lock()

        def fake_audio(text, *args, **kwargs):
            with lock:
                active["n"] += 1
                active["peak"] = max(active["peak"], active["n"])
            started.set()
            gate.wait(3)
            with lock:
                active["n"] -= 1
            return self.audio

        with mock.patch.object(build, "_audio_from_tts", side_effect=fake_audio):
            threads, results = self._run_many(
                [dict(text=f"不同稿{i}", interactive=True) for i in range(8)])
            self.assertTrue(started.wait(2))
            time.sleep(0.7)
            gate.set()
            for thread in threads:
                thread.join(3)
        self.assertEqual(active["peak"], 1)
        statuses = [(r or {}).get("status") for r in results]
        self.assertEqual(statuses.count("built"), 1)
        self.assertEqual(statuses.count("skipped"), 7)

    def test_same_key_eight_callers_synthesize_once_and_all_built(self):
        gate = threading.Event()
        started = threading.Event()
        calls = []

        def fake_audio(text, *args, **kwargs):
            calls.append(text)
            started.set()
            gate.wait(3)
            return self.audio

        with mock.patch.object(build, "_audio_from_tts", side_effect=fake_audio):
            threads, results = self._run_many(
                [dict(text="同一句") for _ in range(8)])
            self.assertTrue(started.wait(2))
            time.sleep(0.15)
            gate.set()
            for thread in threads:
                thread.join(3)
        self.assertEqual(calls, ["同一句"])
        self.assertEqual([r["status"] for r in results], ["built"] * 8)

    def test_cancelled_shared_waiter_keeps_synth_once(self):
        gate = threading.Event()
        started = threading.Event()
        first_cancel, second_cancel = threading.Event(), threading.Event()
        calls = []

        def fake_audio(text, *args, **kwargs):
            calls.append(text)
            started.set()
            gate.wait(3)
            return self.audio

        with mock.patch.object(build, "_audio_from_tts", side_effect=fake_audio):
            first = threading.Thread(target=lambda: results.append(self._build(
                "同句", interactive=True, cancel_event=first_cancel)))
            second = threading.Thread(target=lambda: results.append(self._build(
                "同句", interactive=True, cancel_event=second_cancel)))
            results = []
            first.start()
            self.assertTrue(started.wait(2))
            second.start()
            time.sleep(0.15)
            first_cancel.set()
            time.sleep(0.05)
            gate.set()
            first.join(3)
            second.join(3)
        self.assertEqual(calls, ["同句"])
        self.assertEqual([r["status"] for r in results], ["built", "built"])

    def test_newer_edit_supersedes_joined_callers_without_rebuilding_old_text(self):
        started = threading.Event()
        calls = []
        lock = threading.Lock()

        def fake_audio(text, *args, **kwargs):
            with lock:
                calls.append(text)
            if text == "旧稿":
                started.set()
                token = kwargs.get("cancel_event")
                deadline = time.monotonic() + 2
                while time.monotonic() < deadline:
                    if token is not None and token.is_set():
                        raise build.BuildCancelled("superseded")
                    time.sleep(0.005)
                raise AssertionError("old build was not superseded")
            return self.audio

        results = []

        def joined_worker():
            results.append(self._build("旧稿"))

        with mock.patch.object(build, "_audio_from_tts", side_effect=fake_audio):
            owner = threading.Thread(target=lambda: results.append(
                self._build("旧稿")))
            owner.start()
            self.assertTrue(started.wait(2))
            joined = threading.Thread(target=joined_worker)
            joined.start()
            deadline = time.monotonic() + 1
            while time.monotonic() < deadline:
                with build._BUILD_LOCKS_GUARD:
                    active = build._BUILD_ACTIVE
                    waiters = len(active["cancel"]._waiters) if active else 0
                if waiters >= 2:
                    break
                time.sleep(0.01)
            self.assertGreaterEqual(waiters, 2)
            newer = self._build("新稿", interactive=True)
            owner.join(3)
            joined.join(3)
        self.assertEqual(newer["status"], "built")
        self.assertEqual(calls, ["旧稿", "新稿"])
        self.assertEqual(
            [(r.get("status"), r.get("reason")) for r in results],
            [("skipped", "superseded"), ("skipped", "superseded")])

    def test_cancelled_slow_worker_blocks_new_draft_until_exit(self):
        gate = threading.Event()
        started = threading.Event()
        active = {"n": 0, "peak": 0}
        lock = threading.Lock()
        cancel = threading.Event()

        def fake_audio(text, *args, **kwargs):
            with lock:
                active["n"] += 1
                active["peak"] = max(active["peak"], active["n"])
            if text == "慢稿":
                started.set()
                gate.wait(3)
            with lock:
                active["n"] -= 1
            token = kwargs.get("cancel_event")
            if token is not None and token.is_set():
                raise build.BuildCancelled("superseded")
            return self.audio

        with mock.patch.object(build, "_audio_from_tts", side_effect=fake_audio):
            first = []
            t1 = threading.Thread(target=lambda: first.append(self._build(
                "慢稿", interactive=True, cancel_event=cancel)))
            t1.start()
            self.assertTrue(started.wait(2))
            cancel.set()
            t0 = time.perf_counter()
            second = self._build("第二稿", interactive=True)
            elapsed = time.perf_counter() - t0
            self.assertEqual(second["status"], "skipped")
            self.assertEqual(second.get("reason"), "busy")
            self.assertGreaterEqual(elapsed, build._SUPERSEDE_WAIT_SEC * 0.5)
            self.assertEqual(active["peak"], 1)
            gate.set()
            t1.join(3)
            after = self._build("第三稿", interactive=True)
        self.assertEqual(first[0]["status"], "skipped")
        self.assertEqual(first[0].get("reason"), "superseded")
        self.assertEqual(after["status"], "built")
        self.assertEqual(active["peak"], 1)

    def test_live_tts_cancels_running_build_before_cache_write(self):
        started = threading.Event()
        from tts import activity

        def fake_audio(text, *args, **kwargs):
            started.set()
            token = kwargs.get("cancel_event")
            deadline = time.monotonic() + 2
            while time.monotonic() < deadline:
                if token is not None and token.is_set():
                    raise build.BuildCancelled("superseded")
                time.sleep(0.01)
            return self.audio

        results = []
        with mock.patch.object(build, "_audio_from_tts", side_effect=fake_audio):
            thread = threading.Thread(target=lambda: results.append(
                self._build("直播抢占", interactive=False)))
            thread.start()
            self.assertTrue(started.wait(2))
            t0 = time.perf_counter()
            with activity.live_tts():
                pass
            elapsed = time.perf_counter() - t0
            thread.join(3)
        self.assertLess(elapsed, 0.2)
        self.assertEqual(results[0], {"status": "skipped", "reason": "superseded"})
        self.assertIsNone(self.store.lookup(
            kind="advance", text="直播抢占", avatar_id="a36", voice="v1",
            audio_only=True))

    def test_cache_identity_separates_pipeline_versions(self):
        gate = threading.Event()
        started = threading.Event()
        p1 = ClipStore(Path(self.tmp.name) / "cache", pipeline="fixed-v1")
        p2 = ClipStore(Path(self.tmp.name) / "cache", pipeline="fixed-v2")

        def fake_audio(text, *args, **kwargs):
            started.set()
            gate.wait(3)
            return self.audio

        with mock.patch.object(build, "_audio_from_tts", side_effect=fake_audio):
            first = []
            t1 = threading.Thread(target=lambda: first.append(
                self._build("同稿", store=p1)))
            t1.start()
            self.assertTrue(started.wait(2))
            with build._BUILD_LOCKS_GUARD:
                key_p1 = next(iter(build._BUILD_INFLIGHT))
            self.assertIn("fixed-v1", key_p1)
            second = self._build("同稿", store=p2)
            self.assertEqual(second["status"], "skipped")
            self.assertEqual(second.get("reason"), "busy")
            gate.set()
            t1.join(3)
            third = self._build("同稿", store=p2)
        self.assertEqual(first[0]["status"], "built")
        self.assertEqual(third["status"], "built")
        self.assertIsNotNone(p1.lookup(kind="advance", text="同稿",
                                       avatar_id="a36", voice="v1",
                                       audio_only=True))
        self.assertIsNotNone(p2.lookup(kind="advance", text="同稿",
                                       avatar_id="a36", voice="v1",
                                       audio_only=True))


class PipelineCancelCleanupTest(unittest.TestCase):
    def test_slow_render_waits_for_worker_before_cleanup(self):
        import avatars.fixed_cache_pipeline as fp

        started, release = threading.Event(), threading.Event()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        workdir = str(Path(tmp.name) / "work")
        os.makedirs(workdir)
        cancel = threading.Event()
        result = {}

        class Resp:
            status_code = 200
            content = b"mp4"
            text = ""
            def __enter__(self): return self
            def __exit__(self, *a): return False

        def fake_post(url, **kwargs):
            if url.endswith("/render"):
                started.set()
                release.wait(3)
            return Resp()

        def fake_stream(text, tts, voice, language, task_type, initial_frames,
                        timeout, on_chunk=None, **kwargs):
            audio = np.zeros(fp.SAMPLE_RATE, dtype=np.float32)
            if on_chunk is not None:
                on_chunk(0, audio.size, audio,
                         np.zeros(0, dtype=np.float32))
            return audio

        def run():
            try:
                fp.synth_and_render(
                    "一句测试台词。", tts_server="http://tts.invalid",
                    voice="v1", language="Chinese", task_type="Base",
                    initial_frames=12, render_url="http://render.invalid",
                    cancel_event=cancel)
            except Exception as exc:  # noqa: BLE001
                result["error"] = exc

        with mock.patch.object(fp.tempfile, "mkdtemp", return_value=workdir), \
                mock.patch.object(fp, "render_urls", return_value=["http://render.invalid"]), \
                mock.patch.object(fp, "stream_tts_16k", side_effect=fake_stream), \
                mock.patch.object(fp, "concat_chunks", return_value=1), \
                mock.patch("requests.post", side_effect=fake_post):
            t = threading.Thread(target=run)
            t.start()
            self.assertTrue(started.wait(2))
            cancel.set()
            time.sleep(0.1)
            self.assertTrue(t.is_alive(), "cancel returned before render worker exited")
            self.assertTrue(os.path.isdir(workdir))
            release.set()
            t.join(3)
        self.assertFalse(t.is_alive())
        self.assertIsInstance(result.get("error"), fp.PipelineCancelled)
        self.assertFalse(os.path.exists(workdir),
                         "workdir removed while worker still writing")

    def test_split_render_workers_exit_before_cleanup(self):
        import avatars.fixed_cache_pipeline as fp

        started, release = threading.Event(), threading.Event()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        workdir = str(Path(tmp.name) / "work")
        os.makedirs(workdir)
        cancel = threading.Event()
        result = {}

        class Resp:
            status_code = 200
            content = b"mp4"
            text = ""
            def __enter__(self): return self
            def __exit__(self, *a): return False

        def fake_post(url, **kwargs):
            if url.endswith("/render"):
                started.set()
                release.wait(3)
            return Resp()

        def fake_stream(text, *args, **kwargs):
            return np.zeros(fp.SAMPLE_RATE, dtype=np.float32)

        def run():
            try:
                fp.synth_and_render_split(
                    "第一句测试台词。第二句测试台词。",
                    tts_server="http://tts.invalid", voice="v1",
                    language="Chinese", task_type="Base", initial_frames=12,
                    render_url="http://render.invalid", workers=2,
                    cancel_event=cancel)
            except Exception as exc:  # noqa: BLE001
                result["error"] = exc

        with mock.patch.object(fp.tempfile, "mkdtemp", return_value=workdir), \
                mock.patch.object(fp, "split_sentences",
                                  return_value=["第一句测试台词。", "第二句测试台词。"]), \
                mock.patch.object(fp, "render_urls", return_value=["http://render.invalid"]), \
                mock.patch.object(fp, "stream_tts_16k", side_effect=fake_stream), \
                mock.patch.object(fp, "concat_chunks", return_value=1), \
                mock.patch("requests.post", side_effect=fake_post):
            t = threading.Thread(target=run)
            t.start()
            self.assertTrue(started.wait(2))
            cancel.set()
            time.sleep(0.1)
            self.assertTrue(t.is_alive(), "cancel returned before split render workers exited")
            self.assertTrue(os.path.isdir(workdir))
            release.set()
            t.join(3)
        self.assertFalse(t.is_alive())
        self.assertIsInstance(result.get("error"), fp.PipelineCancelled)
        self.assertFalse(os.path.exists(workdir),
                         "workdir removed while split worker still writing")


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
