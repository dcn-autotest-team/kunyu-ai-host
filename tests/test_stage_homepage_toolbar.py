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
    def test_fullscreen_is_one_named_native_button_with_visible_label(self):
        buttons = _Buttons()
        buttons.feed((WEB / "index.html").read_text(encoding="utf-8"))
        matches = [b for b in buttons.buttons if b[0].get("onclick") == "enterBigScreen()"]
        self.assertEqual(len(matches), 1)
        attrs, children, words = matches[0]
        self.assertEqual(attrs.get("aria-label"), "大屏模式")
        self.assertEqual(attrs.get("type"), "button")
        self.assertEqual("".join(words).strip(), "大屏")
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
        self.page.add_init_script("""window.WebSocket=class extends EventTarget {
            constructor() { super(); window.controlSocket = this; }
            close() {} send() {}
        };""")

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

    def test_stage_brand_uses_original_red_in_both_themes(self):
        p = self.page
        p.set_viewport_size({"width": 320, "height": 720})
        p.goto("http://stage.test/index.html?show_control=0")
        brand = p.get_by_role("link", name="神州鲲泰", exact=True)
        for theme, asset in (("dark", "kutai-logo-white.png"), ("light", "kutai-logo.png")):
            with self.subTest(theme=theme):
                p.evaluate("theme => { document.documentElement.dataset.theme = theme; }", theme)
                visible = brand.locator("img:visible")
                self.assertEqual(visible.count(), 1)
                self.assertEqual(visible.get_attribute("src"), "/assets/" + asset)
                visible.evaluate("img => img.decode()")
                self.assertEqual(visible.evaluate("img => getComputedStyle(img).filter"), "none")
                self.assertLessEqual(p.evaluate("document.documentElement.scrollWidth"), 320)

    def test_brand_follows_theme_button_and_persists_on_reload(self):
        p = self.page
        p.set_viewport_size({"width": 320, "height": 720})
        p.goto("http://stage.test/index.html?show_control=0")
        logo = p.get_by_role("link", name="神州鲲泰", exact=True).locator("img:visible")
        for label, asset in (("切换到浅色模式", "kutai-logo.png"),
                             ("切换到深色模式", "kutai-logo-white.png")):
            with self.subTest(label=label):
                p.get_by_role("button", name=label, exact=True).click()
                self.assertEqual(logo.get_attribute("src"), "/assets/" + asset)
                p.reload()
                self.assertEqual(logo.get_attribute("src"), "/assets/" + asset)
                logo.evaluate("img => img.decode()")

    def test_standby_actions_fit_above_picture_and_keep_keyboard_order(self):
        p = self.page
        for width in (320, 390, 1280, 1920):
            with self.subTest(width=width):
                p.set_viewport_size({"width": width, "height": 900})
                p.goto("http://stage.test/index.html?show_control=0")
                full = p.get_by_role("button", name="大屏模式", exact=True)
                start = p.get_by_role("button", name="开始连接", exact=True)
                picture = p.locator("#videoFrame").bounding_box()
                self.assertTrue(p.locator("#monitorLive").is_visible())
                self.assertTrue(p.locator("#btnRecToggle").is_hidden())
                self.assertTrue(p.locator("#btnDownload").is_hidden())
                self.assertTrue(p.locator("#sessionIdDisplay").is_hidden())
                self.assertNotIn("声音已开启", p.locator("body").inner_text())
                for button in (start, full):
                    box = button.bounding_box()
                    self.assertGreaterEqual(min(box["height"], box["width"]), 44)
                    self.assertGreaterEqual(box["x"], 0)
                    self.assertLessEqual(box["x"] + box["width"], width)
                    self.assertLessEqual(box["y"] + box["height"], picture["y"] + 1)
                self.assertLessEqual(p.evaluate("document.documentElement.scrollWidth"), width)
                before = full.bounding_box()
                full.hover()
                self.assertEqual(before, full.bounding_box())
                p.locator("#btnCaptionSettings").focus()
                p.keyboard.press("Tab")
                self.assertTrue(full.evaluate("b => b === document.activeElement"))
                self.assertEqual(before, full.bounding_box())

    def test_first_step_is_contextual_not_a_tour_or_a_program_caption(self):
        p = self.page
        cdp = p.context.new_cdp_session(p)
        for width in (390, 1280):
            with self.subTest(width=width):
                p.set_viewport_size({"width": width, "height": 850})
                p.goto("http://stage.test/index.html?show_control=0")
                start = p.get_by_role("button", name="开始连接", exact=True)
                tip = p.locator("#stageFirstStep")
                self.assertTrue(p.get_by_role("heading", name="鲲语 · 舞台监看", level=1).is_visible())
                self.assertTrue(tip.is_visible())
                self.assertEqual(start.get_attribute("aria-describedby"), "stageFirstStep")
                self.assertTrue(p.locator("#videoEmpty #stageFirstStep").is_visible())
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

    def test_mute_broadcasts_preserve_browser_audio_recovery(self):
        p = self.page
        for mode in ("1", "0"):
            with self.subTest(mode=mode):
                p.goto("http://stage.test/index.html?show_control=" + mode)
                p.wait_for_function("window.controlSocket && typeof controlSocket.onmessage === 'function'")
                p.evaluate("showAudioHint()")
                for revision, muted in enumerate((True, False), 1):
                    msg = ({"type": "state", "data": {"revision": revision, "program": {"scene": "avatar_live"},
                                                     "audio": {"muted": muted}}}
                           if mode == "1" else {"type": "command", "id": str(revision),
                                                "action": "audio_mute_set", "args": {"muted": muted}})
                    p.evaluate("msg => controlSocket.onmessage({data: JSON.stringify(msg)})", msg)
                    self.assertEqual("节目已静音" in p.locator("#stageMuteHint").inner_text(), muted)
                    self.assertIn("开启声音", p.locator("#audioHint").inner_text())
                    listen = p.get_by_role("button", name="开启声音", exact=True)
                    self.assertTrue(listen.is_visible())
                    self.assertEqual(listen.is_disabled(), muted)
                    if muted:
                        p.evaluate("enableAudio(); applyViewerAudio()")
                        self.assertTrue(p.locator("#audio").evaluate("a => a.muted"))
                p.evaluate("hideAudioHint()")
                self.assertTrue(p.locator("#audioHint").is_hidden())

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
