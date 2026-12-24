"""远程编导台控制通道单元测试（aiohttp TestServer，不联网）。"""
import asyncio
import base64
import json
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from server.control_routes import CONTROL_HUB, setup_control_routes
from server.session_manager import session_manager

# #900：无 Origin 的脚本/测试客户端须显式声明身份。
WS_HEADERS = {"X-Kunyu-Stage": "1"}


class FakeAvatar:
    def __init__(self, opt=None):
        self.opt = opt
        self.recording = False
        self.spoken = []
        self.flushed = 0

    def put_msg_txt(self, text, datainfo=None):
        self.spoken.append((text, datainfo or {}))

    def flush_talk(self):
        self.flushed += 1

    def is_speaking(self):
        return False


class FakeOpt:
    avatar_id = "a36"
    REF_FILE = "zh_meet_f03"


class ControlRoutesTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.app = web.Application()
        setup_control_routes(self.app)
        self.server = TestServer(self.app)
        self.client = TestClient(self.server)
        await self.client.start_server()
        self.host_patch = patch(
            "server.control_routes._host_snapshot",
            return_value={"running": False, "state": "idle"},
        )
        self.host_patch.start()

    async def asyncTearDown(self):
        self.host_patch.stop()
        await self.client.close()

    async def _stage(self, sessionid="sid-test", conn="connected", **extra):
        ws = await self.client.ws_connect("/api/control/ws?role=stage",
                                          headers=WS_HEADERS)
        hello = await ws.receive_json()
        self.assertEqual(hello["type"], "hello")
        payload = {
            "page": "index.html",
            "sessionid": sessionid,
            "conn": conn,
            "title": "鲲语",
            **extra,
        }
        await ws.send_json({"type": "hello", "data": payload})
        registered = await ws.receive_json()
        self.assertEqual(registered["type"], "registered")
        return ws

    async def test_state_offline_and_online(self):
        resp = await self.client.get("/api/control/state")
        self.assertEqual(resp.status, 200)
        body = await resp.json()
        data = body["data"]
        self.assertFalse(data["stage"]["online"])
        self.assertIsNone(data["media"])

        ws = await self._stage()
        await ws.send_json({"type": "status", "data": {
            "conn": "connected",
            "sessionid": "sid-test",
            "recording": False,
            "avatar": "a36",
            "video": {"width": 1080, "height": 1920, "stalled": False},
        }})
        await asyncio.sleep(0.05)
        resp = await self.client.get("/api/control/state")
        body = await resp.json()
        data = body["data"]
        self.assertTrue(data["stage"]["online"])
        # 未配令牌时状态脱敏（#232）：sessionid 不再回显，其余业务字段保留。
        self.assertNotIn("sessionid", data["stage"]["state"])
        self.assertEqual(data["stage"]["state"]["avatar"], "a36")
        await ws.close()

        # 断开后在线状态必须回落，不能继续显示假在线
        await asyncio.sleep(0.05)
        resp = await self.client.get("/api/control/state")
        body = await resp.json()
        self.assertFalse(body["data"]["stage"]["online"])

    async def test_captions_dedupe_and_frame(self):
        ws = await self._stage()
        await ws.send_json({"type": "caption", "data": {
            "speaker": "鲲语", "text": "各位来宾，大家好。", "t": 1000, "final": True,
        }})
        await ws.send_json({"type": "caption", "data": {
            "speaker": "鲲语", "text": "各位来宾，大家好。", "t": 2000, "final": True,
        }})
        raw = b"\xff\xd8\xff\xe0" + b"fake-jpeg" * 20
        await ws.send_json({"type": "frame", "data": {
            "jpeg": base64.b64encode(raw).decode("ascii"),
            "w": 320, "h": 569, "ts": 3000,
        }})
        await asyncio.sleep(0.05)
        resp = await self.client.get("/api/control/state")
        body = await resp.json()
        captions = body["data"]["stage"]["captions"]
        self.assertEqual(len(captions), 1)
        self.assertEqual(captions[0]["text"], "各位来宾，大家好。")
        self.assertTrue(body["data"]["stage"]["frame"]["available"])

        resp = await self.client.get("/api/control/frame")
        self.assertEqual(resp.status, 200)
        self.assertEqual(resp.content_type, "image/jpeg")
        self.assertEqual(await resp.read(), raw)
        await ws.close()

    async def test_duplicate_idle_stage_is_rejected(self):
        ws1 = await self._stage(sessionid="sid-live")
        ws2 = await self.client.ws_connect("/api/control/ws?role=stage",
                                           headers=WS_HEADERS)
        hello = await ws2.receive_json()
        self.assertEqual(hello["type"], "hello")
        await ws2.send_json({"type": "hello", "data": {
            "page": "index.html", "sessionid": None, "conn": "idle",
        }})
        rejected = await ws2.receive_json()
        self.assertEqual(rejected["type"], "error")
        msg = await ws2.receive()
        self.assertEqual(msg.type, web.WSMsgType.CLOSE)
        self.assertEqual(msg.data, 4008)
        await ws1.close()

    async def test_command_relay_and_timeout_error(self):
        ws = await self._stage()

        async def ack_after():
            cmd = await ws.receive_json()
            self.assertEqual(cmd["type"], "command")
            self.assertEqual(cmd["action"], "ping")
            await ws.send_json({
                "type": "ack", "id": cmd["id"], "ok": True,
                "result": {"pong": 123},
            })

        waiter = asyncio.create_task(ack_after())
        resp = await self.client.post("/api/control/command", json={"action": "ping"})
        body = await resp.json()
        await waiter
        self.assertEqual(resp.status, 200)
        self.assertEqual(body["code"], 0)
        self.assertEqual(body["data"]["result"]["pong"], 123)

        resp = await self.client.post("/api/control/command", json={"action": "reboot"})
        self.assertEqual(resp.status, 400)
        body = await resp.json()
        self.assertEqual(body["code"], "invalid")
        await ws.close()

    async def test_command_offline_is_unavailable(self):
        resp = await self.client.post("/api/control/command", json={"action": "ping"})
        self.assertEqual(resp.status, 409)
        body = await resp.json()
        self.assertEqual(body["code"], "unavailable")

    async def test_send_text_targets_stage_session(self):
        avatar = FakeAvatar(opt=FakeOpt())
        session_manager.sessions["sid-stage"] = avatar
        try:
            ws = await self._stage(sessionid="sid-stage")
            resp = await self.client.post("/api/control/send", json={
                "text": "请你介绍本次大会",
                "type": "echo",
                "interrupt": True,
            })
            body = await resp.json()
            self.assertEqual(resp.status, 200)
            self.assertEqual(body["code"], 0)
            self.assertEqual(body["data"]["sessionid"], "sid-stage")
            self.assertEqual(avatar.flushed, 1)
            self.assertEqual(avatar.spoken[-1][0], "请你介绍本次大会")
            await ws.close()
        finally:
            session_manager.sessions.pop("sid-stage", None)

    async def test_send_text_without_stage_media_is_rejected(self):
        resp = await self.client.post("/api/control/send", json={
            "text": "没有画面时不能播", "type": "echo",
        })
        self.assertEqual(resp.status, 409)
        body = await resp.json()
        self.assertIn("舞台画面尚未连接", body["message"])

    async def test_stage_without_session_does_not_fall_back_to_other_session(self):
        """舞台页在线但没连画面时，不能把播报投到另一个活跃会议/压测会话。"""
        avatar = FakeAvatar(opt=FakeOpt())
        session_manager.sessions["sid-other"] = avatar
        try:
            ws = await self._stage(sessionid=None, conn="idle")
            resp = await self.client.get("/api/control/state")
            body = await resp.json()
            self.assertIsNone(body["data"]["media"])
            resp = await self.client.post("/api/control/send", json={
                "text": "不能投到别的会话", "type": "echo",
            })
            self.assertEqual(resp.status, 409)
            self.assertEqual(avatar.spoken, [])
            await ws.close()
        finally:
            session_manager.sessions.pop("sid-other", None)

    async def test_control_token_enforced(self):
        with patch.dict(os.environ, {"KUNYU_CONTROL_TOKEN": "s3cret"}, clear=False):
            resp = await self.client.post("/api/control/command", json={"action": "ping"})
            self.assertEqual(resp.status, 401)
            resp = await self.client.post(
                "/api/control/command",
                json={"action": "ping"},
                headers={"X-Control-Token": "s3cret"},
            )
            self.assertEqual(resp.status, 409)  # 鉴权通过，但舞台离线
        # 未设置 token 时恢复无鉴权行为
        resp = await self.client.post("/api/control/command", json={"action": "ping"})
        self.assertEqual(resp.status, 409)


class ConsoleStaticTest(unittest.TestCase):
    def test_console_page_and_stage_bridge_exist(self):
        repo = Path(__file__).resolve().parents[1]
        console = (repo / "web" / "console-legacy.html").read_text(encoding="utf-8")
        # 交互逻辑独立成可缓存脚本；API 端点字面量不再要求挤在 HTML 里。
        console_js = (repo / "web" / "assets" / "console.js").read_text(encoding="utf-8")
        console_css = (repo / "web" / "assets" / "console.css").read_text(encoding="utf-8")
        index = (repo / "web" / "index.html").read_text(encoding="utf-8")
        bridge = (repo / "web" / "assets" / "js" / "show-agent.js").read_text(encoding="utf-8")
        for key in (
            "btnLeaseAcquire", "btnTake", "btnPanic", "btnRecover", "btnRollback",
            "preflightStatus", "auditList", "stageFrame", "btnSay", "monitorToggle",
            "programScene", "previewScene",
        ):
            self.assertIn(f'id="{key}"', console, key)
        for key in ("btnSettings", "settingsDialog", "confirmDialog", "programSync",
                    "previewStatus", "activity", "stageHint", "btnEditPreview",
                    "btnLeaseRelease", "commandStatus", "settingsForm",
                    "btnProgramme", "programmeAvatar", "programmeVoice",
                    "btnProgrammeSave", "programmeStatus"):
            self.assertIn(f'id="{key}"', console, key)
        self.assertIn("/assets/console.js", console)
        self.assertIn("/assets/console.css", console)
        for endpoint in ("/api/show/state", "/api/show/command", "/api/show/audio", "/api/show/monitor"):
            self.assertIn(endpoint, console_js, endpoint)
        self.assertIn("lease_takeover", console_js)
        self.assertIn("settingsDialog", console_js)
        self.assertNotIn("/offer", console + console_js)
        self.assertNotIn("RTCPeerConnection", console + console_js)
        self.assertIn(".viewport", console_css)
        self.assertIn("prefers-reduced-motion", console_css)
        self.assertIn("show-agent.js", index)
        self.assertIn("guestStandby", index)
        self.assertIn("setRecording", index)
        self.assertIn("type: 'frame'", bridge)
        self.assertIn("type: 'audio'", bridge)

    def test_homepage_is_stage_only_and_links_to_console(self):
        """主页只保留舞台画面；文本/语音播报控件全部由专业编导台承担。"""
        repo = Path(__file__).resolve().parents[1]
        index = (repo / "web" / "index.html").read_text(encoding="utf-8")
        self.assertIn("data-console-link", index)
        self.assertIn('href="/console.html"', index)
        for removed in (
            'id="txtMessage"', 'id="presetQuestions"', 'id="btnSend"',
            'id="btnVoice"', 'id="audioFile"', 'id="txtType"',
        ):
            self.assertNotIn(removed, index, removed)
        # 形象/音色已搬到编导台「节目设置」：舞台页只保留运输与播放按钮。
        self.assertNotIn('id="offerAvatar"', index)
        self.assertNotIn('id="offerRefAudio"', index)
        self.assertNotIn('id="advancedPanel"', index)
        self.assertIn('id="btnStart"', index)


if __name__ == "__main__":
    unittest.main()
