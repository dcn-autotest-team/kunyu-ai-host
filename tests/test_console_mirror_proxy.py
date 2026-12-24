"""Real /kunyu path-isolating relay smoke for the console live-mirror iframe.

No production endpoints: a loopback aiohttp app serves the real web files and
Show Control routes; the repository's path proxy fronts it with Basic Auth and
the /kunyu prefix. The monitor iframe must resolve inside /kunyu, connect as a
read-only viewer, and report ready to the parent.
"""
import asyncio
import json
import threading
import unittest
from pathlib import Path
from urllib.parse import urlsplit

try:
    from aiohttp import web
    from aiohttp.test_utils import TestServer
    from playwright.async_api import async_playwright
except ImportError:  # pragma: no cover
    web = TestServer = async_playwright = None

from deploy.relay.kunyu_path_proxy import Handler, ProxyConfig, ThreadingHTTPServer, _drop_upstream_connection
from server.show_routes import setup_show_routes

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"
PARENT = """<!doctype html><meta charset='utf-8'><body>
<script>
window.__msgs = [];
addEventListener('message', e => {
  if (e.origin === location.origin && e.data && e.data.source === 'kunyu-monitor') window.__msgs.push(e.data);
});
const f = document.createElement('iframe');
f.id = 'm'; f.src = './index.html?role=viewer&director_monitor=1';
document.body.append(f);
</script>"""


@unittest.skipIf(async_playwright is None or web is None, "Playwright and aiohttp required")
class ConsoleMirrorProxy(unittest.IsolatedAsyncioTestCase):
    async def test_monitor_iframe_loads_and_signals_ready_through_real_kunyu_proxy(self):
        app = web.Application()
        state = setup_show_routes(app, state_path="", audit_path="")
        state.update_meeting({"running": True, "state": "discussing", "instance_id": "proxy-smoke"})

        async def host_status(_req):
            return web.json_response({"code": 0, "data": {
                "running": True, "started_at": 1,
                "brain": {"state": "discussing", "agenda": [], "current": 0}}})

        async def empty(_req):
            return web.json_response({"code": 0, "data": {
                "slides": [], "builtins": [], "meetings": [], "decks": []}})

        async def parent(_req):
            return web.Response(text=PARENT, content_type="text/html")

        app.router.add_get("/api/host/status", host_status)
        app.router.add_get("/api/stage/covers", empty)
        app.router.add_get("/api/meeting/list", empty)
        app.router.add_get("/api/show/decks", empty)
        app.router.add_get("/kunyu-smoke-parent.html", parent)
        app.router.add_static("/", WEB)

        async with TestServer(app) as upstream:
            target = ("127.0.0.1", upstream.port)

            class Relay(Handler):
                config = ProxyConfig("/kunyu", target, ("127.0.0.1", 1), "fixture", "local", "http")

                def log_message(self, *_args):
                    pass

                def finish(self):
                    try:
                        super().finish()
                    finally:
                        _drop_upstream_connection("http", *target)

            with ThreadingHTTPServer(("127.0.0.1", 0), Relay) as relay:
                relay.RequestHandlerClass.config.deck_public_origin = f"http://127.0.0.1:{relay.server_port}"
                relay.daemon_threads = True
                threading.Thread(target=relay.serve_forever, daemon=True).start()
                seen, bad, errors = [], [], []
                try:
                    async with async_playwright() as pw:
                        browser = await pw.chromium.launch()
                        try:
                            ctx = await browser.new_context(http_credentials={"username": "fixture", "password": "local"})
                            page = await ctx.new_page()
                            page.set_default_timeout(8000)
                            page.on("pageerror", lambda e: errors.append(str(e)))
                            page.on("response", lambda r: (
                                seen.append(urlsplit(r.url).path),
                                bad.append((urlsplit(r.url).path, r.status)) if r.status >= 400 else None))
                            await page.goto(f"http://127.0.0.1:{relay.server_port}/kunyu/kunyu-smoke-parent.html")
                            await page.wait_for_function("window.__msgs.some(m => m.type === 'ready')", timeout=8000)
                            frame = await (await page.query_selector("#m")).content_frame()
                            await frame.wait_for_function(
                                "window.ShowAgent && ShowAgent.status().viewer && ShowAgent.status().accepted", timeout=8000)
                            src = await page.locator("#m").evaluate("e => e.src")
                            status = await frame.evaluate("ShowAgent.status()")
                            self.assertIn("/kunyu/index.html?role=viewer&director_monitor=1", src)
                            self.assertTrue(status.get("viewer"))
                            self.assertTrue(status.get("accepted"))
                            self.assertEqual(bad, [])
                            self.assertEqual([p for p in seen if not p.startswith("/kunyu/")], [])
                            self.assertEqual(errors, [])
                            await ctx.close()
                        finally:
                            await browser.close()
                finally:
                    relay.shutdown()


if __name__ == "__main__":
    unittest.main()
