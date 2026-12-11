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
        fps=25,  # config.py --fps 的 argparse 默认值（25fps 时代兜底）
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


class AdminConfigFpsTest(unittest.IsolatedAsyncioTestCase):
    """E2E-05：只读配置快照的 fps 必须取运行时值，不能用 argparse 默认 25。

    config.py 的 --fps default=25 是 25fps 时代兜底；30fps 迁移后运行值在
    KUNYU_RENDER_FPS（app.py load_dotenv 注入）。展示 25 会让运维误判输出帧率。
    """

    async def _client(self):
        return TestClient(TestServer(_app()))

    def test_env_var_wins_over_opt_default(self):
        with mock.patch.dict(os.environ, {"KUNYU_RENDER_FPS": "30"}, clear=True):
            self.assertEqual(server_routes.resolve_render_fps(_opt()), 30)

    def test_env_var_wins_over_env_file(self):
        import tempfile
        with tempfile.NamedTemporaryFile("w", suffix=".env", delete=False) as fh:
            fh.write("KUNYU_RENDER_FPS=30\n")
            env_path = fh.name
        try:
            with mock.patch.dict(os.environ, {"KUNYU_RENDER_FPS": "25"}, clear=True):
                self.assertEqual(
                    server_routes.resolve_render_fps(_opt(), env_path=env_path), 25)
        finally:
            os.unlink(env_path)

    def test_env_file_fallback_when_env_missing(self):
        import tempfile
        with tempfile.NamedTemporaryFile("w", suffix=".env", delete=False) as fh:
            fh.write("# 注释\nKUNYU_RENDER_FPS=30\n")
            env_path = fh.name
        try:
            with mock.patch.dict(os.environ, {}, clear=True):
                self.assertEqual(
                    server_routes.resolve_render_fps(_opt(), env_path=env_path), 30)
        finally:
            os.unlink(env_path)

    def test_falls_back_to_opt_fps_when_nothing_resolves(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(
                server_routes.resolve_render_fps(_opt(), env_path="/nonexistent/.env"), 25)

    def test_invalid_env_value_falls_through(self):
        with mock.patch.dict(os.environ, {"KUNYU_RENDER_FPS": "abc"}, clear=True):
            self.assertEqual(
                server_routes.resolve_render_fps(_opt(), env_path="/nonexistent/.env"), 25)

    async def test_api_snapshot_reports_runtime_fps(self):
        with mock.patch.dict(os.environ, {"KUNYU_RENDER_FPS": "30"}, clear=True):
            async with await self._client() as client:
                resp = await client.get("/api/admin/config")
                cfg = (await resp.json())["data"]["config"]
                self.assertEqual(cfg["fps"], 30)


if __name__ == "__main__":
    unittest.main()
