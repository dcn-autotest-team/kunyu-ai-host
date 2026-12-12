"""Actual relay -> programme routes -> local model substitute. No meeting or live output."""
import asyncio
import base64
import json
import os
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from aiohttp import ClientSession, web
from aiohttp.test_utils import TestServer

from deploy.relay.kunyu_path_proxy import Handler, ProxyConfig, ThreadingHTTPServer, _drop_upstream_connection
from server.programme_routes import setup_programme_routes


WEB = Path(__file__).resolve().parents[1] / "web"
COPY = "/api/programme/copy-assist"
PARSE = "/api/programme/rundown-draft"
TEXT = {"field": "copy", "mode": "polish", "text": "领导致辞", "cue": "领导致辞", "brief": "简洁正文"}
SOURCE = {"source": "领导致辞 5 分钟"}
ROW = {"title": "领导致辞", "time": "5 分钟", "owner": "", "script": ""}
TOKEN = "draft-test-only"


class DraftRelay(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.calls, self.received = [], []
        self.error = None

        async def model(req):
            messages = (await req.json())["messages"]
            self.calls.append(messages)
            text = messages[-1]["content"]
            if text == SOURCE["source"]:
                answer = json.dumps([ROW], ensure_ascii=False)
            elif "问：" in json.loads(text)["brief"]:
                answer = "问：请介绍重点。\n答：请嘉宾介绍。"
            else:
                answer = "欢迎领导致辞"
            return web.json_response({"choices": [{"message": {"content": answer}}]})

        @web.middleware
        async def record(req, handler):
            if req.path.startswith("/api/") and req.method == "POST":
                self.received.append((req.path, req.headers.get("Origin")))
                if self.error:
                    return self.error()
            return await handler(req)

        app = web.Application(middlewares=[record])
        setup_programme_routes(app)
        app.router.add_post("/v1/chat/completions", model)
        app.router.add_static("/", WEB)
        self.app = TestServer(app)
        await self.app.start_server()
        self.addAsyncCleanup(self.app.close)
        env = patch.dict(os.environ, {"MAGPIE_BASE_URL": str(self.app.make_url("/v1")),
                                      "MAGPIE_API_KEY": "", "KUNYU_CONTROL_TOKEN": TOKEN,
                                      "KUNYU_HOME_CHAT_RELAY_OPERATOR": ""})
        env.start()
        self.addCleanup(env.stop)
        target = (self.app.host, self.app.port)

        class Relay(Handler):
            config = ProxyConfig("/kunyu", target, ("127.0.0.1", 1), "fixture", "unit", "http")

            def log_message(self, *args):
                pass

            def finish(self):
                try:
                    super().finish()
                finally:
                    _drop_upstream_connection("http", *target)

        self.cfg = Relay.config
        proxy = ThreadingHTTPServer(("127.0.0.1", 0), Relay)
        proxy.daemon_threads = True
        threading.Thread(target=proxy.serve_forever, daemon=True).start()
        self.addCleanup(proxy.server_close)
        self.addAsyncCleanup(asyncio.to_thread, proxy.shutdown)
        self.public = f"http://127.0.0.1:{proxy.server_port}"
        self.direct = str(self.app.make_url("/")).rstrip("/")
        self.base = self.public + "/kunyu"
        self.client = ClientSession()
        self.addAsyncCleanup(self.client.close)
        self.ok = {"Origin": self.public, "Sec-Fetch-Site": "same-origin", "X-Control-Token": TOKEN}

    async def post(self, path=COPY, body=TEXT, headers=None, auth=True):
        headers = self.ok if headers is None else headers
        items = list(headers.items()) if isinstance(headers, dict) else list(headers)
        if auth:
            items.append(("Authorization", "Basic " + base64.b64encode(b"fixture:unit").decode()))
        async with self.client.post(self.base + path, json=body, headers=items) as r:
            return r.status, await r.text()

    async def test_real_draft_routes_keep_auth_and_translate_verified_origin(self):
        for path, data, expected in ((COPY, TEXT, {"text": "欢迎领导致辞"}), (PARSE, SOURCE, {"rows": [ROW]})):
            with self.subTest(path=path):
                code, body = await self.post(path, data)
                self.assertEqual(code, 200, body)
                self.assertEqual(json.loads(body), expected)
                self.assertEqual(self.received[-1], (path, self.direct))
                self.assertEqual((await self.post(path, data, self.ok | {"X-Control-Token": ""}))[0], 401)
        self.assertEqual(len(self.calls), 2)

    async def test_login_then_retry_does_not_reuse_a_connection_with_an_unread_body(self):
        self.assertEqual((await self.post(auth=False))[0], 401)
        self.assertEqual(self.received, [])
        self.assertEqual((await self.post())[0], 200)
        self.assertEqual(len(self.calls), 1)

    async def test_reject_unverified_ambiguous_or_cross_site_without_calling_model(self):
        for extra in ({"Origin": "null"}, {"Origin": ""}, {"Sec-Fetch-Site": "cross-site"},
                      {"Origin": "https://other.invalid", "X-Forwarded-Host": "other.invalid",
                       "X-Forwarded-Proto": "https"}):
            self.assertEqual((await self.post(headers=self.ok | extra))[0], 403)
        for key in ("Origin", "Sec-Fetch-Site"):
            self.assertEqual((await self.post(headers={k: v for k, v in self.ok.items() if k != key}))[0], 403)
            self.assertEqual((await self.post(headers=[*self.ok.items(), (key, self.ok[key])]))[0], 403)
        self.assertFalse(self.received)
        self.assertFalse(self.calls)

    async def test_pinned_origin_no_unrelated_translation_and_direct_route_unchanged(self):
        self.cfg.deck_public_origin = self.public
        self.assertEqual((await self.post(headers={k: v for k, v in self.ok.items() if k != "Sec-Fetch-Site"}))[0], 200)
        self.cfg.deck_public_origin = "https://another.example.invalid"
        self.assertEqual((await self.post())[0], 403)
        self.assertEqual((await self.post("/api/programme/other"))[0], 405)
        self.assertEqual(self.received[-1], ("/api/programme/other", self.public))
        async with self.client.post(self.direct + COPY, json=TEXT, headers=self.ok) as response:
            self.assertEqual(response.status, 403)
        self.assertEqual(len(self.calls), 1)
