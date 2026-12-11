"""控制/管理面统一鉴权中间件回归。

未配置令牌时 no-op（150 现状）；配置后 /api/host/* 与 /api/admin/* 需令牌
（X-Control-Token 或 ?token=），health 探针放行。
"""
import os
import unittest
from unittest import mock

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from server.auth_middleware import control_auth_middleware


def _app():
    app = web.Application(middlewares=[control_auth_middleware])

    async def ok(request):
        return web.json_response({"ok": True})

    for path in ("/api/host/status", "/api/admin/minutes",
                 "/api/admin/health/live", "/api/admin/health/ready",
                 "/api/kb/status", "/api/show/state"):
        app.router.add_get(path, ok)
    return app


def _no_token_env():
    return {k: v for k, v in os.environ.items()
            if k not in ("KUNYU_CONTROL_TOKEN", "EVENT_CONTROL_TOKEN")}


class ControlAuthMiddlewareTest(unittest.IsolatedAsyncioTestCase):
    async def test_no_token_is_noop(self):
        with mock.patch.dict(os.environ, _no_token_env(), clear=True):
            async with TestClient(TestServer(_app())) as c:
                for p in ("/api/host/status", "/api/admin/minutes", "/api/kb/status"):
                    r = await c.get(p)
                    self.assertEqual(r.status, 200, p)

    async def test_token_enforced_on_host_and_admin(self):
        with mock.patch.dict(os.environ, {"KUNYU_CONTROL_TOKEN": "tk"}, clear=False):
            async with TestClient(TestServer(_app())) as c:
                self.assertEqual((await c.get("/api/host/status")).status, 401)
                self.assertEqual((await c.get("/api/admin/minutes")).status, 401)
                self.assertEqual(
                    (await c.get("/api/host/status", headers={"X-Control-Token": "tk"})).status, 200)
                self.assertEqual((await c.get("/api/host/status?token=tk")).status, 200)
                # 健康探针放行
                self.assertEqual((await c.get("/api/admin/health/live")).status, 200)
                self.assertEqual((await c.get("/api/admin/health/ready")).status, 200)
                # 非受保护前缀不受影响
                self.assertEqual((await c.get("/api/kb/status")).status, 200)
                self.assertEqual((await c.get("/api/show/state")).status, 200)

    async def test_event_control_token_alias(self):
        env = _no_token_env()
        env["EVENT_CONTROL_TOKEN"] = "ev"
        with mock.patch.dict(os.environ, env, clear=True):
            async with TestClient(TestServer(_app())) as c:
                self.assertEqual((await c.get("/api/host/status")).status, 401)
                self.assertEqual(
                    (await c.get("/api/host/status", headers={"X-Control-Token": "ev"})).status, 200)


if __name__ == "__main__":
    unittest.main()
