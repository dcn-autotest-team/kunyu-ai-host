"""#343 mobile in-meeting control bar: real host page at 390x844 / 1440x900 / 812x375.

All requests are intercepted; the meeting server is a synthetic stub. No network.
"""
import copy
import os
import time
import unittest
from pathlib import Path
from urllib.parse import urlsplit

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

WEB = Path(__file__).resolve().parents[1] / "web"

AGENDA = [
    {"title": "开场介绍", "minutes": 3, "status": "done"},
    {"title": "销售复盘", "minutes": 8, "status": "active"},
    {"title": "下一步计划", "minutes": 4, "status": "pending"},
]


def meeting(running=True, current=1):
    brain = {
        "state": "discussing", "current": current, "speaking": False,
        "agenda": copy.deepcopy(AGENDA), "started_at": time.time() - 132,
        "transcript": [{"t": 10, "text": "我们先从上周销售数据看起。", "speaker": "张伟"}],
        "host_log": [{"t": 20, "kind": "advance", "text": "进入下一项：销售复盘。"}],
        "meeting_id": "meet-343", "meeting_key": "mk-343", "partial": "",
    }
    return {"running": running, "capture": "browser", "sessionid": "fixture", "mode": "browser",
            "brain": brain if running else None, "agenda_editable": True,
            "asr_backend": "kuntai", "tts_backend": "omnitts"}


@unittest.skipUnless(sync_playwright, "requires Playwright")
class HostMobileControlBar(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        exe = os.environ.get("KUNYU_TEST_CHROMIUM") or pw.chromium.executable_path
        if not Path(exe).is_file():
            raise unittest.SkipTest("requires Chromium")
        cls.browser = pw.chromium.launch(executable_path=exe)
        cls.addClassCleanup(cls.browser.close)

    def open_host(self, width, height, running=True):
        self.posts = []
        self.errors = []
        self.state = meeting(running)
        self.touch = width < 900
        self.page = page = self.browser.new_page(
            viewport={"width": width, "height": height},
            has_touch=self.touch, is_mobile=self.touch)
        self.addCleanup(page.close)
        page.set_default_timeout(5000)
        page.on("pageerror", lambda err: self.errors.append(str(err)))
        page.route("**/*", self.route)
        page.goto("https://host.invalid/host.html?theme=dark")
        page.wait_for_function("booted && !statusUnavailable")
        page.wait_for_timeout(200)
        return page

    def route(self, route):
        req = route.request
        path = urlsplit(req.url).path
        if req.method == "POST":
            self.posts.append(path)
        if path == "/api/host/status":
            return route.fulfill(json={"code": 0, "data": copy.deepcopy(self.state)})
        if path == "/api/host/advance" and req.method == "POST":
            brain = copy.deepcopy(self.state["brain"])
            brain["current"] = min(brain["current"] + 1, len(brain["agenda"]) - 1)
            self.state = dict(copy.deepcopy(self.state), brain=brain)
            return route.fulfill(json={"code": 0, "data": copy.deepcopy(self.state)})
        if path == "/api/host/interrupt" and req.method == "POST":
            return route.fulfill(json={"code": 0})
        if path == "/api/host/stop" and req.method == "POST":
            stopped = copy.deepcopy(self.state)
            stopped["running"] = False
            stopped["brain"]["state"] = "closed"
            self.state = stopped
            return route.fulfill(json={"code": 0, "data": {"meeting_id": "meet-343"}})
        if path == "/api/host/devices":
            return route.fulfill(json={"code": 0, "server_capture": True,
                                       "data": [{"id": "demo", "name": "测试设备"}]})
        if path.startswith("/api/"):
            return route.fulfill(json={"code": 0, "data": {}})
        file = (WEB / path.lstrip("/")).resolve()
        if WEB in file.parents and file.is_file():
            mime = {".js": "application/javascript", ".css": "text/css", ".html": "text/html",
                    ".svg": "image/svg+xml", ".png": "image/png", ".webp": "image/webp"}
            return route.fulfill(path=str(file), content_type=mime.get(file.suffix))
        return route.fulfill(status=404, body="")

    def press(self, selector):
        target = self.page.locator(selector)
        target.tap() if self.touch else target.click()

    def bar_rect(self):
        return self.page.locator("#hostMobileBar").bounding_box()

    def assert_touch_targets(self):
        bad = self.page.evaluate("""() => {
            const out = [];
            document.querySelectorAll('button, summary, input:not([type="hidden"]), select, textarea, a[href]').forEach(el => {
                const r = el.getBoundingClientRect();
                const s = getComputedStyle(el);
                if (r.width <= 0 || r.height <= 0 || s.visibility === 'hidden' || s.display === 'none') return;
                if (r.width < 44 || r.height < 44) out.push({
                    id: el.id || '', cls: String(el.className || ''),
                    w: Math.round(r.width), h: Math.round(r.height),
                    label: (el.getAttribute('aria-label') || el.textContent || '').trim().slice(0, 20)});
            });
            return out;
        }""")
        self.assertEqual(bad, [])

    def test_mobile_meeting_bar_actions_drawer_and_targets(self):
        page = self.open_host(390, 844, running=True)
        bar = page.locator("#hostMobileBar")
        self.assertTrue(bar.is_visible())
        self.assertEqual(bar.evaluate("e => getComputedStyle(e).position"), "fixed")
        self.assertEqual(bar.evaluate("e => Math.round(e.getBoundingClientRect().height)"), 56)
        self.assertIn("env(safe-area-inset-bottom", Path(WEB / "assets/host-mobile-bar.css").read_text(encoding="utf-8"))
        self.assertRegex(page.locator("#hostMobileState").text_content(), r"^正在听会 · \d{2}:\d{2}$")
        self.assertEqual(page.locator("#hostMobileCue").text_content(), "第 2/3 项 · 销售复盘")
        for selector in ("#hostMobileInterrupt", "#hostMobileAdvance", "#hostMobileEnd"):
            box = page.locator(selector).bounding_box()
            self.assertGreaterEqual(box["width"], 44)
            self.assertGreaterEqual(box["height"], 44)

        # Fixed bar stays in place after scrolling to the bottom.
        before = self.bar_rect()
        page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
        page.wait_for_timeout(100)
        self.assertEqual(self.bar_rect(), before)
        self.assertTrue(bar.is_visible())
        page.evaluate("window.scrollTo(0, 0)")
        page.wait_for_timeout(100)

        # Caption/transcript became a bottom half-screen drawer; it stops at the bar top.
        self.press("#hostMobileStatus")
        page.wait_for_timeout(300)
        self.assertTrue(page.locator("#hostMobileDrawer").evaluate("e => e.classList.contains('is-open')"))
        self.assertEqual(page.locator("#hostMobileStatus").get_attribute("aria-expanded"), "true")
        panel = page.locator(".host-mobile-drawer-panel").bounding_box()
        bar_box = self.bar_rect()
        self.assertLessEqual(panel["y"] + panel["height"], bar_box["y"] + 0.5)
        self.assertGreaterEqual(panel["height"], 844 * 0.5 - 1)
        self.assertLessEqual(panel["height"], 844 * 0.5 + 1)
        self.assertTrue(page.locator("#hostMobileBar").is_visible())
        self.assertEqual(page.locator("#transcript").evaluate("e => e.closest('.kt-card').closest('#hostMobileDrawerBody') !== null"), True)
        page.evaluate("document.getElementById('captionFinal').textContent = '现在测试抽屉里的实时字幕'")
        page.wait_for_timeout(100)
        self.assertIn("现在测试抽屉里的实时字幕", page.locator("#hostMobileCaption").text_content())

        # Drag the handle down to close.
        grip = page.locator("#hostMobileDrawerGrip").bounding_box()
        x, y = grip["x"] + grip["width"] / 2, grip["y"] + grip["height"] / 2
        page.mouse.move(x, y)
        page.mouse.down()
        page.mouse.move(x, y + 100, steps=5)
        page.mouse.up()
        page.wait_for_timeout(300)
        self.assertFalse(page.locator("#hostMobileDrawer").evaluate("e => e.classList.contains('is-open')"))
        # Reopen and close with the 44x44 close button.
        self.press("#hostMobileStatus")
        self.press("#hostMobileDrawerClose")
        self.assertFalse(page.locator("#hostMobileDrawer").evaluate("e => e.classList.contains('is-open')"))

        # One click each: interrupt -> visible feedback; advance -> cue title changes.
        self.posts.clear()
        self.press("#hostMobileInterrupt")
        page.wait_for_function("() => document.getElementById('hostMobileFeedback').textContent === '已打断，等待续播'")
        self.assertIn("/api/host/interrupt", self.posts)
        self.assertTrue(page.locator("#hostMobileFeedback").evaluate("e => e.classList.contains('is-visible')"))
        self.assertEqual(page.locator("#hostMobileState").text_content(), "已打断，等待续播")
        self.press("#hostMobileAdvance")
        page.wait_for_function("() => document.getElementById('hostMobileCue').textContent.includes('下一步计划')")
        self.assertEqual(page.locator("#hostMobileCue").text_content(), "第 3/3 项 · 下一步计划")
        self.assertIn("/api/host/advance", self.posts)

        # End needs confirmation; cancel keeps the meeting, confirm closes it and hides the bar.
        self.posts.clear()
        self.press("#hostMobileEnd")
        self.assertTrue(page.locator("#stopConfirmMask").evaluate("e => e.classList.contains('is-open')"))
        self.assertEqual(self.posts, [])
        self.press("#stopConfirmCancel")
        self.assertFalse(page.locator("#stopConfirmMask").evaluate("e => e.classList.contains('is-open')"))
        self.assertTrue(bar.is_visible())
        self.press("#hostMobileEnd")
        self.press("#stopConfirmOk")
        page.wait_for_function("() => document.getElementById('hostMobileBar').hidden")
        self.assertFalse(page.locator("#hostMobileBar").is_visible())
        self.assertIn("/api/host/stop", self.posts)

        # Every visible touch target is >=44x44 on the phone page.
        page.evaluate("window.scrollTo(0, 0)")
        self.assert_touch_targets()
        self.assertEqual(self.errors, [])

    def test_mobile_not_running_has_no_bar_and_agenda_targets(self):
        page = self.open_host(390, 844, running=False)
        self.assertTrue(page.locator("#hostMobileBar").evaluate("e => e.hidden"))
        self.assertFalse(page.locator("#hostMobileBar").is_visible())
        self.assertEqual(page.locator(".host-mobile-drawer-panel").evaluate("e => getComputedStyle(e.closest('#hostMobileDrawer')).visibility"), "hidden")
        self.assertEqual(page.locator("#transcript").evaluate(
            "e => e.closest('.kt-card').parentElement.classList.contains('kt-col-side')"), True)
        steps = page.locator("#agendaList .kt-agenda-step")
        self.assertGreater(steps.count(), 0)
        self.assertTrue(steps.evaluate_all(
            "nodes => nodes.every(el => el.offsetWidth >= 32 && el.offsetHeight >= 32)"))
        self.assert_touch_targets()
        self.assertEqual(self.errors, [])

    def test_landscape_keeps_captions_above_bar(self):
        page = self.open_host(812, 375, running=True)
        bar = page.locator("#hostMobileBar")
        self.assertTrue(bar.is_visible())
        self.assertEqual(round(self.bar_rect()["height"]), 56)
        self.assertEqual(page.evaluate("document.documentElement.scrollWidth <= innerWidth"), True)
        page.evaluate("document.getElementById('stage').scrollIntoView({block: 'start'})")
        page.wait_for_timeout(150)
        caption = page.locator("#stageCaption").bounding_box()
        bar_top = self.bar_rect()["y"]
        self.assertGreater(caption["y"], 0)
        self.assertLess(caption["y"] + caption["height"], bar_top)
        # Drawer is still anchored above the bar in landscape and its list is usable.
        self.press("#hostMobileStatus")
        page.wait_for_timeout(300)
        panel = page.locator(".host-mobile-drawer-panel").bounding_box()
        self.assertLessEqual(panel["y"] + panel["height"], bar_top + 0.5)
        self.assertTrue(page.locator("#tabTranscript").is_visible())
        self.press("#hostMobileDrawerClose")
        self.assertEqual(self.errors, [])

    def test_desktop_running_and_idle_keep_bar_hidden_and_records_in_sidebar(self):
        for running in (True, False):
            with self.subTest(running=running):
                page = self.open_host(1440, 900, running=running)
                bar = page.locator("#hostMobileBar")
                self.assertTrue(bar.evaluate("e => e.hidden"))
                self.assertEqual(bar.evaluate("e => getComputedStyle(e).display"), "none")
                self.assertEqual(page.locator("#hostMobileDrawer").evaluate("e => getComputedStyle(e).display"), "none")
                self.assertEqual(page.locator("#transcript").evaluate(
                    "e => e.closest('.kt-card').parentElement.classList.contains('kt-col-side')"), True)
                self.assertEqual(self.errors, [])
                page.close()


if __name__ == "__main__":
    unittest.main()
