"""Offline rendered desk. Only the in-memory ShowState fixture is allowed to answer HTTP."""
import unittest

from tests import test_console_stage_safety as safety


@unittest.skipIf(safety.async_playwright is None, "Playwright required")
class PracticeDesk(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.writes = []
        await safety.ConsoleSafety.asyncSetUp(self)

    async def route(self, route):
        if route.request.method not in ("GET", "HEAD"):
            self.writes.append((route.request.url, route.request.post_data))
        await safety.ConsoleSafety.route(self, route)

    async def test_first_task_at_phone_width_and_keyboard_escape(self):
        page = self.page
        await page.set_viewport_size({"width": 390, "height": 844})
        before = self.state.snapshot()
        n_writes = len(self.writes)
        await page.locator("#practiceStart").press("Enter")
        for selector in ["#practicePickGuest", "#practicePreview", "#practiceTake", "#practiceCheck", "#practiceWithdraw"]:
            self.assertTrue(await page.locator(selector).evaluate("(b) => b === document.activeElement"))
            await page.keyboard.press("Shift+Enter")
            self.assertTrue(await page.locator(selector).is_visible())
            await page.keyboard.press("Enter")
        self.assertIn("练习完成", await page.locator("#practiceStep").inner_text())
        self.assertIn("主持人", await page.locator("#practicePgm").inner_text())
        self.assertTrue(await page.locator("#btnPanic").is_visible())
        self.assertTrue(await page.locator("#programSync").is_visible())
        self.assertFalse(await page.locator("#btnTake").is_visible())
        self.assertTrue(await page.evaluate("document.documentElement.scrollWidth <= innerWidth+1"))
        await page.keyboard.press("Escape")
        self.assertTrue(await page.locator("#directorPractice").is_hidden())
        self.assertTrue(await page.locator("#practiceStart").evaluate("(b) => b === document.activeElement"))
        after = self.state.snapshot()
        for k in ("program", "preview", "graphic", "revision"):
            self.assertEqual(after[k], before[k])
        self.assertEqual(self.writes[n_writes:], [])
        self.assertEqual(self.errors, [])

    async def test_mode_changes_composition_without_disarming_or_cutting(self):
        page = self.page
        await page.locator('.source[data-scene="lower_third"]').click()
        await page.locator("#pvName").fill("现场核对")
        await page.locator("#btnPreviewSet").click()
        await page.wait_for_function("!document.getElementById('btnTake').disabled")
        before = self.state.snapshot()
        writes = len(self.writes)
        for mode in ("expert", "normal"):
            await page.locator("#directorMode").select_option(mode)
            self.assertEqual(await page.locator("#normalTask").is_visible(), mode == "normal")
            for selector in ["#eventLogPanel", ".trace-strip", ".cue-sheet"]:
                self.assertEqual(await page.locator(selector).is_visible(), mode == "expert", selector)
            for selector in ["#btnPanic", "#btnTake", "#programSync", "#btnGraphicSource"]:
                self.assertTrue(await page.locator(selector).is_visible(), selector)
        await page.locator("#directorOutput").focus()
        await page.keyboard.press("Shift+Enter")
        self.assertTrue(await page.locator("#btnTake").evaluate("(b) => b === document.activeElement"))
        self.assertEqual(self.writes[writes:], [])
        self.assertEqual(self.state.snapshot()["program"], before["program"])
        await page.keyboard.press("Enter")
        await page.wait_for_function("document.getElementById('programSync').textContent.includes('等待舞台确认')")
        self.assertEqual(self.state.snapshot()["program"]["data"]["name"], "现场核对")
        self.assertEqual(len(self.writes), writes + 1)
        self.applied = self.state.snapshot()["revision"]
        await page.wait_for_function("document.getElementById('normalReceipt').textContent.includes('舞台已应用')")
        self.assertEqual(self.errors, [])

