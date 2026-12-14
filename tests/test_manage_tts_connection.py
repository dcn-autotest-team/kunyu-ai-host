"""管理台真实 Chromium 操作，所有请求由本地夹具响应，不依赖 TTS 服务。"""
import io
import json
import mimetypes
import os
import re
import unittest
import wave
from pathlib import Path
from urllib.parse import unquote, urlsplit


WEB = Path(__file__).resolve().parents[1] / "web"


def preview_wav():
    sample = io.BytesIO()
    with wave.open(sample, "wb") as audio:
        audio.setparams((1, 2, 16000, 0, "NONE", ""))
        audio.writeframes(b"\x10\x00\xef\xff" * 1600)
    return sample.getvalue()


class ManageStaticTest(unittest.TestCase):
    def test_no_private_address_literals(self):
        html = (WEB / "manage.html").read_text(encoding="utf-8")
        private = r"\b(?:10\.\d+|192\.168|172\.(?:1[6-9]|2\d|3[01]))\.\d+\.\d+\b"
        self.assertFalse(re.search(private, html), "Do not embed a deployment address in the page.")


class ManageTtsConnectionTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:
            raise unittest.SkipTest("playwright not installed") from exc
        cls.pw = sync_playwright().start()
        cls.addClassCleanup(cls.pw.stop)
        cls.browser = cls.pw.chromium.launch(executable_path=os.getenv("KUNYU_CHROMIUM"))
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.context = self.browser.new_context(service_workers="block")
        self.addCleanup(self.context.close)
        self.page = self.context.new_page()
        self.set_payload({"voices": ["voice_before"]})
        self.probes = 0
        self.held = []
        self.hold_next = False
        self.page.route("**/*", self.respond)
        self.page.route_web_socket("**/*", lambda ws: ws.close())
        # Let both the first tab visit and the initial delayed refresh settle
        # before exercising genuine operator clicks. No arbitrary sleeps.
        with self.page.expect_response(
                lambda res: res.url.endswith("/v1/audio/voices") and self.probes >= 2):
            self.page.goto("https://kunyu.test/manage.html?tts=/proxy#tts")
        self.page.wait_for_function("serverStatusText.textContent === '已连接'")

    def set_payload(self, payload, status=200):
        self.reply = dict(status=status, content_type="application/json", body=json.dumps(payload))

    def respond(self, route):
        url = urlsplit(route.request.url)
        if url.hostname == "kunyu.test":
            if url.path.endswith("/v1/audio/voices"):
                self.probes += 1
                if self.hold_next:
                    self.hold_next = False
                    self.held.append(route)
                    return
                return route.fulfill(**self.reply)
            path = (WEB / unquote(url.path.lstrip("/"))).resolve()
            if path.is_relative_to(WEB) and path.is_file():
                return route.fulfill(body=path.read_bytes(), content_type=(
                    mimetypes.guess_type(str(path))[0] or "application/octet-stream"))
        return route.fulfill(status=503, json={"error": "offline fixture"})

    def click_probe(self, selector):
        with self.page.expect_response(lambda res: res.url.endswith("/v1/audio/voices")):
            self.page.locator(selector).click()
        self.page.locator("#spinnerOverlay.show").wait_for(state="hidden")

    def badge(self):
        return self.page.locator("#serverStatusText").inner_text()

    def test_engine_address_follows_config_then_site(self):
        page = self.page
        page.get_by_role("button", name="连接设置").click()
        field = page.locator("#serverUrl")
        self.assertIn("请输入", field.get_attribute("placeholder"))
        page.evaluate("""() => {
            localStorage.setItem('tts_config', JSON.stringify({serverUrl:'/saved'}));
            const add = (name, content) => {
                const meta = document.createElement('meta');
                meta.name = name; meta.content = content; document.head.append(meta);
            };
            add('kunyu-tts-base', '/kunyu/_tts');
            add('kunyu-base-path', '/kunyu');
            loadConfig();
        }""")
        self.assertEqual(field.input_value(), "/proxy")
        self.assertEqual(page.evaluate("captureServerOrigin()"), "https://kunyu.test/kunyu")
        page.evaluate("history.replaceState(null, '', '/manage.html#tts'); loadConfig()")
        self.assertEqual(field.input_value(), "/kunyu/_tts")
        page.evaluate("""document.querySelector('meta[name="kunyu-tts-base"]').remove(); loadConfig()""")
        self.assertEqual(field.input_value(), "/saved")
        page.evaluate("localStorage.removeItem('tts_config'); serverUrl.value = ''; loadConfig()")
        self.assertEqual(field.input_value(), "http://kunyu.test:8002")
        field.fill("/manual")
        self.click_probe("#btnCheckServer")
        self.assertEqual(self.badge(), "已连接")
        self.assertEqual(field.input_value(), "/manual")

    def test_no_host_requires_manual_entry_and_no_capture_download(self):
        # Run the actual page functions in a document without a hostname.
        page = self.page
        functions = page.evaluate("[loadConfig, captureServerOrigin, downloadCaptureOneClick].map(String)")
        page.goto("about:blank")
        page.set_content('<input id="serverUrl"><output id="notice"></output>')
        page.add_script_tag(content="\n".join(functions))
        page.evaluate("""() => {
            window.KunyuDialog = {notice: msg => document.querySelector('output').textContent = msg};
            loadConfig();
        }""")
        self.assertFalse(page.locator("#serverUrl").input_value())
        self.assertFalse(page.evaluate("captureServerOrigin()"))
        page.evaluate("downloadCaptureOneClick()")
        self.assertIn("管理台网站", page.locator("output").inner_text())

    def test_connection_rejects_html_and_wrong_schema_but_accepts_empty_lists(self):
        page = self.page
        page.get_by_role("button", name="连接设置").click()
        self.reply = dict(status=200, content_type="text/html", body="<html>sign in</html>")
        self.click_probe("#btnCheckServer")
        self.assertEqual(self.badge(), "未连接")
        self.assertNotIn("连接成功", page.locator("#toastContainer").inner_text())
        for invalid in ({}, [], {"data": []}, {"voices": {}}, {"voices": [None]},
                        {"uploaded_voices": [None]}, {"voices": [], "error": "拒绝访问"}):
            with self.subTest(invalid=invalid):
                self.set_payload(invalid)
                self.assertFalse(page.evaluate("refreshVoices({silent:true})"))
                self.assertEqual(self.badge(), "未连接")
        for valid, expected in (({"voices": [], "uploaded_voices": []}, 0),
                                ({"voices": []}, 0),
                                ({"uploaded_voices": [{"name": "clip_only"}]}, 1)):
            with self.subTest(valid=valid):
                self.set_payload(valid)
                self.click_probe("#btnCheckServer")
                self.assertEqual(self.badge(), "已连接")
                self.assertEqual(page.locator("#voiceCount").inner_text(), f"{expected} 个音色")

    def test_refresh_marks_previous_data_and_recovers_on_a_new_valid_catalogue(self):
        page = self.page
        self.set_payload({"error": {"message": "fixture unavailable"}}, 503)
        self.click_probe('[title="刷新音色库"]')
        self.assertEqual(self.badge(), "未连接")
        self.assertTrue(page.locator("#voiceCatalogueStale").is_visible())
        self.assertEqual(page.locator(".voice-row").first.get_attribute("data-name"), "voice_before")
        self.assertIn("fixture unavailable", page.locator("#toastContainer").inner_text())
        self.set_payload({"voices": ["voice_after"], "uploaded_voices": []})
        self.click_probe('[title="刷新音色库"]')
        self.assertEqual(self.badge(), "已连接")
        self.assertFalse(page.locator("#voiceCatalogueStale").is_visible())
        self.assertEqual(page.locator(".voice-row").first.get_attribute("data-name"), "voice_after")

    def test_late_silent_failure_cannot_undo_newer_success(self):
        self.hold_next = True
        with self.page.expect_request(lambda req: req.url.endswith("/v1/audio/voices")):
            self.page.evaluate("() => { window.oldProbe = refreshVoices({silent:true}); }")
        self.set_payload({"uploaded_voices": [{"name": "newest"}]})
        self.assertTrue(self.page.evaluate("refreshVoices({silent:true})"))
        self.held.pop().fulfill(status=503, json={"error": "older request"})
        self.page.evaluate("window.oldProbe")
        self.assertEqual(self.badge(), "已连接")
        self.assertFalse(self.page.locator("#voiceCatalogueStale").is_visible())
        self.assertEqual(self.page.locator(".voice-row").first.get_attribute("data-name"), "newest")

    def test_preview_errors_are_actionable_and_retry_only_on_click(self):
        p = self.page
        p.set_default_timeout(5000)
        p.locator(".voice-row .tts-act-use").first.click()
        p.locator("#synthText").fill("保留这段稿件")
        button = p.locator(".voice-row [data-preview-btn]").first
        toast = p.locator("#toastContainer .custom-toast.error")
        calls = []

        def speech(route):
            calls.append(route.request.method)
            if case == "network":
                return route.abort("connectionrefused")
            if case == "bad":
                return route.fulfill(content_type="audio/wav", body=b"not audio" * 100)
            if case == "good":
                return route.fulfill(content_type="audio/wav", body=preview_wav())
            return route.fulfill(status=case, content_type="text/html", body="private-service-detail")

        p.route("**/v1/audio/speech", speech)
        for n, (case, message) in enumerate([
                (403, "登录"), (504, "超时"), ("network", "网络"),
                (503, "合成失败"), (200, "有效音频"), ("bad", "解码")], 1):
            with self.subTest(case=case):
                button.click()
                toast.first.wait_for()
                self.assertIn(message, toast.first.inner_text())
                self.assertNotIn("private-service-detail", toast.first.inner_text())
                self.assertEqual(button.inner_text(), "试听")
                self.assertEqual(calls, ["POST"] * n)
                p.evaluate("toastContainer.replaceChildren()")

        # Reject just one play; retry via the selected voice card uses the same valid WAV.
        case = "good"
        p.evaluate("""() => {
            const play = HTMLMediaElement.prototype.play;
            HTMLMediaElement.prototype.play = function () {
                if (!window.blocked) {
                    window.blocked = true;
                    return Promise.reject(new DOMException('private-browser-detail', 'NotAllowedError'));
                }
                this.addEventListener('playing', () => window.played = true);
                return play.call(this);
            };
            window.played = false;
        }""")
        button.click()
        toast.first.wait_for()
        self.assertIn("拦截播放", toast.first.inner_text())
        self.assertNotIn("private-browser-detail", toast.first.inner_text())
        self.assertFalse(p.evaluate("window.played"))
        p.locator("#selectedVoiceCard [data-preview-btn]").click()
        p.wait_for_function("window.played")
        self.assertEqual(calls, ["POST"] * 7)
        self.assertEqual(p.locator("#synthText").input_value(), "保留这段稿件")
        self.assertEqual(p.locator("#synthVoice").input_value(), "voice_before")

    def test_preview_timeout_after_headers_restores_button(self):
        p = self.page
        p.set_default_timeout(5000)
        p.evaluate("""() => {
            // Chromium can report an aborted body read as TypeError rather than AbortError.
            const request = window.fetch;
            const timer = window.setTimeout;
            window.setTimeout = (fn, delay, ...args) => timer(fn, delay === 90000 ? 100 : delay, ...args);
            window.fetch = (url, opts) => {
                if (!String(url).endsWith('/v1/audio/speech')) return request(url, opts);
                return Promise.resolve(new Response(new ReadableStream({start(controller) {
                    opts.signal.addEventListener('abort', () => controller.error(new TypeError('private')));
                }}), {headers: {'Content-Type': 'audio/wav'}}));
            };
        }""")
        button = p.locator(".voice-row [data-preview-btn]").first
        button.click()
        self.assertIn("超时", p.locator("#toastContainer .custom-toast.error").inner_text())
        self.assertEqual(button.inner_text(), "试听")

    def test_meeting_started_before_preview_arrived_does_not_play(self):
        p = self.page
        p.set_default_timeout(5000)
        p.evaluate("""() => {
            window.attempts = 0;
            HTMLMediaElement.prototype.play = function () { window.attempts++; return Promise.resolve(); };
        }""")
        running = False
        pending = []
        p.route("**/api/host/status", lambda r: r.fulfill(json={"code": 0, "data": {"running": running}}))
        p.route("**/v1/audio/speech", lambda r: pending.append(r))
        p.evaluate("refreshMeetingGuard()")
        button = p.locator(".voice-row [data-preview-btn]").first
        with p.expect_request("**/v1/audio/speech"):
            button.click()
        running = True
        p.evaluate("refreshMeetingGuard()")
        pending.pop().fulfill(content_type="audio/wav", body=preview_wav())
        p.get_by_text("会议进行中，请会后再试听", exact=True).wait_for()
        self.assertEqual(button.inner_text(), "试听")
        self.assertEqual(p.evaluate("[attempts, previewCache.size]"), [0, 0])

        running = False
        p.evaluate("refreshMeetingGuard()")
        self.assertEqual(p.evaluate("attempts"), 0)
        with p.expect_request("**/v1/audio/speech"):
            button.click()
        p.wait_for_function("ttsSpeechState.promise !== null")
        pending.pop().fulfill(content_type="audio/wav", body=preview_wav())
        p.wait_for_function("attempts === 1")


if __name__ == "__main__":
    unittest.main()
