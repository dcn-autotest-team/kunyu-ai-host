"""#199: real standby CTA, using only local assets and the /kunyu relay rewrite."""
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

    def tap_print(self, width):
        # Hit the printed word's original coordinates, not a selector from the fix.
        # 封面按 background-size:cover + 左对齐铺满（#383），所以缩放比取大的那个，
        # 横向锚在左边缘；纵向仍按居中留白 + 原图按钮的相对位置。
        x, y = self.page.locator("#videoEmpty .cover-slide.is-active").evaluate("""el => {
            const r = el.getBoundingClientRect(), k = Math.max(r.width/1852, r.height/849);
            return [r.x + 209*k, r.y + r.height/2 + (671-424.5)*k];
        }""")
        if width < 900:
            self.page.touchscreen.tap(x, y)
        else:
            self.page.mouse.click(x, y)

    def assert_menu(self):
        p = self.page
        self.assertTrue(p.locator("#manageDropdown").is_visible())
        self.assertIn("编排节目单", p.locator("#manageDropdown :focus").inner_text())
        self.assertEqual(p.locator("#coverExperience").get_attribute("aria-expanded"), "true")
        p.keyboard.press("Escape")
        self.assertTrue(p.locator("#manageDropdown").is_hidden())
        self.assertTrue(p.locator("#coverExperience:focus").count())
        self.assertEqual(p.locator("#manageTrigger").get_attribute("aria-expanded"), "false")
        self.assertEqual(p.evaluate("actions"), [])
        self.assertFalse(p.evaluate("!!document.fullscreenElement || !!document.querySelector('dialog[open]')"))
        self.assertEqual(self.errors, [])

    def test_entry_and_builtin_print_open_only_the_existing_workspace(self):
        p = self.page
        for width in (320, 390, 1366):
            for theme in ("dark", "light"):
                with self.subTest(width=width, theme=theme):
                    p.set_viewport_size({"width": width, "height": 760})
                    url = BASE + "/index.html?theme=" + theme
                    p.goto(url)
                    button = p.get_by_role("button", name="立即体验", exact=True)
                    button.wait_for()
                    self.assertGreaterEqual(button.bounding_box()["height"], 44)
                    self.assertEqual(p.evaluate("document.documentElement.scrollWidth"), width)
                    if width < 900:
                        button.tap()
                    else:
                        button.click()
                    self.assert_menu()
                    for key in ("Enter", "Space"):
                        p.keyboard.press(key)
                        self.assert_menu()
                    p.get_by_role("tab", name="第 3 张待机画面", exact=True).click()
                    p.locator("#videoEmpty .is-active .cover-printed").wait_for()
                    self.tap_print(width)
                    self.assert_menu()
                    self.assertEqual(p.url, url)

    def test_custom_cover_does_not_inherit_hotspot_from_position(self):
        p = self.page
        p.set_viewport_size({"width": 320, "height": 660})
        self.covers = [THIRD] + [CUSTOM] * 5
        p.goto(BASE + "/index.html")
        p.locator("#coverDots button").nth(5).wait_for()
        p.locator("#videoEmpty .is-active .cover-printed").wait_for()
        self.tap_print(320)
        self.assert_menu()
        p.locator("#coverDots button").nth(2).tap()
        self.tap_print(320)
        self.assertTrue(p.locator("#manageDropdown").is_hidden())
        self.assertEqual(p.locator("#videoEmpty .is-active .cover-printed").count(), 0)
        self.assertLessEqual(p.locator("#coverDots").evaluate("e => e.getBoundingClientRect().right"), 320)
        p.locator("#coverExperience").tap()
        self.assert_menu()

    def test_program_output_closes_cover_menu_without_hidden_focus(self):
        p = self.page
        for width in (390, 1366):
            with self.subTest(width=width):
                p.set_viewport_size({"width": width, "height": 768})
                p.goto(BASE + "/index.html?show_control=1")
                p.wait_for_function("window.control && !!control.onmessage")
                full = {"kind": "material", "layout": "full", "id": "full", "text": "整屏资料"}
                for revision, (scene, graphic) in enumerate(
                    [("blackout", None), ("holding", None), ("avatar_live", full)], 1
                ):
                    p.locator("#coverExperience").click()
                    self.assertTrue(p.locator("#manageDropdown :focus").count())
                    p.evaluate("""data => control.onmessage({data: JSON.stringify({type:'state', data})})""",
                               {"revision": 2 * revision, "program": {"scene": scene}, "graphic": {"program": graphic}})
                    p.locator("#manageDropdown").wait_for(state="hidden")
                    self.assertTrue(p.locator("#coverExperience").is_hidden())
                    self.assertFalse(p.locator("#manageDropdown :focus").count())
                    self.assertEqual(p.locator("#manageTrigger").get_attribute("aria-expanded"), "false")
                    p.evaluate("""revision => control.onmessage({data: JSON.stringify({type:'state',
                        data: {revision, program: {scene: 'avatar_live'}}})})""", 2 * revision + 1)
                    p.locator("#coverExperience").wait_for()
        self.assertEqual(self.errors, [])

    def test_standby_only_not_projection_or_media_connect(self):
        p = self.page
        for query in ("role=viewer", "role=display", "director_screen=1", "viewer=1",
                      "program_output=1", "show_control=0"):
            with self.subTest(query=query):
                p.goto(BASE + "/index.html?" + query)
                self.assertTrue(p.locator("#coverExperience").is_hidden())
                self.assertEqual(p.locator("#btnStart").is_visible(), query == "show_control=0")
        p.goto(BASE + "/index.html")
        p.locator("#coverExperience").click()
        p.evaluate("updateStatus('connecting')")
        self.assertTrue(p.locator("#coverExperience").is_hidden())
        self.assertTrue(p.locator("#manageDropdown").is_hidden())
        p.evaluate("updateStatus('idle')")
        p.locator("#coverExperience").wait_for()
        self.assertEqual(self.errors, [])
