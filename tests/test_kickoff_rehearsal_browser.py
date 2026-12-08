"""The kickoff desk must work offline and must not accidentally control production."""
import os
import unittest
from pathlib import Path

try:
    from playwright.sync_api import sync_playwright, expect
except ImportError:
    sync_playwright = None

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipIf(sync_playwright is None, "Playwright is required")
class KickoffRehearsalTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pw = sync_playwright().start()
        cls.addClassCleanup(cls.pw.stop)
        executable = os.environ.get("KUNYU_TEST_CHROMIUM")
        options = {"executable_path": executable} if executable else {}
        cls.browser = cls.pw.chromium.launch(args=["--no-sandbox"], **options)
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.ctx = self.browser.new_context(viewport={"width": 1440, "height": 950}, offline=True)
        self.addCleanup(self.ctx.close)
        self.page = self.ctx.new_page()
        self.errors, self.external = [], []
        self.page.on("pageerror", lambda error: self.errors.append(str(error)))
        self.page.on("request", lambda request: self.external.append(request.url)
                     if not request.url.startswith("file:") else None)
        self.page.goto((ROOT / "web/kickoff.html").as_uri())
        expect(self.page.locator("#total-duration")).to_have_text("180 分钟")

    def tearDown(self):
        self.assertEqual(self.errors, [])
        self.assertEqual(self.external, [])

    def select(self, number):
        self.page.locator('[data-cue-id="' + number + '"]').click()

    def test_start_and_edit_requires_another_preview(self):
        p = self.page
        stage, preview = p.locator("#program-panel"), p.locator("#preview-panel")
        take = p.locator("#take-button")
        expect(take).to_be_disabled()
        self.select("01")
        expect(preview).to_contain_text("正式开场")
        expect(stage).not_to_contain_text("正式开场")
        take.click()
        expect(stage).to_contain_text("正式开场")
        self.select("02")
        p.locator("#edit-minutes").fill("24")
        expect(take).to_be_disabled()
        p.locator("#edit-form button[type=submit]").click()
        expect(p.locator("#total-duration")).to_have_text("184 分钟")
        expect(take).to_be_disabled()
        expect(stage).to_contain_text("正式开场")
        self.select("02")
        take.click()
        expect(stage).to_contain_text("领导致辞")

    def test_answer_approval_and_no_replay_after_takeover(self):
        p = self.page
        take = p.locator("#take-button")
        stage = p.locator("#program-panel")
        release = p.locator("#qa-release")
        self.select("07")
        expect(p.locator("#preview-panel")).to_contain_text("01:55")
        take.click()
        p.locator("#qa-answer").fill("待审核答案 <b>不是标签</b>")
        p.locator("#qa-draft").click()
        expect(stage).not_to_contain_text("待审核答案")
        expect(release).to_be_disabled()
        p.locator("#qa-approve").click()
        expect(stage).not_to_contain_text("待审核答案")
        release.click()
        expect(stage).to_contain_text("待审核答案 <b>不是标签</b>")
        expect(stage.locator("b")).to_have_count(0)
        expect(release).to_be_disabled()
        p.locator("#takeover-button").click()
        expect(stage).to_contain_text("真人接管")
        expect(stage).not_to_contain_text("待审核答案")
        expect(p.locator('[data-cue-id="07"]')).to_be_disabled()
        expect(take).to_be_disabled()
        self.select("08")
        take.click()
        expect(stage).to_contain_text("执行计划与协同安排")
        expect(stage).not_to_contain_text("待审核答案")

    def test_uses_repository_theme_tokens(self):
        p = self.page
        self.assertEqual(p.locator("html").get_attribute("data-theme"), "dark")
        self.assertEqual(p.locator('link[href="./assets/theme.css"]').count(), 1)
        self.assertEqual(p.evaluate(
            "getComputedStyle(document.documentElement).getPropertyValue('--kt-red').trim().toLowerCase()"),
            "#d7001b")
        self.select("01")
        self.assertEqual(p.locator("#take-button").evaluate(
            "el => getComputedStyle(el).backgroundColor"), "rgb(225, 29, 46)")

    def test_skip_zero_and_mobile_layout(self):
        p = self.page
        for width in (320, 390):
            p.set_viewport_size({"width": width, "height": 844})
            self.assertEqual(p.evaluate("document.documentElement.scrollWidth"), width)
        self.select("09")
        p.locator("#edit-minutes").fill("0")
        p.locator("#edit-form button[type=submit]").click()
        expect(p.locator("#total-duration")).to_have_text("165 分钟")
        expect(p.locator('[data-cue-id="09"]')).to_be_disabled()
        expect(p.locator('[data-cue-edit="09"]')).to_be_visible()
        expect(p.locator("#take-button")).to_be_disabled()
