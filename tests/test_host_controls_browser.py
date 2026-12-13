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

    def test_actions_are_explicit_and_use_the_existing_frame_gate(self):
        for width, theme, path in [(390, "dark", "/kunyu/"), (1366, "light", "/")]:
            with self.subTest(width=width):
                p = self.open_host(width, theme, path)
                self.assertEqual(p.locator("#soundSummary").inner_text(), "收音：未开始")
                self.assertEqual(p.locator("#runStatus").inner_text(), "本场尚未开始")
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
