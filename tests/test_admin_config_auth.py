"""GET /api/admin/config 与 /api/admin/sessions 的管理面鉴权与脱敏回归。

P0：这两个端点原先完全无鉴权并返回 vars(opt) 全量配置（含 ssl 路径、TTS
服务器、文件路径等），在 0.0.0.0 自签 HTTPS 上内网可读走。修复后：
- 未配置 KUNYU_CONTROL_TOKEN 时保持开放（兼容 150 内网），但敏感键脱敏；
- 配置了令牌则要求 X-Control-Token，缺失返回 401。
"""
import argparse
import os
import unittest
from unittest import mock

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from server import routes as server_routes


def _opt():
    return argparse.Namespace(
        model="remote_m150", avatar_id="tpl_meeting_room_man",
        ssl_key="/root/kunyu-app/certs/key.pem", ssl_cert="/root/kunyu-app/certs/cert.pem",
        TTS_SERVER="http://127.0.0.1:8002", data_path="./data",
        REF_FILE="zh_meet_m01", REF_TEXT="", batch_size=16,
    )


def _app():
    app = web.Application()
    app["opt"] = _opt()
    app.router.add_get("/api/admin/config", server_routes.admin_config)
    app.router.add_get("/api/admin/sessions", server_routes.admin_sessions)
    return app


class AdminConfigAuthTest(unittest.IsolatedAsyncioTestCase):
    async def _client(self):
        return TestClient(TestServer(_app()))

    async def test_open_when_no_token_but_sensitive_keys_redacted(self):
        env = {k: v for k, v in os.environ.items()
               if k not in ("KUNYU_CONTROL_TOKEN", "EVENT_CONTROL_TOKEN")}
        with mock.patch.dict(os.environ, env, clear=True):
            async with await self._client() as client:
                resp = await client.get("/api/admin/config")
                self.assertEqual(resp.status, 200)
                cfg = (await resp.json())["data"]["config"]
                # 敏感键脱敏
                self.assertEqual(cfg["ssl_key"], "***")
                self.assertEqual(cfg["ssl_cert"], "***")
                self.assertEqual(cfg["REF_FILE"], "***")
                # 非敏感键照常返回
                self.assertEqual(cfg["model"], "remote_m150")
                self.assertEqual(cfg["batch_size"], 16)

    async def test_requires_token_when_configured(self):
        with mock.patch.dict(os.environ, {"KUNYU_CONTROL_TOKEN": "sekret"}, clear=False):
            async with await self._client() as client:
                r = await client.get("/api/admin/config")
                self.assertEqual(r.status, 401)
                r2 = await client.get("/api/admin/config",
                                      headers={"X-Control-Token": "sekret"})
                self.assertEqual(r2.status, 200)

    async def test_sessions_also_gated(self):
        with mock.patch.dict(os.environ, {"KUNYU_CONTROL_TOKEN": "sekret"}, clear=False):
            async with await self._client() as client:
                r = await client.get("/api/admin/sessions")
                self.assertEqual(r.status, 401)


if __name__ == "__main__":
    unittest.main()
