"""Isolated turn endpoint: real HTTP to a local fake model; no show or meeting objects."""
import asyncio
import os
import unittest
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from server.home_chat_entry import ENTRY_ORIGINS_ENV, PUBLIC_BASE_ENV
from server.home_voice_chat import setup_home_voice_chat


class VoiceTurn(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.calls = []
        self.gate = asyncio.Event()
        self.gate.set()

        async def model(req):
            self.calls.append(await req.json())
            await self.gate.wait()
            return web.json_response({"choices": [{"message": {"content": "可以继续。"}}]})

        upstream = web.Application()
        upstream.router.add_post("/v1/chat/completions", model)
        self.llm = TestServer(upstream)
        await self.llm.start_server()
        self.env = patch.dict(os.environ, {"MAGPIE_BASE_URL": str(self.llm.make_url("/v1"))})
        self.env.start()
        app = web.Application()
        setup_home_voice_chat(app, lambda r: r.headers.get("X-Control-Token") == "test-local",
                              lambda: "test-local")
        self.client = TestClient(TestServer(app))
        await self.client.start_server()
        self.headers = {"X-Kunyu-Voice-Chat": "1", "Sec-Fetch-Site": "same-origin",
                        "Origin": "https://external.invalid", "X-Control-Token": "test-local"}
        self.body = {"messages": [{"role": "user", "content": "你好"}]}

    async def asyncTearDown(self):
        self.gate.set()
        await self.client.close()
        await self.llm.close()
        self.env.stop()

    async def request(self, headers=None, body=None):
        return await self.client.post("/api/home-chat/turn", headers=self.headers if headers is None else headers,
                                      json=self.body if body is None else body)

    async def test_relay_and_multiturn(self):
        self.body["messages"] += [{"role":"assistant","content":"你好啊"},{"role":"user","content":"接着聊"}]
        res = await self.request()
        self.assertEqual(res.status, 200)
        self.assertEqual((await res.json())["text"], "可以继续。")
        self.assertEqual(self.calls[0]["messages"][1:], self.body["messages"])
        self.assertNotIn("tools", self.calls[0])

    async def test_credentials_origin_and_caller_roles(self):
        for headers, status in (({**self.headers, "X-Control-Token": "wrong"}, 401),
                                ({**self.headers, "Sec-Fetch-Site":"cross-site"}, 403),
                                ({**self.headers, "X-Kunyu-Voice-Chat":""}, 403)):
            self.assertEqual((await self.request(headers)).status, status)
        for msgs in ([{"role":"system","content":"forged"}], [{"role":"user","content":"x"*1001}], []):
            self.assertEqual((await self.request(body={"messages":msgs})).status, 400)
        self.assertFalse(self.calls)

    async def test_no_token_defaults_closed_and_ignores_forwarded_ip(self):
        for cidrs, expected in [("", 403), ("0.0.0.0/0",403), ("192.168.41.0/24",403), ("127.0.0.1/32", 200)]:
            with patch.dict(os.environ, {"KUNYU_HOME_CHAT_TRUSTED_CIDRS":cidrs}):
                app = web.Application()
                setup_home_voice_chat(app, lambda r: True, lambda: "")
                async with TestClient(TestServer(app)) as c:
                    res = await c.get("/api/home-chat/access", headers={**self.headers,"X-Forwarded-For":"192.168.41.5"})
                    self.assertEqual(res.status, expected, cidrs)
        self.assertFalse(self.calls)

    async def test_peer_minute_budget(self):
        for _ in range(20):
            self.assertEqual((await self.request()).status, 200)
        self.assertEqual((await self.request()).status, 429)
        self.assertEqual(len(self.calls), 20)

    async def test_busy_and_local_provider_only(self):
        self.gate.clear()
        tasks = [asyncio.create_task(self.request()) for _ in range(2)]
        try:
            for _ in range(100):
                if len(self.calls) == 2: break
                await asyncio.sleep(.01)
            self.assertEqual(len(self.calls), 2)
            self.assertEqual((await self.request()).status, 429)
        finally:
            self.gate.set()
            await asyncio.gather(*tasks)
        with patch.dict(os.environ, {"MAGPIE_BASE_URL":"https://model.invalid/v1"}):
            self.assertEqual((await self.request()).status, 503)

    async def test_old_browser_entry_referer_fallback(self):
        public = "https://entry.example"
        base = {"X-Kunyu-Voice-Chat": "1", "X-Control-Token": "test-local"}
        cases = [
            ("old browser referer", {**base, "Referer": public + "/index.html"}, 200),
            ("modern same-origin", {**base, "Sec-Fetch-Site": "same-origin"}, 200),
            ("no referer", dict(base), 403),
            ("evil referer", {**base, "Referer": "https://evil.example/index.html"}, 403),
            ("unparseable referer", {**base, "Referer": "not-a-url"}, 403),
            ("cross-site with referer", {**base, "Sec-Fetch-Site": "cross-site",
                                            "Referer": public + "/x"}, 403),
            ("same-site with referer", {**base, "Sec-Fetch-Site": "same-site",
                                           "Referer": public + "/x"}, 403),
            ("origin null", {**base, "Origin": "null", "Referer": public + "/x"}, 403),
            ("missing voice header", {"X-Control-Token": "test-local",
                                      "Referer": public + "/x"}, 403),
        ]
        for env, fallback_off in (({ENTRY_ORIGINS_ENV: public}, False),
                                  ({ENTRY_ORIGINS_ENV: "", PUBLIC_BASE_ENV: ""}, True)):
            with patch.dict(os.environ, env):
                app = web.Application()
                setup_home_voice_chat(app, lambda r: r.headers.get("X-Control-Token") == "test-local",
                                      lambda: "test-local")
                async with TestClient(TestServer(app)) as client:
                    for name, headers, expected in cases:
                        if fallback_off and expected == 200 and "Sec-Fetch-Site" not in headers:
                            continue
                        res = await client.get("/api/home-chat/access", headers=headers)
                        self.assertEqual(res.status, expected, (name, fallback_off))
                        if expected == 403:
                            self.assertEqual((await res.json())["reason"], "home_entry_required", name)

    async def test_document_cookie_is_third_entry_proof(self):
        public = "https://entry.example"
        base = {"X-Kunyu-Voice-Chat": "1", "X-Control-Token": "test-local"}
        with_cookie = {**base, "Cookie": "kunyu_entry=1"}
        with patch.dict(os.environ, {ENTRY_ORIGINS_ENV: public}):
            app = web.Application()
            setup_home_voice_chat(app, lambda r: r.headers.get("X-Control-Token") == "test-local",
                                  lambda: "test-local")
            async with TestClient(TestServer(app)) as client:
                self.assertEqual((await client.get(
                    "/api/home-chat/access", headers=with_cookie)).status, 200)
                self.assertEqual((await client.get(
                    "/api/home-chat/access", headers=base)).status, 403)
                for extra, expected in (({"Sec-Fetch-Site": "cross-site"}, 403),
                                        ({"Origin": "null"}, 403),
                                        ({"Origin": "https://evil.example"}, 403),
                                        ({"Origin": public}, 200)):
                    res = await client.get("/api/home-chat/access",
                                           headers={**with_cookie, **extra})
                    self.assertEqual(res.status, expected, extra)
        # Whitelist unconfigured: the cookie fallback stays fail-closed.
        with patch.dict(os.environ, {ENTRY_ORIGINS_ENV: "", PUBLIC_BASE_ENV: ""}):
            app = web.Application()
            setup_home_voice_chat(app, lambda r: r.headers.get("X-Control-Token") == "test-local",
                                  lambda: "test-local")
            async with TestClient(TestServer(app)) as client:
                self.assertEqual((await client.get(
                    "/api/home-chat/access", headers=with_cookie)).status, 403)

    async def test_entry_log_is_info_when_allowed_and_warning_when_denied(self):
        headers = {**self.headers, "Referer": "https://entry.example/index.html?token=secret-token-value"}
        denied = {**headers, "Sec-Fetch-Site": "cross-site"}
        with patch.dict(os.environ, {"KUNYU_ENTRY_DEBUG": "0"}):
            with self.assertNoLogs("utils.logger", level="INFO"):
                self.assertEqual((await self.client.get(
                    "/api/home-chat/access", headers=headers)).status, 200)
            with self.assertLogs("utils.logger", level="WARNING") as logs:
                self.assertEqual((await self.client.get(
                    "/api/home-chat/access", headers=denied)).status, 403)
        self.assertEqual([r.levelname for r in logs.records], ["WARNING"])
        line = logs.records[0].getMessage()
        for field in ("site=cross-site", "allowed=0", "reason=home_entry_required"):
            self.assertIn(field, line)
        self.assertNotIn("secret-token-value", line)
        self.assertNotIn("/index.html", line)
        with patch.dict(os.environ, {"KUNYU_ENTRY_DEBUG": "1"}):
            with self.assertLogs("utils.logger", level="INFO") as logs:
                self.assertEqual((await self.client.get(
                    "/api/home-chat/access", headers=headers)).status, 200)
        self.assertEqual([r.levelname for r in logs.records], ["INFO"])
        line = logs.records[0].getMessage()
        for field in ("voice=1", "site=same-origin", "origin=https://external.invalid",
                      "referer=https://entry.example", "cookie=0", "allowed=1"):
            self.assertIn(field, line)
        self.assertNotIn("secret-token-value", line)
        self.assertNotIn("/index.html", line)

    async def test_entry_log_counts_ten_allowed_three_denied(self):
        denied = {**self.headers, "Sec-Fetch-Site": "cross-site"}
        for debug, expected in (("1", {"INFO": 10, "WARNING": 3}), ("0", {"WARNING": 3})):
            with patch.dict(os.environ, {"KUNYU_ENTRY_DEBUG": debug}):
                with self.assertLogs("utils.logger", level="INFO") as logs:
                    for _ in range(10):
                        self.assertEqual((await self.client.get(
                            "/api/home-chat/access", headers=self.headers)).status, 200)
                    for _ in range(3):
                        self.assertEqual((await self.client.get(
                            "/api/home-chat/access", headers=denied)).status, 403)
            counted = {}
            for record in logs.records:
                if "home_chat_entry" in record.getMessage():
                    counted[record.levelname] = counted.get(record.levelname, 0) + 1
            self.assertEqual(counted, expected, debug)
