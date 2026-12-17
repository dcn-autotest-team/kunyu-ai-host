"""#615：进入彩排/开始听会时预热接下来 N 项固定台词。

覆盖：
- 线文本推导与 ``deploy/cache/seed_wave_m01.json`` 逐字一致（开场/串词/收尾）；
- 正常预热：202 + ready/planned/missing，完成后落到既有 ClipStore（fps 口径一致）；
- ``count`` 默认/越界/类型（0、11、"3"、true）；
- 同一 meeting 再发一次取消上一任务；``{"cancel": true}`` 只取消；
- 单条失败跳过并记录，整批继续；
- GET 进度可查、``render_fps`` 与 ``cache_kinds`` 可见；
- 未开始会议 → 202 + 空计划（no_meeting）；未授权 401；非法 JSON 400。

合成/渲染是 stubbed 的（不连 8002/18830），只验证编排、缓存 key、取消与
可观测性，不验证真实首声延迟。
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

try:  # Windows 开发机没有 fcntl；生产/Linux 测试走真实 flock
    import fcntl  # noqa: F401
except ImportError:  # pragma: no cover - only on Windows dev boxes
    sys.modules["fcntl"] = types.SimpleNamespace(
        LOCK_EX=1, LOCK_UN=2, flock=lambda *args, **kwargs: None)

from avatars.fixed_cache_store import FPS, SAMPLE_RATE, ClipStore
from server import prewarm_agenda_routes as par
from server.prewarm_agenda_routes import plan_fixed_lines, setup_prewarm_agenda_routes
from tests.test_fixed_cache import _make_mp4

ROOT = Path(__file__).resolve().parents[1]
AVATAR = "a36"
VOICE = "zh_meet_m01"
AGENDA = [
    {"title": "项目进展", "minutes": 1},
    {"title": "联调风险", "minutes": 1},
    {"title": "行动确认", "minutes": 1},
]


def _audio():
    return np.zeros(SAMPLE_RATE, dtype=np.float32)  # 1.0 s => 1 valid frame at 25/30 fps


def _render(audio):
    return _make_mp4(audio.size), 0.01


def _norm(text):
    return " ".join(str(text or "").split())


def _context(*, agenda=None, current=0, event=None, started=True, voice=VOICE):
    return {"meeting_id": "meet-615", "agenda": list(agenda or AGENDA),
            "current": current, "event": dict(event or {}),
            "started": started, "source": "brain" if started else "starting",
            "avatar": AVATAR, "voice": voice, "tts_engine": "omnitts"}


class LinePlanTest(unittest.TestCase):
    def test_seed_texts_match_derivation(self):
        """本模块推导的开场/串词/收尾必须与生产种子逐字一致（#425 同理）。"""
        seed = json.loads((ROOT / "deploy/cache/seed_wave_m01.json").read_text("utf-8"))
        opening_seed = {_norm(it["text"]) for it in seed if it["kind"] == "opening"}
        advance_seed = {_norm(it["text"]) for it in seed if it["kind"] == "advance"}
        closing_seed = {_norm(it["text"]) for it in seed if it["kind"] == "closing"}

        lines = plan_fixed_lines(agenda=AGENDA, current=0, event={},
                                 started=False, count=3)
        opening = [line for line in lines if line["kind"] == "opening"]
        self.assertEqual(len(opening), 1)
        self.assertIn(_norm(opening[0]["text"]), opening_seed)
        advances = [line for line in lines if line["kind"] == "advance"]
        self.assertEqual(len(advances), 2)
        for line in advances:
            self.assertIn(_norm(line["text"]), advance_seed)
        closings = [line for line in lines if line["kind"] == "closing"]
        self.assertEqual(len(closings), 2)
        for line in closings:
            self.assertIn(_norm(line["text"]), closing_seed)

    def test_live_plan_starts_after_current_item(self):
        lines = plan_fixed_lines(agenda=AGENDA, current=1, event={},
                                 started=True, count=2)
        self.assertEqual([(line["kind"], line["index"]) for line in lines],
                         [("advance", 2), ("closing", 2), ("closing", 2)])

    def test_item_script_wins_over_formula(self):
        agenda = [{"title": "A", "minutes": 1},
                  {"title": "B", "minutes": 1, "script": "请把结论落到行动项。"}]
        lines = plan_fixed_lines(agenda=agenda, current=0, event={},
                                 started=False, count=2)
        self.assertEqual([line["kind"] for line in lines],
                         ["opening", "advance", "closing", "closing"])
        self.assertEqual(lines[1]["text"], "请把结论落到行动项。")

    def test_event_closing_and_opening_are_used_verbatim(self):
        lenient = {"opening": "自定义开场。", "closing": "自定义收尾。"}
        lines = plan_fixed_lines(agenda=[{"title": "A", "minutes": 1}],
                                 current=0, event=lenient, started=False, count=1)
        self.assertEqual([(line["kind"], line["text"]) for line in lines],
                         [("opening", "自定义开场。"), ("closing", "自定义收尾。")])

    def test_empty_agenda_plans_nothing(self):
        self.assertEqual(plan_fixed_lines(agenda=[], current=0, event={},
                                          started=False, count=3), [])


class PrewarmAgendaRoutesTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.cache = str(self.root / "cache")
        self.store = ClipStore(self.cache)
        self.context = _context()
        self.unauthorized_state = {"on": False}
        self.synth_hook = {"fn": None}
        self._env = mock.patch.dict(os.environ, {
            "HOST_FIXED_CACHE_DIR": self.cache,
            "HOST_FIXED_CACHE_MAX_CLIPS": "64",
            "HOST_FIXED_CACHE_MAX_BYTES": str(64 << 20),
        }, clear=False)
        self._env.start()
        os.environ.pop("KUNYU_CONTROL_TOKEN", None)
        os.environ.pop("EVENT_CONTROL_TOKEN", None)

        self.app = web.Application()
        self.app["opt"] = SimpleNamespace(
            avatar_id=AVATAR, REF_FILE=VOICE, tts="omnitts",
            TTS_SERVER="http://127.0.0.1:9", render_url="http://127.0.0.1:9",
            omni_tts_language="Auto", omni_tts_task_type="Base",
            omni_tts_initial_codec_chunk_frames=0)
        setup_prewarm_agenda_routes(self.app)
        self._patches = [
            mock.patch.object(par, "resolve_context",
                              side_effect=lambda app: self.context),
            mock.patch.object(par, "_fixed_cache_runtime",
                              side_effect=lambda request, voice: {
                                  "synth_fn": self._synth, "render_fn": _render,
                                  "cache_dir": self.cache}),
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

    def _synth(self, text):
        hook = self.synth_hook["fn"]
        return hook(text) if hook else _audio()

    def _service(self):
        return self.app[par.AGENDA_PREWARM]

    async def _wait(self, job, timeout=20.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if job is not None and job.state != "running":
                return job
            await asyncio.sleep(0.02)
        raise AssertionError("prewarm did not finish within %.1fs" % timeout)

    async def _post(self, body):
        resp = await self.client.post("/api/show/prewarm-agenda", json=body)
        return resp, (await resp.json())

    async def test_prewarm_returns_ready_planned_and_builds_clips(self):
        resp, payload = await self._post({"count": 3})
        self.assertEqual(resp.status, 202, payload)
        data = payload["data"]
        self.assertEqual((data["ready"], data["planned"]), (0, 4))
        self.assertEqual([(m["kind"], m["queued"]) for m in data["missing"]],
                         [("advance", True), ("advance", True),
                          ("closing", True), ("closing", True)])
        self.assertTrue(all(m["text_summary"] for m in data["missing"]))
        self.assertEqual(data["render_fps"], FPS)
        job = self._service().get(data["meeting_id"])
        await self._wait(job)
        self.assertEqual((job.state, job.built, job.failed), ("done", 4, 0))
        # 落盘 key 与播放器逐字一致，fps 口径命中当前 KUNYU_RENDER_FPS。
        advance = "项目进展先到这里。接下来进入第2项：联调风险，预计1分钟。"
        clip = self.store.lookup(kind="advance", text=advance, avatar_id=AVATAR,
                                 voice=VOICE, tts_engine="omnitts", check_video=True)
        self.assertIsNotNone(clip)
        self.assertEqual(clip.meta.fps, FPS)

    async def test_ready_lines_are_not_rebuilt(self):
        first, _ = await self._post({"count": 3})
        self.assertEqual(first.status, 202)
        await self._wait(self._service().get("meet-615"))
        resp, payload = await self._post({"count": 3})
        self.assertEqual(resp.status, 202)
        self.assertEqual((payload["data"]["state"], payload["data"]["ready"],
                          payload["data"]["planned"]), ("ready", 4, 0))

    async def test_count_bounds_and_types_are_400(self):
        for body in ({"count": 0}, {"count": 11}, {"count": "3"},
                     {"count": True}, {"count": None}):
            resp, payload = await self._post(body)
            self.assertEqual(resp.status, 400, body)
            self.assertEqual(payload["code"], "invalid_count")
        resp, payload = await self._post({"count": 10})
        self.assertEqual(resp.status, 202, payload)  # 3 项节目单按末项截断
        self.assertEqual(len(payload["data"]["missing"]), 4)

    async def test_resend_cancels_previous_job(self):
        gate = threading.Event()
        entered = threading.Event()

        def slow(text):
            entered.set()
            gate.wait(10)
            return _audio()

        self.synth_hook["fn"] = slow
        resp, payload = await self._post({"count": 3})
        self.assertEqual(resp.status, 202)
        old = self._service().get("meet-615")
        self.assertTrue(entered.wait(5), "first job never entered synth")
        resp, payload = await self._post({"count": 1})
        self.assertEqual(resp.status, 202, payload)
        self.assertEqual(payload["data"]["replaced_task_id"], old.task_id)
        gate.set()
        await self._wait(old)
        new = self._service().get("meet-615")
        await self._wait(new)
        self.assertTrue(old.cancel_requested)
        self.assertEqual(old.state, "cancelled")
        self.assertLessEqual(old.built, 1)
        self.assertEqual(new.state, "done")
        self.assertEqual(new.built + new.skipped, new.planned)

    async def test_cancel_body_stops_job(self):
        gate = threading.Event()
        entered = threading.Event()

        def slow(text):
            entered.set()
            gate.wait(10)
            return _audio()

        self.synth_hook["fn"] = slow
        resp, payload = await self._post({"count": 3})
        job = self._service().get("meet-615")
        self.assertTrue(entered.wait(5))
        resp, payload = await self._post({"cancel": True})
        self.assertEqual(resp.status, 202)
        self.assertTrue(payload["data"]["cancelled"])
        gate.set()
        await self._wait(job)
        self.assertEqual(job.state, "cancelled")

    async def test_single_failure_is_skipped_and_recorded(self):
        calls = {"n": 0}

        def flaky(text):
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("tts exploded")
            return _audio()

        self.synth_hook["fn"] = flaky
        resp, payload = await self._post({"count": 3})
        job = self._service().get("meet-615")
        await self._wait(job)
        self.assertEqual(resp.status, 202)
        self.assertEqual(job.state, "done")
        self.assertEqual((job.built, job.failed), (3, 1))
        self.assertEqual(len(job.failures), 1)
        self.assertIn("联调风险", job.failures[0]["text_summary"])
        self.assertIn("tts exploded", job.failures[0]["error"])

    async def test_get_reports_progress_and_lines(self):
        resp, payload = await self._post({"count": 3})
        task_id = payload["data"]["task_id"]
        job = self._service().get("meet-615")
        await self._wait(job)
        resp = await self.client.get("/api/show/prewarm-agenda")
        self.assertEqual(resp.status, 200)
        data = (await resp.json())["data"]
        self.assertEqual(data["task_id"], task_id)
        self.assertEqual((data["state"], data["done"], data["planned"]),
                         ("done", 4, 4))
        self.assertTrue(data["meeting_current"])
        self.assertIsNotNone(data["finished_at"])
        self.assertEqual(data["render_fps"], FPS)
        from avatars.fixed_cache_player import cache_kinds
        self.assertEqual(data["cache_kinds"], list(cache_kinds()))
        self.assertTrue(all(line["status"] in ("built", "ready", "skipped")
                            for line in data["lines"]))

    async def test_no_meeting_returns_202_empty_plan(self):
        self.context = None
        resp, payload = await self._post({"count": 3})
        self.assertEqual(resp.status, 202)
        data = payload["data"]
        self.assertEqual((data["state"], data["ready"], data["planned"],
                          data["missing"]), ("no_meeting", 0, 0, []))
        resp = await self.client.get("/api/show/prewarm-agenda")
        self.assertEqual(resp.status, 200)
        self.assertEqual((await resp.json())["data"]["state"], "idle")

    async def test_invalid_json_and_bad_cancel_are_structured_400(self):
        resp = await self.client.post("/api/show/prewarm-agenda", data="not-json")
        self.assertEqual(resp.status, 400)
        self.assertEqual((await resp.json())["code"], "invalid")
        resp, payload = await self._post({"cancel": "yes"})
        self.assertEqual(resp.status, 400)
        self.assertEqual(payload["code"], "invalid")

    async def test_unauthorized_without_control_token(self):
        with mock.patch.dict(os.environ, {"KUNYU_CONTROL_TOKEN": "secret"}, clear=False):
            resp = await self.client.post("/api/show/prewarm-agenda", json={"count": 1})
            self.assertEqual(resp.status, 401)
            self.assertEqual((await resp.json())["code"], "unauthorized")
            resp = await self.client.post("/api/show/prewarm-agenda", json={"count": 1},
                                          headers={"X-Control-Token": "secret"})
            self.assertEqual(resp.status, 202)


if __name__ == "__main__":
    unittest.main()
