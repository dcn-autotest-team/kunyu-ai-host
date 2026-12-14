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

    async def test_credentials_checked_before_method_hint(self):
        os.environ.update(KUNYU_CONTROL_TOKEN="fixture", EVENT_CONTROL_TOKEN="event")
        self.app.router.add_post("/api/host/fixture", self.endpoint)
        self.app.router.add_post("/api/show/fixture", self.endpoint)
        self.app.router.add_post("/api/event/fixture", self.endpoint)
        c = await self.client()
        control = {"X-Control-Token": "fixture"}
        event = {"X-Event-Token": "event"}
        for url, status, headers in (
            ("/api/host/fixture", 401, {}),
            ("/api/show/fixture", 404, {}),
            ("/api/event/fixture", 404, control),
        ):
            res = await c.get(url, headers=headers)
            self.assertEqual(res.status, status)
            self.assertNotIn("Allow", res.headers)
        self.assertEqual((await c.get("/api/host/fixture", headers=control)).status, 405)
        self.assertEqual((await c.get("/api/show/fixture", headers=control)).status, 405)
        self.assertEqual((await c.get("/api/event/fixture", headers=event)).status, 405)
        self.assertFalse(self.calls)

    async def test_no_hint_on_unknown_authorization(self):
        self.app.router.add_post("/api/show/fixture", self.endpoint)
        c = await self.client()
        res = await c.get("/api/show/fixture")
        self.assertEqual(res.status, 404)
        self.assertNotIn("Allow", res.headers)
        os.environ["KUNYU_CONTROL_TOKEN"] = "fixture"
        with mock.patch("server.routes._admin_authorized", side_effect=TypeError):
            res = await c.get("/api/show/fixture")
        self.assertEqual(res.status, 404)
        self.assertNotIn("Allow", res.headers)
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
