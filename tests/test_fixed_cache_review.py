"""Review regression tests for fixed-cache keys, supersede retry and cancellation."""
from __future__ import annotations

import asyncio
import json
import os
import tempfile
import threading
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
                   "omnitts", False)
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
