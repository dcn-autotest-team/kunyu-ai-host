"""事件包 HTTP API 单元测试：TestClient + FakeRunner/FakeBrain，不联网。"""
import asyncio
import json
import os
import queue
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import host.runner as host_runner_module
from event_host import control, store
from event_host.routes import setup_event_routes
from event_host.schema import SCHEMA_ID
from event_host.recap import build_preflight


def make_pack(pack_id="demo", title="示例大会"):
    return {
        "schema": SCHEMA_ID,
        "id": pack_id,
        "title": title,
        "date": "2026-12-05",
        "meeting_id": "mainconf-20261205",
        "start_at_index": 0,
        "operator": {
            "wake_word_required": True,
            "allow_voice_advance": False,
            "confirm_close": True,
            "allow_voice_close": True,
        },
        "agenda": [
            {"id": "01", "title": "开场与致辞", "minutes": 10, "status": "done",
             "script": "各位来宾，上午好。"},
            {"id": "02", "title": "主题分享", "minutes": 5, "status": "active",
             "script": "接下来进入主题分享。"},
            {"id": "03", "title": "收尾", "minutes": 2, "status": "pending",
             "script": "今天的会议到这里。"},
        ],
    }


class FakeRunner:
    def __init__(self, brain=None):
        self.brain = brain

    def status(self):
        brain = self.brain
        return {
            "running": bool(brain and brain.state in ("discussing", "closing")),
            "asr_connected": True,
            "tts_backend": "omnitts",
            "source_rms": 0.012,
            "source_error": None,
            "error": None,
            "meeting_id": getattr(brain, "meeting_id", None) if brain else None,
            "brain": None,
        }


class CoreFakeBrain:
    """模拟当前核心 brain：有 advance/interrupt/speak/update_agenda，无扩展方法。"""

    def __init__(self, state="discussing", current=1):
        self.state = state
        self.current = current
        self.meeting_id = "mainconf-20261205"
        self.item_started_at = time.time() - 120
        self.speaking = False
        self.muted = False
        self.standby = False
        self.error = None
        self._say_queue = queue.Queue()
        self.agenda = [dict(item) for item in make_pack()["agenda"]]
        self.spoken = []
        self.advance_reason = None
        self.interrupted = 0
        self.close_calls = []
        self.updated_agenda = None
        self.time_checked = False

    def status(self):
        return {
            "state": self.state,
            "current": self.current,
            "agenda": [dict(item) for item in self.agenda],
            "speaking": self.speaking,
            "meeting_id": self.meeting_id,
            "error": self.error,
        }

    def is_speaking(self):
        return self.speaking

    def advance(self, reason="host"):
        self.advance_reason = reason
        if self.current < len(self.agenda) - 1:
            self.agenda[self.current]["status"] = "done"
            self.current += 1
            self.agenda[self.current]["status"] = "active"
            self.item_started_at = time.time()

    def interrupt(self):
        self.interrupted += 1
        self.speaking = False

    def speak(self, text, kind="host", interrupt=False, citations=None, turn=None):
        self.spoken.append({
            "text": text,
            "kind": kind,
            "interrupt": interrupt,
        })

    def time_check(self):
        self.time_checked = True

    def close_meeting(self, wait=True, timeout=None):
        self.close_calls.append(wait)

    def update_agenda(self, items):
        self.updated_agenda = list(items)
        self.agenda = [dict(item) for item in items]
        if self.agenda:
            self.current = min(self.current, len(self.agenda) - 1)


class FullFakeBrain(CoreFakeBrain):
    """模拟扩展后的 brain：具备 jump/skip/mute/standby/set_event/force。"""

    def __init__(self, state="discussing", current=1):
        super().__init__(state=state, current=current)
        self.jumps = []
        self.skips = 0
        self.mute_calls = 0
        self.unmute_calls = 0
        self.event = None

    def speak(self, text, kind="host", interrupt=False, citations=None, turn=None,
              force=False):
        self.spoken.append({
            "text": text,
            "kind": kind,
            "interrupt": interrupt,
            "force": force,
        })

    def jump_to(self, index, speak=True):
        self.jumps.append((index, speak))
        if 0 <= index < len(self.agenda):
            for i, item in enumerate(self.agenda):
                item["status"] = "done" if i < index else ("active" if i == index else "pending")
            self.current = index
            self.item_started_at = time.time()

    def skip_current(self):
        self.skips += 1
        self.agenda[self.current]["status"] = "skipped"

    def mute(self):
        self.mute_calls += 1
        self.muted = True

    def unmute(self):
        self.unmute_calls += 1
        self.muted = False

    def set_standby(self, value):
        self.standby = bool(value)

    def set_event(self, pack):
        self.event = pack


class EventRoutesTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self._old_pack_dir = os.environ.get("EVENT_PACK_DIR")
        os.environ["EVENT_PACK_DIR"] = os.path.join(self.tmp.name, "events")
        self._old_token = os.environ.pop("EVENT_CONTROL_TOKEN", None)

        self._old_runner = host_runner_module.runner
        host_runner_module.runner = FakeRunner(None)

        self.app = web.Application()
        setup_event_routes(self.app)
        self.client = TestClient(TestServer(self.app))
        await self.client.start_server()

    async def asyncTearDown(self):
        await self.client.close()
        host_runner_module.runner = self._old_runner
        if self._old_pack_dir is None:
            os.environ.pop("EVENT_PACK_DIR", None)
        else:
            os.environ["EVENT_PACK_DIR"] = self._old_pack_dir
        if self._old_token is None:
            os.environ.pop("EVENT_CONTROL_TOKEN", None)
        else:
            os.environ["EVENT_CONTROL_TOKEN"] = self._old_token
        self.tmp.cleanup()

    # ── helpers ──────────────────────────────────────────────
    def _save(self, pack=None):
        return store.save_pack(pack or make_pack())

    def _use_brain(self, brain):
        host_runner_module.runner = FakeRunner(brain)

    async def _get(self, path, **params):
        response = await self.client.get(path, params=params or None)
        return response, await response.json()

    async def _post(self, path, payload, headers=None):
        response = await self.client.post(path, json=payload, headers=headers)
        return response, await response.json()

    # ── state ────────────────────────────────────────────────
    async def test_state_returns_pack_and_live_calculation(self):
        self._save()
        brain = FullFakeBrain(current=1)
        brain.item_started_at = time.time() - 125
        self._use_brain(brain)

        response, body = await self._get("/api/event/state", name="demo")
        self.assertEqual(response.status, 200)
        self.assertEqual(body["code"], 0)
        data = body["data"]
        self.assertEqual(data["pack"]["id"], "demo")
        self.assertEqual(data["pack"]["start_at_index"], 0)
        self.assertEqual(data["pack"]["operator"]["allow_voice_close"], True)

        live = data["live"]
        self.assertIs(live["available"], True)
        self.assertEqual(live["state"], "discussing")
        self.assertEqual(live["current"], 1)
        self.assertEqual(len(live["agenda"]), 3)
        self.assertEqual(live["agenda"][1]["status"], "active")
        self.assertEqual(live["item"]["title"], "主题分享")
        self.assertEqual(live["next"]["title"], "收尾")
        self.assertFalse(live["speaking"])
        self.assertFalse(live["muted"])
        self.assertFalse(live["standby"])
        self.assertTrue(live["running"])
        self.assertTrue(live["asr_connected"])
        self.assertEqual(live["tts_backend"], "omnitts")
        self.assertEqual(live["meeting_id"], "mainconf-20261205")
        self.assertAlmostEqual(live["elapsed_sec"], 125, delta=3)
        self.assertAlmostEqual(
            live["remaining_sec"], 300 - live["elapsed_sec"], delta=0.11
        )

    async def test_state_without_brain_reports_unavailable(self):
        self._save()
        self._use_brain(None)
        response, body = await self._get("/api/event/state", name="demo")
        self.assertEqual(response.status, 200)
        live = body["data"]["live"]
        self.assertIs(live["available"], False)
        self.assertEqual(live["agenda"], [])
        self.assertIsNone(live["elapsed_sec"])
        self.assertIsNone(live["remaining_sec"])
        self.assertFalse(live["running"])

    # ── control: advance / status ────────────────────────────
    async def test_advance_uses_manual_reason_and_returns_live(self):
        self._save()
        brain = FullFakeBrain(current=1)
        self._use_brain(brain)
        response, body = await self._post(
            "/api/event/control", {"action": "advance"}
        )
        self.assertEqual(response.status, 200)
        self.assertEqual(body["code"], 0)
        self.assertEqual(body["data"]["action"], "advance")
        self.assertFalse(body["data"]["degraded"])
        self.assertEqual(brain.advance_reason, "manual")
        self.assertEqual(body["data"]["live"]["current"], 2)
        self.assertEqual(body["data"]["live"]["agenda"][2]["status"], "active")

    async def test_advance_rejected_when_host_not_running(self):
        for brain in (None, FullFakeBrain(state="idle")):
            with self.subTest(brain=brain):
                self._use_brain(brain)
                response, body = await self._post(
                    "/api/event/control", {"action": "advance"}
                )
                self.assertEqual(response.status, 400)
                self.assertEqual(body["code"], "invalid")
                self.assertIn("host is not running", body["message"])

    async def test_status_works_without_running_host(self):
        self._use_brain(CoreFakeBrain(state="idle"))
        response, body = await self._post(
            "/api/event/control", {"action": "status"}
        )
        self.assertEqual(response.status, 200)
        self.assertEqual(body["data"]["action"], "status")
        self.assertEqual(body["data"]["live"]["state"], "idle")

        self._use_brain(None)
        response, body = await self._post(
            "/api/event/control", {"action": "status"}
        )
        self.assertEqual(response.status, 200)
        self.assertIs(body["data"]["live"]["available"], False)

    # ── control: mute / standby ──────────────────────────────
    async def test_mute_fallback_clears_queue_and_marks_degraded(self):
        brain = CoreFakeBrain()   # 没有 mute()
        brain.speaking = True
        brain._say_queue.put(("first", "host", False, [], None))
        brain._say_queue.put(("second", "host", False, [], None))
        self._use_brain(brain)

        response, body = await self._post(
            "/api/event/control", {"action": "mute"}
        )
        self.assertEqual(response.status, 200)
        self.assertEqual(body["data"]["action"], "mute")
        self.assertIs(body["data"]["degraded"], True)
        self.assertIn("只停了当前句/队列，自动回答仍可能再开口", body["data"]["message"])
        self.assertEqual(brain.interrupted, 1)
        self.assertTrue(brain._say_queue.empty())
        self.assertEqual(brain._say_queue.unfinished_tasks, 0)
        self.assertFalse(body["data"]["live"]["muted"])

    async def test_native_mute_is_not_degraded(self):
        brain = FullFakeBrain()
        self._use_brain(brain)
        response, body = await self._post(
            "/api/event/control", {"action": "mute"}
        )
        self.assertEqual(response.status, 200)
        self.assertFalse(body["data"]["degraded"])
        self.assertEqual(brain.mute_calls, 1)
        self.assertTrue(body["data"]["live"]["muted"])

    async def test_unmute_unsupported_without_core_method(self):
        self._use_brain(CoreFakeBrain())
        response, body = await self._post(
            "/api/event/control", {"action": "unmute"}
        )
        self.assertEqual(response.status, 400)
        self.assertIn("unsupported", body["message"])

    async def test_standby_and_resume(self):
        brain = FullFakeBrain()
        self._use_brain(brain)
        response, body = await self._post(
            "/api/event/control", {"action": "standby"}
        )
        self.assertEqual(response.status, 200)
        self.assertTrue(body["data"]["live"]["standby"])
        response, body = await self._post(
            "/api/event/control", {"action": "resume_standby"}
        )
        self.assertEqual(response.status, 200)
        self.assertFalse(body["data"]["live"]["standby"])

    async def test_standby_unsupported_without_core_method(self):
        self._use_brain(CoreFakeBrain())
        response, body = await self._post(
            "/api/event/control", {"action": "standby"}
        )
        self.assertEqual(response.status, 400)
        self.assertIn("unsupported", body["message"])

    # ── control: back / jump / skip ──────────────────────────
    async def test_back_and_jump(self):
        brain = FullFakeBrain(current=1)
        self._use_brain(brain)
        response, body = await self._post(
            "/api/event/control", {"action": "back"}
        )
        self.assertEqual(response.status, 200)
        self.assertEqual(brain.jumps[-1], (0, True))
        self.assertEqual(body["data"]["live"]["current"], 0)

        response, body = await self._post(
            "/api/event/control", {"action": "jump", "index": 2}
        )
        self.assertEqual(response.status, 200)
        self.assertEqual(brain.jumps[-1], (2, True))
        self.assertEqual(body["data"]["live"]["current"], 2)

    async def test_back_at_first_item_is_rejected(self):
        self._use_brain(FullFakeBrain(current=0))
        response, body = await self._post(
            "/api/event/control", {"action": "back"}
        )
        self.assertEqual(response.status, 400)
        self.assertIn("first", body["message"])

    async def test_jump_unsupported_and_out_of_range(self):
        self._use_brain(CoreFakeBrain())
        response, body = await self._post(
            "/api/event/control", {"action": "jump", "index": 1}
        )
        self.assertEqual(response.status, 400)
        self.assertIn("unsupported", body["message"])

        self._use_brain(FullFakeBrain())
        response, body = await self._post(
            "/api/event/control", {"action": "jump", "index": 99}
        )
        self.assertEqual(response.status, 400)
        self.assertIn("out of range", body["message"])

        response, body = await self._post(
            "/api/event/control", {"action": "jump"}
        )
        self.assertEqual(response.status, 400)

    async def test_skip(self):
        brain = FullFakeBrain()
        self._use_brain(brain)
        response, _ = await self._post(
            "/api/event/control", {"action": "skip"}
        )
        self.assertEqual(response.status, 200)
        self.assertEqual(brain.skips, 1)

        self._use_brain(CoreFakeBrain())
        response, body = await self._post(
            "/api/event/control", {"action": "skip"}
        )
        self.assertEqual(response.status, 400)
        self.assertIn("unsupported", body["message"])

    # ── control: speak_script ────────────────────────────────
    async def test_speak_script_by_index_uses_force_when_supported(self):
        pack = make_pack()
        pack["agenda"][1]["script"] = "主题分享的讲稿。"
        self._save(pack)
        brain = FullFakeBrain()
        self._use_brain(brain)
        response, body = await self._post(
            "/api/event/control",
            {"action": "speak_script", "name": "demo", "index": 1},
        )
        self.assertEqual(response.status, 200)
        self.assertEqual(body["code"], 0)
        self.assertEqual(brain.spoken[-1]["text"], "主题分享的讲稿。")
        self.assertEqual(brain.spoken[-1]["kind"], "manual")
        self.assertTrue(brain.spoken[-1]["interrupt"])
        self.assertTrue(brain.spoken[-1]["force"])

    async def test_speak_script_falls_back_without_force(self):
        pack = make_pack()
        pack["agenda"][1]["script"] = "主题分享的讲稿。"
        self._save(pack)
        brain = CoreFakeBrain()   # speak 没有 force 参数
        self._use_brain(brain)
        response, body = await self._post(
            "/api/event/control",
            {"action": "speak_script", "name": "demo", "index": 1},
        )
        self.assertEqual(response.status, 200)
        self.assertEqual(brain.spoken[-1]["text"], "主题分享的讲稿。")
        self.assertNotIn("force", brain.spoken[-1])

    async def test_speak_script_accepts_console_pack_id_field(self):
        pack = make_pack()
        pack["agenda"][1]["script"] = "主题分享的讲稿。"
        self._save(pack)
        brain = FullFakeBrain()
        self._use_brain(brain)
        # console.html 发的是 {"action":"speak_script","pack":"<id>","index":...}
        response, body = await self._post(
            "/api/event/control",
            {"action": "speak_script", "pack": "demo", "index": 1},
        )
        self.assertEqual(response.status, 200)
        self.assertEqual(brain.spoken[-1]["text"], "主题分享的讲稿。")

    async def test_speak_script_direct_text_needs_no_pack(self):
        brain = FullFakeBrain()
        self._use_brain(brain)
        response, _ = await self._post(
            "/api/event/control",
            {"action": "speak_script", "text": "临时台词。"},
        )
        self.assertEqual(response.status, 200)
        self.assertEqual(brain.spoken[-1]["text"], "临时台词。")

    async def test_speak_script_empty_text_rejected(self):
        self._use_brain(FullFakeBrain())
        response, body = await self._post(
            "/api/event/control",
            {"action": "speak_script", "text": "   "},
        )
        self.assertEqual(response.status, 400)
        self.assertIn("text or index", body["message"])

    # ── control: apply_pack / close ──────────────────────────
    async def test_apply_pack_by_name_applies_agenda(self):
        self._save()
        brain = FullFakeBrain()
        self._use_brain(brain)
        response, body = await self._post(
            "/api/event/control", {"action": "apply_pack", "name": "demo"}
        )
        self.assertEqual(response.status, 200)
        self.assertFalse(body["data"]["degraded"])
        self.assertEqual(brain.event["id"], "demo")
        self.assertEqual(brain.event["start_at_index"], 0)
        self.assertIs(brain.event["operator"]["allow_voice_close"], True)
        self.assertEqual(
            [item["title"] for item in brain.updated_agenda],
            ["开场与致辞", "主题分享", "收尾"],
        )
        self.assertEqual(
            [item["title"] for item in body["data"]["live"]["agenda"]],
            ["开场与致辞", "主题分享", "收尾"],
        )

    async def test_apply_pack_with_body_marks_skipped_step_degraded(self):
        brain = CoreFakeBrain()   # 没有 set_event，有 update_agenda
        self._use_brain(brain)
        response, body = await self._post(
            "/api/event/control",
            {"action": "apply_pack", "pack": make_pack("inline-pack")},
        )
        self.assertEqual(response.status, 200)
        self.assertIs(body["data"]["degraded"], True)
        self.assertIn("brain.set_event", body["data"]["message"])
        self.assertIsNotNone(brain.updated_agenda)

    async def test_apply_pack_requires_pack_or_name(self):
        self._use_brain(FullFakeBrain())
        response, body = await self._post(
            "/api/event/control", {"action": "apply_pack"}
        )
        self.assertEqual(response.status, 400)
        self.assertIn("pack or name", body["message"])

    async def test_apply_pack_rejected_when_not_running(self):
        self._use_brain(CoreFakeBrain(state="idle"))
        response, body = await self._post(
            "/api/event/control",
            {"action": "apply_pack", "pack": make_pack("inline-pack")},
        )
        self.assertEqual(response.status, 400)
        self.assertIn("host is not running", body["message"])

    async def test_close_and_time_check(self):
        brain = FullFakeBrain()
        self._use_brain(brain)
        response, _ = await self._post(
            "/api/event/control", {"action": "close"}
        )
        self.assertEqual(response.status, 200)
        self.assertEqual(brain.close_calls, [False])

        response, _ = await self._post(
            "/api/event/control", {"action": "time_check"}
        )
        self.assertEqual(response.status, 200)
        self.assertTrue(brain.time_checked)

    async def test_unknown_action_is_rejected(self):
        self._use_brain(FullFakeBrain())
        response, body = await self._post(
            "/api/event/control", {"action": "dance"}
        )
        self.assertEqual(response.status, 400)
        self.assertIn("unknown action", body["message"])

    # ── auth ────────────────────────────────────────────────
    async def test_write_auth_token(self):
        os.environ["EVENT_CONTROL_TOKEN"] = "s3cret"
        self._use_brain(FullFakeBrain())

        response, body = await self._post(
            "/api/event/control", {"action": "status"}
        )
        self.assertEqual(response.status, 401)
        self.assertEqual(body["code"], "unauthorized")

        response, _ = await self._post(
            "/api/event/control", {"action": "status"},
            headers={"X-Event-Token": "wrong"},
        )
        self.assertEqual(response.status, 401)

        response, body = await self._post(
            "/api/event/control", {"action": "status"},
            headers={"X-Event-Token": "s3cret"},
        )
        self.assertEqual(response.status, 200)

        # 读接口不需要 token
        response, body = await self._get("/api/event/packs")
        self.assertEqual(response.status, 200)

        # 写事件包需要 token
        response, _ = await self._post(
            "/api/event/pack", {"pack": make_pack("auth-pack")}
        )
        self.assertEqual(response.status, 401)

        response, body = await self._post(
            "/api/event/pack", {"pack": make_pack("auth-pack")},
            headers={"X-Event-Token": "s3cret"},
        )
        self.assertEqual(response.status, 200)
        self.assertEqual(body["code"], 0)

    # ── pack CRUD / errors ───────────────────────────────────
    async def test_pack_crud_via_http(self):
        self._save()
        response, body = await self._get("/api/event/packs")
        self.assertEqual(response.status, 200)
        self.assertEqual(body["data"]["items"][0]["id"], "demo")

        response, body = await self._get("/api/event/pack", name="demo")
        self.assertEqual(response.status, 200)
        self.assertEqual(body["data"]["id"], "demo")

        response, body = await self._post(
            "/api/event/pack", {"pack": make_pack("crud")}
        )
        self.assertEqual(response.status, 200)
        self.assertEqual(body["data"]["pack"]["id"], "crud")

        response, body = await self._post(
            "/api/event/pack/duplicate", {"from": "demo", "to": "copy"}
        )
        self.assertEqual(response.status, 200)
        self.assertEqual(body["data"]["pack"]["id"], "copy")

        response, body = await self._get("/api/event/pack", name="copy")
        self.assertEqual(response.status, 200)
        self.assertEqual(body["data"]["id"], "copy")

        response, body = await self._delete("/api/event/pack", name="copy")
        self.assertEqual(response.status, 200)
        self.assertEqual(body["data"]["deleted"], True)

        response, body = await self._get("/api/event/pack", name="copy")
        self.assertEqual(response.status, 404)

    async def test_pack_delete_post_alias(self):
        self._save()
        response, body = await self._post(
            "/api/event/pack/delete", {"name": "demo"}
        )
        self.assertEqual(response.status, 200)
        self.assertEqual(body["data"]["deleted"], True)
        response, body = await self._get("/api/event/pack", name="demo")
        self.assertEqual(response.status, 404)

    async def test_pack_validation_and_error_branches(self):
        response, body = await self._get("/api/event/pack")
        self.assertEqual(response.status, 400)

        response, body = await self._get("/api/event/pack", name="../evil")
        self.assertEqual(response.status, 400)
        self.assertEqual(body["code"], "invalid")

        response, body = await self._get("/api/event/pack", name="missing")
        self.assertEqual(response.status, 404)

        response, body = await self._post("/api/event/pack", {})
        self.assertEqual(response.status, 400)

        pack = make_pack()
        del pack["id"]
        response, body = await self._post("/api/event/pack", {"pack": pack})
        self.assertEqual(response.status, 400)

        bad_title = make_pack("bad-title")
        bad_title["title"] = "   "
        response, body = await self._post("/api/event/pack", {"pack": bad_title})
        self.assertEqual(response.status, 400)

        response, body = await self._post(
            "/api/event/pack/duplicate", {"from": "demo"}
        )
        self.assertEqual(response.status, 400)

        response, body = await self._delete("/api/event/pack")
        self.assertEqual(response.status, 400)

        response, body = await self._get("/api/event/state", name="missing")
        self.assertEqual(response.status, 404)

    # ── health ──────────────────────────────────────────────
    async def test_health_route(self):
        fake_health = {
            "ok": True,
            "checks": [{"name": "host", "ok": True, "ms": 12, "detail": "HTTP 200"}],
        }
        with patch.object(control, "health", new=AsyncMock(return_value=fake_health)):
            response, body = await self._get("/api/event/health")
        self.assertEqual(response.status, 200)
        self.assertEqual(body["code"], 0)
        self.assertTrue(body["data"]["ok"])

    async def test_health_never_returns_500(self):
        with patch.object(
            control, "health", new=AsyncMock(side_effect=RuntimeError("boom"))
        ):
            response, body = await self._get("/api/event/health")
        self.assertEqual(response.status, 200)
        self.assertEqual(body["code"], 0)
        self.assertIs(body["data"]["ok"], False)
        self.assertEqual(len(body["data"]["checks"]), len(control.HEALTH_TARGETS))
        self.assertTrue(all(check["ok"] is False for check in body["data"]["checks"]))
        self.assertNotIn("boom", json.dumps(body, ensure_ascii=False))
        self.assertTrue(all(check["detail"] in control.HEALTH_REASONS.values()
                            for check in body["data"]["checks"]))

    async def test_health_failure_detail_is_chinese_and_raw_only_in_log(self):
        async def healthy(_request):
            return web.Response(text="ok")

        healthy_app = web.Application()
        healthy_app.router.add_get("/health", healthy)
        healthy_runner = web.AppRunner(healthy_app)
        await healthy_runner.setup()
        healthy_site = web.TCPSite(healthy_runner, "127.0.0.1", 0)
        await healthy_site.start()
        self.addAsyncCleanup(healthy_runner.cleanup)
        healthy_port = healthy_site._server.sockets[0].getsockname()[1]

        async def drop(_reader, writer):
            writer.transport.abort()

        closing = await asyncio.start_server(drop, "127.0.0.1", 0)
        self.addAsyncCleanup(closing.wait_closed)
        self.addAsyncCleanup(closing.close)
        bad_port = closing.sockets[0].getsockname()[1]

        env = {
            "EVENT_HEALTH_HOST": f"http://127.0.0.1:{bad_port}/",
            "EVENT_HEALTH_RENDER": f"http://127.0.0.1:{bad_port}/",
            "EVENT_HEALTH_ASR": f"http://127.0.0.1:{bad_port}/",
            "EVENT_HEALTH_LLM": f"http://127.0.0.1:{bad_port}/",
            "EVENT_HEALTH_TTS": f"http://127.0.0.1:{healthy_port}/health",
        }
        with patch.dict(os.environ, env):
            with self.assertLogs("utils.logger", level="WARNING") as logs:
                response, body = await self._get("/api/event/health")

        self.assertEqual(response.status, 200)
        self.assertEqual(body["code"], 0)
        data = body["data"]
        self.assertIs(data["ok"], False)
        checks = {check["name"]: check for check in data["checks"]}
        self.assertEqual(checks["tts"]["ok"], True)
        self.assertEqual(checks["tts"]["detail"], "HTTP 200")
        self.assertEqual(checks["asr"]["ok"], False)
        self.assertEqual(checks["asr"]["detail"], "语音识别服务未就绪")
        self.assertEqual(checks["render"]["detail"], "渲染服务未就绪")
        text = json.dumps(body, ensure_ascii=False)
        for token in ("Exception", "Traceback", "ClientConnectorError",
                      "ServerDisconnectedError", "ssl:", "127.0.0.1",
                      "Connect call failed"):
            self.assertNotIn(token, text)

        self.assertEqual(len(logs.records), 4)
        raw_logs = "\n".join(record.getMessage() for record in logs.records)
        for record in logs.records:
            self.assertIsNone(record.exc_info)
            message = record.getMessage()
            self.assertTrue(message.startswith("[EVENT-HEALTH] probe failed"),
                            message)
            self.assertEqual(len(message.splitlines()), 1, message)
        self.assertRegex(raw_logs, r"name=asr error=[A-Za-z]+Error")

        preflight = build_preflight(make_pack(), health=data, kb={})
        rows = {row["id"]: row for row in preflight["checks"]}
        self.assertEqual(rows["health_asr"]["detail"], "语音识别服务未就绪")
        self.assertNotIn("ServerDisconnectedError",
                         json.dumps(preflight, ensure_ascii=False))

    async def _delete(self, path, **params):
        response = await self.client.delete(path, params=params or None)
        return response, await response.json()


if __name__ == "__main__":
    unittest.main()
