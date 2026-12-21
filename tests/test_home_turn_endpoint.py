"""首页语音对话的句尾判定（Jev 小服务 HTTP 客户端 + asr_server 的 continue 分支）。

不起真实服务、不连模型：用 aiohttp 的 TestServer 当假 Jev 服务。
"""
import asyncio
import base64
import os
import unittest
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from server.home_turn_endpoint import HomeTurnEndpoint, ENDPOINT_WINDOW_BYTES


class FakeJev:
    def __init__(self, prob=0.2, status=200, payload=None):
        self.calls = []
        self.prob = prob
        self.status = status
        self.payload = payload

    async def handler(self, request):
        self.calls.append(await request.json())
        if self.status != 200:
            return web.json_response({"error": "nope"}, status=self.status)
        if self.payload is not None:
            return web.json_response(self.payload)
        return web.json_response({"prob": self.prob, "ms": 1.0})


class HomeTurnEndpointTest(unittest.IsolatedAsyncioTestCase):
    async def _serve(self, fake):
        app = web.Application()
        app.router.add_post("/prob", fake.handler)
        client = TestClient(TestServer(app))
        await client.start_server()
        self.addAsyncCleanup(client.close)
        return client

    async def test_disabled_without_url(self):
        endpoint = HomeTurnEndpoint(url="")
        self.assertFalse(endpoint.enabled)
        self.assertIsNone(await endpoint.prob(b"\x00" * 640))

    async def test_sends_last_8s_and_parses_prob(self):
        fake = FakeJev(prob=0.2)
        client = await self._serve(fake)
        endpoint = HomeTurnEndpoint(url=str(client.make_url("/prob")))
        pcm = bytes(range(256)) * 1200  # 307200 B > 8 秒（256000 B）
        self.assertAlmostEqual(await endpoint.prob(pcm), 0.2)
        sent = base64.b64decode(fake.calls[0]["pcm"])
        self.assertEqual(len(sent), ENDPOINT_WINDOW_BYTES)
        self.assertEqual(sent, pcm[-ENDPOINT_WINDOW_BYTES:])
        self.assertEqual(fake.calls[0]["rate"], 16000)

    async def test_http_error_is_fail_open_and_backs_off(self):
        fake = FakeJev(status=500)
        client = await self._serve(fake)
        endpoint = HomeTurnEndpoint(url=str(client.make_url("/prob")))
        self.assertIsNone(await endpoint.prob(b"\x00" * 640))
        self.assertIsNone(await endpoint.prob(b"\x00" * 640))  # 30 秒内不再发请求
        self.assertEqual(len(fake.calls), 1)

    async def test_bad_probability_is_fail_open(self):
        fake = FakeJev(payload={"prob": 1.5})
        client = await self._serve(fake)
        endpoint = HomeTurnEndpoint(url=str(client.make_url("/prob")))
        self.assertIsNone(await endpoint.prob(b"\x00" * 640))
        self.assertFalse(endpoint.available)


class AsrContinueTest(unittest.IsolatedAsyncioTestCase):
    """asr_server 收到 is_speaking:false 后：概率低 → continue；最终 → 原样 final。"""

    async def asyncSetUp(self):
        from tests.test_asr_server import load_asr_server

        self.module = load_asr_server()

    async def _start(self, fake):
        jev_app = web.Application()
        jev_app.router.add_post("/prob", fake.handler)
        jev = TestClient(TestServer(jev_app))
        await jev.start_server()
        self.addAsyncCleanup(jev.close)

        env = patch.dict(os.environ, {
            "KUNYU_HOME_TURN_ENDPOINT_URL": str(jev.make_url("/prob")),
            "KUNYU_HOME_TURN_ENDPOINT_MAX_CONTINUES": "2",
            "KUNYU_HOME_TURN_ENDPOINT_THRESHOLD": "0.5",
        })
        env.start()
        self.addCleanup(env.stop)

        app = web.Application()
        app.router.add_get("/asr", self.module.asr_websocket_handler)
        http = TestClient(TestServer(app))
        await http.start_server()
        self.addAsyncCleanup(http.close)
        return http

    async def test_low_probability_returns_continue_then_final(self):
        http = await self._start(FakeJev(prob=0.1))
        with patch.object(self.module, "_run_inference", return_value=("你好。", 0, 0)) as infer:
            async with http.ws_connect("/asr") as ws:
                await ws.send_json({"is_speaking": True, "wav_name": "home-chat", "mode": "2pass"})
                await ws.send_bytes(bytes(6400))
                await ws.send_json({"is_speaking": False})
                first = await ws.receive_json(timeout=2)
                self.assertFalse(first["is_final"])
                self.assertEqual(first["action"], "continue")
                self.assertNotIn("text", first)

                await ws.send_bytes(bytes(640))  # 继续收音：音频接着累积到同一段
                await ws.send_json({"is_speaking": False})
                second = await ws.receive_json(timeout=2)
                self.assertEqual(second["action"], "continue")

                await ws.send_json({"is_speaking": False})
                third = await ws.receive_json(timeout=2)
        self.assertTrue(third["is_final"])
        self.assertEqual(third["text"], "你好。")
        # 两次 continue + 一次 final：只在最终出 final 时转写一次
        self.assertEqual(infer.call_count, 1)

    async def test_high_probability_finalizes_immediately(self):
        http = await self._start(FakeJev(prob=0.9))
        with patch.object(self.module, "_run_inference", return_value=("好的。", 0, 0)):
            async with http.ws_connect("/asr") as ws:
                await ws.send_json({"is_speaking": True, "wav_name": "home-chat", "mode": "2pass"})
                await ws.send_bytes(bytes(6400))
                await ws.send_json({"is_speaking": False})
                first = await ws.receive_json(timeout=2)
        self.assertTrue(first["is_final"])
        self.assertEqual(first["text"], "好的。")

    async def test_meeting_channel_never_asks_endpoint(self):
        fake = FakeJev(prob=0.1)
        http = await self._start(fake)
        with patch.object(self.module, "_run_inference", return_value=("会议", 0, 0)):
            async with http.ws_connect("/asr") as ws:
                await ws.send_json({"is_speaking": True, "wav_name": "live", "mode": "2pass"})
                await ws.send_bytes(bytes(6400))
                await ws.send_json({"is_speaking": False})
                first = await ws.receive_json(timeout=2)
        self.assertTrue(first["is_final"])
        self.assertEqual(fake.calls, [])


if __name__ == "__main__":
    unittest.main()
