"""Click host controls at phone and desktop widths; synthetic peer, all requests intercepted."""
import os
from pathlib import Path
import unittest
from urllib.parse import urlsplit

if __package__:
    from .test_host_video_path import HOST, PEER, sync_playwright
else:
    from test_host_video_path import HOST, PEER, sync_playwright


@unittest.skipUnless(sync_playwright, "requires Playwright")
class HostControls(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        exe = os.environ.get("KUNYU_TEST_CHROMIUM") or pw.chromium.executable_path
        if not Path(exe).is_file():
            raise unittest.SkipTest("requires Chromium")
        cls.browser = pw.chromium.launch(executable_path=exe)
        cls.addClassCleanup(cls.browser.close)

    def route(self, route):
        req = route.request
        path = urlsplit(req.url).path.removeprefix("/kunyu")
        if req.method == "POST":
            self.posts.append(path)
        if path == "/offer":
            return route.fulfill(json={"code": 0, "sdp": "", "sessionid": "fixture"})
        if path == "/api/host/devices":
            return route.fulfill(json={"code": 0, "server_capture": True,
                                       "data": [{"id": "demo", "name": "测试设备"}]})
        if path == "/api/host/start":
            mode = req.post_data_json["capture"]
            # host.runner: a playback-only meeting is running despite having no audio input.
            self.data.update(capture=mode, running=True, sessionid="fixture", mode=req.post_data_json["mode"],
                             brain={"state": "discussing", "current": 0, "agenda": []})
        if path == "/api/host/status" and self.outage:
            return route.fulfill(status=503, json={"code": 1})
        if path.startswith("/api/"):
            return route.fulfill(json={"code": 0, "data": self.data})
        file = (HOST.parent / path.lstrip("/")).resolve()
        if HOST.parent in file.parents and file.is_file():
            return route.fulfill(path=str(file))
        return route.fulfill(status=404, body="")

    def open_host(self, width, theme, path):
        self.posts, self.errors, self.outage = [], [], False
        self.data = dict(brain=None, running=False, last_minutes_path="last.md",
                         asr_backend="kuntai", tts_backend="omnitts")
        self.touch = width < 800
        self.page = p = self.browser.new_page(
            viewport={"width": width, "height": 850}, has_touch=self.touch, is_mobile=self.touch)
        self.addCleanup(p.close)
        p.set_default_timeout(4500)
        p.on("pageerror", lambda err: self.errors.append(str(err)))
        p.route("**/*", self.route)
        p.add_init_script(PEER + """
            window.captureCalls = 0;
            for (const method of ['getUserMedia', 'getDisplayMedia']) {
                navigator.mediaDevices[method] = async () => { captureCalls++; throw Error(method); };
            }
        """)
        p.goto("https://host.invalid" + path + "host.html?theme=" + theme)
        p.wait_for_function("booted && !statusUnavailable")
        return p

    def press(self, selector):
        target = self.page.locator(selector)
        target.tap() if self.touch else target.click()

    def test_host_header_and_agenda_targets(self):
        for width in (320, 390, 1366):
            for theme in ("light", "dark"):
                with self.subTest(width=width, theme=theme):
                    p = self.open_host(width, theme, "/kunyu/")
                    toolbar = p.locator(".kt-header-actions")
                    toggle = p.locator("#hostMoreToggle")
                    links = p.locator("#hostMoreActions a:visible")
                    self.assertEqual(toggle.is_visible(), self.touch)
                    if self.touch:
                        self.assertEqual(links.count(), 0)
                        self.press("#hostMoreToggle")
                        self.assertEqual(toggle.get_attribute("aria-expanded"), "true")
                    self.assertEqual(links.count(), 3)
                    self.assertEqual(p.locator("a[href*='baseline='], #baselinePanel, #guestTrack").count(), 0)
                    self.assertTrue(toolbar.evaluate("e => e.clientWidth >= e.scrollWidth"))
                    controls = toolbar.locator(":is(a, button):visible")
                    self.assertEqual(controls.count(), 7 if self.touch else 6)
                    self.assertTrue(controls.evaluate_all("""(nodes, min) => nodes.every(el => {
                        const r = el.getBoundingClientRect();
                        return r.left >= 0 && r.right <= innerWidth && r.width >= min && r.height >= min &&
                            el.contains(document.elementFromPoint(r.x + r.width/2, r.y + r.height/2));
                    })""", 44 if self.touch else 32))
                    if self.touch:
                        links.first.press("Escape")
                        self.assertEqual(links.count(), 0)
                        self.assertTrue(toggle.evaluate("e => e === document.activeElement"))
                    self.press("#kunyuThemeToggle")
                    self.assertEqual(p.locator("html").get_attribute("data-theme"),
                                     "dark" if theme == "light" else "light")
                    self.press("#kunyuThemeToggle")
                    self.assertEqual(p.locator("html").get_attribute("data-theme"), theme)
                    self.press(".kt-header-actions button[onclick='openKbManage()']")
                    self.press("#kbManageMask [aria-label='关闭会议资料']")
                    self.assertFalse(p.locator("#kbManageMask.is-open").count())

                    row = "#agendaList .kt-agenda-row:first-child "
                    self.assertTrue(p.locator(row + "button").evaluate_all(
                        "buttons => buttons.length === 4 && buttons.every(b => b.offsetWidth >= 44 && b.offsetHeight >= 44)"))
                    field = p.locator(row + ".kt-agenda-min input")
                    initial = int(field.input_value())
                    self.press(row + ".kt-agenda-step:last-child")
                    self.assertEqual(int(field.input_value()), initial + 1)
                    self.press(row + ".kt-agenda-step:first-child")
                    self.assertEqual(int(field.input_value()), initial)

                    grips = p.locator("#agendaList .kt-agenda-grip")
                    titles = p.locator("#agendaList .kt-agenda-title")
                    first = titles.first.input_value()
                    grips.first.evaluate("el => el.scrollIntoView({block: 'center', behavior: 'instant'})")
                    if self.touch:
                        cdp = p.context.new_cdp_session(p)
                        for event, grip in (("touchStart", grips.first), ("touchMove", grips.nth(1))):
                            rect = grip.bounding_box()
                            cdp.send("Input.dispatchTouchEvent", {"type": event, "touchPoints": [
                                {"x": rect["x"] + rect["width"]/2, "y": rect["y"] + rect["height"]/2}]})
                        cdp.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})
                        cdp.detach()
                    else:
                        grips.first.drag_to(grips.nth(1))
                    self.assertEqual(titles.nth(1).input_value(), first)
                    grips.nth(1).press("ArrowUp")
                    self.assertEqual(titles.first.input_value(), first)
                    self.assertTrue(p.evaluate("document.documentElement.scrollWidth <= innerWidth"))
                    self.assertEqual(p.evaluate("captureCalls"), 0)
                    self.assertEqual(self.posts, [])
                    self.assertEqual(self.errors, [])
                    p.close()

    def test_baseline_is_opt_in_and_returns_to_a_clean_host(self):
        p = self.open_host(390, "dark", "/")
        host = "https://host.invalid/host.html"

        def assert_ordinary():
            p.wait_for_function("booted && !statusUnavailable")
            self.assertEqual(p.locator("[id^=baseline], #guestTrack, a[href*='baseline=']").count(), 0)
            self.assertFalse(p.evaluate("!!window.hostBaseline"))
            self.assertFalse(p.evaluate("performance.getEntriesByType('resource').some(r => r.name.includes('/baseline/'))"))
            self.assertTrue(p.locator("#btnConnect").is_visible())
            self.assertTrue(p.locator("#btnStage").is_visible())

        assert_ordinary()
        p.reload()
        assert_ordinary()
        # An existing synthetic meeting keeps the test player in its read-only state.
        self.data.update(running=True, brain={"state": "discussing", "agenda": []})
        p.route("**/baseline/meeting.json", lambda r: r.fulfill(json={"segments": []}))
        p.route("**/baseline/local/result.json", lambda r: r.fulfill(status=404, body=""))
        p.goto(host + "?baseline=1")
        p.locator("#baselinePanel").wait_for()
        p.wait_for_function("document.getElementById('baselineState').textContent.includes('已有会议')")
        self.assertEqual(p.locator("#baselineChecks li").count(), 1)
        self.data.update(running=False, brain=None)
        self.press("#baselineExit")
        p.wait_for_url(host)
        assert_ordinary()
        self.assertEqual(p.evaluate("captureCalls"), 0)
        self.assertEqual(self.posts, [])
        self.assertEqual(self.errors, [])

    def test_actions_are_explicit_and_use_the_existing_frame_gate(self):
        for width, theme, path in [(390, "dark", "/kunyu/"), (1366, "light", "/")]:
            with self.subTest(width=width):
                p = self.open_host(width, theme, path)
                self.assertEqual(p.locator("#soundSummary").inner_text(), "收音：未开启")
                self.assertEqual(p.locator("#runStatus").inner_text(), "会议未开始")
                self.assertIn("上一场", p.locator("#btnMinutes").inner_text())
                self.assertEqual(p.locator(".kt-col-main .kt-btn-primary:visible").count(), 1)
                for selector in ("#btnStart", "#btnStartTop", "#btnDisconnect", "#manualText",
                                 "#btnPrepareStart", "#btnPlaybackOnly", "#startsIn5", "#voiceBackend"):
                    self.assertFalse(p.locator(selector).is_visible(), selector)
                self.press("#hostVoiceDetails summary")
                self.assertIn("语音识别", p.locator("#voiceBackend").inner_text())
                self.press("#soundToggle")
                self.assertTrue(p.locator("#soundSettings").is_visible())
                self.press("#soundToggle")
                self.press("#hostManual summary")
                p.locator("#manualText").fill("请在两分钟内结束")
                self.press("#hostManual summary")
                self.press("#hostStartOptions summary")
                self.assertTrue(p.locator("#btnPlaybackOnly").is_disabled())
                self.assertTrue(p.locator("#btnPrepareStart").is_enabled())
                for minutes in (5, 10, 15):
                    self.press("#startsIn" + str(minutes))
                    self.assertIn("自动开场", p.locator("#prepareScheduleValue").inner_text())
                self.press("#startsAtNone")
                self.assertEqual(p.locator("#prepareScheduleValue").text_content(), "")
                self.assertEqual(self.posts, [])
                self.assertTrue(p.evaluate("document.documentElement.scrollWidth <= innerWidth"))
                self.outage = True
                p.evaluate("refreshStatus()")
                self.assertTrue(p.locator("#btnPrepareStart").is_disabled())
                self.assertEqual(p.locator("#asrText").inner_text(), "状态待确认")
                self.outage = False
                p.evaluate("refreshStatus()")
                self.press("#hostStartOptions summary")
                self.press("#btnConnect")
                p.wait_for_function("videoTrackSeen && sessionid && !connecting")
                self.assertTrue(p.locator("#btnStart").is_hidden())
                # The peer has no video. Supply a local canvas frame, not a new session or a fake DOM status.
                p.evaluate("""() => {
                    const canvas = document.createElement('canvas');
                    canvas.width = 320; canvas.height = 180;
                    const ctx = canvas.getContext('2d');
                    const player = document.getElementById('video');
                    player.srcObject.addTrack(canvas.captureStream(12).getVideoTracks()[0]);
                    player.play().catch(() => {});
                    ctx.fillStyle = '#654'; ctx.fillRect(0, 0, 320, 180);
                }""")
                p.wait_for_function("stagePhase === 'live' && !pictureUnavailable()")
                self.assertEqual(self.posts, ["/offer"])
                self.assertEqual(p.locator(".kt-col-main .kt-btn-primary:visible").count(), 1)
                self.assertIn("开始听会", p.locator("#btnStart").inner_text())
                if self.touch:
                    self.press("#hostStartOptions summary")
                    self.press("#btnPlaybackOnly")
                    p.get_by_role("button", name="知道了").tap()
                else:
                    self.press("#btnStart")
                p.wait_for_function("liveMeeting && !starting && lastStatusData.brain")
                self.assertEqual(self.posts, ["/offer", "/api/host/start"])
                self.assertEqual(self.data["capture"], "none" if self.touch else "server")
                self.assertNotIn("中断", p.locator("#hostStatus").inner_text())
                if self.touch:
                    self.assertEqual(p.locator("#asrText").inner_text(), "仅播放")
                    self.assertNotIn("正在听会", p.locator("#hostStatus").inner_text())
                    self.assertIn("不收音", p.locator("#soundSummary").inner_text())
                    self.assertFalse(p.locator("#btnStart").is_visible())
                self.assertTrue(p.locator("#hostStartOptions").is_hidden())
                self.assertTrue(p.locator("#btnInterrupt").is_visible())
                self.press("#btnStop")
                self.press("#stopConfirmCancel")
                self.assertTrue(p.locator("#btnStop").is_enabled())
                self.press("#hostManual summary")
                self.assertEqual(p.locator("#manualText").input_value(), "请在两分钟内结束")
                self.press("#hostManual button")
                p.wait_for_function("!document.getElementById('manualText').value")
                self.assertEqual(self.posts, ["/offer", "/api/host/start", "/api/host/speak"])
                self.assertEqual(p.evaluate("captureCalls"), 0)
                self.assertEqual(self.errors, [])
