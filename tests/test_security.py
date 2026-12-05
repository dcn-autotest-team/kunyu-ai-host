"""Optional access control, headers, audit and CORS baseline."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from server import security


async def _ok(request):
    return web.json_response({"code": 0, "data": {"path": request.path}})


async def _ws(request):
    ws = web.WebSocketResponse()
    await ws.prepare(request)
    await ws.send_str("ok")
    await ws.close()
    return ws


def _app():
    app = web.Application(middlewares=[security.security_middleware])
    app.router.add_get("/health", _ok)
    app.router.add_get("/api/version", _ok)
    app.router.add_get("/host.html", _ok)
    app.router.add_get("/api/host/status", _ok)
    app.router.add_post("/api/host/start", _ok)
    app.router.add_get("/ws", _ws)
    security.setup_security_routes(app)
    return app


class SecurityDisabledTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self._env = mock.patch.dict("os.environ", {"KUNYU_ACCESS_KEY": ""})
        self._env.start()
        security._LOGIN_ATTEMPTS.clear()
        self.client = TestClient(TestServer(_app()))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    async def test_requests_pass_without_key(self):
        resp = await self.client.get("/api/host/status")
        self.assertEqual(resp.status, 200)
        self.assertEqual(resp.headers["X-Content-Type-Options"], "nosniff")


class SecurityEnabledTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.audit = Path(self._tmp.name) / "audit.log"
        self._env = mock.patch.dict("os.environ", {
            "KUNYU_ACCESS_KEY": "s3cret",
            "KUNYU_AUDIT_LOG": str(self.audit),
        })
        self._env.start()
        security._LOGIN_ATTEMPTS.clear()
        self.client = TestClient(TestServer(_app()))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    async def test_api_requires_key_but_health_and_version_are_public(self):
        self.assertEqual((await self.client.get("/api/host/status")).status, 401)
        self.assertEqual((await self.client.get("/health")).status, 200)
        self.assertEqual((await self.client.get("/api/version")).status, 200)

    async def test_page_redirects_to_login(self):
        resp = await self.client.get("/host.html", allow_redirects=False)
        self.assertEqual(resp.status, 302)
        self.assertIn("/login.html?next=", resp.headers["Location"])

    async def test_login_sets_cookie_and_grants_access(self):
        bad = await self.client.post("/api/auth/login", json={"key": "wrong"})
        self.assertEqual(bad.status, 401)
        good = await self.client.post("/api/auth/login", json={"key": "s3cret"})
        self.assertEqual(good.status, 200)
        self.assertEqual(good.cookies[security.COOKIE_NAME].value,
                         security._session_token("s3cret"))
        self.assertEqual((await self.client.get("/api/host/status")).status, 200)
        # Mutations are audited without request bodies.
        await self.client.post("/api/host/start", json={"secret": "body"})
        lines = [json.loads(x) for x in self.audit.read_text().splitlines()]
        events = {x["event"] for x in lines}
        self.assertIn("login_failed", events)
        self.assertIn("login_ok", events)
        self.assertIn("mutation", events)
        self.assertNotIn("s3cret", self.audit.read_text())

    async def test_header_key_works_for_scripts_and_websocket(self):
        resp = await self.client.get(
            "/api/host/status", headers={"X-Kunyu-Key": "s3cret"})
        self.assertEqual(resp.status, 200)
        ws = await self.client.ws_connect("/ws?access_key=s3cret")
        self.assertEqual(await ws.receive_str(), "ok")
        await ws.close()

    async def test_websocket_without_key_is_rejected(self):
        with self.assertRaises(Exception):
            await self.client.ws_connect("/ws")

    async def test_security_headers_are_set(self):
        resp = await self.client.get("/health")
        self.assertEqual(resp.headers["X-Frame-Options"], "SAMEORIGIN")
        self.assertEqual(resp.headers["Referrer-Policy"], "no-referrer")


if __name__ == "__main__":
    unittest.main()
