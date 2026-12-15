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
    def test_stage_actions_are_named_icon_buttons(self):
        buttons = _Buttons()
        buttons.feed((WEB / "index.html").read_text(encoding="utf-8"))
        actions = [b for b in buttons.buttons if b[0].get("id") in
                   {"btnStart", "btnStop", "btnRecToggle", "btnCaptions", "btnCaptionSettings"}]
        self.assertEqual(len(actions), 5)
        for attrs, children, words in actions:
            with self.subTest(button=attrs.get("id")):
                self.assertTrue(attrs.get("aria-label"), "每个图标按钮都要有可访问名称")
                self.assertEqual(attrs.get("title"), attrs.get("aria-label"))
                self.assertTrue(any(tag == "svg" and a.get("aria-hidden") == "true" for tag, a in children))
        start = [b for b in actions if b[0].get("id") == "btnStart"][0]
        self.assertIn("开始连接", "".join(start[2]))  # 待机时按钮带可见文字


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

    def test_transcript_touch_targets_copy_export_and_cancel_clear(self):
        p = self.page
        p.add_init_script("""Object.defineProperty(navigator, 'clipboard', {
            value: {writeText: async text => {window.clipboardText = text;}}
        });""")
        for width in (320, 390, 1366):
            for theme in ("light", "dark"):
                with self.subTest(width=width, theme=theme):
                    p.set_viewport_size({"width": width, "height": 844})
                    url = "https://stage.test/index.html?theme=" + theme
                    p.goto(url)
                    p.evaluate("""updateStatus(true); setVideoEmpty('');
                        recordCaption('验证触控', '鲲语');""")
                    p.locator("#btnCaptions").click()
                    actions = p.locator("#captionDrawer .cd-foot-actions button")
                    self.assertTrue(actions.evaluate_all("""buttons => buttons.length === 3 && buttons.every(b => {
                        const r = b.getBoundingClientRect();
                        return r.width >= 44 && r.height >= 44 && r.left >= 0 &&
                            r.right <= innerWidth && r.bottom <= innerHeight;
                    })"""))
                    actions.nth(0).click()
                    self.assertIn("鲲语：验证触控", p.evaluate("clipboardText"))
                    with p.expect_download() as export:
                        actions.nth(1).click()
                    self.assertIn("鲲语：验证触控", export.value.path().read_text(encoding="utf-8"))
                    actions.nth(2).click()
                    p.get_by_role("button", name="取消", exact=True).click()
                    self.assertIn("验证触控", p.locator("#captionDrawer").inner_text())

    def test_brand_opens_fullscreen_from_standby(self):
        p = self.page
        p.goto("http://stage.test/index.html")
        p.get_by_role("button", name="进入大屏模式").click()
        p.wait_for_function("document.fullscreenElement === document.documentElement && !document.querySelector('#bigscreen').hidden")
        p.keyboard.press("Escape")
        p.wait_for_function("!document.fullscreenElement && document.querySelector('#bigscreen').hidden")

    def test_standby_cover_and_live_toolbar_do_not_compete(self):
        p = self.page
        for width, height in ((390, 844), (1440, 900)):
            with self.subTest(width=width):
                p.set_viewport_size({"width": width, "height": height})
                p.goto("http://stage.test/index.html?show_control=0")
                start = p.get_by_role("button", name="开始连接", exact=True)
                start.focus()
                self.assertTrue(start.evaluate("b => b.matches(':focus-visible')"))
                box = start.bounding_box()
                art = p.locator(".cover-slide.is-active")
                art_box = art.bounding_box()
                frame = p.locator("#videoFrame").bounding_box()
                self.assertGreaterEqual(box["height"], 44)
                # #383：待机封面铺满画面上沿（cover），不再是 contain 的纯色留白。
                self.assertEqual(art.evaluate("el => getComputedStyle(el).backgroundSize"), "cover")
                self.assertGreaterEqual(box["y"], art_box["y"] + art_box["height"])
                self.assertLess(box["y"] + box["height"], frame["y"] + frame["height"])
                self.assertTrue(p.locator(".player-actions").is_hidden())
                size = p.evaluate("""async () => {
                    const img = new Image();
                    img.src = 'assets/templates/t16-stage-cover.webp';
                    await img.decode();
                    return [img.naturalWidth, img.naturalHeight];
                }""")
                self.assertEqual(size, [1920, 1080])
                p.evaluate("updateStatus(true); setVideoEmpty('');")
                self.assertTrue(start.is_hidden())
                self.assertTrue(p.locator("#btnStop").is_visible())
                p.locator("#btnCaptionSettings").focus()
                self.assertIn("显示设置", p.locator("#btnCaptionSettings").evaluate(
                    "b => getComputedStyle(b, '::after').content"))
                p.evaluate("""const r = document.querySelector('#btnRecToggle');
                    r.hidden = false; r.classList.add('is-rec');""")
                self.assertTrue(p.locator(".record-stop-mark").is_visible())

    def test_bigscreen_standby_follows_theme(self):
        p = self.page
        p.goto("http://stage.test/index.html?show_control=0")
        for theme, stage, empty in (("light", "rgb(255, 255, 255)", "rgb(244, 244, 245)"),
                                    ("dark", "rgb(8, 8, 10)", "rgb(5, 5, 6)")):
            with self.subTest(theme=theme):
                p.evaluate("theme => { document.documentElement.dataset.theme = theme; }", theme)
                p.evaluate("void enterBigScreen()")
                p.wait_for_function("document.fullscreenElement === document.documentElement")
                try:
                    self.assertTrue(p.locator("#bigscreenEmpty").is_visible())
                    for selector, expected in (("#bigscreen", stage), ("#bigscreenEmpty", empty),
                                               (".show-blackout", "rgb(0, 0, 0)")):
                        self.assertEqual(p.locator(selector).evaluate("el => getComputedStyle(el).backgroundColor"), expected)
                finally:
                    p.locator(".bigscreen-meta .bigscreen-exit").click()  # 退出大屏按钮（.bigscreen-exit 也被恢复提示共用）
                    p.wait_for_function("!document.fullscreenElement")

    def test_stage_brand_uses_original_red_in_both_themes(self):
        p = self.page
        p.set_viewport_size({"width": 320, "height": 720})
        p.goto("http://stage.test/index.html?show_control=0")
        brand = p.locator(".site-header .brand")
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
        logo = p.locator(".site-header .brand img:visible")
        for label, asset in (("切换到浅色模式", "kutai-logo.png"),
                             ("切换到深色模式", "kutai-logo-white.png")):
            with self.subTest(label=label):
                p.get_by_role("button", name=label, exact=True).click()
                self.assertEqual(logo.get_attribute("src"), "/assets/" + asset)
                p.reload()
                self.assertEqual(logo.get_attribute("src"), "/assets/" + asset)
                logo.evaluate("img => img.decode()")

    def test_standby_shows_carousel_and_one_primary_action(self):
        p = self.page
        for width in (320, 390, 1280, 1920):
            with self.subTest(width=width):
                p.set_viewport_size({"width": width, "height": 900})
                p.goto("http://stage.test/index.html?show_control=0")
                start = p.get_by_role("button", name="开始连接", exact=True)
                picture = p.locator("#videoFrame").bounding_box()
                self.assertEqual(p.locator(".video-empty .cover-slide").count(), 3)
                self.assertEqual(p.locator("#coverDots .cover-dot").count(), 3)
                # 待机时不显示底栏，状态徽标仍在 DOM 里待命
                self.assertEqual(p.locator("#monitorLiveText").text_content().strip(), "未连接")
                self.assertTrue(p.locator("#btnRecToggle").is_hidden())
                self.assertTrue(p.locator("#btnDownload").is_hidden())
                self.assertTrue(p.locator("#sessionIdDisplay").is_hidden())
                self.assertNotIn("声音已开启", p.locator("body").inner_text())
                box = start.bounding_box()
                self.assertGreaterEqual(box["height"], 44)
                self.assertGreaterEqual(box["x"], 0)
                self.assertLessEqual(box["x"] + box["width"], width)
                self.assertLessEqual(box["y"] + box["height"], picture["y"] + picture["height"])
                self.assertLessEqual(p.evaluate("document.documentElement.scrollWidth"), width)

    def test_standby_margins_follow_theme_and_single_cover_has_no_dots(self):
        p = self.page
        p.goto("http://stage.test/index.html?show_control=0")
        colors = []
        for theme in ("light", "dark"):
            p.evaluate("theme => document.documentElement.dataset.theme = theme", theme)
            colors.append(p.locator("#videoEmpty").evaluate("e => getComputedStyle(e).backgroundColor"))
            for selector in (".cover-controls", ".cover-slide.is-active"):
                self.assertEqual(p.locator(selector).evaluate("e => getComputedStyle(e).backgroundColor"), colors[-1])
            # 封面盒 / 控件条与页面同色；只有图本身用 cover 铺满，不再出现 contain 的纯色带。
            art = p.locator(".cover-slide.is-active")
            self.assertEqual(art.evaluate("e => getComputedStyle(e).backgroundSize"), "cover")
            self.assertIn("0%", art.evaluate("e => getComputedStyle(e).backgroundPosition"))
        self.assertNotEqual(colors[0], colors[1])
        p.evaluate("stageCoverRender([{url:'assets/templates/stage-covers/cover-1.webp'}])")
        self.assertTrue(p.locator("#coverDots").is_hidden())
        self.assertTrue(p.locator("#btnStart").is_visible())

    def test_first_step_is_contextual_not_a_tour_or_a_program_caption(self):
        p = self.page
        cdp = p.context.new_cdp_session(p)
        for width in (390, 1280):
            with self.subTest(width=width):
                p.set_viewport_size({"width": width, "height": 850})
                p.goto("http://stage.test/index.html?show_control=0")
                start = p.get_by_role("button", name="开始连接", exact=True)
                tip = p.locator("#stageFirstStep")
                self.assertEqual(p.locator("section.stage-layout").get_attribute("aria-label"), "鲲语 · 舞台监看")
                self.assertTrue(tip.is_hidden())
                self.assertIsNone(start.get_attribute("aria-describedby"))
                self.assertTrue(start.is_visible())
                self.assertEqual(p.locator("#videoEmptyText").inner_text(), "")
                p.evaluate("beginOpening(); setVideoEmpty('正在连接数字人…');")
                self.assertTrue(tip.is_hidden())
                p.evaluate("updateStatus(true); markStageLive(); showAudioHint();")
                self.assertTrue(tip.is_hidden())
                self.assertTrue(p.get_by_role("button", name="开启声音", exact=True).is_visible())
                p.evaluate("void enterBigScreen()")
                p.wait_for_function("document.fullscreenElement === document.documentElement && !document.querySelector('#bigscreen').hidden")
                self.assertNotIn("连接后确认", p.locator("#bigscreen").inner_text())
                self.assertTrue(p.get_by_role("button", name="退出大屏 · Esc").is_visible())
                p.keyboard.press("Escape")
                self.wait_for_windowed_stage(cdp)
                p.evaluate("stop()")
                # 断开后回到待机封面：标题与「开始连接」重新出现，且不重复写说明
                self.assertTrue(tip.is_hidden())
                self.assertTrue(start.is_visible())
                self.assertEqual(p.locator("#videoEmptyText").inner_text(), "")

    def test_mute_broadcasts_preserve_browser_audio_recovery(self):
        p = self.page
        for mode in ("1", "0"):
            with self.subTest(mode=mode):
                p.goto("http://stage.test/index.html?show_control=" + mode)
                p.wait_for_function("window.controlSocket && typeof controlSocket.onmessage === 'function'")
                p.evaluate("updateStatus(true); showAudioHint()")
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


    def test_zero_native_volume_recovers_only_with_explicit_stage_click(self):
        p = self.page
        p.goto("http://stage.test/index.html?show_control=0")
        p.evaluate("""() => {
            updateStatus(true); setVideoEmpty('');
            const v = document.querySelector('#video'), a = document.querySelector('#audio');
            v.muted = false; v.volume = .35;
            const ctx = new AudioContext(), osc = ctx.createOscillator();
            const dest = ctx.createMediaStreamDestination();
            osc.connect(dest); osc.start(); a.srcObject = dest.stream;
            window.stageFixture = {ctx, osc, dest};
        }""")
        p.wait_for_function("document.querySelector('#audio').volume === .35")
        p.evaluate("document.querySelector('#video').volume = 0")
        p.wait_for_function("document.querySelector('#audio').volume === 0")
        p.evaluate("hideAudioHint(); applyViewerAudio();")
        listen = p.locator("#btnAudio")
        self.assertTrue(listen.is_visible(), "silent, authorized stage must offer local recovery")
        # A legacy remote request and routine state pushes may not lift a local zero.
        p.evaluate("enableAudio(); applyViewerAudio();")
        self.assertEqual(p.evaluate("audio.volume"), 0)
        listen.click()
        p.wait_for_function("audio.volume === .35 && video.volume === .35 && !audio.muted")
        self.assertTrue(p.locator("#btnAudio").is_hidden())
        self.assertEqual(p.evaluate("audio.srcObject === stageFixture.dest.stream"), True)

    def test_zero_volume_recovery_respects_program_mute_and_native_pause(self):
        p = self.page
        p.goto("http://stage.test/index.html?show_control=0")
        p.evaluate("""() => {
            updateStatus(true); setVideoEmpty('');
            const v = document.querySelector('#video'), a = document.querySelector('#audio');
            a.srcObject = new MediaStream(); v.volume = 0;
        }""")
        p.wait_for_function("audio.volume === 0")
        p.evaluate("applyViewerAudio(true); renderAudioPrompt(true)")
        self.assertTrue(p.locator("#btnAudio").is_disabled())
        p.evaluate("enableAudio(true)")
        self.assertEqual(p.evaluate("audio.volume"), 0)
        p.evaluate("applyViewerAudio(false); _previewHeld=true; enableAudio(true)")
        self.assertEqual(p.evaluate("audio.volume"), 0)

    def test_status_chips_fit_the_narrow_stage_bar(self):
        p = self.page
        p.set_viewport_size({"width": 320, "height": 720})
        p.goto("http://stage.test/index.html?show_control=0")
        p.evaluate("""() => {
            updateStatus(true);
            setVideoEmpty('');
            recStartedAt = Date.now() - 65000;
            updateRecChip();
            flashMonitorNotice('已恢复直播');
        }""")
        for selector in ("#monitorLive", "#monitorRec", "#monitorNotice"):
            item = p.locator(".stage-actions " + selector)
            self.assertTrue(item.is_visible(), selector)
            box = item.bounding_box()
            self.assertGreaterEqual(box["x"], 0)
            self.assertLessEqual(box["x"] + box["width"], 320)
        self.assertEqual(p.locator("#monitorNotice").inner_text(), "已恢复直播")
        self.assertLessEqual(p.evaluate("document.documentElement.scrollWidth"), 320)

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
                p.evaluate("void enterBigScreen()")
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
        p.evaluate("void enterBigScreen()")
        p.wait_for_function("!!document.fullscreenElement")
        p.keyboard.press("Escape")
        p.wait_for_function("!document.fullscreenElement && document.querySelector('#bigscreen').hidden")
        p.evaluate("void enterBigScreen()")
        p.wait_for_function("!!document.fullscreenElement")
        p.evaluate("releaseFirstEnter()")
        self.assertTrue(p.evaluate("!document.querySelector('#bigscreen').hidden && !!document.fullscreenElement"))
        # Exiting via the browser API (without the on-page exit control) must
        # still close the new projection and leave its normal toolbar available.
        p.evaluate("document.exitFullscreen()")
        p.wait_for_function("!document.fullscreenElement && document.querySelector('#bigscreen').hidden")
        self.assertTrue(p.locator("#btnStart").is_visible())

    def test_escape_closes_projection_when_native_fullscreen_is_unavailable(self):
        p = self.page
        p.add_init_script("Element.prototype.requestFullscreen = () => Promise.reject(new Error('not available'));")
        p.goto("http://stage.test/index.html?show_control=0")
        p.evaluate("void enterBigScreen()")
        self.assertTrue(p.locator("#bigscreen").is_visible())
        self.assertTrue(p.get_by_role("button", name="退出大屏 · Esc").is_visible())
        p.keyboard.press("Escape")
        self.assertTrue(p.locator("#bigscreen").is_hidden())

if __name__ == "__main__":
    unittest.main()
