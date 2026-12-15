"""#474：只使用临时合成静态树和本机 aiohttp，正向点击走真实浏览器。"""
from pathlib import Path
import tempfile
import unittest

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
try:
    from playwright.async_api import async_playwright
except ImportError:
    async_playwright = None

from server.static_artifacts import mount_web_root
from server.static_dir_routes import setup_static_dir_routes


class StaticArtifactsBrowserTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.event = self.root / "event-assets"
        self.event.mkdir()
        (self.root / "tts").mkdir()
        (self.root / "index.html").write_text('<a href="/tts">Preview</a>', encoding="utf-8")
        (self.root / "tts/index.html").write_text(
            '<a href="/event/demo.html?draft=x.tmp">Event</a>', encoding="utf-8")
        (self.event / "demo.html").write_text("<h1>Ready</h1>", encoding="utf-8")

        async def api(request):
            return web.Response(text="api")

        app = web.Application()
        app.router.add_get("/api/fixture/{name}", api)
        app.router.add_static("/event/", self.event)
        setup_static_dir_routes(app, self.root)
        mount_web_root(app, self.root)
        self.client = TestClient(TestServer(app))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    async def test_static_artifacts_stay_unpublished(self):
        for base, prefix in ((self.root, "/"), (self.event, "/event/")):
            for name in ("demo.bak", "demo.BAK-saved", "demo.orig", "demo.tmp", ".demo.swp",
                         "demo~", "demo.tmp.gz", "old.bak/index.html"):
                fixture = base / name
                fixture.parent.mkdir(exist_ok=True)
                fixture.write_bytes(b"fixture-only")
                for method in ("GET", "HEAD"):
                    with self.subTest(prefix=prefix, name=name, method=method):
                        response = await self.client.request(method, prefix + name)
                        self.assertEqual(response.status, 404)
                        self.assertEqual(response.headers["Cache-Control"], "no-store")
                        self.assertNotIn("Content-Disposition", response.headers)
                        self.assertNotIn(b"fixture-only", await response.read())

    @unittest.skipUnless(async_playwright, 'Playwright not installed')
    async def test_real_navigation(self):
        async with async_playwright() as pw:
            browser = await pw.chromium.launch()
            try:
                page = await browser.new_page(viewport={"width": 390, "height": 844})
                await page.goto(str(self.client.make_url("/index.html")))
                await page.get_by_role("link", name="Preview").click()
                await page.get_by_role("link", name="Event").click()
                await page.get_by_role("heading", name="Ready").wait_for()
            finally:
                await browser.close()

    async def test_regular_assets_and_explicit_api_still_work(self):
        for name in ("VERSION", "stage.js", "icon.bakery.svg", "font.woff2", "demo.wav"):
            (self.root / name).write_bytes(b"asset")
            self.assertEqual(await (await self.client.get("/" + name)).read(), b"asset")
            self.assertEqual((await self.client.head("/" + name)).status, 200)
        self.assertEqual(await (await self.client.get("/api/fixture/notes.tmp")).text(), "api")
