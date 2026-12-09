"""Rehearsal usability and isolation (keeps the existing show-control gate's module name)."""
import os
import unittest
from pathlib import Path

from tests import test_console_stage_safety as safety
from tests.console_rehearsal_fixture import URL, nameplate, observe_lesson


@unittest.skipIf(safety.async_playwright is None, "Playwright required")
class RehearsalJourney(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        pw = await safety.async_playwright().start()
        self.addAsyncCleanup(pw.stop)
        options = {}
        if os.getenv("KUNYU_TEST_CHROMIUM"):
            options["executable_path"] = os.environ["KUNYU_TEST_CHROMIUM"]
        browser = await pw.chromium.launch(headless=True, **options)
        self.addAsyncCleanup(browser.close)
        self.context = await browser.new_context(viewport={"width": 1440, "height": 900}, reduced_motion="reduce")
        self.faults = []
        await observe_lesson(self.context, self.faults)
        self.page = await self.context.new_page()
        self.page.set_default_timeout(5000)
        await self.page.goto(URL)
        await self.page.get_by_role("heading", name="嘉宾登台").wait_for()

    async def asyncTearDown(self):
        self.assertEqual(self.faults, [])

    async def screenshot(self, filename):
        folder = os.getenv("KUNYU_REHEARSAL_SHOTS")
        if folder:
            await self.page.evaluate("() => Promise.all([...document.images].map(img => img.decode()))")
            await self.page.evaluate("document.fonts.ready")
            await self.page.screenshot(path=str(Path(folder) / filename), full_page=True, animations="disabled")

    async def test_cut_by_cue_and_independent_transfer(self):
        p = self.page
        await nameplate(p, "林岚")
        self.assertEqual(await p.locator("#pgmCanvas").get_attribute("data-scene"), "avatar_live")
        self.assertEqual(await p.locator("#pvwCanvas .s-scene-title").inner_text(), "林岚")
        await self.screenshot("01-preview.png")
        # Inspect within the click task, before a simulated stage can reply.
        pgm, status, enabled = await p.locator("#take").evaluate("""b => {
            b.click();
            return [document.querySelector('#pgmCanvas').dataset.scene,
                    document.querySelector('#pgmStatus').textContent,b.getAttribute('aria-disabled')];
        }""")
        self.assertEqual((pgm, enabled), ("avatar_live", "true"))
        self.assertIn("等待模拟回执", status)
        await p.locator('#pgmCanvas[data-scene="lower_third"]').wait_for()
        self.assertIn("模拟舞台已应用", await p.locator("#pgmStatus").inner_text())
        await self.screenshot("02-program.png")
        await p.get_by_role("button", name="回切").click()
        await p.locator("#nextLesson").wait_for()
        self.assertTrue(await p.locator("#take").is_disabled())
        self.assertEqual(await p.locator("#pgmCanvas").get_attribute("data-scene"), "avatar_live")
        await p.get_by_role("button", name="换个任务").click()
        await p.get_by_role("heading", name="会中茶歇").wait_for()
        self.assertTrue(await p.locator("#lessonHint").is_hidden())
        await p.get_by_role("button", name="品牌待机").click()
        await p.get_by_role("textbox", name="标题").fill("茶歇十分钟")
        await p.get_by_role("button", name="应用到预览").click()
        self.assertIn("茶歇开始", await p.locator("#lessonCue").inner_text())
        await p.locator("#take").click()
        await p.locator('#pgmCanvas[data-scene="holding"]').wait_for()
        self.assertEqual(await p.locator("#pgmCanvas .s-scene-title").inner_text(), "茶歇十分钟")
        await p.locator("#rollback").click()
        await p.locator("#nextLesson").wait_for()
        self.assertIn("独立完成", await p.locator("#lessonCue").inner_text())

    async def test_mistake_unapplied_draft_and_optional_hint(self):
        p = self.page
        await p.locator("#hintToggle").click()
        self.assertIn("应用到预览", await p.locator("#lessonHint").inner_text())
        await nameplate(p, "周舟")
        self.assertIn("先修正姓名", await p.locator("#lessonCue").inner_text())
        await p.get_by_role("button", name="嘉宾名牌").click()
        field = p.get_by_role("textbox", name="嘉宾姓名")
        self.assertTrue(await field.evaluate("e=>e===document.activeElement"))
        await field.fill("   ")
        self.assertTrue(await p.locator("#applyPreview").is_disabled())
        self.assertEqual(await field.get_attribute("aria-invalid"), "true")
        await field.fill("林岚")
        await p.keyboard.press("Escape")
        self.assertTrue(await p.locator("#lessonEditor").is_hidden())
        self.assertTrue(await p.locator("#take").is_disabled())
        self.assertEqual(await p.locator("#pvwCanvas .s-scene-title").inner_text(), "周舟")
        self.assertIn("草稿", await p.locator("#pvwStatus").inner_text())
        await p.get_by_role("button", name="嘉宾名牌").click()
        self.assertEqual(await field.input_value(), "林岚")
        await p.locator("#applyPreview").click()
        self.assertTrue(await p.locator("#take").is_enabled())

    async def tab_to(self, control):
        for _ in range(18):
            if await control.evaluate("e => e === document.activeElement"):
                return
            await self.page.keyboard.press("Tab")
        self.fail("Control not reachable by Tab: " + str(control))

    async def test_phone_keyboard_and_escape_without_shortcut_cut(self):
        p = self.page
        await p.set_viewport_size({"width": 390, "height": 844})
        await self.tab_to(p.get_by_role("button", name="嘉宾名牌"))
        await p.keyboard.press("Enter")
        self.assertEqual(await p.evaluate("document.activeElement.id"), "mainField")
        await p.keyboard.insert_text("林岚")
        await self.tab_to(p.locator("#applyPreview"))
        await p.keyboard.press("Enter")
        await p.keyboard.press("Shift+Enter")
        self.assertEqual(await p.evaluate("document.activeElement.id"), "take")
        self.assertEqual(await p.locator("#pgmCanvas").get_attribute("data-scene"), "avatar_live")
        await p.keyboard.press("Enter")
        await p.locator('#pgmCanvas[data-scene="lower_third"]').wait_for()
        await self.tab_to(p.locator("#rollback"))
        await p.keyboard.press("Enter")
        await p.locator("#nextLesson").wait_for()
        self.assertEqual(await p.evaluate("document.activeElement.id"), "nextLesson")
        await p.keyboard.press("Enter")
        await p.get_by_role("heading", name="会中茶歇").wait_for()
        await p.keyboard.press("Escape")
        self.assertEqual(await p.evaluate("document.activeElement.id"), "exitTitle")
        await self.tab_to(p.locator("#again"))
        await p.keyboard.press("Enter")
        self.assertTrue(await p.locator("#take").is_disabled())

    async def test_narrow_reflow_and_keyboard_labels_in_forced_colors(self):
        p = self.page
        await p.emulate_media(forced_colors="active", reduced_motion="reduce")
        for width in (1440, 720, 600, 390, 320):
            await p.set_viewport_size({"width": width, "height": 844})
            pgm = await p.locator("#pgmCanvas").bounding_box()
            pvw = await p.locator("#pvwCanvas").bounding_box()
            if width > 600:
                self.assertLess(pgm["x"], pvw["x"])
                self.assertAlmostEqual(pgm["y"], pvw["y"], delta=2)
            else:
                self.assertLess(pgm["y"], pvw["y"])
            self.assertTrue(await p.evaluate("document.documentElement.scrollWidth <= innerWidth+1"), width)
            for label in ["节目输出", "待播预览", "不连接现场"]:
                self.assertTrue(await p.get_by_text(label, exact=True).is_visible())
            cut = p.locator("#take")
            await cut.scroll_into_view_if_needed()
            self.assertTrue(await cut.evaluate("""e => { const r=e.getBoundingClientRect();
                return e.contains(document.elementFromPoint(r.x+r.width/2, r.y+r.height/2)); }"""), width)
        await p.locator("#hintToggle").click()
        self.assertTrue(await p.locator("#lessonHint").is_visible())
        await p.get_by_role("button", name="嘉宾名牌").click()
        await p.get_by_role("textbox", name="嘉宾姓名").fill("甲乙丙丁戊己庚辛壬癸" * 12)
        await p.locator("#applyPreview").click()
        self.assertTrue(await p.evaluate("document.documentElement.scrollWidth <= innerWidth+1"))
        # At 200% text size, the action remains reachable and the editor does not clip horizontally.
        await p.evaluate("document.documentElement.style.fontSize='200%'")
        await p.get_by_role("button", name="嘉宾名牌").click()
        self.assertTrue(await p.locator("#lessonEditor").evaluate("e => e.scrollWidth <= e.clientWidth+1"))
        self.assertTrue(await p.locator("#applyPreview").is_visible())

    async def test_cancel_pending_cut_reload_and_background_tick_offline(self):
        p = self.page
        await p.clock.install()
        await nameplate(p, "林岚")
        await p.evaluate("document.querySelector('#take').click(); document.querySelector('#exitLesson').click()")
        await p.clock.fast_forward(16000)
        self.assertTrue(await p.get_by_role("heading", name="已退出彩排").is_visible())
        await p.locator("#again").click()
        self.assertEqual(await p.locator("#pgmCanvas").get_attribute("data-scene"), "avatar_live")
        self.assertTrue(await p.locator("#take").is_disabled())
        await nameplate(p, "测试草稿重置")
        await p.reload()
        await p.get_by_role("button", name="嘉宾名牌").click()
        self.assertEqual(await p.get_by_role("textbox", name="嘉宾姓名").input_value(), "")
        self.assertEqual(await p.locator("#pgmCanvas").get_attribute("data-scene"), "avatar_live")

    async def test_steps_follow_the_receipts_and_skip_discards_pending_cut(self):
        p = self.page
        step = p.locator("#lessonStep")
        await nameplate(p, "其他人")
        self.assertIn("1 / 3", await step.inner_text())
        await nameplate(p, "林岚")
        self.assertIn("2 / 3", await step.inner_text())
        pending = await p.locator("#take").evaluate("""b => {b.click(); b.click();
            return [document.querySelector('#lessonStep').textContent, document.querySelector('#pgmCanvas').dataset.scene];}""")
        self.assertIn("2 / 3", pending[0])
        self.assertEqual(pending[1], "avatar_live")
        await p.locator('#pgmCanvas[data-scene="lower_third"]').wait_for()
        self.assertIn("3 / 3", await step.inner_text())
        await p.locator("#skipTask").click()
        self.assertEqual(await p.locator("#lessonTitle").inner_text(), "会中茶歇")
        self.assertIn("1 / 3", await step.inner_text())
        self.assertEqual(await p.locator("#pgmCanvas").get_attribute("data-scene"), "avatar_live")
        source = p.get_by_role("button", name="品牌待机")
        await source.click()
        await p.keyboard.press("Escape")
        self.assertTrue(await source.evaluate("e => document.activeElement === e"))
        await p.keyboard.press("Escape")
        self.assertTrue(await p.locator("#exitTitle").evaluate("e => document.activeElement === e"))
