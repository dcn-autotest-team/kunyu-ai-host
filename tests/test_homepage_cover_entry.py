"""#199: real standby cover experience, using only local assets and the /kunyu relay rewrite.

2026-12-24 首页中性化（51477b87）后，普通首页不再加载 show-agent、不显示
「立即体验」封面热区；封面轮播仍由 #videoEmpty / #coverDots 呈现。本文件保留
封面轮播、坏图降级与慢图回归；旧的封面热区菜单用例随已移除的入口一起删掉。
"""
import mimetypes
import os
from pathlib import Path
import unittest
from urllib.parse import urlsplit

from deploy.relay.kunyu_path_proxy import rewrite_text

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

WEB = Path(__file__).resolve().parents[1] / "web"
BASE = "https://stage.test/kunyu"
FIRST = "/assets/templates/stage-covers/cover-1.webp"
THIRD = "/assets/templates/stage-covers/cover-3.webp"
CUSTOM = "/api/stage/covers/file/" + "a" * 32 + ".webp"


@unittest.skipIf(sync_playwright is None, "Playwright is required")
class CoverEntryBrowser(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        cls.browser = pw.chromium.launch(executable_path=os.getenv("KUNYU_TEST_CHROMIUM"))
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        p = self.page = self.browser.new_page(has_touch=True, reduced_motion="reduce")
        self.addCleanup(p.close)
        self.errors = []
        self.covers = []
        p.on("pageerror", lambda e: self.errors.append(str(e)))
        p.set_default_timeout(3500)
        p.route("**/*", self.serve)
        p.add_init_script("""window.actions = [];
            window.WebSocket = class extends EventTarget {
                constructor(url) { super(); window.control = this;
                    if (!url.includes('/api/show/ws')) actions.push('other socket'); }
                send() { actions.push('send'); } close() {}
            };
            navigator.mediaDevices.getUserMedia = async () => { actions.push('mic'); throw Error('mic'); };
            HTMLMediaElement.prototype.play = async () => { actions.push('play'); };
            window.RTCPeerConnection = class { constructor(){ actions.push('RTC'); } };
            window.open = () => { actions.push('open'); };""")

    def serve(self, route):
        req = route.request
        if req.method != "GET" or not req.url.startswith(BASE + "/"):
            self.errors.append(req.method + " " + req.url)
            return route.abort()
        path = urlsplit(req.url).path.removeprefix("/kunyu")
        if path == "/api/stage/covers":
            return route.fulfill(json={"data": {"slides": [{"url": url} for url in self.covers]}})
        if path == CUSTOM:
            path = "/assets/templates/stage-covers/cover-1.webp"
        f = (WEB / path.lstrip("/")).resolve()
        if not f.is_relative_to(WEB) or not f.is_file():
            return route.fulfill(json={"data": {}})
        if f.suffix in (".html", ".js", ".css"):
            mime = mimetypes.guess_type(f)[0]
            return route.fulfill(content_type=mime + "; charset=utf-8",
                                 body=rewrite_text(f.read_bytes(), "/kunyu", mime, BASE))
        return route.fulfill(path=str(f))

    def test_custom_cover_does_not_inherit_hotspot_from_position(self):
        p = self.page
        p.set_viewport_size({"width": 320, "height": 660})
        self.covers = [THIRD] + [CUSTOM] * 5
        p.goto(BASE + "/index.html")
        p.locator("#coverDots button").nth(5).wait_for()
        p.locator("#videoEmpty .is-active").wait_for()
        self.assertEqual(p.locator("#videoEmpty .cover-printed:visible").count(), 0)
        self.assertLessEqual(p.locator("#coverDots").evaluate("e => e.getBoundingClientRect().right"), 320)
        self.assertEqual(self.errors, [])

    def test_slow_image_cannot_blank_standby_and_joins_after_decoding(self):
        p = self.page
        pending = []
        p.route(BASE + CUSTOM, lambda r: pending.append(r))
        self.covers = [THIRD, CUSTOM]
        p.goto(BASE + "/index.html?theme=light", wait_until="domcontentloaded")
        p.locator("#videoEmpty .is-active").wait_for()
        dot = p.locator("#coverDots button").nth(1)
        self.assertTrue(p.locator("#showBlackout").is_hidden())
        self.assertIn("stage-covers/cover-", p.locator("#videoEmpty .is-active")
                      .evaluate("e => e.style.backgroundImage"))
        for route in pending:
            route.fulfill(path=WEB / FIRST.lstrip("/"))
        dot.tap()
        p.wait_for_function("""() => document.querySelector('#videoEmpty .is-active')
            ?.style.backgroundImage.includes('file/')""", timeout=5000)
        self.assertEqual(self.errors, [])

    def test_broken_custom_first_and_builtin_second_keep_a_usable_home(self):
        p = self.page
        self.covers = [CUSTOM]
        p.route(BASE + CUSTOM, lambda r: r.fulfill(status=404))
        p.route(BASE + FIRST.replace("-1.webp", "-2.webp"), lambda r: r.fulfill(status=404))
        p.goto(BASE + "/index.html")
        p.locator("#coverDots button").nth(1).wait_for(state="hidden")
        p.locator("#videoEmpty .is-active").wait_for()
        p.locator("#coverDots button").nth(2).tap()
        p.locator("#videoEmpty .is-active").wait_for()
        self.assertEqual(self.errors, [])

    def test_pending_builtin_first_uses_the_only_decoded_image(self):
        p = self.page
        pending = []
        p.route(BASE + FIRST, lambda r: pending.append(r))
        p.route(BASE + FIRST.replace("-1.webp", "-2.webp"), lambda r: r.fulfill(status=404))
        p.goto(BASE + "/index.html", wait_until="domcontentloaded")
        p.locator("#videoEmpty .is-active").wait_for()
        self.assertIn("cover-3.webp", p.locator("#bigscreenEmpty .is-active").evaluate(
            "e => e.style.backgroundImage"))
        self.assertTrue(pending)
        self.assertFalse(p.evaluate("!!stageCover.timer"))
        for route in pending:
            route.fulfill(path=WEB / FIRST.lstrip("/"))
        p.locator("#coverDots button").first.tap()
        self.assertIn("cover-1.webp", p.locator("#videoEmpty .is-active").evaluate(
            "e => e.style.backgroundImage"))
        self.assertEqual(self.errors, [])

    def test_all_broken_shows_a_local_brand_placeholder_not_an_empty_slide(self):
        p = self.page
        self.covers = [CUSTOM]
        p.route(BASE + CUSTOM, lambda r: r.fulfill(status=404))
        p.route(BASE + "/assets/templates/stage-covers/*.webp", lambda r: r.fulfill(status=404))
        p.goto(BASE + "/index.html")
        p.locator("#videoEmpty .cover-fallback").wait_for()
        self.assertIn("AI 会议主持", p.locator("#videoEmpty .cover-fallback").inner_text())
        self.assertEqual(p.locator("[data-cover-host] .is-active").count(), 0)
        self.assertTrue(p.locator("#coverDots").is_hidden())
        self.assertTrue(p.locator("#showBlackout").is_hidden())
        self.assertEqual(self.errors, [])



if __name__ == "__main__":
    unittest.main()
