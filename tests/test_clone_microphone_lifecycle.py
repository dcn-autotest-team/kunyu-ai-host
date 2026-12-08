"""Clone dialog microphone ownership: isolated Chromium + delayed synthetic capture."""
import mimetypes
import os
from pathlib import Path
import unittest
from urllib.parse import unquote, urlsplit

WEB = Path(__file__).resolve().parents[1] / "web"
INIT = """
window.micRequests = []; window.testTracks = [];
navigator.mediaDevices.getUserMedia = () => new Promise((resolve,reject) => micRequests.push({resolve,reject}));
window.grantMic = (index) => {
    const context = new AudioContext(), target = context.createMediaStreamDestination();
    const oscillator = context.createOscillator(); oscillator.connect(target); oscillator.start();
    const track = target.stream.getAudioTracks()[0]; testTracks.push(track);
    micRequests[index].resolve(target.stream);
};
"""


class CloneMicrophoneLifecycleTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:
            raise unittest.SkipTest("playwright not installed") from exc
        cls.pw = sync_playwright().start()
        try:
            cls.browser = cls.pw.chromium.launch(executable_path=os.environ.get("KUNYU_CHROMIUM"))
        except Exception:
            cls.pw.stop()
            raise

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()

    def setUp(self):
        self.context = self.browser.new_context(service_workers="block")
        self.addCleanup(self.context.close)
        self.posts = []

        def serve(route):
            u = urlsplit(route.request.url)
            asset = (WEB / unquote(u.path).lstrip("/")).resolve()
            if route.request.method == "GET" and u.hostname == "kunyu.test" and asset.is_relative_to(WEB) and asset.is_file():
                route.fulfill(body=asset.read_bytes(), content_type=mimetypes.guess_type(asset.name)[0] or "application/octet-stream")
            else:
                if route.request.method == "POST":
                    self.posts.append(u.path)
                route.fulfill(status=503, content_type="application/json", body='{"error":"fixture"}')

        self.context.route("**/*", serve)
        self.context.add_init_script(INIT)
        self.page = self.context.new_page()
        self.page.set_default_timeout(1800)
        self.page.goto("https://kunyu.test/manage.html?tts=/fixture#tts")
        self.open_recorder()

    def open_recorder(self):
        self.page.get_by_role("button", name="新建克隆音色").click()
        self.page.locator("#cloneTabRecord").click()

    def start(self):
        self.page.locator("#btnCloneRecord").click()

    def active(self):
        self.page.wait_for_function("document.querySelector('#btnCloneRecord').getAttribute('aria-label') === '停止录制'")

    def assert_released(self, expected=1):
        # A failed release must fail as an assertion; allow an async recorder.stop callback.
        from playwright.sync_api import TimeoutError
        try:
            self.page.wait_for_function("n => testTracks.length === n && testTracks.every(x => x.readyState === 'ended')", arg=expected, timeout=1200)
        except TimeoutError:
            self.fail("Synthetic track(s) not released: " + str(self.page.evaluate("testTracks.map(x=>x.readyState)")))

    def assert_discard(self):
        self.assertEqual(self.posts, [], "closing must not transcribe or submit the discarded sample")
        self.assertTrue(self.page.locator("#cloneSample").evaluate("e=>e.hidden"))

    def test_escape_ends_active_track_and_discards(self):
        self.start()
        self.page.evaluate("grantMic(0)")
        self.active()
        self.page.keyboard.press("Escape")
        self.page.locator("#cloneDialog").wait_for(state="hidden")
        self.assert_released()
        self.assert_discard()

    def test_backdrop_ends_active_track(self):
        self.start()
        self.page.evaluate("grantMic(0)")
        self.active()
        self.page.mouse.click(2, 2)
        self.page.locator("#cloneDialog").wait_for(state="hidden")
        self.assert_released()
        self.assert_discard()

    def test_close_then_grant_does_not_arm_hidden_dialog(self):
        self.start()
        self.page.locator("#cloneDialog .tts-clone-dialog-close").click()
        self.page.evaluate("grantMic(0)")
        self.assert_released()
        self.assertFalse(self.page.locator("#cloneDialog").is_visible())
        self.assert_discard()

    def test_double_click_starts_one_request_and_manual_stop_releases(self):
        self.start()
        self.start()
        self.assertEqual(self.page.evaluate("micRequests.length"), 1)
        self.page.evaluate("grantMic(0)")
        self.active()
        self.start()  # existing explicit stop still works
        self.assert_released()
        self.assertTrue(self.page.locator("#cloneDialog").is_visible())

    def test_late_old_grant_cannot_interfere_with_reopened_recorder(self):
        self.start()
        self.page.locator("#cloneDialog .tts-clone-dialog-close").click()
        self.open_recorder()
        self.start()
        self.assertEqual(self.page.evaluate("micRequests.length"), 2)
        self.page.evaluate("grantMic(1)")
        self.active()
        self.page.evaluate("grantMic(0)")
        self.page.wait_for_function("testTracks.length===2")
        self.assertEqual(self.page.evaluate("testTracks.map(x=>x.readyState)"), ["live", "ended"])
        self.page.keyboard.press("Escape")
        self.assert_released(2)
        self.assert_discard()

    def test_rejected_old_constraints_do_not_prompt_again(self):
        self.start()
        self.page.locator("#cloneDialog .tts-clone-dialog-close").click()
        self.page.evaluate("micRequests[0].reject(new DOMException('fixture', 'OverconstrainedError'))")
        self.assertEqual(self.page.evaluate("micRequests.length"), 1)
        self.assert_discard()
