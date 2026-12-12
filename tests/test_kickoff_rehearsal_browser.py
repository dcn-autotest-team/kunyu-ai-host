"""The kickoff desk must work offline and must not accidentally control production."""
import json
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
                     if not request.url.startswith(("file:", "blob:")) else None)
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
        expect(p.locator("#mode-edit")).to_be_disabled()
        expect(p.locator("#edit-form")).to_be_hidden()
        p.locator("#takeover-button").click()
        expect(stage).to_contain_text("真人接管")
        p.locator("#mode-edit").click()
        self.select("02")
        p.locator("#edit-minutes").fill("24")
        expect(take).to_be_disabled()
        p.locator("#edit-form button[type=submit]").click()
        expect(p.locator("#total-duration")).to_have_text("184 分钟")
        p.locator("#mode-play").click()
        expect(take).to_be_disabled()
        expect(stage).to_contain_text("真人接管")
        self.select("02")
        take.click()
        expect(stage).to_contain_text("领导致辞")

    def test_standby_photo_yields_to_program_and_takeover(self):
        p = self.page
        stage = p.locator("#program-panel")

        def backdrop():
            return stage.evaluate("el => getComputedStyle(el, '::after').backgroundImage")

        self.assertIn("standby.webp", backdrop())
        self.select("01")
        self.assertIn("standby.webp", backdrop())
        p.locator("#take-button").click()
        self.assertEqual(backdrop(), "none")
        p.locator("#takeover-button").click()
        self.assertEqual(backdrop(), "none")
        p.locator("#reset-button").click()
        p.locator("dialog.ma-confirm[open] [data-a=yes]").click()
        self.assertIn("standby.webp", backdrop())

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

    def test_theme_toggle_matches_rest_of_site(self):
        p = self.page
        toggle = p.locator(".mast-side #kunyuThemeToggle")
        expect(toggle).to_have_count(1)
        toggle.click()
        expect(p.locator("html")).to_have_attribute("data-theme", "light")
        self.assertEqual(p.evaluate("localStorage.getItem('kunyu_theme')"), "light")
        self.assertEqual(p.evaluate(
            "getComputedStyle(document.documentElement).getPropertyValue('--kt-page-bg').trim()"), "#FAFAFA")
        toggle.click()
        expect(p.locator("html")).to_have_attribute("data-theme", "dark")

    def test_skip_zero_and_mobile_layout(self):
        p = self.page
        for width in (320, 390):
            p.set_viewport_size({"width": width, "height": 844})
            self.assertEqual(p.evaluate("document.documentElement.scrollWidth"), width)
        p.locator("#mode-edit").click()
        self.select("09")
        p.locator("#edit-minutes").fill("0")
        p.locator("#edit-form button[type=submit]").click()
        expect(p.locator("#total-duration")).to_have_text("165 分钟")
        expect(p.locator('[data-cue-id="09"]')).to_be_enabled()  # still editable
        p.locator("#mode-play").click()
        expect(p.locator('[data-cue-id="09"]')).to_be_disabled()
        expect(p.locator("#take-button")).to_be_disabled()

    def test_template_and_order_can_be_changed_without_going_on_air(self):
        p = self.page
        p.locator("#mode-edit").click()
        expect(p.locator("#program-panel")).to_be_hidden()
        p.locator("#template-select").select_option("meeting-90")
        p.locator("#template-apply").click()
        p.locator("dialog.ma-confirm[open] [data-a=yes]").click()
        expect(p.locator("#total-duration")).to_have_text("90 分钟")
        first = p.locator('[data-cue-id]').first.get_attribute("data-cue-id")
        self.select(first)
        p.locator("#cue-add").click()
        p.locator("#edit-title").fill("现场议题")
        p.locator("#edit-topic").fill("如何交接会后资料")
        p.locator("#edit-minutes").fill("6")
        p.locator("#edit-form button[type=submit]").click()
        expect(p.locator("#total-duration")).to_have_text("96 分钟")
        p.locator("#cue-up").click()
        expect(p.locator('[data-cue-id]').first).to_contain_text("现场议题")
        p.locator("#cue-delete").click()
        p.locator("dialog.ma-confirm[open] [data-a=yes]").click()
        expect(p.locator("#total-duration")).to_have_text("90 分钟")
        p.locator("#mode-play").click()
        expect(p.locator("#take-button")).to_be_disabled()

    def test_native_handoff_exports_only_plan_then_director_imports_it(self):
        p = self.page
        p.locator("#mode-edit").click()
        self.select("07")
        p.locator("#edit-question").fill("现场批准过的主问题")
        p.locator("#edit-backup-question").fill("另一个批准问题")
        p.locator("#edit-minutes").fill("3")
        p.locator("#edit-form button[type=submit]").click()
        p.get_by_text("节目单备份", exact=True).click()
        with p.expect_download() as info:
            p.locator("#plan-export").click()
        plan = json.loads(Path(info.value.path()).read_text())
        self.assertEqual(set(plan), {"schema", "cues"})
        self.assertEqual(plan["schema"], "kunyu-kickoff-plan/1")
        qa = next(c for c in plan["cues"] if c["kind"] == "qa")
        self.assertEqual((qa["question"], qa["backupQuestion"], qa["minutes"]),
                         ("现场批准过的主问题", "另一个批准问题", 3))
        p.reload()
        expect(p.locator("#total-duration")).to_have_text("180 分钟")
        expect(p.locator("#plan-tools")).to_be_hidden()
        p.locator("#plan-import").set_input_files({
            "name": "启动会节目单.json", "mimeType": "application/json",
            "buffer": json.dumps(plan, ensure_ascii=False).encode()
        })
        p.locator("dialog.ma-confirm[open] [data-a=yes]").click()
        expect(p.locator("#total-duration")).to_have_text("181 分钟")
        expect(p.locator("#qa-question-text")).to_have_text("现场批准过的主问题")
        expect(p.locator("#qa-backup-text")).to_have_text("另一个批准问题")
        expect(p.locator("#take-button")).to_be_disabled()

    def test_reject_invalid_import_and_block_editor_during_output(self):
        p = self.page
        p.locator("#plan-import").set_input_files({
            "name": "invalid.json", "mimeType": "application/json",
            "buffer": b'{"schema":"kunyu-kickoff-plan/1","cues":[{"id":"x"}]}'
        })
        expect(p.locator("#notice")).to_contain_text("原节目单保留")
        expect(p.locator("#total-duration")).to_have_text("180 分钟")
        self.select("01")
        p.locator("#take-button").click()
        expect(p.locator("#mode-edit")).to_be_disabled()
        expect(p.locator("#plan-import-button")).to_be_disabled()
        expect(p.locator("#program-panel")).to_contain_text("正式开场")
