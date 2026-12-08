"""Stage entry: a quiet standby page, with a discoverable fullscreen control.

Run with python -m unittest discover -s tests -p test_stage_homepage_toolbar.py.
The browser fixture reads only local web/ assets and does not create a show.
"""
import os
from time import monotonic, sleep
from html.parser import HTMLParser
from pathlib import Path
import unittest
from urllib.parse import urlsplit

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

WEB = Path(__file__).resolve().parents[1] / "web"


class _Buttons(HTMLParser):
    def __init__(self):
        super().__init__()
        self.buttons = []
        self.current = None

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if tag == "button":
            self.current = (attributes, [], [])
            self.buttons.append(self.current)
        elif self.current:
            self.current[1].append((tag, attributes))

    def handle_data(self, data):
        if self.current:
            self.current[2].append(data)

    def handle_endtag(self, tag):
        if tag == "button":
            self.current = None


class StageEntryMarkup(unittest.TestCase):
    def test_fullscreen_is_one_named_native_icon_button(self):
        buttons = _Buttons()
        buttons.feed((WEB / "index.html").read_text(encoding="utf-8"))
        matches = [b for b in buttons.buttons if b[0].get("onclick") == "enterBigScreen()"]
        self.assertEqual(len(matches), 1)
        attrs, children, words = matches[0]
        self.assertEqual(attrs.get("aria-label"), "大屏模式")
        self.assertEqual(attrs.get("type"), "button")
        self.assertFalse("".join(words).strip(), "Only the icon belongs inside the button")
        self.assertTrue(any(tag == "svg" and a.get("aria-hidden") == "true" for tag, a in children))
        self.assertTrue(any(tag == "use" and a.get("href") == "#i-maximize" for tag, a in children))


@unittest.skipIf(sync_playwright is None, "Playwright is required")
class StageEntryBrowser(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        opts = {"executable_path": os.environ["KUNYU_TEST_CHROMIUM"]} if os.getenv("KUNYU_TEST_CHROMIUM") else {}
        cls.browser = pw.chromium.launch(**opts)
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.page = self.browser.new_page(reduced_motion="reduce")
        self.addCleanup(self.page.close)
        self.page.set_default_timeout(3500)

        def serve(route):
            url = urlsplit(route.request.url)
            if url.hostname != "stage.test":
                return route.abort()
            path = (WEB / url.path.lstrip("/")).resolve()
            if path.is_relative_to(WEB) and path.is_file():
                return route.fulfill(path=str(path))
            return route.fulfill(status=204, body="")

        self.page.route("**/*", serve)
        self.page.add_init_script("window.WebSocket=class extends EventTarget { close(){} send(){} };")

    def wait_for_windowed_stage(self, cdp):
        self.page.wait_for_function("document.querySelector('#bigscreen').hidden && !document.fullscreenElement")
        # The overlay, the Fullscreen API and the browser window settle separately.
        end = monotonic() + 3
        while True:
            state = cdp.send("Browser.getWindowForTarget")["bounds"]["windowState"]
            if state == "normal":
                return
            if monotonic() >= end:
                self.fail(f"browser window still {state} after leaving the stage")
            sleep(0.02)

    def test_hint_does_not_move_any_controls_or_cover_the_picture(self):
        p = self.page
        for width in (320, 390, 1280, 1920):
            with self.subTest(width=width):
                p.set_viewport_size({"width": width, "height": 900})
                p.goto("http://stage.test/index.html?show_control=0")
                btn = p.get_by_role("button", name="大屏模式", exact=True)
                hint = p.locator(".stage-action-hint")
                self.assertTrue(p.get_by_role("button", name="开始连接", exact=True).is_visible())
                self.assertTrue(p.locator("#statusBadge").is_visible())
                self.assertTrue(p.locator(".stage-controls").get_by_role("button", name="大屏模式", exact=True).is_visible())
                p.mouse.move(0, 0)
                self.assertTrue(hint.is_hidden())
                before = btn.bounding_box()
                self.assertGreaterEqual(min(before["width"], before["height"]), 44)
                self.assertGreaterEqual(before["x"], 0)
                self.assertLessEqual(before["x"] + before["width"], width)
                self.assertLessEqual(p.evaluate("document.documentElement.scrollWidth"), width)
                btn.hover()
                self.assertTrue(hint.is_visible())
                self.assertEqual(before, btn.bounding_box())
                self.assertGreaterEqual(hint.bounding_box()["y"], p.locator("#videoFrame").bounding_box()["y"] + p.locator("#videoFrame").bounding_box()["height"] - 1)
                p.mouse.move(0, 0)
                # From subtitle settings, disabled download and hidden audio are
                # skipped on standby; Tab must reach fullscreen using the real order.
                p.locator("#btnCaptionSettings").focus()
                p.keyboard.press("Tab")
                self.assertTrue(btn.evaluate("b => b === document.activeElement"))
                self.assertTrue(hint.is_visible())
                self.assertEqual(before, btn.bounding_box())

    def test_first_step_is_contextual_not_a_tour_or_a_program_caption(self):
        p = self.page
        cdp = p.context.new_cdp_session(p)
        for width in (390, 1280):
            with self.subTest(width=width):
                p.set_viewport_size({"width": width, "height": 850})
                p.goto("http://stage.test/index.html?show_control=0")
                start = p.get_by_role("button", name="开始连接", exact=True)
                tip = p.locator("#stageFirstStep")
                self.assertEqual(p.locator(".stage-hero .eyebrow").inner_text(), "舞台监看")
                self.assertTrue(tip.is_visible())
                self.assertEqual(start.get_attribute("aria-describedby"), "stageFirstStep")
                self.assertTrue(tip.evaluate("e => e.previousElementSibling.id === 'btnStart'"))
                self.assertEqual(p.locator("#videoEmptyText").inner_text(), "")
                p.evaluate("beginOpening(); setVideoEmpty('正在连接数字人…');")
                self.assertTrue(tip.is_hidden())
                p.evaluate("markStageLive(); showAudioHint();")
                self.assertTrue(tip.is_hidden())
                self.assertTrue(p.get_by_role("button", name="开启声音", exact=True).is_visible())
                p.get_by_role("button", name="大屏模式", exact=True).click()
                p.wait_for_function("document.fullscreenElement === document.documentElement && !document.querySelector('#bigscreen').hidden")
                self.assertNotIn("连接后确认", p.locator("#bigscreen").inner_text())
                self.assertTrue(p.get_by_role("button", name="退出大屏 · Esc").is_visible())
                p.keyboard.press("Escape")
                self.wait_for_windowed_stage(cdp)
                p.evaluate("stop()")
                self.assertTrue(tip.is_hidden())
                self.assertIn("开始连接", p.locator("#videoEmptyText").inner_text())

    def test_clock_recording_and_transient_notice_still_fit_a_narrow_header(self):
        p = self.page
        p.set_viewport_size({"width": 320, "height": 720})
        p.goto("http://stage.test/index.html?show_control=0")
        p.evaluate("""() => {
            recStartedAt = Date.now() - 65000;
            updateRecChip();
            flashMonitorNotice('已恢复直播');
        }""")
        for selector in ("#monitorClock", "#monitorLive", "#monitorRec", "#monitorNotice"):
            item = p.locator(".card-head " + selector)
            self.assertTrue(item.is_visible(), selector)
            box = item.bounding_box()
            self.assertGreaterEqual(box["x"], 0)
            self.assertLessEqual(box["x"] + box["width"], 320)
        self.assertEqual(p.locator("#monitorNotice").inner_text(), "已恢复直播")

    def test_rapid_native_escape_restores_document_and_browser_window(self):
        # Observe the genuine request's settlement, not just the local overlay:
        # after Escape it is possible to see both values false *before* Chrome enters.
        p = self.page
        p.add_init_script("""(() => {
            const request = Element.prototype.requestFullscreen;
            Element.prototype.requestFullscreen = function (...args) {
                const native = request.apply(this, args);
                window.nativeStageRequest = native.then(() => true, () => false);
                return native;
            };
        })();""")
        cdp = p.context.new_cdp_session(p)
        url = "http://stage.test/index.html?show_control=0"
        for width in (390, 1280, 390):
            with self.subTest(width=width):
                p.set_viewport_size({"width": width, "height": 850})
                p.goto(url)
                p.get_by_role("button", name="大屏模式", exact=True).click()
                p.keyboard.press("Escape")
                self.assertTrue(p.evaluate("() => window.nativeStageRequest"), "native entry was not exercised")
                self.wait_for_windowed_stage(cdp)
                p.set_viewport_size({"width": width + 1, "height": 850})
                self.assertEqual(p.evaluate("window.innerWidth"), width + 1)

    def test_old_enter_completion_does_not_close_a_new_projection(self):
        p = self.page
        # The first native request is real; hold only its notification back to
        # the application until the user has exited and entered a second time.
        p.add_init_script("""(() => {
            const request = Element.prototype.requestFullscreen;
            const gate = new Promise(done => { window.releaseFirstEnter = done; });
            let count = 0;
            Element.prototype.requestFullscreen = function (...args) {
                const native = request.apply(this, args);
                return (++count === 1) ? native.then(() => gate) : native;
            };
        })();""")
        p.goto("http://stage.test/index.html?show_control=0")
        btn = p.get_by_role("button", name="大屏模式", exact=True)
        btn.click()
        p.wait_for_function("!!document.fullscreenElement")
        p.keyboard.press("Escape")
        p.wait_for_function("!document.fullscreenElement && document.querySelector('#bigscreen').hidden")
        btn.click()
        p.wait_for_function("!!document.fullscreenElement")
        p.evaluate("releaseFirstEnter()")
        self.assertTrue(p.evaluate("!document.querySelector('#bigscreen').hidden && !!document.fullscreenElement"))
        # Exiting via the browser API (without the on-page exit control) must
        # still close the new projection and leave its normal toolbar available.
        p.evaluate("document.exitFullscreen()")
        p.wait_for_function("!document.fullscreenElement && document.querySelector('#bigscreen').hidden")
        self.assertTrue(btn.is_visible())

    def test_keyboard_activation_and_escape_work_without_native_fullscreen(self):
        p = self.page
        p.add_init_script("Element.prototype.requestFullscreen = () => Promise.reject(new Error('not available'));")
        p.goto("http://stage.test/index.html?show_control=0")
        btn = p.get_by_role("button", name="大屏模式", exact=True)
        for key in ("Enter", "Space"):
            with self.subTest(key=key):
                btn.focus()
                p.keyboard.press(key)
                self.assertTrue(p.locator("#bigscreen").is_visible())
                self.assertTrue(p.get_by_role("button", name="退出大屏 · Esc").is_visible())
                p.keyboard.press("Escape")
                self.assertTrue(p.locator("#bigscreen").is_hidden())


if __name__ == "__main__":
    unittest.main()
