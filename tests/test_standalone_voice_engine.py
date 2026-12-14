"""#283: real standalone pages, synthetic engines only (KUNYU_CHROMIUM=/path/to/chromium)."""
import io
import mimetypes
import os
import unittest
import wave
from pathlib import Path
from urllib.parse import urlsplit

from deploy.relay.kunyu_path_proxy import rewrite_text

WEB = Path(__file__).resolve().parents[1] / "web"
ORIGIN = "http://127.0.0.1:8010"
DIRECT = "http://127.0.0.1:8002"
RELAY = ORIGIN + "/kunyu/_tts"
VOICES = "/v1/audio/voices"
SPEECH = "/v1/audio/speech"
PAGES = ("voice.html", "index-en.html")
CATALOGUE = {"voices": [f"preset_{i}" for i in range(16)],
             "uploaded_voices": [{"name": f"clone_{i}"} for i in range(16)]}


def wave_sample():
    sample = io.BytesIO()
    with wave.open(sample, "wb") as audio:
        audio.setparams((1, 2, 16000, 0, "NONE", ""))
        audio.writeframes(b"\x10\x00\xef\xff" * 1600)
    return sample.getvalue()


class VoicePage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:
            raise unittest.SkipTest("playwright not installed") from exc
        client = sync_playwright().start()
        cls.addClassCleanup(client.stop)
        cls.browser = client.chromium.launch(executable_path=os.getenv("KUNYU_CHROMIUM"))
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.origin = ORIGIN
        self.context = self.browser.new_context(
            viewport={"width": 320, "height": 844}, is_mobile=True, has_touch=True,
            service_workers="block")
        self.addCleanup(self.context.close)
        self.page = self.context.new_page()
        self.page.set_default_timeout(3500)
        self.context.route("**/*", self.respond)
        self.context.route_web_socket("**/*", lambda ws: ws.close())
        self.requests, self.errors = [], []
        self.page.on("pageerror", lambda err: self.errors.append(str(err)))
        self.addCleanup(lambda: self.assertEqual(self.errors, []))
        self.status, self.reply = 200, CATALOGUE
        self.held = []
        self.defer = False

    def respond(self, route):
        req = route.request
        url = urlsplit(req.url)
        if req.url.startswith(self.origin + "/") and "/v1/" not in url.path:
            prefix = "/kunyu" if url.path.startswith("/kunyu/") else ""
            path = (WEB / url.path.removeprefix(prefix).lstrip("/")).resolve()
            if path.is_relative_to(WEB) and path.is_file():
                data = path.read_bytes()
                mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
                if prefix and path.suffix in (".html", ".css", ".js"):
                    data = rewrite_text(data, prefix, mime, self.origin + prefix)
                return route.fulfill(body=data, content_type=mime)
            return route.fulfill(status=404)
        # Catch every engine request, including the old adapter and bare public 404.
        self.requests.append((req.method, req.url))
        if req.url.startswith("http://app.invalid:8002/"):
            return route.abort("blockedbyclient")
        if req.url == self.origin + VOICES:
            if "/kunyu/" in self.page.url:
                return route.fulfill(status=404, content_type="text/html", body="not found")
            return route.fulfill(json={"voices": [f"adapter_{i}" for i in range(6)]})
        if self.defer:
            self.defer = False
            self.held.append(route)
            return
        if req.url.endswith(SPEECH):
            return route.fulfill(body=wave_sample(), content_type="audio/wav")
        if req.method in ("POST", "DELETE"):
            return route.fulfill(json={"success": True})
        if isinstance(self.reply, str):
            return route.fulfill(body=self.reply, content_type="text/html", status=self.status)
        return route.fulfill(json=self.reply, status=self.status)

    def visit(self, prefix="", page="voice.html", query=""):
        self.requests.clear()
        self.page.goto(self.origin + prefix + "/tts/" + page + query)
        self.page.wait_for_load_state("networkidle")

    def expect_catalogue(self, base):
        self.assertEqual(self.requests, [("GET", base + VOICES)])
        self.assertEqual(self.page.locator(".badge-preset").count(), 16)
        self.assertEqual(self.page.locator(".badge-uploaded").count(), 16)
        self.assertEqual(self.page.locator("#synthVoice optgroup option").count(), 32)
        self.assertEqual(self.page.locator("#serverDot.on").count(), 1)

    def click(self, selector):
        self.page.locator(selector).click()
        self.page.locator("#spinnerOverlay.show").wait_for(state="hidden")

    def test_both_routes_use_product_for_list_refresh_preview_upload_and_delete(self):
        p = self.page
        for prefix, base in (("", DIRECT), ("/kunyu", RELAY)):
            for name in PAGES:
                with self.subTest(prefix=prefix, page=name):
                    self.visit(prefix, name)
                    self.expect_catalogue(base)
                    self.assertLessEqual(p.evaluate("document.documentElement.scrollWidth"), 320)
                    self.requests.clear()
                    self.click('[onclick="checkServer()"]')
                    self.click('[onclick="refreshVoices()"]')
                    self.click('tr:has(.badge-uploaded) [onclick^="selectVoice("] >> nth=0')
                    self.assertEqual(p.locator("#synthVoice").input_value(), "clone_0")
                    self.click("#btnSynthesize")
                    p.wait_for_function("document.querySelector('#audioPreview').readyState >= 2")
                    p.locator("#cloneAudioFile").set_input_files(
                        {"name": "synthetic.wav", "mimeType": "audio/wav", "buffer": wave_sample()})
                    p.locator("#cloneName").fill("fixture_only")
                    p.locator("#cloneRefText").fill("synthetic")
                    self.click("#btnUpload")
                    button = p.locator('[onclick^="deleteVoice("]').first
                    button.click()
                    p.keyboard.press("Escape")
                    self.assertFalse(any(method == "DELETE" for method, _ in self.requests))
                    button.click()
                    self.click('dialog [data-a="yes"]')
                    self.assertEqual(self.requests, [
                        ("GET", base + VOICES), ("GET", base + VOICES),
                        ("POST", base + SPEECH), ("POST", base + VOICES),
                        ("GET", base + VOICES), ("DELETE", base + VOICES + "/clone_0"),
                        ("GET", base + VOICES)])

    def test_relay_ignores_stale_settings_and_does_not_overwrite_direct_choice(self):
        self.context.add_init_script(
            "localStorage.setItem('tts_config', JSON.stringify({serverUrl:'/custom-engine'}));")
        self.visit("/kunyu", query="?tts=//untrusted.invalid")
        self.expect_catalogue(RELAY)
        self.click('[onclick="saveConfig()"]')
        self.assertEqual(self.page.evaluate("JSON.parse(localStorage.tts_config).serverUrl"),
                         "/custom-engine")
        self.visit()
        self.expect_catalogue(ORIGIN + "/custom-engine")

    def test_old_defaults_bad_addresses_and_unauthorized_or_missing_engines(self):
        self.context.add_init_script(
            "localStorage.setItem('tts_config', JSON.stringify({serverUrl:location.origin}));")
        self.visit()
        self.expect_catalogue(DIRECT)
        p = self.page
        for value in ("", "no-port:8002", "//other.invalid", "https://user@other.invalid",
                      "http://", "javascript:bad", "/bad?test"):
            with self.subTest(value=value):
                self.requests.clear()
                p.locator("#serverUrl").fill(value)
                self.click('[onclick="checkServer()"]')
                self.assertEqual(self.requests, [])
                self.assertEqual(p.locator("#serverDot.off").count(), 1)
                self.assertTrue(p.locator("#voiceConnectionNote").inner_text())
                self.assertTrue(p.locator("#btnUpload").is_disabled())
        p.locator("#serverUrl").fill(DIRECT)
        for self.status, self.reply in ((401, {}), (403, {}), (404, "Not found"),
                                        (503, {}), (200, "<html>Login</html>"),
                                        (200, {"voices": [None]}), (200, {"uploaded_voices": [{}]}),
                                        (200, {"voices": [], "error": "private-detail"})):
            with self.subTest(status=self.status, reply=self.reply):
                self.click('[onclick="refreshVoices()"]')
                self.assertEqual(p.locator("#serverDot.off").count(), 1)
                self.assertEqual(p.locator("#synthVoice optgroup option").count(), 0)
                note = p.locator("#voiceConnectionNote").inner_text()
                self.assertTrue(note)
                if self.status >= 400:
                    self.assertIn(str(self.status), note)
                self.assertNotIn("private-detail", note)
        self.status, self.reply = 200, {"voices": [], "uploaded_voices": []}
        self.click('[onclick="refreshVoices()"]')
        self.assertEqual(p.locator("#serverDot.on").count(), 1)
        self.assertFalse(p.locator("#btnUpload").is_disabled())

    def test_secure_page_does_not_fall_back_to_the_adapter_when_http_is_blocked(self):
        self.origin = "https://app.invalid:8010"
        self.visit()
        self.assertEqual(self.page.locator("#serverUrl").input_value(), "http://app.invalid:8002")
        self.assertEqual(self.page.locator("#serverDot.off").count(), 1)
        self.assertIn("HTTPS", self.page.locator("#voiceConnectionNote").inner_text())
        self.assertNotIn(("GET", self.origin + VOICES), self.requests)
        self.visit("/kunyu")
        self.expect_catalogue(self.origin + "/kunyu/_tts")

    def test_foreign_saved_engine_requires_an_explicit_click(self):
        self.context.add_init_script(
            "localStorage.setItem('tts_config', JSON.stringify({serverUrl:'https://engine.invalid'}));")
        self.visit()
        self.assertEqual(self.requests, [])
        self.assertTrue(self.page.locator("#btnUpload").is_disabled())
        self.click('[onclick="checkServer()"]')
        self.expect_catalogue("https://engine.invalid")

    def test_late_first_result_does_not_change_newer_selection(self):
        self.defer = True
        p = self.page
        with p.expect_request(lambda req: req.url.endswith(VOICES)):
            p.goto(ORIGIN + "/tts/voice.html")
        p.locator("#serverUrl").fill("/custom-engine")
        self.reply = {"uploaded_voices": [{"name": "newer"}]}
        self.click('[onclick="checkServer()"]')
        self.held.pop().fulfill(json=CATALOGUE)
        p.wait_for_load_state("networkidle")
        self.assertEqual(p.locator("#voiceListContainer strong").all_text_contents(), ["newer"])

    def test_preview_failure_is_localised_and_keeps_input(self):
        p = self.page
        p.route("**/v1/audio/speech", lambda r: r.fulfill(
            content_type="application/json", json={"error": {"message": "private-service-detail"}}))
        for name, expected in zip(PAGES, ("有效音频", "No valid audio")):
            with self.subTest(page=name):
                self.visit("/kunyu", name)
                p.locator("#synthVoice").select_option("clone_0")
                p.locator("#synthText").fill("keep this draft")
                self.click("#btnSynthesize")
                toast = p.locator("#toastContainer .custom-toast.error")
                self.assertIn(expected, toast.inner_text())
                self.assertNotIn("private-service-detail", toast.inner_text())
                self.assertEqual(p.locator("#synthText").input_value(), "keep this draft")
                self.assertEqual(p.locator("#synthVoice").input_value(), "clone_0")
                self.assertFalse(p.locator("#btnSynthesize").is_disabled())
                self.assertTrue(p.locator("#btnDownload").is_disabled())
                self.assertFalse(p.locator("#audioPreviewSection").is_visible())


if __name__ == "__main__":
    unittest.main()
