"""控制/管理面统一鉴权中间件回归。

未配置令牌时 no-op（150 现状）；配置后 /api/host/* 与 /api/admin/* 需令牌
（X-Control-Token 或 ?token=），health 探针放行。
"""
import os
import unittest
from html.parser import HTMLParser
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
                for path in ("/api/host/status", "/api/admin/minutes"):
                    self.assertEqual((await c.get(path)).status, 401, path)
                    denied = await c.get(path, headers={"X-Control-Token": "wrong"})
                    self.assertEqual(denied.status, 401, path)
                    self.assertEqual(denied.headers.get("Cache-Control"), "no-store")
                    allowed = await c.get(path, headers={"X-Control-Token": "tk"})
                    self.assertEqual(allowed.status, 200, path)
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


class _ScriptTags(HTMLParser):
    """保留外链脚本的实际顺序和布尔属性，不把注释或内联字符串当成标签。"""

    def __init__(self):
        super().__init__()
        self.scripts = []

    def handle_starttag(self, tag, attrs):
        if tag == "script":
            script = dict(attrs)
            if "src" in script:
                self.scripts.append(script)


class ControlTokenPageLoadTest(unittest.TestCase):
    """E2E-06：受保护页面必须在业务脚本前同步加载一次 control-token.js。"""

    PAGES = ("console-next.html", "host.html", "manage.html", "index.html", "minutes.html",
             "console-legacy.html", "templates.html", "admin-en.html", "history.html",
             "meeting-agenda.html")
    TOKEN = "/assets/js/control-token.js"
    REQUEST_FREE = ("assets/theme.js", "assets/js/stage-cover-url.js",
                    "assets/js/director-phase-clock.js")
    ROOT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web")

    def test_pages_load_control_token_before_business_scripts(self):
        """只忽略缓存版本；令牌脚本安装 fetch 包装之前不得先加载业务脚本。"""
        for name in self.PAGES:
            with self.subTest(page=name):
                parser = _ScriptTags()
                with open(os.path.join(self.ROOT, name), encoding="utf-8") as fh:
                    parser.feed(fh.read())
                parser.close()
                paths = [(tag["src"] or "").partition("?")[0] for tag in parser.scripts]
                self.assertEqual(paths.count(self.TOKEN), 1, f"{name} 令牌脚本缺失或重复")
                index = paths.index(self.TOKEN)
                token = parser.scripts[index]
                self.assertFalse({"async", "defer", "nomodule"} & token.keys(), name)
                self.assertIn(token.get("type", ""), ("", "text/javascript", "application/javascript"))
                for path in paths[:index]:
                    self.assertIn(path.removeprefix("./").removeprefix("/"), self.REQUEST_FREE,
                                  f"{name} 中 {path} 在 control-token.js 之前加载")


if __name__ == "__main__":
    unittest.main()
