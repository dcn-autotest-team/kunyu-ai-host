"""Browser-level operator path; all requests stay inside the in-memory ShowState fixture."""
import shutil
import subprocess
import unittest
from pathlib import Path

from tests import test_console_stage_safety as safety

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(shutil.which("node"), "the offline JS controller suite needs Node")
class DirectorController(unittest.TestCase):
    def test_offline_controller(self):
        subprocess.run(["node", "--test", str(ROOT / "tests/console_director.test.cjs")],
                       check=True, cwd=ROOT)


@unittest.skipIf(safety.async_playwright is None, "Playwright required")
class DirectorJourney(unittest.IsolatedAsyncioTestCase):
    # Real page and in-memory command service, identical to our stage safety checks.
    async def asyncSetUp(self):
        self.commands = []
        await safety.ConsoleSafety.asyncSetUp(self)

    async def route(self, route):
        if route.request.url.endswith("/api/show/command"):
            self.commands.append(route.request.post_data_json["action"])
        await safety.ConsoleSafety.route(self, route)

    async def test_first_visit_preview_take_verify_and_clear(self):
        page = self.page
        # Fixture acquires the lease through the ordinary button. No other startup command.
        self.assertEqual(self.commands, ["lease_acquire"])
        await page.locator("#directorGuideNext").press("Shift+Enter")
        await page.locator("#directorGuideNext").click()
        self.assertIn("嘉宾名牌", await page.locator("#directorGuideText").inner_text())
        await page.locator("#directorMode").select_option("expert")
        self.assertTrue(await page.locator(".trace-strip").is_visible())
        await page.locator("#directorMode").select_option("normal")
        self.assertFalse(await page.locator(".trace-strip").is_visible())
        self.assertEqual(self.commands, ["lease_acquire"])
        await page.locator("#directorGuideClose").click()
        # A normal scene: dirty editing cannot cut; PVW and PGM are independent.
        await page.locator('.source[data-scene="lower_third"]').click()
        await page.locator("#pvName").fill("测试嘉宾")
        self.assertTrue(await page.locator("#btnTake").is_disabled())
        await page.locator("#btnPreviewSet").click()
        await page.wait_for_function("!document.querySelector('#btnTake').disabled")
        self.assertNotEqual(self.state.snapshot()["program"]["scene"], "lower_third")
        await page.locator("#btnTake").click()
        await page.wait_for_function("document.querySelector('#programSync').textContent.includes('等待舞台确认')")
        self.applied = self.state.snapshot()["revision"]
        await page.wait_for_function("document.querySelector('#programSync').textContent === '舞台已应用'")
        self.assertEqual(self.state.snapshot()["program"]["data"]["name"], "测试嘉宾")
        # DSK overlay is separate from scene TAKE; clear must not undo that scene.
        await page.locator("#btnGraphicSource").click()
        await page.locator("#graphicText").fill("演示资料 A")
        await page.locator("#btnGraphicPreview").click()
        await page.wait_for_function("!document.querySelector('#btnGraphicTake').disabled")
        await page.locator("#graphicText").fill("演示资料 B")
        self.assertTrue(await page.locator("#btnGraphicTake").is_disabled())
        await page.locator("#btnGraphicPreview").click()
        await page.locator("#btnGraphicTake").click()
        await page.locator("#btnGraphicSource").click()
        await page.locator("#btnGraphicClear").click()
        await page.wait_for_function("document.querySelector('#consoleDrawer').hidden")
        snapshot = self.state.snapshot()
        self.assertIsNone(snapshot["graphic"]["program"])
        self.assertIsNone(snapshot["graphic"]["preview"])
        self.assertEqual(snapshot["program"]["scene"], "lower_third")
        self.assertEqual([c for c in self.commands if c != "lease_renew"],
                         ["lease_acquire", "preview_set", "take", "graphic_preview",
                          "graphic_preview", "graphic_take", "graphic_clear"])
        self.assertFalse(self.errors)

    async def test_small_viewport_safety_and_preferences(self):
        await self.page.set_viewport_size({"width": 390, "height": 844})
        await self.page.locator("#directorMode").select_option("expert")
        await self.page.locator("#directorGuideClose").click()
        await self.page.reload()
        self.assertEqual(await self.page.locator("#directorMode").input_value(), "expert")
        self.assertFalse(await self.page.locator("#directorGuide").is_visible())
        await self.page.locator("#directorGuideToggle").click()
        for sel in ["#directorGuideNext", "#btnPanic", "#btnFtb", "#programSync"]:
            self.assertTrue(await self.page.locator(sel).is_visible(), sel)
        self.assertTrue(await self.page.evaluate(
            "document.documentElement.scrollWidth <= window.innerWidth + 1"))
