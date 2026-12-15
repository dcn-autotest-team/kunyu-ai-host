"""后端安全守卫回归：CORS 收敛、安全头、Content-Type 闸门、错误信封、静态压缩。

对应 issues #180 / #219 / #222 / #223 / #225。只使用临时静态目录、合成处理器
与本机 aiohttp TestServer；不连 8010/8001/8002/18830/18010，不起浏览器。
"""
import asyncio
import gzip
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from server import routes as routes_module
from server.auth_middleware import control_auth_middleware
from server.routes import (_setup_web, api_error_envelope_middleware, configure_cors,
                           json_content_type_middleware, security_headers_middleware)


def _no_token_env(**extra):
    env = {k: v for k, v in os.environ.items()
           if k not in ("KUNYU_CONTROL_TOKEN", "EVENT_CONTROL_TOKEN",
                        "KUNYU_CORS_ORIGINS", "KUNYU_HSTS_MAX_AGE")}
    env.update(extra)
    return env


class BackendGuards(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        (self.root / "index.html").write_text("<h1>fixture</h1>", encoding="utf-8")
        self.big = "x" * 200_000
        (self.root / "host.html").write_text(self.big, encoding="utf-8")
        self.calls = []

    async def make_client(self):
        app = web.Application()
        app.middlewares.append(security_headers_middleware)
        app.middlewares.append(api_error_envelope_middleware)
        app.middlewares.append(control_auth_middleware)
        app.middlewares.append(json_content_type_middleware)

        async def ok(request):
            self.calls.append(request.method)
            return web.json_response({"code": 0, "data": {"method": request.method}})

        async def boom(request):
            raise RuntimeError('secret "traceback 内部细节"')

        async def share_page(request):
            # Tokenized share pages keep their explicit no-referrer.
            return web.Response(text="<p>share</p>", content_type="text/html",
                                headers={"Referrer-Policy": "no-referrer"})
        app.router.add_post("/api/fixture/save", ok)
        app.router.add_post("/api/kb/upload", ok)
        app.router.add_post("/api/avatar", ok)
        app.router.add_post("/offer", ok)
        app.router.add_get("/share/fixture", share_page)
        app.router.add_get("/api/fixture/boom", boom)
        app.router.add_post("/human", routes_module.human)
        app.router.add_post("/is_speaking", routes_module.is_speaking)
        _setup_web(app, self.root)
        configure_cors(app)
        client = TestClient(TestServer(app))
        await client.start_server()
        self.addAsyncCleanup(client.close)
        return client

    # ── #225 安全响应头 ────────────────────────────────────────────────
    async def test_security_headers_on_page_api_and_errors(self):
        with mock.patch.dict(os.environ, _no_token_env(), clear=True):
            c = await self.make_client()
            page = await c.get("/index.html")
            api = await c.get("/api/fixture/save")
            boom = await c.get("/api/fixture/boom")
            for res in (page, api, boom):
                self.assertEqual(res.headers.get("X-Frame-Options"), "SAMEORIGIN")
                self.assertEqual(res.headers.get("X-Content-Type-Options"), "nosniff")
                self.assertIn("frame-ancestors 'self'", res.headers["Content-Security-Policy"])
                self.assertIsNone(res.headers.get("Strict-Transport-Security"))
            # HTML documents allow origin-only Referer + plant the entry proof cookie.
            self.assertEqual(page.headers.get("Referrer-Policy"),
                             "strict-origin-when-cross-origin")
            cookie = page.headers.get("Set-Cookie")
            for part in ("kunyu_entry=1", "Path=/", "Max-Age=1800",
                         "HttpOnly", "SameSite=Lax"):
                self.assertIn(part, cookie)
            # APIs, errors and non-documents keep no-referrer and no entry cookie.
            for res in (api, boom):
                self.assertEqual(res.headers.get("Referrer-Policy"), "no-referrer")
                self.assertNotIn("kunyu_entry", res.headers.get("Set-Cookie", ""))

    async def test_explicit_document_referrer_policy_is_preserved(self):
        with mock.patch.dict(os.environ, _no_token_env(), clear=True):
            c = await self.make_client()
            res = await c.get("/share/fixture")
            self.assertEqual(res.headers.get("Referrer-Policy"), "no-referrer")
            self.assertIn("kunyu_entry=1", res.headers.get("Set-Cookie"))

    async def test_401_carries_security_headers(self):
        with mock.patch.dict(os.environ,
                             _no_token_env(KUNYU_CONTROL_TOKEN="tk"), clear=True):
            c = await self.make_client()
            res = await c.get("/api/fixture/save")
            self.assertEqual(res.status, 401)
            self.assertEqual(res.headers.get("X-Frame-Options"), "SAMEORIGIN")

    # ── #180 CORS 收敛 ────────────────────────────────────────────────
    async def test_cors_default_is_same_origin_only(self):
        with mock.patch.dict(os.environ, _no_token_env(), clear=True):
            c = await self.make_client()
            for origin in ("https://evil.example", "http://127.0.0.1:19527"):
                res = await c.get("/api/fixture/save", headers={"Origin": origin})
                self.assertNotIn("Access-Control-Allow-Origin", res.headers)
                self.assertNotIn("Access-Control-Allow-Credentials", res.headers)
            preflight = await c.options("/api/fixture/save", headers={
                "Origin": "https://evil.example",
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "content-type",
            })
            self.assertNotIn("Access-Control-Allow-Origin", preflight.headers)

    async def test_cors_explicit_allowlist(self):
        env = _no_token_env(KUNYU_CORS_ORIGINS="http://ok.example")
        with mock.patch.dict(os.environ, env, clear=True):
            c = await self.make_client()
            allowed = await c.get("/api/fixture/save", headers={"Origin": "http://ok.example"})
            self.assertEqual(allowed.headers.get("Access-Control-Allow-Origin"), "http://ok.example")
            self.assertEqual(allowed.headers.get("Access-Control-Allow-Credentials"), "true")
            evil = await c.get("/api/fixture/save", headers={"Origin": "https://evil.example"})
            self.assertNotIn("Access-Control-Allow-Origin", evil.headers)
            preflight = await c.options("/api/fixture/save", headers={
                "Origin": "http://ok.example",
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "content-type",
            })
            self.assertEqual(preflight.status, 200)
            self.assertEqual(preflight.headers.get("Access-Control-Allow-Origin"), "http://ok.example")
            self.assertIn("POST", preflight.headers.get("Access-Control-Allow-Methods", ""))

    # ── #222 Content-Type 闸门 ────────────────────────────────────────
    async def test_json_body_requires_json_content_type(self):
        payload = '{"sessionid":"probe"}'
        with mock.patch.dict(os.environ, _no_token_env(), clear=True):
            c = await self.make_client()
            for headers in ({"Content-Type": "text/plain"},
                            {"Content-Type": "application/x-www-form-urlencoded"},
                            {"Content-Type": "multipart/form-data; boundary=x"}):
                res = await c.post("/api/fixture/save", data=payload, headers=headers)
                self.assertEqual(res.status, 415, headers)
                self.assertEqual((await res.json())["code"], "unsupported_media_type")
            self.assertFalse(self.calls)
            self.assertEqual(
                (await c.post("/api/fixture/save", json={"sessionid": "probe"})
                 ).status, 200)
            # 文件上传/表单接口照常接受表单与 JSON；无请求体的写接口不受影响。
            self.assertEqual(
                (await c.post("/api/kb/upload", data={"file": "x"})).status, 200)
            self.assertEqual((await c.post("/api/kb/upload", json={})).status, 200)
            # 建形象页用 multipart 上传视频（avatars-en.html → /api/avatar）。
            self.assertEqual(
                (await c.post("/api/avatar", data={"avatar_id": "a1"})).status, 200)
            self.assertEqual((await c.post("/api/fixture/save")).status, 200)
            # WebRTC 信令是裸 SDP，不是 JSON。
            sdp = await c.post("/offer", data="v=0\r\n", headers={"Content-Type": "application/sdp"})
            self.assertEqual(sdp.status, 200)
            self.assertIn("POST", self.calls)

    # ── #223 统一错误信封 ────────────────────────────────────────────
    async def test_unknown_api_is_json_404(self):
        with mock.patch.dict(os.environ, _no_token_env(), clear=True):
            c = await self.make_client()
            res = await c.get("/api/does-not-exist")
            self.assertEqual(res.status, 404)
            self.assertEqual(res.content_type, "application/json")
            self.assertEqual((await res.json())["code"], "not_found")

    async def test_put_on_post_only_route_is_json_405(self):
        with mock.patch.dict(os.environ, _no_token_env(), clear=True):
            c = await self.make_client()
            res = await c.put("/api/fixture/save")
            self.assertEqual(res.status, 405)
            self.assertEqual(res.content_type, "application/json")
            self.assertIn("POST", res.headers.get("Allow", ""))
            self.assertEqual((await res.json())["code"], "method_not_allowed")

    async def test_unhandled_error_is_json_500_without_traceback(self):
        with mock.patch.dict(os.environ, _no_token_env(), clear=True):
            c = await self.make_client()
            res = await c.get("/api/fixture/boom")
            self.assertEqual(res.status, 500)
            self.assertEqual(res.content_type, "application/json")
            body = await res.json()
            self.assertEqual(body["code"], "internal")
            self.assertTrue(body["trace_id"])
            raw = await res.text()
            self.assertNotIn("RuntimeError", raw)
            self.assertNotIn("traceback", raw)
            self.assertNotIn("内部细节", raw)

    async def test_legacy_routes_return_clean_400(self):
        with mock.patch.dict(os.environ, _no_token_env(), clear=True), \
                mock.patch.object(routes_module, "get_session", return_value=None):
            c = await self.make_client()
            for body in ("[]", '"qa6"', "123", "{oops"):
                res = await c.post("/human", data=body,
                                   headers={"Content-Type": "application/json"})
                self.assertEqual(res.status, 400, body)
                payload = await res.json()
                self.assertEqual(payload["code"], -1)
                self.assertNotIn("has no attribute", payload["message"])
            bad = await c.post("/is_speaking", data="{bad json",
                                 headers={"Content-Type": "application/json"})
            self.assertEqual(bad.status, 400)
            self.assertEqual(bad.content_type, "application/json")

    async def test_kb_metrics_hides_qa_text(self):
        # #182：未鉴权/低权限调用只看聚合计数，不返回问答原文。
        from server import kb_routes

        rows = [{"latency_ms": 10, "refused": False,
                 "question": "联调验收谁负责？", "answer": "张伟负责权限与审计"}]
        with mock.patch.object(kb_routes, "_read_queries", return_value=rows):
            app = web.Application()
            app.router.add_get("/api/kb/metrics", kb_routes.metrics)
            client = TestClient(TestServer(app))
            await client.start_server()
            self.addAsyncCleanup(client.close)
            res = await client.get("/api/kb/metrics?meeting_id=mainconf-20261205")
            self.assertEqual(res.status, 200)
            self.assertEqual((await res.json())["data"]["count"], 1)
            self.assertNotIn("last", (await res.json())["data"])
            self.assertNotIn("张伟", await res.text())

    def test_meeting_records_strip_agenda_scripts(self):
        from server.meeting_routes import _strip_scripts

        record = {"instance_id": "m1", "state": "live",
                  "agenda": [{"title": "开场", "script": "内部台词"}]}
        self.assertEqual(_strip_scripts(record),
                         {"instance_id": "m1", "state": "live",
                          "agenda": [{"title": "开场"}]})

    # ── #219 静态压缩与缓存 ──────────────────────────────────────────
    async def test_static_html_is_gzipped_and_cacheable(self):
        with mock.patch.dict(os.environ, _no_token_env(), clear=True):
            c = await self.make_client()
            res = await c.get("/host.html", headers={"Accept-Encoding": "gzip"},
                              auto_decompress=False)
            self.assertEqual(res.status, 200)
            self.assertEqual(res.headers.get("Content-Encoding"), "gzip")
            self.assertEqual(res.headers.get("Cache-Control"), "no-cache")
            self.assertEqual(res.headers.get("Vary"), "Accept-Encoding")
            raw = await res.read()
            self.assertEqual(gzip.decompress(raw), self.big.encode("utf-8"))
            self.assertLess(len(raw), len(self.big) // 2)
            # 没有 Accept-Encoding 时直出原文。
            plain = await c.get("/host.html", skip_auto_headers={"Accept-Encoding"})
            # 带 ETag 的条件请求走 304，仍带 Cache-Control。
            etag = res.headers["Etag"]
            cached = await c.get("/host.html", headers={"If-None-Match": etag})
            self.assertEqual(cached.status, 304)
            self.assertEqual(cached.headers.get("Cache-Control"), "no-cache")

    # ── #224 SSE 心跳与断连清理 ──────────────────────────────────────
    async def test_sse_heartbeat_and_session_cleanup(self):
        class FakeAvatar:
            def __init__(self):
                self.msgqueues = []

            def add_msgqueue(self, queue):
                self.msgqueues.append(queue)

        fake = FakeAvatar()

        def get_session(sessionid):
            return fake if sessionid == "s-live" else None

        env = _no_token_env(KUNYU_SSE_HEARTBEAT_SEC="0.05")
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(routes_module.session_manager, "get_session",
                                  side_effect=get_session):
            app = web.Application(middlewares=[control_auth_middleware])
            app.router.add_get("/sse", routes_module.sse_handler)
            client = TestClient(TestServer(app))
            await client.start_server()
            self.addAsyncCleanup(client.close)
            missing = await client.get("/sse?sessionid=none")
            self.assertEqual(missing.status, 404)
            self.assertEqual(missing.content_type, "application/json")
            stream = await client.get("/sse?sessionid=s-live")
            self.assertEqual(stream.status, 200)
            self.assertEqual(stream.headers.get("Cache-Control"), "no-cache")
            self.assertEqual(
                await asyncio.wait_for(stream.content.readuntil(b"\n\n"), 2),
                b"retry: 5000\n\n")
            self.assertEqual(
                await asyncio.wait_for(stream.content.readuntil(b"\n\n"), 2),
                b": ping\n\n")
            self.assertEqual(len(fake.msgqueues), 1)
            stream.close()
            for _ in range(60):
                if not fake.msgqueues:
                    break
                await asyncio.sleep(0.05)
            self.assertEqual(fake.msgqueues, [])


if __name__ == "__main__":
    unittest.main()
