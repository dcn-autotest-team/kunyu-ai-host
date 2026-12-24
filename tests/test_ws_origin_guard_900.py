"""#900：无令牌部署下所有 WS 通道共用同源/显式声明准入。

覆盖 5 个实际注册的 WS 路由、8 个路径/角色：
- /api/show/ws?role=stage|operator|viewer|display
- /api/show/monitor
- /api/show/audio
- /api/show/frame/ws
- /api/control/ws?role=stage

判据矩阵：
- 跨源 Origin / Origin: null / 无 Origin 且无声明 → 4403；
- Origin 跨源时 X-Kunyu-Stage: 1 不能覆盖（Origin 优先）；
- 同源 Origin、显式 X-Kunyu-Stage: 1、受信回环代理 X-Forwarded-Host → 合法握手；
- 配了 KUNYU_CONTROL_TOKEN 时保留显式凭据契约：有效令牌跨源放行，缺令牌 4401。

只连本机临时 TestServer，不连 8010/150，不启浏览器。
"""
import asyncio
import base64
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
from aiohttp import WSMsgType, web
from aiohttp.test_utils import TestClient, TestServer
from multidict import CIMultiDict

from server import show_audio
from server.control_routes import setup_control_routes
from server.show_audio import AudioTap, FRAME_SAMPLES
from server.show_routes import SHOW_STAGE, setup_show_routes

EVIL_ORIGIN = "https://evil.example"
PUBLIC_HOST = "kunyu.yanwh.ggff.net"
PUBLIC_ORIGIN = "https://" + PUBLIC_HOST

# (名称, 路径, 预期首帧类型)
CHANNELS = (
    ("show-stage", "/api/show/ws?role=stage", "hello"),
    ("show-operator", "/api/show/ws?role=operator", "hello"),
    ("show-viewer", "/api/show/ws?role=viewer", "hello"),
    ("show-display", "/api/show/ws?role=display", "hello"),
    ("show-monitor", "/api/show/monitor", None),
    ("show-audio", "/api/show/audio", "hello"),
    ("show-frame", "/api/show/frame/ws", "fps"),
    ("control-stage", "/api/control/ws?role=stage", "hello"),
)


class WsOriginGuard900Test(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self._env = patch.dict(
            os.environ,
            {"KUNYU_CONTROL_TOKEN": "", "EVENT_CONTROL_TOKEN": ""},
            clear=False,
        )
        self._env.start()
        self._tmp = tempfile.TemporaryDirectory()
        self.tap = AudioTap()
        self.tap.observe(np.zeros(FRAME_SAMPLES, dtype=np.int16))
        self._tap_patch = patch.object(show_audio, "SOURCE", self.tap)
        self._tap_patch.start()
        self.app = web.Application()
        self.state = setup_show_routes(
            self.app,
            state_path=str(Path(self._tmp.name) / "state.json"),
            audit_path=str(Path(self._tmp.name) / "audit.jsonl"),
        )
        setup_control_routes(self.app)
        self.bridge = self.app[SHOW_STAGE]
        self.state.set_frame({
            "jpeg": base64.b64encode(b"\xff\xd8stage900").decode("ascii"),
            "w": 640, "h": 360, "ts": 1798082533090,
        })
        self.client = TestClient(TestServer(self.app))
        await self.client.start_server()

    async def asyncTearDown(self):
        await self.client.close()
        self._tap_patch.stop()
        self._tmp.cleanup()
        self._env.stop()

    def _refresh_audio(self, path):
        if path == "/api/show/audio":
            self.tap.observe(np.zeros(FRAME_SAMPLES, dtype=np.int16))

    async def _assert_rejected(self, path, headers=None):
        self._refresh_audio(path)
        ws = await self.client.ws_connect(path, headers=headers or {})
        try:
            msg = await ws.receive_json(timeout=2)
            self.assertEqual(msg.get("type"), "error")
            self.assertIn("same-origin", str(msg.get("message")))
            close = await ws.receive(timeout=2)
            self.assertEqual(close.type, WSMsgType.CLOSE)
            self.assertEqual(close.data, 4403)
            self.assertEqual(ws.close_code, 4403)
        finally:
            await ws.close()

    async def _assert_auth_rejected(self, path, headers=None):
        self._refresh_audio(path)
        ws = await self.client.ws_connect(path, headers=headers or {})
        try:
            msg = await ws.receive_json(timeout=2)
            self.assertEqual(msg.get("type"), "error")
            self.assertEqual(msg.get("message"), "invalid control token")
            close = await ws.receive(timeout=2)
            self.assertEqual(close.type, WSMsgType.CLOSE)
            self.assertEqual(close.data, 4401)
            self.assertEqual(ws.close_code, 4401)
        finally:
            await ws.close()

    async def _assert_accepted(self, path, headers, expected):
        self._refresh_audio(path)
        ws = await self.client.ws_connect(path, headers=headers)
        try:
            if expected is None:
                # /api/show/monitor 连接成功没有首帧；以注册进 bridge 为准。
                for _ in range(100):
                    if self.bridge.monitors:
                        break
                    await asyncio.sleep(0.01)
                self.assertTrue(self.bridge.monitors)
            else:
                first = await ws.receive_json(timeout=2)
                if expected == "fps":
                    self.assertIn("fps", first)
                    self.assertNotIn("error", first)
                else:
                    self.assertEqual(first.get("type"), "hello", first)
                    self.assertTrue("data" in first or "protocol" in first, first)
        finally:
            await ws.close()
            await asyncio.sleep(0.02)

    async def test_cross_site_and_undeclared_connections_rejected_on_all_channels(self):
        cases = (
            ("evil-origin", {"Origin": EVIL_ORIGIN}),
            ("evil-origin-with-declaration",
             {"Origin": EVIL_ORIGIN, "X-Kunyu-Stage": "1"}),
            ("null-origin", {"Origin": "null"}),
            ("no-origin", None),
            ("malformed-declaration", {"X-Kunyu-Stage": "0"}),
            ("duplicate-declaration",
             CIMultiDict([("X-Kunyu-Stage", "1"), ("X-Kunyu-Stage", "1")])),
        )
        for name, path, _expected in CHANNELS:
            for case, headers in cases:
                with self.subTest(channel=name, case=case):
                    await self._assert_rejected(path, headers)

    async def test_same_origin_and_explicit_declaration_allowed_on_all_channels(self):
        origin = str(self.client.make_url("/")).rstrip("/")
        for name, path, expected in CHANNELS:
            with self.subTest(channel=name, case="same-origin"):
                await self._assert_accepted(path, {"Origin": origin}, expected)
            with self.subTest(channel=name, case="declared-script"):
                await self._assert_accepted(
                    path, {"X-Kunyu-Stage": "1"}, expected)

    async def test_trusted_loopback_relay_forwarded_host_contract_all_channels(self):
        trusted = {"Origin": PUBLIC_ORIGIN, "X-Forwarded-Host": PUBLIC_HOST}
        for name, path, expected in CHANNELS:
            with self.subTest(channel=name, case="trusted-forwarded-host"):
                await self._assert_accepted(path, trusted, expected)
        forged = {"Origin": PUBLIC_ORIGIN, "X-Forwarded-Host": "evil.example"}
        for name, path, _expected in CHANNELS:
            with self.subTest(channel=name, case="forged-forwarded-host"):
                await self._assert_rejected(path, forged)

    async def test_control_token_keeps_cross_origin_credential_contract(self):
        with patch.dict(os.environ, {"KUNYU_CONTROL_TOKEN": "secret"}, clear=False):
            for name, path, expected in CHANNELS:
                with self.subTest(channel=name, case="valid-token-cross-origin"):
                    await self._assert_accepted(
                        path,
                        {"Origin": EVIL_ORIGIN, "X-Control-Token": "secret"},
                        expected,
                    )
                with self.subTest(channel=name, case="missing-token"):
                    await self._assert_auth_rejected(path, {"Origin": EVIL_ORIGIN})


if __name__ == "__main__":
    unittest.main()
