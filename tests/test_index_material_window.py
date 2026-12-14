"""普通首页屏幕资料：实际 Chromium 点按、切换角色；仅使用合成节目和本机静态文件。"""
import mimetypes
import os
import unittest
from pathlib import Path
from urllib.parse import urlsplit

from deploy.relay.kunyu_path_proxy import rewrite_text

ROOT = Path(__file__).resolve().parents[1] / "web"
PANEL = "#stageSidebar"
TOGGLE = "#btnStageSidebar"
CLOSE = PANEL + " .ss-close"
MATERIAL = {"kind": "material", "id": "graphic-197", "layout": "side", "text": "年度计划", "page": 1}


class MaterialWindowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            raise unittest.SkipTest("需要 Playwright")
        cls.pw = sync_playwright().start()
        cls.addClassCleanup(cls.pw.stop)
        cls.browser = cls.pw.chromium.launch(executable_path=os.getenv("KUNYU_TEST_CHROMIUM") or None)
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.errors = []
        self.revision = 0
        self.p = p = self.browser.new_page(has_touch=True, reduced_motion="reduce")
        self.addCleanup(p.close)
        p.set_default_timeout(4500)
        p.route("**/*", self.serve)
        p.on("pageerror", lambda error: self.errors.append(str(error)))
        p.add_init_script("""window.WebSocket = class extends EventTarget {
          constructor(url) { super(); if (url.includes('/api/show/ws')) window.testSocket = this; }
          close(){} send(){}
        };
        navigator.mediaDevices.getUserMedia = () => { throw Error("不应打开麦克风"); };""")

    def tearDown(self):
        self.assertEqual(self.errors, [])

    def serve(self, route):
        u = urlsplit(route.request.url)
        if u.hostname != "stage.invalid" or route.request.method != "GET":
            self.errors.append((route.request.method, u.path))
            return route.abort()
        path = (ROOT / u.path.removeprefix("/kunyu/").lstrip("/")).resolve()
        if ROOT not in path.parents or not path.is_file():
            return route.fulfill(status=204, body="")
        if path.suffix in (".html", ".js", ".css"):
            mime = mimetypes.guess_type(path)[0]
            body = path.read_bytes()
            if u.path.startswith("/kunyu/"):
                body = rewrite_text(body, "/kunyu", mime, "https://stage.invalid/kunyu")
            return route.fulfill(content_type=mime + "; charset=utf-8", body=body)
        route.fulfill(path=path)

    def visit(self, width=390, height=844, theme="light", options="", prefix="/kunyu"):
        p = self.p
        p.set_viewport_size({"width": width, "height": height})
        p.goto(f"https://stage.invalid{prefix}/index.html?show_control=1&theme={theme}{options}")
        p.wait_for_function("window.testSocket && !!testSocket.onmessage")
        self.assertEqual(p.locator("html").get_attribute("data-theme"), theme)
        self.assertTrue(p.locator(TOGGLE).is_hidden())

    def push(self, graphic=MATERIAL, scene="avatar_live", meeting="meeting-a"):
        self.revision += 1
        state = {"revision": self.revision, "program": {"scene": scene},
                 "meeting": {"instance_id": meeting}, "graphic": {"program": graphic},
                 "captions": {"mode": "all", "visible": True}}
        self.p.evaluate("s => testSocket.onmessage({data: JSON.stringify({type:'state', data:s})})", state)

    def assert_readable(self, width, height):
        p = self.p
        frame = p.locator("#videoFrame").bounding_box()
        cover = p.locator(".cover-slide.is-active").bounding_box()
        self.assertGreater(cover["width"], 0)
        self.assertGreater(cover["height"], 0)
        self.assertLess(cover["y"], height)
        self.assertLessEqual(p.evaluate("document.documentElement.scrollWidth"), width)
        for selector in ("#manageTrigger", TOGGLE, "#kunyuThemeToggle", "#homeVoiceStart"):
            self.assertTrue(p.locator(selector).evaluate("""el => {
              const r = el.getBoundingClientRect();
              return el.contains(document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2));
            }"""), selector)
        box = p.locator(PANEL).bounding_box()
        if box:
            if width <= 900:
                self.assertGreaterEqual(box["y"], frame["y"] + frame["height"])
                self.assertLessEqual(box["height"], height * .49)
            else:
                self.assertGreaterEqual(box["x"], cover["x"] + cover["width"])
        return cover["width"]

    def test_touch_close_reopen_and_reclaim_space(self):
        p = self.p
        for theme in ("light", "dark"):
            for w, h in ((320, 640), (390, 844), (844, 390), (1366, 768), (1440, 900)):
                with self.subTest(width=w, theme=theme):
                    self.visit(w, h, theme)
                    self.push()
                    p.locator(CLOSE).wait_for()
                    opened = self.assert_readable(w, h)
                    p.locator(CLOSE).tap()
                    self.assertTrue(p.locator(PANEL).is_hidden())
                    self.assertTrue(p.locator(TOGGLE).evaluate("el => el === document.activeElement"))
                    self.assertEqual(p.locator(TOGGLE).get_attribute("aria-expanded"), "false")
                    closed = self.assert_readable(w, h)
                    if w > 900:
                        self.assertGreater(closed, opened)
                    p.get_by_role("button", name="会议资料（大屏展示）", exact=True).tap()
                    self.assertTrue(p.locator(CLOSE).evaluate("el => el === document.activeElement"))
                    self.assertEqual(p.locator(TOGGLE).get_attribute("aria-expanded"), "true")
                    self.assertIn("年度计划", p.locator(PANEL).inner_text())

    def test_keyboard_session_and_authoritative_updates(self):
        p = self.p
        for prefix in ("", "/kunyu"):
            with self.subTest(prefix=prefix):
                self.visit(prefix=prefix)
                self.push()
                p.locator("#manageTrigger").click()
                p.keyboard.press("Escape")
                self.assertTrue(p.locator("#manageDropdown").is_hidden())
                self.assertTrue(p.locator(PANEL).is_visible())
                p.keyboard.press("Escape")
                self.push()
                self.assertTrue(p.locator(PANEL).is_hidden())
                p.reload()
                p.wait_for_function("window.testSocket && !!testSocket.onmessage")
                self.push(dict(MATERIAL, text="更新后的资料"))
                self.assertTrue(p.locator(PANEL).is_hidden())
                p.locator(TOGGLE).press("Enter")
                self.assertIn("更新后的资料", p.locator(PANEL).inner_text())
                p.keyboard.press("Escape")
                p.keyboard.press("Space")
                self.assertTrue(p.locator(CLOSE).evaluate("el => el === document.activeElement"))
                p.locator(TOGGLE).click()
                self.push(meeting="meeting-b")
                self.assertTrue(p.locator(PANEL).is_visible())
                p.locator(CLOSE).click()
                self.push(scene="blackout", meeting="meeting-b")
                self.assertTrue(p.locator(TOGGLE).is_hidden())
                self.assertTrue(p.locator(PANEL).is_hidden())
                self.push()
                p.locator(CLOSE).focus()
                self.push(None)
                self.assertTrue(p.locator(TOGGLE).is_hidden())
                self.assertTrue(p.locator("#manageTrigger").evaluate("el => el === document.activeElement"))

    def test_rotation_projection_and_role_do_not_inherit_local_collapse(self):
        p = self.p
        self.visit()
        self.push()
        p.locator(CLOSE).focus()
        for width, height in ((844, 390), (1366, 768), (390, 844)):
            p.set_viewport_size({"width": width, "height": height})
            p.wait_for_function("""() => stageSidebar.parentElement.matches(
              innerWidth <= 900 ? '.stage-layout' : '#videoFrame')""")
            self.assertTrue(p.locator(CLOSE).evaluate("el => el === document.activeElement"))
        p.locator(CLOSE).tap()
        p.locator(".brand").click()
        p.locator("#bigscreenSidebar").wait_for()
        self.assertTrue(p.locator(TOGGLE).is_hidden())
        p.keyboard.press("Escape")
        p.locator(TOGGLE).wait_for()
        self.assertTrue(p.locator(PANEL).is_hidden())
        p.evaluate("testSocket.onclose({code:4009})")
        p.wait_for_function("ShowAgent.isDisplay()")
        self.assertTrue(p.locator(TOGGLE).is_hidden())
        self.assertTrue(p.locator("#videoFrame > #stageSidebar").is_visible())
        for role in ("program_output=1", "director_screen=1", "role=display", "viewer=1"):
            with self.subTest(role=role):
                self.visit(options="&" + role)
                self.push()
                self.assertTrue(p.locator(TOGGLE).is_hidden())
                self.assertTrue(p.locator("#videoFrame > #stageSidebar").is_visible())
