"""Touch targets must open the intended link, not the neighboring one (#458)."""
import os
import threading
import unittest
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright, expect


ROOT = Path(__file__).resolve().parents[1] / "web"
LINKS = {"/manage.html": "#tts", "/host.html": "", "/index.html": ""}


class _Handler(SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        path = urlsplit(self.path).path
        if path.startswith("/kunyu/"):
            path = path[len("/kunyu"):]
        if path.startswith("/api/"):
            self._fixture("application/json", b'{"code":0,"data":{"voices":[],"sentences":[],"missing":true}}')
        elif path in LINKS:
            self._fixture("text/html", b"<!doctype html><title>Header link destination</title>")
        else:
            self.path = path
            super().do_GET()

    def _fixture(self, content_type, body):
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class VoiceAbHeaderHitBrowser(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), partial(_Handler, directory=str(ROOT)))
        cls.addClassCleanup(cls.server.server_close)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.addClassCleanup(cls.server.shutdown)
        cls.base = f"http://127.0.0.1:{cls.server.server_port}"
        cls.pw = sync_playwright().start()
        cls.addClassCleanup(cls.pw.stop)
        if os.getenv("KUNYU_TEST_FIREFOX"):
            cls.browser = cls.pw.firefox.launch(executable_path=os.environ["KUNYU_TEST_FIREFOX"])
        else:
            cls.browser = cls.pw.chromium.launch(executable_path=os.getenv("KUNYU_TEST_CHROMIUM"))
        cls.addClassCleanup(cls.browser.close)

    def open(self, width, theme, prefix):
        context = self.browser.new_context(viewport={"width": width, "height": 900})
        context.route("**/*", lambda route: route.continue_() if route.request.url.startswith(self.base + "/") else route.abort())
        context.add_init_script("localStorage.setItem('kunyu_theme', %r)" % theme)
        page = context.new_page()
        page.set_default_timeout(3000)
        url = self.base + prefix + "/voice_ab.html"
        page.goto(url, wait_until="load")
        expect(page.locator("html")).to_have_attribute("data-theme", theme)
        return context, page, url

    def check_targets(self, page, url):
        selectors = ".page-links a"
        targets = page.locator(selectors)
        expect(targets).to_have_count(3)
        for i, (path, fragment) in enumerate(LINKS.items()):
            target = targets.nth(i)
            # Click near the right edge: #470 passes a size or center test but
            # steals this part of the first and second link at 601–820px.
            rect = target.bounding_box()
            self.assertIsNotNone(rect, path)
            self.assertGreaterEqual(rect["width"], 44 - 0.1, path)
            self.assertGreaterEqual(rect["height"], 44 - 0.1, path)
            self.assertGreaterEqual(rect["x"], 0, path)
            self.assertLessEqual(rect["x"] + rect["width"], page.viewport_size["width"], path)
            x, y = rect["x"] + rect["width"] - 3, rect["y"] + rect["height"] / 2
            with page.expect_navigation(wait_until="domcontentloaded"):
                page.mouse.click(x, y)
            self.assertEqual(
                self.base + path + fragment, page.url,
                f"point ({x:.1f},{y:.1f}) inside {path}, width={page.viewport_size['width']}",
            )
            page.goto(url, wait_until="load")
        self.assertEqual(0, page.evaluate("document.documentElement.scrollWidth - innerWidth"))
        button = page.locator("#kunyuThemeToggle")
        expect(button).to_be_visible()
        theme = page.locator("html").get_attribute("data-theme")
        button.click()
        expect(page.locator("html")).to_have_attribute("data-theme", "light" if theme == "dark" else "dark")

    def test_pointer_hits_own_link_at_mobile_tablet_and_desktop_widths(self):
        for prefix in ("", "/kunyu"):
            for width in (320, 390, 600, 601, 768, 800, 820, 821, 1440):
                for theme in ("light", "dark"):
                    with self.subTest(prefix=prefix, width=width, theme=theme):
                        context, page, url = self.open(width, theme, prefix)
                        try:
                            self.check_targets(page, url)
                        finally:
                            context.close()

    def test_tab_and_enter_navigate_to_each_of_three_links(self):
        for prefix, theme in (("", "dark"), ("/kunyu", "light")):
            with self.subTest(prefix=prefix, theme=theme):
                context, page, url = self.open(768, theme, prefix)
                try:
                    for index, (path, fragment) in enumerate(LINKS.items()):
                        links = page.locator(".page-links a")
                        links.first.focus()
                        for _ in range(index):
                            page.keyboard.press("Tab")
                        expect(links.nth(index)).to_be_focused()
                        with page.expect_navigation(wait_until="domcontentloaded"):
                            page.keyboard.press("Enter")
                        self.assertEqual(self.base + path + fragment, page.url)
                        page.goto(url, wait_until="load")
                finally:
                    context.close()
