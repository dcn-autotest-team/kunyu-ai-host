"""控制/管理面统一鉴权中间件回归。

- 未配置令牌：**完全 no-op**（150 内网演示现状，行为不变；#177 的默认安全
  姿态/生成令牌属于部署层，另列为待协调项）；
- 配置令牌：所有非公开接口都要令牌（#177/#181/#232），health 探针与
  `/api/public/*` 等自证路径放行；
- 令牌可用 X-Control-Token、?token= 或服务端回写的会话 cookie 携带（#181：
  新保护前缀无需逐个前端改动）。
"""
import os
import re
import shutil
import subprocess
import unittest
from html.parser import HTMLParser
from pathlib import Path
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
                 "/api/kb/status", "/api/show/state", "/api/control/state",
                 "/api/avatar", "/api/public/bgm", "/page"):
        app.router.add_get(path, ok)
    app.router.add_post("/human", ok)
    app.router.add_post("/api/kb/upload", ok)
    return app


def _no_token_env():
    return {k: v for k, v in os.environ.items()
            if k not in ("KUNYU_CONTROL_TOKEN", "EVENT_CONTROL_TOKEN")}


class ControlAuthMiddlewareTest(unittest.IsolatedAsyncioTestCase):
    async def test_no_token_is_full_noop(self):
        with mock.patch.dict(os.environ, _no_token_env(), clear=True):
            async with TestClient(TestServer(_app())) as c:
                for p in ("/api/host/status", "/api/admin/minutes", "/api/kb/status",
                          "/api/show/state", "/api/control/state", "/api/avatar",
                          "/api/public/bgm"):
                    self.assertEqual((await c.get(p)).status, 200, p)
                self.assertEqual((await c.post("/human")).status, 200)
                self.assertEqual((await c.post("/api/kb/upload")).status, 200)

    async def test_token_enforced_on_all_control_surfaces(self):
        with mock.patch.dict(os.environ, {"KUNYU_CONTROL_TOKEN": "tk"}, clear=False):
            async with TestClient(TestServer(_app())) as c:
                for path in ("/api/host/status", "/api/admin/minutes", "/api/kb/status",
                             "/api/show/state", "/api/control/state", "/api/avatar",
                             "/api/kb/upload"):
                    self.assertEqual((await c.get(path)).status, 401, path)
                self.assertEqual((await c.post("/human")).status, 401)
                wrong = await c.get("/api/host/status", headers={"X-Control-Token": "wrong"})
                self.assertEqual(wrong.status, 401)
                self.assertEqual(wrong.headers.get("Cache-Control"), "no-store")
                for path in ("/api/host/status", "/api/kb/status", "/api/control/state"):
                    self.assertEqual(
                        (await c.get(path, headers={"X-Control-Token": "tk"})).status, 200, path)
                self.assertEqual((await c.get("/api/host/status?token=tk")).status, 200)
                # 健康探针与公开分享路径放行（不泄露配置、自证凭据）。
                for path in ("/api/admin/health/live", "/api/admin/health/ready",
                             "/api/public/bgm"):
                    self.assertEqual((await c.get(path)).status, 200, path)

    async def test_cookie_bridges_newly_protected_prefixes(self):
        with mock.patch.dict(os.environ, {"KUNYU_CONTROL_TOKEN": "tk"}, clear=False):
            async with TestClient(TestServer(_app())) as c:
                # 首次带 ?token= 打开任意页面，服务端回写会话 cookie。
                page = await c.get("/page?token=tk")
                self.assertEqual(page.status, 200)
                self.assertTrue(any(c.key == "kunyu_control_token_v1"
                                    for c in c.session.cookie_jar))
                # 之后同源请求无需逐前缀补头（#181 新增保护面的前端兼容）。
                for path in ("/api/kb/status", "/api/control/state", "/api/show/state"):
                    self.assertEqual((await c.get(path)).status, 200, path)

    async def test_options_preflight_is_not_auth_gated(self):
        with mock.patch.dict(os.environ, {"KUNYU_CONTROL_TOKEN": "tk"}, clear=False):
            async with TestClient(TestServer(_app())) as c:
                res = await c.options("/api/host/status")
                self.assertNotEqual(res.status, 401)
                self.assertEqual(res.headers.get("Allow"), "GET,HEAD")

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
    # 只允许 ?v= 缓存版本；判据是脚本路径与出现顺序，不比对整段标签文本（#440）。
    TOKEN_SRC = re.compile(r"^assets/js/control-token\.js(\?v=[0-9A-Za-z._-]+)?$")
    # 允许先于令牌脚本加载的工具脚本：自身不发请求，没有令牌也不改变行为。
    REQUEST_FREE = ("assets/theme.js", "assets/js/stage-cover-url.js",
                    "assets/js/director-phase-clock.js", "assets/js/home-nav-links.js")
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
                self.assertRegex((token["src"] or "").removeprefix("./").removeprefix("/"),
                                 self.TOKEN_SRC, f"{name} 令牌脚本 src 只能是 control-token.js 或带 ?v=")
                for path in paths[:index]:
                    self.assertIn(path.removeprefix("./").removeprefix("/"), self.REQUEST_FREE,
                                  f"{name} 中 {path} 在 control-token.js 之前加载")


@unittest.skipUnless(shutil.which("node"), "the offline control-token suite needs Node")
class ControlTokenScriptTest(unittest.TestCase):
    """control-token.js 的 URL 脱敏/轮换/401 清理/前缀/Request+URL 处理（#911）。"""

    def test_control_token_client_suite(self):
        root = Path(__file__).resolve().parents[1]
        subprocess.run(
            ["node", "--test", str(root / "tests" / "control_token.test.cjs")],
            check=True, cwd=root,
        )


if __name__ == "__main__":
    unittest.main()
