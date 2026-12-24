"""舞台位被占时，第二个 index.html 转为只读观众屏。

- 只读观众屏接收同一份 ShowState（名牌/资料/安全画面），多屏显示一致；
- 它不占舞台位、不回监视帧、不执行命令；
- 因 4008/4009 临时让位待命的舞台页收到 promote 后要能接回舞台位；
- URL 显式指定的永久只读 display 页（role=display/viewer、viewer=1）不抢舞台位。
"""
import asyncio
import json
import mimetypes
import os
import unittest
from pathlib import Path
from urllib.parse import urlsplit

try:
    from playwright.async_api import async_playwright
except ImportError:  # pragma: no cover - 只在没有 Playwright 的环境跳过
    async_playwright = None

WEB = Path(__file__).resolve().parents[1] / "web"


def snapshot(revision, name):
    return {
        "revision": revision,
        "program": {"scene": "lower_third", "data": {"name": name, "title": ""}},
        "preview": {"scene": "avatar_live", "data": {}},
        "graphic": {"preview": None, "program": None},
        "captions": {"visible": True, "mode": "all"},
        "audio": {"muted": False},
        "display": {"bigscreen": False},
        "avatar": {"desired": "disconnected", "sessionid": None},
        "meeting": {"running": False},
        "stage": {"online": True, "page": "index.html"},
    }


@unittest.skipIf(async_playwright is None, "Playwright required for viewer mode test")
class StageViewerMode(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.state = snapshot(7, "镜检牌测试")
        self.sockets = []
        self.viewer_messages = []
        self.ws_ready = asyncio.Event()
        self.stage_rejected = False
        self.errors = []
        pw = await async_playwright().start()
        self.addAsyncCleanup(pw.stop)
        opts = {"executable_path": os.environ["KUNYU_TEST_CHROMIUM"]} if os.getenv("KUNYU_TEST_CHROMIUM") else {}
        self.browser = await pw.chromium.launch(**opts)
        self.addAsyncCleanup(self.browser.close)
        self.page = await self.browser.new_page()
        self.page.set_default_timeout(4000)
        self.page.on("pageerror", lambda error: self.errors.append(str(error)))
        await self.page.route("**/*", self.route)
        await self.page.route_web_socket("**/api/show/ws*", self.open_socket)
        await self.page.goto("http://127.0.0.1:18002/index.html?show_control=1")
        await asyncio.wait_for(self.ws_ready.wait(), 3)

    async def route(self, route):
        url = urlsplit(route.request.url)
        if url.hostname != "127.0.0.1":
            return await route.abort()
        if url.path == "/api/show/state":
            return await route.fulfill(json={"code": 0, "data": self.state})
        path = (WEB / url.path.lstrip("/")).resolve()
        if WEB in path.parents and path.is_file():
            return await route.fulfill(
                body=path.read_bytes(),
                content_type=mimetypes.guess_type(path.name)[0] or "application/octet-stream")
        return await route.fulfill(json={"code": 0, "data": {}})

    async def open_socket(self, ws):
        role = "viewer" if "role=viewer" in ws.url else "stage"
        self.sockets.append({"role": role, "ws": ws})

        def receive(text):
            if role == "viewer":
                self.viewer_messages.append(json.loads(text)["type"] if isinstance(text, str) else "binary")

        ws.on_message(receive)
        if role == "stage" and not self.stage_rejected:
            # 第一次舞台页注册被另一个（后台）大屏页占位：4008 待命。
            self.stage_rejected = True
            ws.send(json.dumps({"type": "error",
                                      "message": "另一个舞台页正在控制；本页进入待命"}))
            await asyncio.sleep(0.01)
            await ws.close(code=4008, reason="stage busy")
            return
        hello = {"state": self.state, "viewer": role == "viewer"}
        ws.send(json.dumps({"type": "hello", "data": hello}))
        if role == "viewer":
            self.ws_ready.set()

    async def wait_viewer(self):
        await self.page.wait_for_function(
            "window.ShowAgent && ShowAgent.status().viewer === true")
        await self.page.wait_for_function(
            "ShowAgent.status().applied_revision === 7")

    async def test_viewer_shows_program_without_stage_slot(self):
        await self.wait_viewer()
        lower = self.page.locator("#showLowerThird")
        await lower.wait_for(state="visible")
        self.assertEqual(await self.page.locator("#showLowerName").text_content(), "镜检牌测试")
        # 只读：没有第二次舞台页注册，也没有上报 status。
        self.assertEqual([item["role"] for item in self.sockets], ["stage", "viewer"])
        self.assertEqual(await self.page.evaluate("document.querySelector('#audio').muted"), False)

    async def test_promote_makes_visible_standby_take_the_stage(self):
        await self.wait_viewer()
        self.assertFalse(await self.page.evaluate("document.hidden"))
        viewer = self.sockets[1]["ws"]
        updated = snapshot(8, "更新后的名牌")
        updated["stage"]["online"] = False
        self.state = updated
        viewer.send(json.dumps({"type": "promote",
                                "data": {"reason": "stage offline", "state": updated}}))
        await self.page.wait_for_function("ShowAgent.status().viewer === false", timeout=4000)
        await self.page.wait_for_function(
            "ShowAgent.status().accepted && ShowAgent.role() === 'operator'", timeout=4000)
        self.assertEqual(self.sockets[-1]["role"], "stage")
        await self.page.wait_for_function("ShowAgent.status().applied_revision === 8")
        self.assertEqual(await self.page.locator("#showLowerName").text_content(), "更新后的名牌")
        self.assertEqual(self.errors, [])

    async def test_hidden_standby_promotes_after_visibility_returns(self):
        await self.wait_viewer()
        await self.page.evaluate(
            "Object.defineProperty(document, 'hidden', {configurable: true, get: () => true})")
        viewer = self.sockets[1]["ws"]
        updated = snapshot(8, "后台更新名牌")
        updated["stage"]["online"] = False
        self.state = updated
        viewer.send(json.dumps({"type": "promote",
                                "data": {"reason": "stage offline", "state": updated}}))
        await self.page.wait_for_function("ShowAgent.status().applied_revision === 8")
        await self.page.wait_for_timeout(150)
        self.assertEqual([s["role"] for s in self.sockets], ["stage", "viewer"])
        self.assertTrue(await self.page.evaluate("ShowAgent.status().viewer"))
        await self.page.evaluate("""() => {
            delete document.hidden;
            document.dispatchEvent(new Event('visibilitychange'));
        }""")
        await self.page.wait_for_function("ShowAgent.status().viewer === false", timeout=4000)
        await self.page.wait_for_function(
            "ShowAgent.status().accepted && ShowAgent.role() === 'operator'", timeout=4000)
        self.assertEqual(self.sockets[-1]["role"], "stage")
        self.assertEqual(await self.page.locator("#showLowerName").text_content(), "后台更新名牌")
        self.assertEqual(self.errors, [])

    async def test_explicit_display_role_ignores_promote(self):
        for query in ("role=display", "role=viewer", "viewer=1"):
            with self.subTest(query=query):
                self.state = snapshot(7, "镜检牌测试")
                self.sockets.clear()
                self.viewer_messages.clear()
                self.stage_rejected = False
                self.ws_ready = asyncio.Event()
                await self.page.goto("http://127.0.0.1:18002/index.html?" + query)
                await asyncio.wait_for(self.ws_ready.wait(), 3)
                await self.page.wait_for_function(
                    "window.ShowAgent && ShowAgent.status().viewer === true"
                    " && ShowAgent.status().applied_revision === 7")
                self.assertEqual([s["role"] for s in self.sockets], ["viewer"],
                                 "explicit display page must not try to attach as stage")
                viewer = self.sockets[0]["ws"]
                updated = snapshot(8, "观众更新名牌")
                updated["stage"]["online"] = False
                self.state = updated
                viewer.send(json.dumps({"type": "promote",
                                        "data": {"reason": "stage offline", "state": updated}}))
                await self.page.wait_for_function("ShowAgent.status().applied_revision === 8")
                self.assertEqual(await self.page.locator("#showLowerName").text_content(), "观众更新名牌")
                self.assertEqual(await self.page.evaluate("ShowAgent.role()"), "display")
                self.assertFalse(await self.page.evaluate("ShowAgent.mediaAvailable()"))
                self.assertEqual([s["role"] for s in self.sockets], ["viewer"])
                self.assertIn("hello", self.viewer_messages)
                self.assertFalse(set(self.viewer_messages) - {"hello", "ping"}, self.viewer_messages)
        self.assertEqual(self.errors, [])


if __name__ == "__main__":
    unittest.main()
