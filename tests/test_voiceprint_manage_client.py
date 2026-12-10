"""Manage-page voiceprint enrollment smoke test (mocked API + mocked engine).

Verifies the feature moved from host.html to manage.html#settings:
- library list loads from /api/host/voiceprints
- audio file import -> (mocked) embedding -> save POST
- delete calls DELETE and updates the list
"""
import json
import math
import struct
import tempfile
import threading
import unittest
import wave
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

WEB_DIR = Path(__file__).resolve().parent.parent / "web"


def _playwright_or_skip():
    try:
        import playwright.sync_api  # noqa: F401
    except Exception as exc:  # pragma: no cover
        raise unittest.SkipTest("playwright not installed") from exc


class ManageVoiceprintEnrollTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _playwright_or_skip()
        cls.server = ThreadingHTTPServer(
            ("127.0.0.1", 0), partial(SimpleHTTPRequestHandler, directory=str(WEB_DIR))
        )
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = "http://127.0.0.1:%d" % cls.server.server_address[1]

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def _make_wav(self, seconds=9.0, rate=16000):
        path = tempfile.NamedTemporaryFile(suffix=".wav", delete=False)
        path.close()
        with wave.open(path.name, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(rate)
            for i in range(int(rate * seconds)):
                value = int(0.2 * 32767 * math.sin(2 * math.pi * 440 * i / rate))
                wf.writeframes(struct.pack("<h", value))
        return path.name

    def test_enroll_and_delete_in_settings(self):
        from playwright.sync_api import sync_playwright

        posted, deleted = [], []
        wav_path = self._make_wav()

        def handle_api(route):
            request = route.request
            url = request.url
            if "/api/host/voiceprints" in url:
                if request.method == "GET":
                    route.fulfill(status=200, content_type="application/json",
                                  body=json.dumps({"code": 0, "data": []}))
                    return
                if request.method == "POST":
                    payload = json.loads(request.post_data or "{}")
                    posted.append(payload)
                    route.fulfill(status=200, content_type="application/json",
                                  body=json.dumps({"code": 0, "data": payload}))
                    return
                if request.method == "DELETE":
                    deleted.append(url)
                    route.fulfill(status=200, content_type="application/json",
                                  body=json.dumps({"code": 0, "data": {"deleted": True}}))
                    return
            if "/api/admin/config" in url:
                route.fulfill(status=200, content_type="application/json",
                              body=json.dumps({"code": 0, "data": {"config": {
                                  "model": "musetalk", "avatar_id": "a36", "tts": "omnitts",
                                  "listenport": 8010,
                              }}}))
                return
            if "/api/admin/profiles" in url:
                route.fulfill(status=200, content_type="application/json",
                              body=json.dumps({"code": 0, "data": {
                                  "profiles": [], "active": None, "token": "test"}}))
                return
            if "/api/host/status" in url:
                route.fulfill(status=200, content_type="application/json",
                              body=json.dumps({"code": 0, "data": {
                                  "running": False, "capture": "none", "mode": "mic",
                                  "source_frames": 0, "brain": None}}))
                return
            route.fulfill(status=404, content_type="application/json",
                          body=json.dumps({"code": 404, "message": "not found"}))

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page()
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.route("**/api/**", handle_api)
            page.goto(self.base + "/manage.html#settings", wait_until="load", timeout=20000)

            page.wait_for_function(
                "document.getElementById('vpManageBadge').textContent.includes('0 个')",
                timeout=10000,
            )
            # 声纹引擎由真实页面加载；这里替换初始化/提取，避免 29MB 模型下载
            page.evaluate("""() => {
                KunyuVoiceprint.init = () => Promise.resolve();
                KunyuVoiceprint.extractAveragedEmbedding = () =>
                    Promise.resolve(Float32Array.from({length: 192}, (_, i) => i === 0 ? 1 : 0));
            }""")

            page.locator("#pane-settings button", has_text="录入声纹").click()
            self.assertTrue(page.locator("#vpManageForm").is_visible())
            page.fill("#vpManageName", "测试员")
            page.fill("#vpManageRole", "QA")
            page.locator("#vpManageFile").set_input_files(wav_path)
            page.wait_for_function(
                "document.getElementById('vpManageRecordStatus').textContent.includes('✓ 声纹已采集')",
                timeout=10000,
            )
            page.check("#vpManageConsent")
            page.locator("#pane-settings button", has_text="保存声纹").click()

            page.wait_for_function(
                "document.querySelector('#vpManageList .vp-manage-name')"
                " && document.querySelector('#vpManageList .vp-manage-name').textContent === '测试员'",
                timeout=10000,
            )
            self.assertIn("1 个", page.inner_text("#vpManageBadge"))
            self.assertEqual(len(posted), 1, posted)
            self.assertEqual(posted[0]["name"], "测试员")
            self.assertEqual(posted[0]["role"], "QA")
            self.assertEqual(len(posted[0]["embedding"]), 192)

            page.locator("#vpManageList .vp-manage-del").click()
            page.get_by_role("button", name="删除声纹", exact=True).click()
            page.wait_for_function(
                "document.getElementById('vpManageBadge').textContent.includes('0 个')",
                timeout=5000,
            )
            self.assertEqual(len(deleted), 1, deleted)
            self.assertTrue(deleted[0].endswith("/" + posted[0]["id"]) or "/api/host/voiceprints/" in deleted[0])
            self.assertEqual(errors, [])
            browser.close()
        Path(wav_path).unlink(missing_ok=True)


if __name__ == "__main__":
    unittest.main()
