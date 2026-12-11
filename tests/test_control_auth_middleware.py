"""控制/管理面统一鉴权中间件回归。

未配置令牌时 no-op（150 现状）；配置后 /api/host/* 与 /api/admin/* 需令牌
（X-Control-Token 或 ?token=），health 探针放行。
"""
import os
import re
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


class ControlTokenPageLoadTest(unittest.TestCase):
    """E2E-06：受保护页面必须同步加载 control-token.js（且紧跟 theme.js）。"""

    PAGES = ("console-next.html", "host.html", "manage.html", "index.html", "minutes.html",
             # 范围外但同样调用 /api/host/ 的页面（修复会话补入，避免新页漏挂）：
             "console-legacy.html", "templates.html")
    TAG = '<script src="/assets/js/control-token.js"></script>'
    REQUEST_FREE = ("stage-cover-url.js", "director-phase-clock.js")
    ROOT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web")

    def test_pages_load_control_token_before_business_scripts(self):
        """契约是「同步加载、早于任何业务脚本」：脚本猴补 window.fetch，
        晚于任何 fetch 调用就会漏带 X-Control-Token。
        manage.html 的令牌脚本在 theme.js(39) 之前（line 14），同样满足且更早，
        因此这里不强制「紧跟 theme.js」，只强制「先于所有其它 /assets/js/ 脚本」。
        """
        for name in self.PAGES:
            with self.subTest(page=name):
                with open(os.path.join(self.ROOT, name), encoding="utf-8") as fh:
                    html = fh.read()
                self.assertIn(self.TAG, html, f"{name} 未加载 control-token.js")
                self.assertNotIn('src="/assets/js/control-token.js" defer', html, name)
                self.assertNotIn('src="/assets/js/control-token.js" async', html, name)
                token_at = html.index(self.TAG)
                for match in re.finditer(r'src="(?:/)?assets/js/([^"]+)"', html):
                    partial = match.group(1)
                    if partial.startswith("control-token.js"):
                        continue
                    # 纯地址/主题工具，不发任何请求（已核对无 fetch/XHR），可早于令牌脚本。
                    if partial.split("?")[0] in self.REQUEST_FREE:
                        continue
                    self.assertGreater(match.start(), token_at,
                                       f"{name} 中 {partial} 在 control-token.js 之前加载")


if __name__ == "__main__":
    unittest.main()
