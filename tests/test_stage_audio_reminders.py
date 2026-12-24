"""Channel admission, real aiohttp primary WS receipts, cancellation and lease fencing."""
import asyncio
import io
import os
from pathlib import Path
import tempfile
import unittest
import uuid
import wave
from unittest.mock import AsyncMock, patch

from aiohttp import FormData, web
from aiohttp.test_utils import TestClient, TestServer
from server import programme_routes, show_routes, stage_audio
from server.show_state import ShowState


def wav(duration=.05):
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setparams((1, 2, 16000, 0, 'NONE', 'none'))
        w.writeframes(b"\x05\x01" * int(16000*duration))
    return out.getvalue()


class StageAudioTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        env = patch.dict(os.environ, {"KUNYU_CONTROL_TOKEN": "test-only"})
        env.start(); self.addCleanup(env.stop)
        self.state = ShowState(str(root/"state"), str(root/"audit"))
        self.bridge = show_routes.StageBridge(self.state)
        self.app = web.Application()
        self.app[show_routes.SHOW_STATE] = self.state
        self.app[show_routes.SHOW_STAGE] = self.bridge
        self.app.router.add_get("/ws", show_routes.show_ws)
        stage_audio.setup(self.app, self.bridge, show_routes._authorized)
        self.client = TestClient(TestServer(self.app))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)
        res = await self.state.execute({"action": "lease_acquire", "actor":"director", "command_id":uuid.uuid4().hex})
        self.lease = res["lease_id"]
        self.ws = await self.client.ws_connect("/ws?role=stage&owner=stage&token=test-only")
        hello = (await self.ws.receive_json())["data"]
        self.key = hello["stage_audio_key"]
        self.assertNotIn("media_key", hello)
        self.addAsyncCleanup(self.ws.close)

    def headers(self):
        return {"X-Show-Lease":self.lease, "X-Show-Revision":str(self.state.snapshot()["revision"]),
                "X-Control-Token":"test-only", "X-Show-Command-Id":uuid.uuid4().hex}

    async def command(self, action, args=None):
        return await self.state.execute({"action":action, "args":args or {}, "actor":"director",
            "lease_id":self.lease, "expected_revision":self.state.snapshot()["revision"],
            "command_id":uuid.uuid4().hex}, deliver=self.bridge)

    async def receive(self, action):
        while True:
            m = await asyncio.wait_for(self.ws.receive_json(), 3)
            if m.get("type") == "command" and m.get("action") == action:
                return m

    async def ack(self, msg, data):
        await self.ws.send_json(dict(type="ack", id=msg["id"], ok=True, result=data))

    async def send_file(self, raw=None, headers=None):
        form = FormData()
        form.add_field("file", raw if raw is not None else wav(), filename="reminder.wav", content_type="audio/wav")
        return await self.client.post("/api/show/stage-audio", headers=headers or self.headers(), data=form)

    async def test_file_no_avatar_program_unchanged_and_dedupe(self):
        old = self.state.snapshot()
        self.assertFalse(self.state.stage_session_id())
        h = self.headers(); raw=wav()
        pending = asyncio.create_task(self.send_file(raw, h))
        cmd = await self.receive("stage_audio_play"); args = cmd["args"]
        self.assertEqual(args["lease_id"], self.lease)
        self.assertTrue(args["expires_at"] > 0)
        # WAV 上传没有文本，不能凭空给字幕。
        self.assertNotIn("text", args)
        url = "/api/show/stage-audio/"+args["clip_id"]
        for bad in ({},{"X-Control-Token":"test-only"},{"X-Kunyu-Stage":"another"}):
            self.assertEqual((await self.client.get(url, headers=bad)).status,404)
        reply = await self.client.get(url,headers={"X-Kunyu-Stage":self.key})
        self.assertEqual(await reply.read(), raw)
        self.assertEqual(reply.headers["Cache-Control"],"no-store")
        await self.ack(cmd, {"started":True})
        self.assertEqual((await (await pending).json())["data"], {"started":True})
        self.assertEqual((await self.send_file(raw,h)).status,409)
        self.assertEqual(self.state.snapshot()["program"],old["program"])
        self.assertEqual(self.state.snapshot()["graphic"],old["graphic"])
        self.assertFalse(self.state.stage_session_id())
        stop = asyncio.create_task(self.client.post("/api/show/stage-audio/stop",headers=self.headers()))
        c2 = await self.receive("stage_audio_stop")
        self.assertGreater(c2["args"]["generation"],args["generation"])
        await self.ack(c2, {"stopped":True})
        self.assertEqual((await (await stop).json())["data"],{"stopped":True})
        self.assertEqual((await self.client.get(url,headers={"X-Kunyu-Stage":self.key})).status,404)

    async def test_text_requires_strict_start_ack(self):
        with patch.object(programme_routes,"_synth_wav",new=AsyncMock(return_value=(wav(),"a","audio/wav"))) as synth:
            task=asyncio.create_task(self.client.post("/api/show/stage-audio",headers=self.headers(),json={"text":"嘉宾还有一分钟"}))
            cmd=await self.receive("stage_audio_play")
            # 文字提醒把原稿随命令下发，舞台据此上同文字幕。
            self.assertEqual(cmd["args"].get("text"), "嘉宾还有一分钟")
            await self.ack(cmd,{"queued":True})
            res=await task
            self.assertEqual(res.status,409)
            self.assertEqual((await res.json())["code"],"not_confirmed")
            self.assertEqual(synth.await_count,1)
            self.assertEqual(synth.await_args.args[1],"嘉宾还有一分钟")
            stopped=await self.receive("stage_audio_stop"); await self.ack(stopped,{"stopped":True})

    async def test_panic_during_text_work_then_recover_can_never_revive_old_audio(self):
        entered,resume=asyncio.Event(),asyncio.Event()
        async def synth(*a,**k):
            entered.set(); await resume.wait(); return wav(),"a","audio/wav"
        with patch.object(programme_routes,"_synth_wav",synth):
            task=asyncio.create_task(self.client.post("/api/show/stage-audio",headers=self.headers(),json={"text":"旧提醒"}))
            await asyncio.wait_for(entered.wait(),2)
            await self.command("panic")
            stopped=await self.receive("stage_audio_stop"); await self.ack(stopped,{"stopped":True})
            await self.command("recover")
            resume.set()
            res=await task; self.assertEqual(res.status,409); self.assertEqual((await res.json())["code"],"cancelled")
        self.assertIsNone(self.bridge.stage_audio.clip)

    async def test_takeover_during_fetch_invalidates_url_and_play_ack(self):
        task=asyncio.create_task(self.send_file())
        c=await self.receive("stage_audio_play")
        url="/api/show/stage-audio/"+c["args"]["clip_id"]
        await self.command("lease_takeover",{"expected_lease_id":self.lease})
        await self.ack(c,{"started":True})
        self.assertEqual((await task).status,409)
        self.assertEqual((await self.client.get(url,headers={"X-Kunyu-Stage":self.key})).status,404)
        self.assertEqual((await self.send_file()).status,403)

    async def test_gates_and_nonwav(self):
        missing=self.headers();missing.pop("X-Control-Token")
        self.assertEqual((await self.send_file(headers=missing)).status,401)
        stale=self.headers();stale["X-Show-Revision"]="-2"
        self.assertEqual((await self.send_file(headers=stale)).status,409)
        self.assertEqual((await self.send_file(b"mp3?")).status,400)
        with stage_audio.ending(self.app):
            self.assertEqual((await self.send_file()).status,409)
        await self.command("panic")
        self.assertEqual((await self.send_file()).status,409)

    async def test_takeover_socket_rotates_capability_viewer_gets_no_key(self):
        viewer=await self.client.ws_connect("/ws?role=viewer&token=test-only")
        try:
            while True:
                msg=await asyncio.wait_for(viewer.receive_json(),2)
                if msg.get("type")=="hello": break
            self.assertNotIn("stage_audio_key",msg["data"])
        finally:
            await viewer.close()
        task=asyncio.create_task(self.send_file())
        c=await self.receive("stage_audio_play")
        url="/api/show/stage-audio/"+c["args"]["clip_id"]
        await self.ws.close()
        self.assertNotEqual((await task).status,200)
        another=await self.client.ws_connect("/ws?role=stage&owner=next&token=test-only")
        try:
            key2=(await another.receive_json())["data"]["stage_audio_key"]
            self.assertNotEqual(key2,self.key)
            for key in (self.key,key2):
                self.assertEqual((await self.client.get(url,headers={"X-Kunyu-Stage":key})).status,404)
        finally:
            await another.close()


    async def test_renewal_pushes_current_lease_during_playback(self):
        pending=asyncio.create_task(self.send_file(wav(1)))
        while True:
            m=await asyncio.wait_for(self.ws.receive_json(),2)
            if m["type"] == "state":
                initial=m["data"]["lease"]; break
        self.assertEqual(initial["id"],self.lease)
        c=await self.receive("stage_audio_play");await self.ack(c,{"started":True})
        self.assertEqual((await pending).status,200)
        await self.command("lease_renew",{"ttl_sec":45})
        m=await asyncio.wait_for(self.ws.receive_json(),2)
        self.assertEqual(m["type"],"state")
        self.assertGreater(m["data"]["lease"]["expires_at"],initial["expires_at"])

    async def test_text_limit_counts_unicode_code_points(self):
        """#918: 320 字上限按 Unicode 码点（与前端计数一致），320 个 emoji 可用、321 个被拒。"""
        emoji320 = "😀" * 320
        with patch.object(programme_routes, "_synth_wav",
                          new=AsyncMock(return_value=(wav(), "a", "audio/wav"))) as synth:
            pending = asyncio.create_task(self.client.post(
                "/api/show/stage-audio", headers=self.headers(), json={"text": emoji320}))
            play = await self.receive("stage_audio_play")
            self.assertEqual(play["args"].get("text"), emoji320)
            await self.ack(play, {"started": True})
            res = await pending
            self.assertEqual(res.status, 200)
            self.assertEqual((await res.json())["data"], {"started": True})
            self.assertEqual(synth.await_args.args[1], emoji320)
            stop = asyncio.create_task(self.client.post(
                "/api/show/stage-audio/stop", headers=self.headers()))
            stopped = await self.receive("stage_audio_stop")
            await self.ack(stopped, {"stopped": True})
            self.assertEqual((await stop).status, 200)

            for text in ("😀" * 321, "字" * 321):
                res = await self.client.post(
                    "/api/show/stage-audio", headers=self.headers(), json={"text": text})
                self.assertEqual(res.status, 400)
                body = await res.json()
                self.assertEqual(body["code"], "invalid")
                self.assertEqual(body["message"], "请输入 1 至 320 字的提醒。")
                self.assertEqual(synth.await_count, 1)
                cancelled = await self.receive("stage_audio_stop")
                await self.ack(cancelled, {"stopped": True})

            zh320 = "字" * 320
            pending = asyncio.create_task(self.client.post(
                "/api/show/stage-audio", headers=self.headers(), json={"text": zh320}))
            play = await self.receive("stage_audio_play")
            self.assertEqual(play["args"].get("text"), zh320)
            await self.ack(play, {"started": True})
            res = await pending
            self.assertEqual(res.status, 200)
            self.assertEqual(synth.await_args.args[1], zh320)

    async def test_full_admission_ledger_does_not_block_stop(self):
        lane = self.bridge.stage_audio
        for i in range(512):
            lane.once(self.lease, str(i))
        self.assertEqual((await self.send_file()).status, 429)
        task = asyncio.create_task(self.client.post("/api/show/stage-audio/stop", headers=self.headers()))
        stop = await self.receive("stage_audio_stop")
        await self.ack(stop, {"stopped": True})
        self.assertEqual((await (await task).json())["data"], {"stopped": True})
