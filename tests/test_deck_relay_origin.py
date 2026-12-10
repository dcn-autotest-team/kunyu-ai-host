"""Exercise the real path relay against the existing upload auth + origin guard."""
import asyncio
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from aiohttp import ClientSession, web
from aiohttp.test_utils import TestServer

from deploy.relay.kunyu_path_proxy import Handler, ProxyConfig, ThreadingHTTPServer, _drop_upstream_connection
from server import deck_routes


class DeckRelayOrigin(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        app = web.Application()
        deck_routes.setup_deck_routes(app, lambda r: r.headers.get("X-Control-Token") == "test-only",
                                      Path(self.tmp.name))
        self.app = TestServer(app)
        await self.app.start_server()
        self.addAsyncCleanup(self.app.close)
        target = ("127.0.0.1", self.app.port)
        class Relay(Handler):
            config = ProxyConfig("/kunyu", target, ("127.0.0.1", 1), "", "", "http")
            def finish(self):
                try:
                    super().finish()
                finally:
                    _drop_upstream_connection("http", *target)

            def log_message(self, fmt, *args):
                pass
        self.cfg = Relay.config
        self.proxy = ThreadingHTTPServer(("127.0.0.1", 0), Relay)
        self.proxy.daemon_threads = True
        threading.Thread(target=self.proxy.serve_forever, daemon=True).start()
        self.addCleanup(self.proxy.server_close)
        self.addAsyncCleanup(asyncio.to_thread, self.proxy.shutdown)
        self.public = f"http://127.0.0.1:{self.proxy.server_port}"
        self.url = self.public + "/kunyu/api/show/decks"
        self.client = ClientSession()
        self.addAsyncCleanup(self.client.close)
        # Verify 422 for a rejected file only after passing the independent
        # token and origin guards. Never substitute a fake conversion result.
        self.headers = {"Origin":self.public, "X-Control-Token":"test-only", "Sec-Fetch-Site":"same-origin"}

    async def post(self, extras=None, path=None, body=b"non-presentation", file="not.txt"):
        # Send a fixed-length packet in one write so the relay can reject
        # foreign origins before reading the body, just as it does in service.
        data = (f'--fixture\r\nContent-Disposition: form-data; name="file"; filename="{file}"\r\n'
                'Content-Type: application/octet-stream\r\n\r\n').encode() + body + b"\r\n--fixture--\r\n"
        headers = self.headers | {"Content-Type":"multipart/form-data; boundary=fixture"} | (extras or {})
        async with self.client.post(path or self.url, data=data, headers=headers) as r:
            return r.status, await r.text()

    async def test_normalized_only_on_relay(self):
        self.assertEqual((await self.post())[0], 422)
        self.assertEqual((await self.post({"X-Control-Token":"invalid"}))[0], 401)
        self.assertEqual((await self.post(path=str(self.app.make_url("/api/show/decks"))))[0], 403)

    async def test_no_trust_in_forwarded_headers(self):
        foreign = "https://elsewhere.invalid"
        self.assertEqual((await self.post({"Origin":foreign,"X-Forwarded-Host":"elsewhere.invalid",
                                           "X-Forwarded-Proto":"https"}))[0], 403)
        self.assertEqual((await self.post({"Origin":"null"}))[0], 403)
        self.assertEqual((await self.post({"Sec-Fetch-Site":"cross-site"}))[0], 403)

    async def test_explicit_origin_for_outer_tls_terminator(self):
        self.cfg.deck_public_origin = "https://meeting.invalid:8443"
        self.assertEqual((await self.post({"Origin":"https://meeting.invalid:8443"}))[0], 422)
        self.assertEqual((await self.post({"Origin":"https://meeting.invalid"}))[0], 403)

    async def test_empty_file(self):
        status, body = await self.post(body=b"", file="空.pdf")
        self.assertEqual(status, 422)
        self.assertIn("文件为空", json.loads(body)["message"])

    async def test_missing_converter_keeps_sandbox_fail_closed(self):
        with patch.object(asyncio,"create_subprocess_exec",side_effect=FileNotFoundError):
            status,msg = await self.post(file="正常.pdf")
            self.assertEqual(status,422)
            # json.dumps may escape the Chinese message.
            self.assertIn("沙箱", json.loads(msg)["message"])
