"""声音克隆录音的移动端兼容回归。

手机浏览器（OPPO/一加 HeyTap、部分 Android WebView、iOS Safari 26）会出现
MediaRecorder 声称支持某 MIME、start() 抛错，或小 timeslice 只产出空 Blob。
这里验证 manage.html 已保留 PCM/WAV 兜底，并用假麦克风跑一次真实页面录制。
"""
import threading
import unittest
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WEB_DIR = ROOT / "web"
MANAGE_HTML = WEB_DIR / "manage.html"


class CloneRecordStaticTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = MANAGE_HTML.read_text(encoding="utf-8")

    def test_recorder_has_pcm_wav_fallback(self):
        for needle in (
            "function cloneWavFromPcm(",
            "function createCloneRecorder(",
            "function startClonePcmCapture(",
            "function mergeClonePcm(",
            "兼容模式 WAV",
        ):
            self.assertIn(needle, self.html)
        # Safari 26 对小 timeslice 会产出空 Blob；不要退回 start(100)。
        self.assertIn("recorder.start(1000)", self.html)
        self.assertNotIn("recorder.start(100)", self.html)

    def test_empty_mediarecorder_blob_falls_back(self):
        self.assertIn("if (!discard && blob.size)", self.html)
        self.assertIn("file = cloneWavFromPcm(rec);", self.html)


class CloneRecordBrowserTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            from playwright.sync_api import sync_playwright  # noqa: F401
        except Exception as exc:  # pragma: no cover - 环境缺 Playwright 时跳过
            raise unittest.SkipTest(f"playwright unavailable: {exc}")
        handler = partial(SimpleHTTPRequestHandler, directory=str(WEB_DIR))
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.port = cls.server.server_address[1]

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def test_record_works_without_mediarecorder(self):
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            try:
                browser = p.chromium.launch(headless=True, args=[
                    "--use-fake-ui-for-media-stream",
                    "--use-fake-device-for-media-stream",
                ])
            except Exception as exc:  # pragma: no cover
                self.skipTest(f"chromium/fake media unavailable: {exc}")
            try:
                context = browser.new_context(permissions=["microphone"])
                page = context.new_page()
                # 模拟手机浏览器没有 MediaRecorder / 只有空 Blob 的情况
                page.add_init_script("window.MediaRecorder = undefined;")
                page.goto(f"http://localhost:{self.port}/manage.html#tts",
                          wait_until="domcontentloaded", timeout=30000)
                page.wait_for_selector("#cloneCard", state="attached", timeout=15000)
                page.locator("#pane-tts button", has_text="新建克隆音色").click()
                page.wait_for_selector("#cloneDialog[open]", timeout=5000)
                page.click("#cloneTabRecord")
                page.click("#btnCloneRecord")
                page.wait_for_function(
                    "() => document.getElementById('cloneRecordStatus').textContent.includes('兼容模式')",
                    timeout=10000,
                )
                page.wait_for_timeout(1200)
                page.click("#btnCloneRecord")
                page.wait_for_function(
                    "() => document.getElementById('cloneRecordTime').textContent.includes('已录制')"
                    " || /没有录到声音|无法启动录音/.test("
                    "document.getElementById('cloneRecordStatus').textContent)",
                    timeout=30000,
                )
                recorded = page.locator("#cloneRecordTime").inner_text()
                status = page.locator("#cloneRecordStatus").inner_text()
                self.assertIn("已录制", recorded)
                self.assertTrue("录音已就绪" in status or "已录制" in status, status)
                name = page.locator("#cloneSampleName").inner_text()
                self.assertTrue(name.endswith(".wav"), name)
            finally:
                browser.close()


if __name__ == "__main__":
    unittest.main()
