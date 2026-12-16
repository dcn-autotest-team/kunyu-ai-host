"""根静态目录与 POST 方法的契约。只使用临时目录、合成处理器与本机 aiohttp。"""
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import aiohttp_cors
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from server.auth_middleware import control_auth_middleware
from server.routes import _setup_web


class StaticMethodContract(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        env = mock.patch.dict(os.environ, {"KUNYU_CONTROL_TOKEN": "", "EVENT_CONTROL_TOKEN": ""})
        env.start()
        self.addCleanup(env.stop)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        (self.root / "index.html").write_text("fixture", encoding="utf-8")
        self.app = web.Application(middlewares=[control_auth_middleware])
        self.calls = []

    async def endpoint(self, request):
        self.calls.append(request.method)
        return web.Response(text=request.method)

    async def client(self, *, cors=False):
        _setup_web(self.app, self.root)
        if cors:
            config = aiohttp_cors.setup(self.app, defaults={
                "https://fixture.example": aiohttp_cors.ResourceOptions(),
            })
            for route in list(self.app.router.routes()):
                config.add(route)
        client = TestClient(TestServer(self.app))
        await client.start_server()
        self.addAsyncCleanup(client.close)
        return client

    async def test_get_head_and_real_methods(self):
        self.app.router.add_post("/api/fixture/save", self.endpoint)
        self.app.router.add_post("/offer", self.endpoint)
        self.app.router.add_patch("/api/fixture/save", self.endpoint)
        os.environ["KUNYU_CONTROL_TOKEN"] = "fixture"
        headers = {"X-Control-Token": "fixture"}
        c = await self.client()
        res = await c.get("/api/fixture/save?x=1", headers=headers)
        self.assertEqual(res.status, 405)
        self.assertEqual(res.headers["Allow"], "PATCH, POST")
        self.assertEqual(res.headers["Cache-Control"], "no-store")
        body = await res.json()
        self.assertEqual(body["code"], "method_not_allowed")
        self.assertEqual(body["allowed_methods"], ["PATCH", "POST"])
        head = await c.head("/offer", headers=headers)
        self.assertEqual((head.status, head.headers["Allow"], await head.read()), (405, "POST", b""))
        self.assertEqual(self.calls, [])
        self.assertEqual(await (await c.post("/api/fixture/save")).text(), "POST")
        self.assertEqual(await (await c.patch("/api/fixture/save")).text(), "PATCH")
        self.assertEqual(self.calls, ["POST", "PATCH"])

    async def test_read_routes_static_navigation_and_real_404(self):
        async def missing(request):
            return web.json_response({"code": "missing_item"}, status=404)

        self.app.router.add_post("/api/fixture/document", self.endpoint)
        self.app.router.add_get("/api/fixture/document", missing)
        self.app.router.add_get("/api/fixture/{item}", self.endpoint)
        self.app.router.add_post("/api/fixture/details", self.endpoint)
        self.app.router.add_post("/index.html", self.endpoint)
        self.app.router.add_static("/event/", self.root)
        os.environ["KUNYU_CONTROL_TOKEN"] = "fixture"
        c = await self.client()
        c.session.headers["X-Control-Token"] = "fixture"
        self.assertEqual(await (await c.get("/api/fixture/document")).json(), {"code": "missing_item"})
        self.assertEqual(await (await c.get("/api/fixture/details")).text(), "GET")
        for url in ("/index.html", "/event/index.html"):
            self.assertEqual(await (await c.get(url)).text(), "fixture")
        for url in ("/api/absent", "/absent.js", "/api/fixture/document/"):
            res = await c.get(url)
            self.assertEqual(res.status, 404)
            self.assertNotIn("Allow", res.headers)

    async def test_missing_page_returns_html_404_not_empty_body(self):
        assets = self.root / "assets"
        assets.mkdir()
        (assets / "app.css").write_bytes(b"body{}")
        # /event/、/kunyu/ 是独立静态挂载，未命中曾绕过根目录兜底（#508）。
        self.app.router.add_static("/event/", self.root)
        self.app.router.add_static("/kunyu/", self.root)
        c = await self.client()
        for url in ("/event/nope/", "/nope/", "/nope", "/a/b/c/nope.html",
                    "/event/nope.html", "/assets/missing.css"):
            res = await c.get(url)
            self.assertEqual(res.status, 404, url)
            self.assertEqual(res.headers["Content-Type"], "text/html; charset=utf-8", url)
            self.assertEqual(res.headers["X-Content-Type-Options"], "nosniff", url)
            self.assertEqual(res.headers["Cache-Control"], "no-store", url)
            self.assertGreater(int(res.headers["Content-Length"]), 0, url)
            body = await res.text()
            self.assertGreater(len(body), 0, url)
            self.assertIn("页面不存在", body)
            self.assertIn('href="/"', body)
        for url in ("/event/nope.html", "/nope/", "/a/b/c/nope.html"):
            head = await c.head(url)
            self.assertEqual(head.status, 404, url)
            self.assertEqual(head.headers["Content-Type"], "text/html; charset=utf-8", url)
            self.assertEqual(head.headers["Cache-Control"], "no-store", url)
            self.assertGreater(int(head.headers["Content-Length"]), 0, url)
            self.assertEqual(await head.read(), b"")
        for url in ("/event/index.html", "/kunyu/index.html"):
            self.assertEqual((await c.get(url)).status, 200, url)

    async def test_missing_api_stays_json_404(self):
        c = await self.client()
        res = await c.get("/api/nope")
        self.assertEqual(res.status, 404)
        self.assertEqual(res.headers["Content-Type"], "application/json; charset=utf-8")
        body = await res.json()
        self.assertEqual(body["code"], "not_found")
        self.assertTrue(body["message"])

    async def test_existing_static_hits_still_200(self):
        assets = self.root / "assets"
        assets.mkdir()
        (assets / "app.css").write_bytes(b"body{}")
        c = await self.client()
        for url, expected in (("/index.html", b"fixture"), ("/assets/app.css", b"body{}")):
            res = await c.get(url)
            self.assertEqual((res.status, await res.read()), (200, expected), url)

    async def test_credentials_checked_before_method_hint(self):
        os.environ.update(KUNYU_CONTROL_TOKEN="fixture", EVENT_CONTROL_TOKEN="event")
        self.app.router.add_post("/api/host/fixture", self.endpoint)
        self.app.router.add_post("/api/show/fixture", self.endpoint)
        self.app.router.add_post("/api/event/fixture", self.endpoint)
        c = await self.client()
        control = {"X-Control-Token": "fixture"}
        # 受保护前缀鉴权先于方法提示：无凭据 401，拿不到 Allow。
        for url in ("/api/host/fixture", "/api/show/fixture"):
            res = await c.get(url)
            self.assertEqual(res.status, 401, url)
            self.assertNotIn("Allow", res.headers)
        # /api/event/* 属于显式公开前缀（自带 X-Event-Token 模型），方法提示可见；
        # 但仍不能进入业务处理器。
        res = await c.get("/api/event/fixture")
        self.assertEqual((res.status, res.headers["Allow"]), (405, "POST"))
        for url, headers in (("/api/host/fixture", control),
                             ("/api/show/fixture", control),
                             ("/api/event/fixture", {"X-Event-Token": "event"})):
            self.assertEqual((await c.get(url, headers=headers)).status, 405, url)
        self.assertFalse(self.calls)

    async def test_method_hint_visible_on_intranet_without_token(self):
        self.app.router.add_post("/api/show/fixture", self.endpoint)
        c = await self.client()
        # 未配置令牌时本机/内网就是可信调用方（#177 的新姿态）：GET 必须 405，
        # 而不是被根静态目录吞成 404/空体（#188）。
        res = await c.get("/api/show/fixture")
        self.assertEqual((res.status, res.headers["Allow"]), (405, "POST"))
        self.assertEqual((await res.json())["code"], "method_not_allowed")
        self.assertFalse(self.calls)

    async def test_keep_existing_static_resources_and_directories(self):
        import gzip

        os.environ["KUNYU_CONTROL_TOKEN"] = "fixture"
        headers = {"X-Control-Token": "fixture", "Accept-Encoding": "gzip"}
        assets = self.root / "api" / "fixture"
        assets.mkdir(parents=True)
        (assets / "document").write_bytes(b"static")
        (assets / "compressed.gz").write_bytes(gzip.compress(b"compressed"))
        (assets / "folder").mkdir()
        self.app.router.add_post("/api/fixture/document", self.endpoint)
        self.app.router.add_post("/api/fixture/compressed", self.endpoint)
        self.app.router.add_post("/api/fixture/folder", self.endpoint)
        c = await self.client()
        for name, data in (("document", b"static"), ("compressed", b"compressed")):
            res = await c.get("/api/fixture/" + name, headers=headers)
            self.assertEqual((res.status, await res.read()), (200, data))
        self.assertEqual((await c.get("/api/fixture/folder", headers=headers)).status, 403)
        self.assertFalse(self.calls)

    async def test_preflight_registered_after_mount(self):
        self.app.router.add_post("/api/fixture/save", self.endpoint)
        os.environ["KUNYU_CONTROL_TOKEN"] = "fixture"
        c = await self.client(cors=True)
        res = await c.get("/api/fixture/save", headers={"X-Control-Token": "fixture"})
        self.assertEqual(res.headers["Allow"], "OPTIONS, POST")
        preflight = await c.options("/api/fixture/save", headers={
            "Origin": "https://fixture.example", "Access-Control-Request-Method": "POST",
        })
        self.assertEqual(preflight.status, 200)
        self.assertEqual(preflight.headers["Access-Control-Allow-Methods"], "POST")
        self.assertFalse(self.calls)

    async def test_late_whep_resource_retains_own_options(self):
        _setup_web(self.app, self.root)
        self.app.router.add_post("/whep", self.endpoint)
        self.app.router.add_options("/whep", self.endpoint)
        async with TestClient(TestServer(self.app)) as c:
            self.assertEqual(await (await c.options("/whep")).text(), "OPTIONS")
            self.assertEqual(await (await c.post("/whep")).text(), "POST")
            self.assertEqual((await c.get("/whep")).status, 404)
            self.assertEqual(self.calls, ["OPTIONS", "POST"])
