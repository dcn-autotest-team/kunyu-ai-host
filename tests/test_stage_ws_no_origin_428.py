"""#428：无 Origin 的舞台 WS 必须显式声明 ``X-Kunyu-Stage: 1``。

矩阵（判据写死在 ``server.show_routes._same_origin``）：

- 无 Origin + 无声明头 → 4403（本次收紧）；
- 无 Origin + 恰好一条 ``X-Kunyu-Stage: 1`` → 101；
- 无 Origin + 其它值/重复/逗号拼接/空串 → 4403；
- Origin 存在时 Origin 优先：evil/null + 声明头 → 4403；
- 正常同源 Origin → 101（不回归）；#900 起 viewer/display 同样参与该判据。

只构造 aiohttp mocked request / 本机 TestServer；不连 8010/8001/8002/18830/18010。
"""
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer, make_mocked_request
from multidict import CIMultiDict

from server.show_routes import _same_origin, setup_show_routes

INTERNAL_HOST = "127.0.0.1:8010"
PUBLIC_HOST = "kunyu.yanwh.ggff.net"


def make_request(origin=None, header=None, forwarded=None, peer="127.0.0.1",
                 host=INTERNAL_HOST):
    headers = [("Host", host)]
    if origin is not None:
        headers.append(("Origin", origin))
    if header is not None:
        values = header if isinstance(header, (list, tuple)) else [header]
        headers.extend(("X-Kunyu-Stage", value) for value in values)
    if forwarded is not None:
        values = forwarded if isinstance(forwarded, (list, tuple)) else [forwarded]
        headers.extend(("X-Forwarded-Host", value) for value in values)
    transport = None
    if peer is not None:
        transport = mock.Mock()
        transport.get_extra_info.return_value = (peer, 51000)
    return make_mocked_request("GET", "/api/show/ws?role=stage", headers=headers,
                               transport=transport)


class NoOriginJudgmentTest(unittest.TestCase):
    def test_no_origin_without_declaration_is_rejected(self):
        self.assertFalse(_same_origin(make_request()))
        self.assertFalse(_same_origin(make_request(peer="192.168.41.44")))

    def test_no_origin_with_exactly_one_header_is_allowed(self):
        self.assertTrue(_same_origin(make_request(header="1")))
        self.assertTrue(_same_origin(make_request(header="1", peer="192.168.41.44")))

    def test_no_origin_with_forged_or_malformed_header_is_rejected(self):
        for header in ("0", "", "true", "11", "1,1", "1" * 64, ["1", "1"], "１"):
            with self.subTest(header=header):
                self.assertFalse(_same_origin(make_request(header=header)))

    def test_origin_wins_over_the_header(self):
        self.assertFalse(_same_origin(make_request(origin="https://evil.example",
                                                  header="1")))
        self.assertFalse(_same_origin(make_request(origin="null", header="1")))

    def test_same_origin_origin_is_unchanged(self):
        self.assertTrue(_same_origin(make_request(origin="http://" + INTERNAL_HOST)))
        self.assertTrue(_same_origin(make_request(origin="http://" + INTERNAL_HOST,
                                                 header="0")))

    def test_trusted_forwarded_host_branch_is_unchanged(self):
        public = "https://" + PUBLIC_HOST
        self.assertTrue(_same_origin(make_request(origin=public,
                                                  forwarded=PUBLIC_HOST)))
        self.assertFalse(_same_origin(make_request(origin=public,
                                                   forwarded="evil.example")))
        # 非回环 peer 伪造 XFH：哪怕再带声明头，Origin 分支也不会采信 XFH。
        self.assertFalse(_same_origin(make_request(origin=public,
                                                   peer="192.168.41.44",
                                                   forwarded=PUBLIC_HOST,
                                                   header="1")))

    def test_public_origin_without_origin_and_without_header_is_rejected(self):
        # 中继只改写 Host/XFH，不会替客户端补 Origin：无 Origin 仍须声明头。
        self.assertFalse(_same_origin(make_request(forwarded=PUBLIC_HOST)))


class StageWsHandshakeTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        env = patch.dict(os.environ, {"KUNYU_CONTROL_TOKEN": "",
                                      "EVENT_CONTROL_TOKEN": ""}, clear=False)
        env.start()
        self.addCleanup(env.stop)
        app = web.Application()
        setup_show_routes(app,
                          state_path=str(Path(self._tmp.name) / "state.json"),
                          audit_path=str(Path(self._tmp.name) / "audit.jsonl"))
        self.client = TestClient(TestServer(app))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)
        self._ws = []

    async def asyncTearDown(self):
        for ws in self._ws:
            if not ws.closed:
                await ws.close()

    async def _connect(self, role="stage", headers=None):
        ws = await self.client.ws_connect("/api/show/ws?role=" + role,
                                          headers=headers)
        self._ws.append(ws)
        return ws

    async def _assert_closed(self, ws):
        error = await ws.receive_json(timeout=2)
        self.assertEqual(error["type"], "error")
        self.assertIn("same-origin", error["message"])
        close = await ws.receive(timeout=2)
        self.assertEqual(close.type, web.WSMsgType.CLOSE)
        self.assertEqual(close.data, 4403)

    async def _assert_hello(self, ws):
        hello = await ws.receive_json(timeout=2)
        self.assertEqual(hello["type"], "hello")
        return hello

    async def test_no_origin_without_header_closes_4403(self):
        await self._assert_closed(await self._connect())

    async def test_no_origin_with_declaration_is_101(self):
        hello = await self._assert_hello(
            await self._connect(headers={"X-Kunyu-Stage": "1"}))
        self.assertIn("state", hello["data"])

    async def test_no_origin_with_other_values_closes_4403(self):
        for headers in ({"X-Kunyu-Stage": "0"},
                        {"X-Kunyu-Stage": ""},
                        {"X-Kunyu-Stage": "1,1"},
                        {"X-Kunyu-Stage": "1" * 64},
                        CIMultiDict([("X-Kunyu-Stage", "1"), ("X-Kunyu-Stage", "1")])):
            with self.subTest(headers=headers):
                await self._assert_closed(await self._connect(headers=headers))

    async def test_cross_site_origin_with_header_closes_4403(self):
        await self._assert_closed(await self._connect(
            headers={"Origin": "https://evil.example", "X-Kunyu-Stage": "1"}))
        await self._assert_closed(await self._connect(
            headers={"Origin": "null", "X-Kunyu-Stage": "1"}))

    async def test_same_origin_without_header_still_101(self):
        origin = str(self.client.make_url("/")).rstrip("/")
        await self._assert_hello(await self._connect(headers={"Origin": origin}))

    async def test_viewer_and_display_also_require_origin_guard(self):
        # #900：同源准入不再只保护 role=stage；观众/display 同样须同源或显式声明。
        for role in ("viewer", "display"):
            with self.subTest(role=role):
                await self._assert_closed(await self._connect(role=role))
                await self._assert_hello(await self._connect(
                    role=role, headers={"X-Kunyu-Stage": "1"}))


if __name__ == "__main__":
    unittest.main()
