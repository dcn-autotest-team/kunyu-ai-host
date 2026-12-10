"""舞台位被占时，第二个 index.html 转为只读观众屏。

- 只读观众屏接收同一份 ShowState（名牌/资料/安全画面），多屏显示一致；
- 它不占舞台位、不回监视帧、不执行命令；
- 舞台页离开后，服务端发 promote，观众屏可见时接管舞台位。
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
        self.ws_ready = asyncio.Event()
        self.stage_rejected = False
        pw = await async_playwright().start()
        self.addAsyncCleanup(pw.stop)
        opts = {"executable_path": os.environ["KUNYU_TEST_CHROMIUM"]} if os.getenv("KUNYU_TEST_CHROMIUM") else {}
        browser = await pw.chromium.launch(**opts)
        self.addAsyncCleanup(browser.close)
        self.page = await browser.new_page()
        self.page.set_default_timeout(4000)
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
            pass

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

    async def test_promote_makes_visible_viewer_take_the_stage(self):
        await self.wait_viewer()
        viewer = self.sockets[1]["ws"]
        viewer.send(json.dumps({"type": "promote",
                                      "data": {"reason": "stage offline", "state": self.state}}))
        await self.page.wait_for_function(
            "ShowAgent.status().viewer === false", timeout=4000)
        self.assertEqual(self.sockets[-1]["role"], "stage")
        self.assertEqual(await self.page.evaluate("document.querySelector('#showLowerName').textContent"),
                         "镜检牌测试")


if __name__ == "__main__":
    unittest.main()
