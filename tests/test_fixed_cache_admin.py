"""固定台词缓存状态/手动预热（#346）：store 真读写 + aiohttp，不连 150。

覆盖：
- 状态判定：无源文本、未预热、部分、已预热、上次失败原因；
- 预热：202 立即返回、运行中幂等、失败可重试、完成后 prepared 增长；
- 反向：非法 avatar/voice 400、未知组合 200 未预热、无源文本 409、未授权 401；
- 并发：预热合成阻塞时，保存节目单仍立即返回；
- 降噪：同一 avatar+voice 的状态/播放告警恰好 1 条，不同组合各 1 条。

这里的合成/渲染是 stubbed 的（不连 8002/18830）；只验证状态判定、任务编排、
幂等、告警降噪与不阻塞，不验证真实首声延迟。
"""
from __future__ import annotations

import asyncio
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
from aiohttp.test_utils import TestClient, TestServer

from avatars.fixed_cache_admin import PrewarmService, reset_warnonce
from avatars.fixed_cache_player import CachedClipPlayer
from avatars.fixed_cache_store import SAMPLE_RATE, ClipStore
from server import fixed_cache_routes
from server.fixed_cache_routes import setup_fixed_cache_routes
from tests.test_fixed_cache import _make_mp4

LINES = (
    [{"kind": "opening", "text": "开场第%d句" % i} for i in range(1, 8)]
    + [{"kind": "closing", "text": "结束第%d句" % i} for i in range(1, 7)]
)
KINDS = ("opening", "closing")
AUDIO_SEC = 1.0  # _make_mp4() floors n//16000*fps; <1s yields 1 frame and fails validation
AVATAR = "a36"
SOURCE_VOICE = "zh_meet_m01"
NEW_VOICE = "zh_spark_yanglan"


def _audio():
    return np.zeros(int(SAMPLE_RATE * AUDIO_SEC), dtype=np.float32)


def _write_clip(store, *, avatar, voice, kind, text, force=True):
    audio = _audio()
    store.write(kind=kind, text=text, avatar_id=avatar, voice=voice,
                audio16k=audio, mp4_bytes=_make_mp4(audio.size), force=force)


def _seed(store, voice, avatar=AVATAR, start=0, stop=None):
    for line in LINES[start:stop]:
        _write_clip(store, avatar=avatar, voice=voice, **line)


def _synth(text):
    return _audio()


def _render(audio):
    return _make_mp4(audio.size), 0.01


def _guard_ok(app_url, allow_unknown):
    return {"ok": True, "running": False, "state": "idle"}


def _wait_job(job, timeout=20.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if job.state != "running":
            return job
        time.sleep(0.02)
    raise AssertionError("prewarm did not finish within %.1fs" % timeout)


class PrewarmServiceTest(unittest.TestCase):
    def setUp(self):
        reset_warnonce()
        self.tmp = tempfile.TemporaryDirectory()
        self.cache = str(Path(self.tmp.name) / "cache")
        self.store = ClipStore(self.cache)

    def tearDown(self):
        self.tmp.cleanup()
        reset_warnonce()

    def _status(self, service, voice, avatar=AVATAR):
        return service.status(avatar_id=avatar, voice=voice, kinds=KINDS,
                              cache_dir=self.cache, tts_engine="omnitts")

    def _start(self, service, voice=NEW_VOICE, items=None, *, synth=_synth,
               force=False, max_failures=3):
        return service.start(
            avatar_id=AVATAR, voice=voice, items=items if items is not None else LINES,
            kinds=KINDS, cache_dir=self.cache, tts_engine="omnitts",
            synth_fn=synth, render_fn=_render, guard_fn=_guard_ok,
            force=force, max_failures=max_failures)

    def test_no_source_lines_is_not_an_error(self):
        data = self._status(PrewarmService(), NEW_VOICE, avatar="tpl_missing")
        self.assertEqual(data["expected"], 0)
        self.assertEqual(data["prepared"], 0)
        self.assertEqual(data["state"], "no_source")
        self.assertFalse(data["first_sound_slow"])
        self.assertEqual(data["voices"], {})

    def test_empty_then_partial_then_ready_counts(self):
        _seed(self.store, SOURCE_VOICE)
        service = PrewarmService()
        data = self._status(service, NEW_VOICE)
        self.assertEqual((data["expected"], data["prepared"]), (13, 0))
        self.assertEqual((data["state"], data["missing"]), ("empty", 13))
        self.assertTrue(data["first_sound_slow"])
        self.assertEqual(data["voices"], {SOURCE_VOICE: 13})
        self.assertEqual(len(data["missing_lines"]), 13)
        self.assertIn(LINES[0], data["missing_lines"])

        _seed(self.store, NEW_VOICE, stop=5)
        data = self._status(service, NEW_VOICE)
        self.assertEqual((data["state"], data["prepared"], data["missing"]),
                         ("partial", 5, 8))

        _seed(self.store, NEW_VOICE, start=5)
        data = self._status(service, NEW_VOICE)
        self.assertEqual((data["state"], data["prepared"], data["missing"]),
                         ("ready", 13, 0))
        self.assertFalse(data["first_sound_slow"])
        self.assertIsNone(data["last_error"])

    def test_prewarm_is_idempotent_while_running(self):
        _seed(self.store, SOURCE_VOICE)
        gate = threading.Event()

        def synth(text):
            assert gate.wait(10), "test gate never opened"
            return _audio()

        service = PrewarmService()
        first = self._start(service, synth=synth)
        self.assertEqual(first["state"], "running")
        self.assertFalse(first["already_running"])
        second = self._start(service, synth=synth)
        self.assertEqual((second["task_id"], second["already_running"]),
                         (first["task_id"], True))
        self.assertTrue(self._status(service, NEW_VOICE)["running"])
        gate.set()
        job = _wait_job(service._job_for(AVATAR, NEW_VOICE))
        self.assertEqual((job.state, job.built, job.skipped), ("done", 13, 0))
        data = self._status(service, NEW_VOICE)
        self.assertEqual((data["state"], data["prepared"]), ("ready", 13))
        self.assertFalse(data["running"])

    def test_failed_prewarm_reports_reason_and_can_be_retried(self):
        _seed(self.store, SOURCE_VOICE)

        def broken(text):
            raise RuntimeError("tts down")

        service = PrewarmService()
        first = self._start(service, synth=broken, max_failures=2)
        job = _wait_job(service._job_for(AVATAR, NEW_VOICE))
        self.assertEqual(job.state, "failed")
        self.assertIn("2 consecutive failures", job.error)
        data = self._status(service, NEW_VOICE)
        self.assertEqual(data["last_error"], job.error)
        self.assertEqual((data["state"], data["prepared"]), ("empty", 0))
        self.assertEqual(job.failed, 2)

        second = self._start(service)
        self.assertNotEqual(second["task_id"], first["task_id"])
        self.assertFalse(second["already_running"])
        job = _wait_job(service._job_for(AVATAR, NEW_VOICE))
        self.assertEqual((job.state, job.built), ("done", 13))
        self.assertEqual(self._status(service, NEW_VOICE)["state"], "ready")

    def test_existing_clips_are_skipped_unless_forced(self):
        _seed(self.store, SOURCE_VOICE)
        _seed(self.store, NEW_VOICE, stop=3)
        service = PrewarmService()
        self._start(service)
        job = _wait_job(service._job_for(AVATAR, NEW_VOICE))
        self.assertEqual((job.built, job.skipped), (10, 3))
        self._start(service, force=True)
        job = _wait_job(service._job_for(AVATAR, NEW_VOICE))
        self.assertEqual((job.built, job.skipped), (13, 0))

    def test_status_and_player_share_one_warning_per_pair(self):
        _seed(self.store, SOURCE_VOICE)
        service = PrewarmService()
        player = CachedClipPlayer(self.store, avatar_id=AVATAR, voice=NEW_VOICE,
                                  kinds=KINDS)
        with mock.patch("utils.logger.logger") as fake:
            for _ in range(5):
                self._status(service, NEW_VOICE)
            self.assertEqual(len(fake.warning.call_args_list), 1)
            self.assertIn("not fully cached for voice", fake.warning.call_args.args[0])
            # 播放路径共用同一 warn-once：同一组合不再重复。
            self.assertFalse(player.maybe_play(object(), LINES[0]["text"],
                                               {"kind": "opening"}))
            self.assertEqual(len(fake.warning.call_args_list), 1)
            # 不同组合各自一条。
            self._status(service, "zh_spark_other")
            self.assertEqual(len(fake.warning.call_args_list), 2)
            self.assertFalse(player.maybe_play(object(), LINES[0]["text"],
                                               {"kind": "opening"}))
            self.assertEqual(len(fake.warning.call_args_list), 2)


class FixedCacheRoutesTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        reset_warnonce()
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.cache = str(self.root / "cache")
        self.store = ClipStore(self.cache)
        _seed(self.store, SOURCE_VOICE)
        self._env = mock.patch.dict(os.environ, {
            "HOST_FIXED_CACHE_DIR": self.cache,
            "KUNYU_PROGRAMME_PATH": str(self.root / "show" / "programme.json"),
        }, clear=False)
        self._env.start()
        self.synth_fn = _synth
        self.app = web.Application()
        self.app["opt"] = SimpleNamespace(
            avatar_id=AVATAR, REF_FILE=SOURCE_VOICE, tts="omnitts",
            TTS_SERVER="http://127.0.0.1:9", render_url="http://127.0.0.1:9",
            omni_tts_language="Auto", omni_tts_task_type="Base",
            omni_tts_initial_codec_chunk_frames=0)
        setup_fixed_cache_routes(self.app)
        from server.programme_routes import setup_programme_routes
        setup_programme_routes(self.app)
        self._patches = [
            mock.patch.object(fixed_cache_routes, "_fixed_cache_runtime",
                              side_effect=self._runtime),
            mock.patch.object(fixed_cache_routes, "_fixed_cache_guard",
                              side_effect=_guard_ok),
        ]
        for patch in self._patches:
            patch.start()
        self.server = TestServer(self.app)
        self.client = TestClient(self.server)
        await self.client.start_server()

    async def asyncTearDown(self):
        await self.client.close()
        for patch in self._patches:
            patch.stop()
        self._env.stop()
        self._tmp.cleanup()
        reset_warnonce()

    def _runtime(self, request, voice):
        return {"synth_fn": lambda text: self.synth_fn(text),
                "render_fn": _render, "cache_dir": self.cache}

    def _service(self):
        return self.app[fixed_cache_routes.FIXED_CACHE_SERVICE]

    async def _wait_job(self, voice, timeout=20.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            job = self._service()._job_for(AVATAR, voice)
            if job is not None and job.state != "running":
                return job
            await asyncio.sleep(0.02)
        raise AssertionError("prewarm did not finish within %.1fs" % timeout)

    async def test_status_unwarmed_then_ready(self):
        data = await self._status(NEW_VOICE)
        self.assertEqual(data["expected"], 13)
        self.assertEqual(data["prepared"], 0)
        self.assertEqual(data["state"], "empty")
        self.assertTrue(data["first_sound_slow"])
        self.assertEqual(data["voices"], {SOURCE_VOICE: 13})

        _seed(self.store, NEW_VOICE)
        data = await self._status(NEW_VOICE)
        self.assertEqual((data["prepared"], data["missing"]), (13, 0))
        self.assertEqual(data["state"], "ready")
        self.assertFalse(data["first_sound_slow"])

    async def _status(self, voice, avatar=AVATAR):
        resp = await self.client.get("/api/show/fixed-cache",
                                     params={"avatar": avatar, "voice": voice})
        self.assertEqual(resp.status, 200)
        return (await resp.json())["data"]

    async def test_unknown_combination_is_unwarmed_not_500(self):
        data = await self._status("zh_spark_nobody")
        self.assertEqual((data["state"], data["prepared"], data["expected"]),
                         ("empty", 0, 13))
        data = await self._status("zh_spark_nobody", avatar="tpl_not_here")
        self.assertEqual((data["state"], data["prepared"], data["expected"]),
                         ("no_source", 0, 0))

    async def test_invalid_avatar_or_voice_is_400(self):
        for exc, params in (
            ({"code": "invalid_avatar"}, {"avatar": "../escape", "voice": SOURCE_VOICE}),
            ({"code": "invalid_avatar"}, {"avatar": "", "voice": SOURCE_VOICE}),
            ({"code": "invalid_voice"}, {"avatar": AVATAR, "voice": "vivian"}),
        ):
            resp = await self.client.get("/api/show/fixed-cache", params=params)
            self.assertEqual(resp.status, 400)
            body = await resp.json()
            for key, value in exc.items():
                self.assertEqual(body[key], value)

        for body in ({"avatar": "", "voice": NEW_VOICE},
                     {"avatar": AVATAR, "voice": "default"},
                     {"voice": NEW_VOICE, "force": "yes"}):
            resp = await self.client.post("/api/show/fixed-cache/prewarm", json=body)
            self.assertEqual(resp.status, 400)
            self.assertIn((await resp.json())["code"], ("invalid_avatar", "invalid_voice", "invalid"))

    async def test_prewarm_202_idempotent_and_completes(self):
        first = await self._prewarm({"voice": NEW_VOICE})
        self.assertEqual(first["state"], "running")
        self.assertFalse(first["already_running"])
        self.assertEqual(first["total"], 13)
        second = await self._prewarm({"voice": NEW_VOICE})
        self.assertEqual((second["task_id"], second["already_running"]),
                         (first["task_id"], True))
        job = await self._wait_job(NEW_VOICE)
        self.assertEqual((job.state, job.built), ("done", 13))
        data = await self._status(NEW_VOICE)
        self.assertEqual((data["state"], data["prepared"]), ("ready", 13))
        self.assertFalse(data["running"])

    async def _prewarm(self, body):
        resp = await self.client.post("/api/show/fixed-cache/prewarm", json=body)
        self.assertEqual(resp.status, 202, await resp.text())
        return (await resp.json())["data"]

    async def test_prewarm_without_source_lines_is_409(self):
        resp = await self.client.post("/api/show/fixed-cache/prewarm",
                                      json={"avatar": "tpl_not_here", "voice": NEW_VOICE})
        self.assertEqual(resp.status, 409)
        body = await resp.json()
        self.assertEqual(body["code"], "no_source")

    async def test_config_error_reports_failure_then_retry(self):
        def broken(text):
            raise RuntimeError("tts down")

        self.synth_fn = broken
        await self._prewarm({"voice": NEW_VOICE})
        job = await self._wait_job(NEW_VOICE)
        self.assertEqual(job.state, "failed")
        data = await self._status(NEW_VOICE)
        self.assertEqual(data["state"], "empty")
        self.assertIn("tts down", data["last_error"])
        self.synth_fn = _synth
        await self._prewarm({"voice": NEW_VOICE})
        job = await self._wait_job(NEW_VOICE)
        self.assertEqual(job.state, "done")
        self.assertEqual((await self._status(NEW_VOICE))["prepared"], 13)

    async def test_unconfigured_token_401(self):
        with mock.patch.dict(os.environ, {"KUNYU_CONTROL_TOKEN": "sekret"}, clear=False):
            resp = await self.client.get("/api/show/fixed-cache",
                                         params={"avatar": AVATAR, "voice": NEW_VOICE})
            self.assertEqual(resp.status, 401)
            self.assertEqual((await resp.json())["code"], "unauthorized")
            resp = await self.client.post("/api/show/fixed-cache/prewarm",
                                          json={"voice": NEW_VOICE})
            self.assertEqual(resp.status, 401)
            resp = await self.client.get("/api/show/fixed-cache",
                                         params={"avatar": AVATAR, "voice": NEW_VOICE},
                                         headers={"X-Control-Token": "sekret"})
            self.assertEqual(resp.status, 200)

    async def test_programme_save_is_not_blocked_by_prewarm(self):
        gate = threading.Event()

        def slow(text):
            assert gate.wait(10), "test gate never opened"
            return _audio()

        self.synth_fn = slow
        await self._prewarm({"voice": NEW_VOICE})
        self.assertNotEqual(self._service()._job_for(AVATAR, NEW_VOICE).state, "done")
        with mock.patch("server.programme_routes._known_voices",
                        new=mock.AsyncMock(return_value=[SOURCE_VOICE])):
            t0 = time.perf_counter()
            resp = await self.client.post("/api/programme",
                                          json={"voice": SOURCE_VOICE, "actor": "tester"})
            elapsed = time.perf_counter() - t0
        self.assertEqual(resp.status, 200, await resp.text())
        self.assertLess(elapsed, 1.0)
        self.assertNotEqual(self._service()._job_for(AVATAR, NEW_VOICE).state, "done")
        gate.set()
        job = await self._wait_job(NEW_VOICE)
        self.assertEqual((job.state, job.built), ("done", 13))

        # 预热期间保存节目单仍落盘（不是被“先预热再保存”串行化）。
        import server.programme_state as programme_state
        self.assertEqual(programme_state.programme_voice(), SOURCE_VOICE)

    async def test_status_warning_is_once_per_pair_over_http(self):
        with mock.patch("utils.logger.logger") as fake:
            for _ in range(4):
                await self._status(NEW_VOICE)
            self.assertEqual(len(fake.warning.call_args_list), 1)
            await self._status("zh_spark_other")
            self.assertEqual(len(fake.warning.call_args_list), 2)

    async def test_procedural_presenter_uses_audio_only_clips_and_line_api(self):
        from server.show_routes import SHOW_STATE
        self.app[SHOW_STATE] = SimpleNamespace(
            snapshot=lambda: {"display": {"presenter": "a924-glide-b"}})
        for line in LINES:
            self.store.write(kind=line["kind"], text=line["text"],
                             avatar_id=AVATAR, voice=NEW_VOICE,
                             audio16k=_audio(), audio_only=True, force=True)
        data = await self._status(NEW_VOICE)
        self.assertEqual((data["state"], data["prepared"]), ("ready", 13))

        from avatars import fixed_cache_build as build
        with mock.patch.object(build, "build_async",
                               return_value={"status": "built"}) as fake:
            resp = await self.client.post("/api/show/fixed-cache/line",
                                          json={"kind": "opening",
                                                "text": "自定义台词"})
        self.assertEqual(resp.status, 200)
        self.assertEqual((await resp.json())["data"]["status"], "built")
        kwargs = fake.call_args.kwargs
        self.assertTrue(kwargs["audio_only"])
        self.assertTrue(kwargs["interactive"])
        self.assertTrue(kwargs["allow_live"])
        self.assertIsInstance(kwargs["cancel_event"], threading.Event)

    async def test_audio_only_requires_explicit_avatar_to_match_stage_avatar(self):
        from server.show_routes import SHOW_STATE
        self.app[SHOW_STATE] = SimpleNamespace(
            snapshot=lambda: {"display": {"presenter": "a924-glide-b"}})
        req = SimpleNamespace(app=self.app)
        with mock.patch.object(fixed_cache_routes, "_live_session_opt",
                               return_value=None):
            self.assertTrue(fixed_cache_routes._fixed_cache_audio_only(req, AVATAR))
            self.assertFalse(fixed_cache_routes._fixed_cache_audio_only(
                req, "tpl_other"))
            self.app[SHOW_STATE] = SimpleNamespace(
                snapshot=lambda: {"display": {"presenter": "native"}})
            self.assertFalse(fixed_cache_routes._fixed_cache_audio_only(
                req, AVATAR))

        self.app[SHOW_STATE] = SimpleNamespace(
            snapshot=lambda: {"display": {"presenter": "a924-glide-b"}})
        from avatars import fixed_cache_build as build
        with mock.patch.object(fixed_cache_routes, "_live_session_opt",
                               return_value=None), \
                mock.patch.object(build, "build_async",
                                  return_value={"status": "built"}) as fake:
            resp = await self.client.post(
                "/api/show/fixed-cache/line",
                json={"kind": "opening", "text": "另一个形象", "avatar": "tpl_other"})
        self.assertEqual(resp.status, 200)
        self.assertFalse(fake.call_args.kwargs["audio_only"])
