"""#232：未配令牌时 /api/control/state 只回显脱敏后的业务状态。

不动鉴权默认：未配令牌仍是 200（内网可读），但不再泄露 sessionid / host /
历史指令失败原因与参数；配了令牌则与修前逐字节一致（tests/fixtures 里的
修前响应 + sha256）。控制台页面不消费这组已弃用接口（web/ 0 引用），
这里仍按最小 DOM 断言守住页面可加载。
"""
import copy
import hashlib
import json
import os
import sys
import unittest
from html.parser import HTMLParser
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from server import control_routes  # noqa: E402
from server.control_routes import CONTROL_HUB, setup_control_routes  # noqa: E402
from server.session_manager import session_manager  # noqa: E402

WEB = REPO_ROOT / "web"
FIXTURE = REPO_ROOT / "tests" / "fixtures" / "control_state_232_pre_fix.json"
PRE_FIX_RAW = FIXTURE.read_bytes()
PRE_FIX = json.loads(PRE_FIX_RAW)
PRE_FIX_SHA256 = "a5da7f7003650675e324033468bcfd3df0d0afe87fcad813e4b3a9f9efb8ba65"
TOKEN = "fixture-control-232"


class FrozenClock:
    """固定 time.time()/monotonic()，让修前/修后响应可做字节对照。"""

    @staticmethod
    def time():
        return PRE_FIX["data"]["time"]

    @staticmethod
    def monotonic():
        return 1000.0


class FakeAvatar:
    def __init__(self):
        self.opt = SimpleNamespace(avatar_id="a36", REF_FILE="zh_meet_f01")
        self.recording = True

    def is_speaking(self):
        return True


class ControlStateRedactionTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.env = patch.dict(os.environ, {
            "KUNYU_CONTROL_TOKEN": "", "EVENT_CONTROL_TOKEN": "",
        }, clear=False)
        self.env.start()
        self.addCleanup(self.env.stop)
        self.clock = patch.object(control_routes, "time", FrozenClock)
        self.clock.start()
        self.addCleanup(self.clock.stop)
        self.host = patch.object(
            control_routes, "_host_snapshot",
            return_value=copy.deepcopy(PRE_FIX["data"]["host"]),
        )
        self.host.start()
        self.addCleanup(self.host.stop)

        self.app = web.Application()
        setup_control_routes(self.app)
        hub = self.app[CONTROL_HUB]
        hub.stage = dict(PRE_FIX["data"]["stage"]["state"])
        hub.commands = copy.deepcopy(PRE_FIX["data"]["stage"]["commands"])
        self.sid = hub.stage["sessionid"]
        session_manager.sessions[self.sid] = FakeAvatar()
        self.client = TestClient(TestServer(self.app))
        await self.client.start_server()

    async def asyncTearDown(self):
        session_manager.sessions.pop(self.sid, None)
        await self.client.close()

    async def _state(self, token=None):
        headers = {"X-Control-Token": token} if token else {}
        response = await self.client.get("/api/control/state", headers=headers)
        return response, await response.read()

    async def test_no_token_redacts_identity_and_meeting_details(self):
        response, raw = await self._state()
        self.assertEqual(response.status, 200)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        text = raw.decode("utf-8")
        # 断言方式按任务要求：响应原文 grep 为 0。
        self.assertEqual(text.count("sessionid"), 0)
        self.assertEqual(raw.count(b'"host"'), 0)
        self.assertNotIn(self.sid, text)
        self.assertNotIn("meeting-abc123", text)
        self.assertNotIn("minutes_path", text)
        self.assertNotIn("transcript_tail", text)
        self.assertNotIn("不支持的动作", text)

        data = json.loads(raw)["data"]
        self.assertNotIn("host", data)
        self.assertEqual(set(data), {"time", "stage", "media", "sessions"})

        sessions = data["sessions"]
        self.assertTrue(sessions)
        for item in sessions:
            self.assertNotIn("sessionid", item)
            for key in ("connected", "speaking", "recording", "avatar_id", "ref_file"):
                self.assertIn(key, item)
        self.assertNotIn("sessionid", data["media"])
        for key in ("connected", "speaking", "recording", "avatar_id", "ref_file"):
            self.assertIn(key, data["media"])
        self.assertEqual(data["media"]["avatar_id"], "a36")
        self.assertEqual(data["media"]["ref_file"], "zh_meet_f01")

        stage = data["stage"]
        for key in ("online", "age_sec", "connected_at", "state", "frame", "captions",
                    "commands", "source", "legacy_online", "deprecated", "replacement",
                    "connected", "stale", "status"):
            self.assertIn(key, stage)
        self.assertEqual(stage["status"], "disconnected")
        self.assertEqual(stage["state"]["page"], "index.html")
        self.assertEqual(stage["state"]["conn"], "connected")
        self.assertEqual(stage["state"]["avatar"], "a36")
        self.assertNotIn("sessionid", stage["state"])

        # 历史指令的非敏感部分仍可见：时间、动作、结果；失败原因/参数已去掉。
        commands = stage["commands"]
        self.assertEqual([item["action"] for item in commands],
                         ["qa6-no-such-action", "ping"])
        self.assertEqual([item["ok"] for item in commands], [False, True])
        for item in commands:
            self.assertIn("t", item)
            self.assertNotIn("message", item)
            self.assertNotIn("args", item)

    async def test_token_configured_response_matches_pre_fix_bytes(self):
        with patch.dict(os.environ, {"KUNYU_CONTROL_TOKEN": TOKEN}, clear=False):
            response, raw = await self._state(token=TOKEN)
        self.assertEqual(response.status, 200)
        self.assertEqual(raw, PRE_FIX_RAW)
        self.assertEqual(hashlib.sha256(raw).hexdigest(), PRE_FIX_SHA256)
        data = json.loads(raw)["data"]
        self.assertIn("host", data)
        self.assertEqual(data["host"]["meeting_id"], "meeting-abc123")
        self.assertEqual(data["sessions"][0]["sessionid"], self.sid)
        self.assertEqual(data["media"]["sessionid"], self.sid)
        self.assertEqual(data["stage"]["state"]["sessionid"], self.sid)
        self.assertEqual(data["stage"]["commands"][0]["message"],
                         "不支持的动作：qa6-no-such-action")

    async def test_token_configured_still_rejects_missing_or_wrong_token(self):
        with patch.dict(os.environ, {"KUNYU_CONTROL_TOKEN": TOKEN}, clear=False):
            for headers in ({}, {"X-Control-Token": "wrong"}):
                response = await self.client.get("/api/control/state", headers=headers)
                self.assertEqual(response.status, 401)
                self.assertNotIn("data", await response.json())


class _IdCollector(HTMLParser):
    def __init__(self):
        super().__init__()
        self.ids = set()

    def handle_starttag(self, tag, attrs):
        for name, value in attrs:
            if name == "id" and value:
                self.ids.add(value)


def _dom_ids(html):
    collector = _IdCollector()
    collector.feed(html)
    return collector.ids


class ConsolePagesStillLoadTest(unittest.IsolatedAsyncioTestCase):
    """最小静态断言：控制台页能加载，且没有任何页面消费旧控制状态。"""

    async def asyncSetUp(self):
        app = web.Application()
        for name in ("console-next.html", "manage.html"):
            async def page(_request, name=name):
                return web.FileResponse(WEB / name)

            app.router.add_get("/" + name, page)
        setup_control_routes(app)
        self.client = TestClient(TestServer(app))
        await self.client.start_server()

    async def asyncTearDown(self):
        await self.client.close()

    async def test_console_pages_load_without_control_state_details(self):
        response = await self.client.get("/console-next.html")
        self.assertEqual(response.status, 200)
        ids = _dom_ids(await response.text())
        for key in ("program", "preview", "meetingAgenda", "say"):
            self.assertIn(key, ids)

        response = await self.client.get("/manage.html")
        self.assertEqual(response.status, 200)
        ids = _dom_ids(await response.text())
        for key in ("sessionsContainer", "sessionCount", "configTable"):
            self.assertIn(key, ids)

        response = await self.client.get("/api/control/state")
        self.assertEqual(response.status, 200)
        data = (await response.json())["data"]
        self.assertNotIn("host", data)

    def test_no_web_page_consumes_the_deprecated_control_state(self):
        for path in ("console-next.html", "manage.html",
                     "assets/js/stage-control.js", "assets/console.js"):
            text = (WEB / path).read_text(encoding="utf-8")
            self.assertNotIn("/api/control/state", text, path)


if __name__ == "__main__":
    unittest.main()
