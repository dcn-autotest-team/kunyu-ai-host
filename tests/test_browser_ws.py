"""浏览器采集 WebSocket 端点测试（不启动模型/GPU）。"""
import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from server import host_routes


class FakeRunner:
    def __init__(self):
        self.capture = "browser"
        self.brain = SimpleNamespace(state="discussing")
        self.status = lambda: {"running": True, "capture": self.capture}
        self.pcms = []
        self.calls = []

    def start(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        return {"running": False, "capture": kwargs.get("capture")}

    def feed_pcm(self, pcm):
        self.pcms.append(pcm)
        return True


class BrowserAudioWsTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.runner = FakeRunner()
        patcher = patch.object(host_routes, "runner", self.runner)
        patcher.start()
        self.addCleanup(patcher.stop)
        app = web.Application()
        app[host_routes._lifecycle_lock] = asyncio.Lock()
        app.router.add_get("/api/host/audio", host_routes.audio_ws)
        self.http = TestClient(TestServer(app))
        await self.http.start_server()
        self.addAsyncCleanup(self.http.close)

    async def test_binary_pcm_is_fed_to_runner(self):
        ws = await self.http.ws_connect("/api/host/audio")
        await ws.send_bytes(b"\x01\x02" * 1600)
        await asyncio.sleep(0.05)
        self.assertEqual(len(self.runner.pcms), 1)
        await ws.close()

    async def test_non_browser_capture_rejected(self):
        self.runner.capture = "server"
        ws = await self.http.ws_connect("/api/host/audio")
        msg = await ws.receive_json()
        self.assertEqual(msg.get("code"), -1)
        await ws.close()

    async def test_meeting_not_running_rejected(self):
        self.runner.brain = SimpleNamespace(state="closed")
        ws = await self.http.ws_connect("/api/host/audio")
        msg = await ws.receive_json()
        self.assertEqual(msg.get("code"), -1)
        await ws.close()

    async def test_second_capture_client_takes_over(self):
        ws1 = await self.http.ws_connect("/api/host/audio")
        ws2 = await self.http.ws_connect("/api/host/audio")
        # ws1 应收到 4001 关闭；ws2 保持可用并继续喂帧
        msg = await ws1.receive()
        self.assertIn(msg.type, (web.WSMsgType.CLOSE, web.WSMsgType.CLOSED,
                                 web.WSMsgType.CLOSING))
        await ws2.send_bytes(b"\x00\x10" * 1600)
        await asyncio.sleep(0.05)
        self.assertEqual(len(self.runner.pcms), 1)
        await ws2.close()


class StartCaptureParamTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.runner = FakeRunner()
        self.runner.brain = None
        patcher = patch.object(host_routes, "runner", self.runner)
        patcher.start()
        self.addCleanup(patcher.stop)
        app = web.Application()
        app[host_routes._lifecycle_lock] = asyncio.Lock()
        app.router.add_post("/api/host/start", host_routes.start)
        self.http = TestClient(TestServer(app))
        await self.http.start_server()
        self.addAsyncCleanup(self.http.close)

    async def test_start_passes_browser_capture(self):
        resp = await self.http.post("/api/host/start",
                                    json={"sessionid": "s1", "mode": "loopback",
                                          "capture": "browser"})
        self.assertEqual(resp.status, 200)
        body = await resp.json()
        self.assertEqual(body.get("code"), 0)
        self.assertEqual(self.runner.calls[0][1].get("capture"), "browser")


if __name__ == "__main__":
    unittest.main()
