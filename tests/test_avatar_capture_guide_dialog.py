"""Browser acceptance for filming help. Use existing Playwright/Chromium; no live service."""
import os
import unittest
from pathlib import Path
from urllib.parse import unquote, urlsplit

try:
    from playwright.sync_api import Error, sync_playwright, expect
except ImportError:
    sync_playwright = None

WEB = Path(__file__).resolve().parents[1] / "web"


@unittest.skipUnless(sync_playwright, "Playwright not available")
class AvatarGuideDialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pw = sync_playwright().start()
        try:
            cls.browser = cls.pw.chromium.launch(executable_path=os.environ.get("KUNYU_TEST_CHROMIUM"))
        except Error as exc:
            cls.pw.stop()
            if not os.environ.get("KUNYU_TEST_CHROMIUM") and "Executable doesn't exist" in str(exc):
                raise unittest.SkipTest("Chromium unavailable; set KUNYU_TEST_CHROMIUM to run this gate") from exc
            raise

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()

    def setUp(self):
        self.context = self.browser.new_context(viewport={"width": 1024, "height": 768}, reduced_motion="reduce")
        self.addCleanup(self.context.close)
        self.page = self.context.new_page()
        self.page.set_default_timeout(3500)
        self.requests = []
        self.writes = []

        def offline(route):
            url = urlsplit(route.request.url)
            self.requests.append(url.path)
            if route.request.method not in ("GET", "HEAD"):
                self.writes.append((route.request.method, url.path))
                return route.abort()
            if url.hostname != "kunyu.invalid":
                return route.abort()
            path = unquote(url.path).lstrip("/")
            if path.startswith("api/"):
                return route.fulfill(json={"code": 0, "data": {"avatars": []}})
            asset = (WEB / path).resolve()
            if WEB not in asset.parents or not asset.is_file():
                return route.fulfill(status=404, body="Missing local fixture")
            return route.fulfill(path=asset)

        self.context.route("**/*", offline)
        self.page.goto("http://kunyu.invalid/manage.html#avatars", wait_until="domcontentloaded")
        self.guide = self.page.get_by_role("dialog", name="数字人拍摄指南")
        self.outer = self.page.locator("#avatarGuideButton")
        self.create = self.page.locator("#createModal")
        self.inner = self.page.get_by_role("button", name="怎么拍？查看拍摄指南")
        self.movie = "/assets/avatar-guide-demo-15s.mp4"

    def test_library_guide_is_modal_optional_and_reversible(self):
        self.outer.click()
        expect(self.guide).to_be_visible(timeout=3500)
        self.assertTrue(self.guide.evaluate("el => el.matches(':modal')"))
        expect(self.guide.get_by_role("button", name="关闭拍摄指南")).to_be_focused()
        self.assertNotIn(self.movie, self.requests)
        toggler = self.guide.get_by_role("button", name="观看 15 秒示范")
        film = self.guide.locator("video")
        self.assertIsNone(film.get_attribute("src"))
        toggler.click()
        expect(film).to_be_visible()
        expect(film).to_have_attribute("src", "assets/avatar-guide-demo-15s.mp4")
        self.assertTrue(film.evaluate("v => v.paused && !v.autoplay"))
        # 展开并不等于播放；明确请求播放后才验证真实本地影片，而非伪造媒体事件。
        if film.evaluate("v => !!v.canPlayType('video/mp4; codecs=\"avc1.42E01E\"')"):
            film.evaluate("v => v.play()")
            self.page.wait_for_function("document.querySelector('#avatarGuidePanel video').currentTime > 0.05")
            self.assertEqual(film.evaluate("v => [v.videoWidth, v.videoHeight, Math.round(v.duration)]"),
                             [1280, 720, 15])
            self.assertIn(self.movie, self.requests)
        self.page.keyboard.press("Escape")
        expect(self.guide).not_to_be_visible()
        expect(self.outer).to_be_focused()
        self.assertIsNone(self.page.locator("#avatarGuidePanel video").get_attribute("src"))
        expect(self.create).not_to_be_visible()
        self.outer.click()
        expect(self.guide).to_be_visible()
        self.guide.get_by_role("button", name="返回形象管理").click()
        expect(self.outer).to_be_focused()
        self.assertFalse(self.writes)

    def test_create_draft_file_and_preview_survive_both_ways_back(self):
        self.page.get_by_role("button", name="新建形象", exact=True).click()
        expect(self.create).to_be_visible()
        self.page.locator("#createAvatarName").fill("彩排主持")
        self.page.locator("#createAvatarId").fill("host-rehearsal")
        self.page.locator("#createAvatarDescription").fill("保留现场备注")
        self.page.locator("#createModel").select_option("musetalk")
        self.page.locator("#createAvatarVideo").set_input_files({
            "name": "my-test.mp4", "mimeType": "video/mp4", "buffer": b"local test bytes",
        })
        preview = self.page.locator("#avatarLocalPreview")
        blob = preview.get_attribute("src")
        self.assertTrue(blob and blob.startswith("blob:"))
        for ending in ("escape", "continue", "close"):
            with self.subTest(ending=ending):
                self.inner.click()
                expect(self.guide).to_be_visible()
                expect(self.create).not_to_be_visible()
                self.assertEqual(self.page.locator(".modal-backdrop").count(), 0)
                if ending == "escape":
                    self.page.keyboard.press("Escape")
                else:
                    self.guide.get_by_role("button", name="继续填写" if ending == "continue" else "关闭拍摄指南").click()
                expect(self.create).to_be_visible()
                expect(self.inner).to_be_focused()
                expect(self.page.locator("#createAvatarName")).to_have_value("彩排主持")
                expect(self.page.locator("#createAvatarId")).to_have_value("host-rehearsal")
                expect(self.page.locator("#createAvatarDescription")).to_have_value("保留现场备注")
                expect(self.page.locator("#createModel")).to_have_value("musetalk")
                self.assertEqual(self.page.locator("#createAvatarVideo").evaluate("el => el.files[0].name"), "my-test.mp4")
                self.assertEqual(preview.get_attribute("src"), blob)
        self.assertNotIn(self.movie, self.requests)
        self.assertFalse(self.writes)

    def test_keyboard_and_viewports(self):
        for width, height in [(320, 568), (390, 844), (1280, 720)]:
            with self.subTest(width=width):
                self.page.set_viewport_size({"width": width, "height": height})
                self.outer.click()
                expect(self.guide).to_be_visible()
                close = self.guide.get_by_role("button", name="关闭拍摄指南")
                back = self.guide.get_by_role("button", name="返回形象管理")
                expect(close).to_be_focused()
                self.page.keyboard.press("Shift+Tab")
                expect(back).to_be_focused()
                self.page.keyboard.press("Tab")
                expect(close).to_be_focused()
                self.assertTrue(self.guide.evaluate("""el => {
                    const r=el.getBoundingClientRect(), inner=el.querySelector('.avatar-guide-scroll');
                    return r.left>=0 && r.right<=innerWidth && r.top>=0 && r.bottom<=innerHeight
                        && inner.scrollWidth<=inner.clientWidth+1;
                }"""))
                for control in (close, back):
                    bounds = control.bounding_box()
                    self.assertTrue(bounds and bounds["y"] >= 0 and bounds["y"] + bounds["height"] <= height)
                back.click()
                expect(self.outer).to_be_focused()


if __name__ == "__main__":
    unittest.main()

