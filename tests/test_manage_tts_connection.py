"""管理台真实 Chromium 操作，所有请求由本地夹具响应，不依赖 TTS 服务。"""
import json
import mimetypes
import os
import unittest
from pathlib import Path
from urllib.parse import unquote, urlsplit


WEB = Path(__file__).resolve().parents[1] / "web"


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
        self.click_probe('[title="重新获取音色库"]')
        self.assertEqual(self.badge(), "未连接")
        self.assertTrue(page.locator("#voiceCatalogueStale").is_visible())
        self.assertEqual(page.locator(".voice-row").first.get_attribute("data-name"), "voice_before")
        self.assertIn("fixture unavailable", page.locator("#toastContainer").inner_text())
        self.set_payload({"voices": ["voice_after"], "uploaded_voices": []})
        self.click_probe('[title="重新获取音色库"]')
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


if __name__ == "__main__":
    unittest.main()
