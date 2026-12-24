"""Issue #937: voice-reminder play/stop must be written to Show audit.

Real aiohttp routes + real Show Control state + primary stage WebSocket; only
TTS synthesis is replaced. Verifies /api/show/audit and audit.jsonl fields.
"""
import asyncio
import hashlib
import io
import json
import os
import tempfile
import unittest
import uuid
import wave
from pathlib import Path
from unittest.mock import AsyncMock, patch

from aiohttp import FormData, web
from aiohttp.test_utils import TestClient, TestServer
from server import programme_routes, show_routes, stage_audio
from server.show_state import ShowState


def wav(duration=.05):
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setparams((1, 2, 16000, 0, "NONE", "none"))
        w.writeframes(b"\x05\x01" * int(16000 * duration))
    return out.getvalue()


TEXT = "【QA-937】还剩两分钟，请留意时间。"


class StageAudioAuditTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        env = patch.dict(os.environ, {"KUNYU_CONTROL_TOKEN": "test-only"})
        env.start()
        self.addCleanup(env.stop)
        self.audit_path = self.root / "audit.jsonl"
        self.state = ShowState(str(self.root / "state.json"), str(self.audit_path))
        self.bridge = show_routes.StageBridge(self.state)
        self.app = web.Application()
        self.app[show_routes.SHOW_STATE] = self.state
        self.app[show_routes.SHOW_STAGE] = self.bridge
        self.app.router.add_get("/ws", show_routes.show_ws)
        self.app.router.add_get("/api/show/audit", show_routes.show_audit_get)
        stage_audio.setup(self.app, self.bridge, show_routes._authorized)
        self.client = TestClient(TestServer(self.app))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)
        res = await self.state.execute({
            "action": "lease_acquire", "actor": "director",
            "command_id": uuid.uuid4().hex,
        })
        self.lease = res["lease_id"]
        self.ws = await self.client.ws_connect("/ws?role=stage&owner=stage&token=test-only")
        hello = (await self.ws.receive_json())["data"]
        self.key = hello["stage_audio_key"]
        self.addAsyncCleanup(self.ws.close)

    def headers(self, actor=None, cid=None):
        headers = {
            "X-Show-Lease": self.lease,
            "X-Show-Revision": str(self.state.snapshot()["revision"]),
            "X-Control-Token": "test-only",
            "X-Show-Command-Id": cid or uuid.uuid4().hex,
        }
        if actor is not None:
            headers["X-Show-Actor"] = actor
        return headers

    async def command(self, action, args=None):
        return await self.state.execute({
            "action": action, "args": args or {}, "actor": "director",
            "lease_id": self.lease,
            "expected_revision": self.state.snapshot()["revision"],
            "command_id": uuid.uuid4().hex,
        }, deliver=self.bridge)

    async def receive(self, action):
        while True:
            message = await asyncio.wait_for(self.ws.receive_json(), 3)
            if message.get("type") == "command" and message.get("action") == action:
                return message

    async def ack(self, message, data):
        await self.ws.send_json(dict(type="ack", id=message["id"], ok=True, result=data))

    async def send_text(self, text=TEXT, *, headers=None):
        return await self.client.post(
            "/api/show/stage-audio", headers=headers or self.headers(),
            json={"text": text})

    async def send_file(self, raw=None, *, headers=None):
        form = FormData()
        form.add_field("file", raw if raw is not None else wav(),
                       filename="reminder.wav", content_type="audio/wav")
        return await self.client.post(
            "/api/show/stage-audio", headers=headers or self.headers(), data=form)

    async def stop_reminder(self, *, headers=None, acked=True):
        task = asyncio.create_task(self.client.post(
            "/api/show/stage-audio/stop", headers=headers or self.headers()))
        command = await self.receive("stage_audio_stop")
        await self.ack(command, {"stopped": acked})
        return await task, command

    async def audit_items(self, limit=100):
        response = await self.client.get("/api/show/audit?limit=%d" % limit)
        self.assertEqual(response.status, 200)
        return (await response.json())["data"]["items"]

    def audit_file_items(self):
        if not self.audit_path.exists():
            return []
        return [json.loads(line) for line in
                self.audit_path.read_text(encoding="utf-8").splitlines() if line.strip()]

    def stage_audio_items(self, items):
        return [item for item in items if str(item.get("action", "")).startswith("stage_audio")]

    async def test_text_play_and_stop_are_audited_with_actor_and_ack(self):
        raw = wav(.05)
        cid = "notice:play-937"
        with patch.object(programme_routes, "_synth_wav",
                          new=AsyncMock(return_value=(raw, "zh_meet_m01", "audio/wav"))):
            pending = asyncio.create_task(self.send_text(
                headers=self.headers(actor="编导甲", cid=cid)))
            command = await self.receive("stage_audio_play")
            self.assertEqual(command["args"].get("text"), TEXT)
            await self.ack(command, {"started": True})
            response = await pending
        self.assertEqual(response.status, 200)
        self.assertEqual((await response.json())["data"], {"started": True})

        stop_cid = "stop-937"
        stop_response, stop_command = await self.stop_reminder(
            headers=self.headers(actor="编导乙", cid=stop_cid))
        self.assertEqual(stop_response.status, 200)
        self.assertEqual((await stop_response.json())["data"], {"stopped": True})
        self.assertGreater(stop_command["args"]["generation"], command["args"]["generation"])

        items = await self.audit_items()
        stage_items = self.stage_audio_items(items)
        self.assertEqual([item["action"] for item in stage_items],
                         ["stage_audio_stop", "stage_audio_play"])
        stopped, played = stage_items
        self.assertEqual(played["actor"], "编导甲")
        self.assertEqual(played["command_id"], cid)
        self.assertEqual(played["lease_id"], self.lease)
        self.assertEqual(played["status"], "ok")
        self.assertFalse(played["duplicate"])
        self.assertFalse(played["degraded"])
        self.assertIsInstance(played["ts"], int)
        self.assertEqual(played["args"]["kind"], "text")
        self.assertEqual(played["args"]["text"], TEXT)
        self.assertEqual(played["args"]["bytes"], len(raw))
        self.assertEqual(played["args"]["duration_sec"], round(.05, 3))
        self.assertEqual(played["args"]["sha256"], hashlib.sha256(raw).hexdigest())
        self.assertEqual(played["args"]["clip_id"], command["args"]["clip_id"])
        self.assertEqual(played["args"]["generation"], command["args"]["generation"])
        self.assertEqual(played["args"]["stage_action"], "stage_audio_play")
        self.assertTrue(played["ack"]["acked"])
        self.assertTrue(played["ack"]["started"])
        self.assertTrue(played["ack"]["stage_online"])
        self.assertTrue(played["ack"]["delivered"])
        self.assertIsNone(played["ack"]["error"])

        self.assertEqual(stopped["actor"], "编导乙")
        self.assertEqual(stopped["command_id"], stop_cid)
        self.assertEqual(stopped["lease_id"], self.lease)
        self.assertEqual(stopped["status"], "ok")
        self.assertEqual(stopped["args"]["clip_id"], command["args"]["clip_id"])
        self.assertEqual(stopped["args"]["generation"], stop_command["args"]["generation"])
        self.assertTrue(stopped["ack"]["acked"])
        self.assertTrue(stopped["ack"]["stopped"])
        self.assertTrue(stopped["ack"]["stage_online"])
        self.assertTrue(stopped["ack"]["delivered"])
        self.assertIsNone(stopped["ack"]["error"])

        # Both the API and the append-only file have exactly one record per action.
        file_items = self.stage_audio_items(self.audit_file_items())
        self.assertEqual([item["action"] for item in file_items],
                         ["stage_audio_play", "stage_audio_stop"])
        self.assertEqual([item["command_id"] for item in file_items], [cid, stop_cid])
        self.assertEqual(file_items[0]["args"], played["args"])
        self.assertEqual(file_items[1]["args"], stopped["args"])

    async def test_wav_reminder_audits_metadata_without_text(self):
        raw = wav(.1)
        pending = asyncio.create_task(self.send_file(raw, headers=self.headers(actor="编导甲")))
        command = await self.receive("stage_audio_play")
        self.assertNotIn("text", command["args"])
        await self.ack(command, {"started": True})
        response = await pending
        self.assertEqual(response.status, 200)

        stop_response, stop_command = await self.stop_reminder(
            headers=self.headers(actor="编导甲"))
        self.assertEqual(stop_response.status, 200)

        stage_items = self.stage_audio_items(await self.audit_items())
        self.assertEqual([item["action"] for item in stage_items],
                         ["stage_audio_stop", "stage_audio_play"])
        played, stopped = stage_items[1], stage_items[0]
        self.assertEqual(played["args"]["kind"], "wav")
        self.assertNotIn("text", played["args"])
        self.assertNotIn("filename", played["args"])
        self.assertEqual(played["args"]["bytes"], len(raw))
        self.assertEqual(played["args"]["duration_sec"], round(.1, 3))
        self.assertEqual(played["args"]["sha256"], hashlib.sha256(raw).hexdigest())
        self.assertEqual(played["args"]["clip_id"], command["args"]["clip_id"])
        self.assertEqual(played["args"]["stage_action"], "stage_audio_play")
        self.assertTrue(played["ack"]["started"])
        self.assertEqual(stopped["args"]["clip_id"], command["args"]["clip_id"])
        self.assertTrue(stopped["ack"]["stopped"])
        self.assertEqual(stop_command["args"]["generation"], stopped["args"]["generation"])
        # Audit stores a short hash, never the raw audio payload.
        self.assertLess(len(json.dumps(played, ensure_ascii=False)), 1200)

    async def test_deck_full_play_is_one_unified_audit_record(self):
        await self.command("graphic_preview", {
            "id": "a" * 32, "kind": "deck", "layout": "full",
            "title": "报告", "text": "报告", "page": 1, "pages": 2,
            "source": "slides", "rundown_id": "annual", "cue_id": "cue-1",
        })
        await self.command("graphic_take")
        raw = wav(.05)
        with patch.object(programme_routes, "_synth_wav",
                          new=AsyncMock(return_value=(raw, "zh_meet_m01", "audio/wav"))):
            pending = asyncio.create_task(self.send_text(headers=self.headers(actor="编导甲")))
            prepare = await self.receive("stage_audio_prepare")
            await self.ack(prepare, {"ready": True})
            commit = await self.receive("stage_audio_commit")
            await self.ack(commit, {"started": True})
            response = await pending
        self.assertEqual(response.status, 200)
        stop_response, _ = await self.stop_reminder(headers=self.headers(actor="编导甲"))
        self.assertEqual(stop_response.status, 200)

        stage_items = self.stage_audio_items(await self.audit_items())
        self.assertEqual([item["action"] for item in stage_items],
                         ["stage_audio_stop", "stage_audio_play"])
        played = stage_items[1]
        self.assertEqual(played["args"]["stage_action"], "stage_audio_commit")
        self.assertEqual(played["args"]["clip_id"], commit["args"]["clip_id"])
        self.assertTrue(played["ack"]["started"])
        self.assertTrue(played["ack"]["ready"])
        self.assertTrue(played["ack"]["acked"])

    async def test_failed_start_ack_is_audited_once_with_partial_ack(self):
        raw = wav(.05)
        with patch.object(programme_routes, "_synth_wav",
                          new=AsyncMock(return_value=(raw, "zh_meet_m01", "audio/wav"))):
            pending = asyncio.create_task(self.send_text(headers=self.headers(actor="编导甲")))
            command = await self.receive("stage_audio_play")
            await self.ack(command, {"queued": True})
            response = await pending
        self.assertEqual(response.status, 409)
        self.assertEqual((await response.json())["code"], "not_confirmed")
        # Failed play cleans up with an implicit stage stop, not a second audit.
        cleanup = await self.receive("stage_audio_stop")
        await self.ack(cleanup, {"stopped": True})

        stage_items = self.stage_audio_items(await self.audit_items())
        self.assertEqual([item["action"] for item in stage_items], ["stage_audio_play"])
        failed = stage_items[0]
        self.assertEqual(failed["status"], "error")
        self.assertEqual(failed["code"], "not_confirmed")
        self.assertEqual(failed["actor"], "编导甲")
        self.assertEqual(failed["args"]["kind"], "text")
        self.assertEqual(failed["args"]["text"], TEXT)
        self.assertEqual(failed["args"]["clip_id"], command["args"]["clip_id"])
        self.assertTrue(failed["ack"]["acked"])
        self.assertFalse(failed["ack"]["started"])
        self.assertIsNone(failed["ack"]["error"])
        self.assertEqual(failed["args"]["sha256"], hashlib.sha256(raw).hexdigest())

    async def test_tts_failure_and_invalid_wav_are_audited(self):
        error = programme_routes.SynthError(502, "tts_error", "合成失败")
        with patch.object(programme_routes, "_synth_wav", new=AsyncMock(side_effect=error)):
            response = await self.send_text(headers=self.headers(actor="编导甲"))
        self.assertEqual(response.status, 502)
        self.assertEqual((await response.json())["code"], "tts_error")
        cleanup = await self.receive("stage_audio_stop")
        await self.ack(cleanup, {"stopped": True})

        bad = b"not-a-wav"
        response = await self.send_file(bad, headers=self.headers(actor="编导乙"))
        self.assertEqual(response.status, 400)
        self.assertEqual((await response.json())["code"], "invalid")
        cleanup = await self.receive("stage_audio_stop")
        await self.ack(cleanup, {"stopped": True})

        stage_items = self.stage_audio_items(await self.audit_items())
        self.assertEqual([item["action"] for item in stage_items],
                         ["stage_audio_play", "stage_audio_play"])
        invalid, tts_failed = stage_items
        self.assertEqual((invalid["status"], invalid["code"]), ("error", "invalid"))
        self.assertEqual(invalid["actor"], "编导乙")
        self.assertEqual(invalid["args"]["kind"], "wav")
        self.assertEqual(invalid["args"]["bytes"], len(bad))
        self.assertNotIn("clip_id", invalid["args"])
        self.assertEqual((tts_failed["status"], tts_failed["code"]), ("error", "tts_error"))
        self.assertEqual(tts_failed["actor"], "编导甲")
        self.assertEqual(tts_failed["message"], "合成失败")

    async def test_cancel_during_synthesis_audits_failed_play_and_ok_stop(self):
        entered, resume = asyncio.Event(), asyncio.Event()

        async def slow_synth(*args, **kwargs):
            entered.set()
            try:
                await resume.wait()
            except asyncio.CancelledError:
                raise
            return wav(.05), "zh_meet_m01", "audio/wav"

        play_headers = self.headers(actor="编导甲", cid="notice:play-cancel")
        stop_headers = self.headers(actor="编导乙", cid="notice:play-cancel")
        with patch.object(programme_routes, "_synth_wav", side_effect=slow_synth):
            play = asyncio.create_task(self.send_text(headers=play_headers))
            await asyncio.wait_for(entered.wait(), 2)
            try:
                stop_response, _ = await self.stop_reminder(headers=stop_headers)
                self.assertEqual(stop_response.status, 200)
                await asyncio.wait_for(play, 2)
            finally:
                resume.set()
        response = await play
        self.assertEqual(response.status, 409)
        self.assertEqual((await response.json())["code"], "cancelled")

        stage_items = self.stage_audio_items(await self.audit_items())
        self.assertEqual(len(stage_items), 2)
        plays = [item for item in stage_items if item["action"] == "stage_audio_play"]
        stops = [item for item in stage_items if item["action"] == "stage_audio_stop"]
        self.assertEqual(len(plays), 1)
        self.assertEqual(len(stops), 1)
        self.assertEqual((plays[0]["status"], plays[0]["code"]), ("error", "cancelled"))
        self.assertEqual(plays[0]["actor"], "编导甲")
        self.assertEqual(stops[0]["status"], "ok")
        self.assertEqual(stops[0]["actor"], "编导乙")
        self.assertEqual(stops[0]["args"]["clip_id"], None)
        self.assertTrue(stops[0]["ack"]["stopped"])

    async def test_stop_without_ack_is_audited_as_error(self):
        pending = asyncio.create_task(self.send_file(wav(.05), headers=self.headers(actor="编导甲")))
        command = await self.receive("stage_audio_play")
        await self.ack(command, {"started": True})
        self.assertEqual((await pending).status, 200)

        stop_response, _ = await self.stop_reminder(
            headers=self.headers(actor="编导乙"), acked=False)
        self.assertEqual(stop_response.status, 409)
        self.assertEqual((await stop_response.json())["code"], "not_confirmed")
        stage_items = self.stage_audio_items(await self.audit_items())
        self.assertEqual([item["action"] for item in stage_items],
                         ["stage_audio_stop", "stage_audio_play"])
        failed = stage_items[0]
        self.assertEqual((failed["status"], failed["code"]), ("error", "not_confirmed"))
        self.assertEqual(failed["actor"], "编导乙")
        self.assertEqual(failed["args"]["clip_id"], command["args"]["clip_id"])
        self.assertTrue(failed["ack"]["acked"])
        self.assertFalse(failed["ack"]["stopped"])

    async def test_actor_falls_back_to_lease_and_preflight_rejection_is_audited(self):
        pending = asyncio.create_task(self.send_file(wav(.05), headers=self.headers()))
        command = await self.receive("stage_audio_play")
        await self.ack(command, {"started": True})
        self.assertEqual((await pending).status, 200)
        stop_response, _ = await self.stop_reminder(headers=self.headers())
        self.assertEqual(stop_response.status, 200)
        stage_items = self.stage_audio_items(await self.audit_items())
        self.assertEqual([item["actor"] for item in stage_items], ["director", "director"])

        # A rejected play is traceable without changing the HTTP contract; an
        # unauthenticated request never writes an audit entry.
        bad = self.headers(actor="编导甲")
        bad["X-Show-Lease"] = "wrong-lease"
        response = await self.send_text(headers=bad)
        self.assertEqual(response.status, 403)
        self.assertEqual((await response.json())["code"], "lease_required")
        unauthorized = self.headers(actor="编导乙")
        unauthorized.pop("X-Control-Token")
        self.assertEqual((await self.send_text(headers=unauthorized)).status, 401)
        changed = self.stage_audio_items(await self.audit_items())
        self.assertEqual(len(changed), 3)
        rejected = changed[0]
        self.assertEqual(rejected["action"], "stage_audio_play")
        self.assertEqual((rejected["status"], rejected["code"]), ("error", "lease_required"))
        self.assertEqual(rejected["actor"], "编导甲")
        self.assertNotIn("text", rejected["args"])
