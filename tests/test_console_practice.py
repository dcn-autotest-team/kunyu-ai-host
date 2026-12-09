"""Offline rendered desk. Only the in-memory ShowState fixture is allowed to answer HTTP."""
import unittest

from tests import test_console_stage_safety as safety
from tests.console_rehearsal_fixture import URL, nameplate, observe_lesson


@unittest.skipIf(safety.async_playwright is None, "Playwright required")
class PracticeDesk(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.writes = []
        await safety.ConsoleSafety.asyncSetUp(self)

    async def route(self, route):
        if route.request.method not in ("GET", "HEAD"):
            self.writes.append((route.request.url, route.request.post_data))
        await safety.ConsoleSafety.route(self, route)

    async def test_armed_expert_launches_and_closes_lesson_without_touching_live_lease(self):
        live = self.page
        await live.locator("#directorMode").select_option("expert")
        await live.locator('.source[data-scene="lower_third"]').click()
        await live.locator("#pvName").fill("实际备播")
        await live.locator("#btnPreviewSet").click()
        await live.locator("#btnTake:enabled").wait_for()
        before, writes = self.state.snapshot(), len(self.writes)
        faults = []
        await observe_lesson(live.context, faults)
        entry = live.get_by_role("link", name="练一次切播")
        self.assertEqual(await entry.get_attribute("target"), "_blank")
        async with live.context.expect_page() as opened:
            await entry.press("Enter")
        lesson = await opened.value
        await lesson.wait_for_url(URL)
        self.assertTrue(await lesson.evaluate("window.opener === null"))
        await nameplate(lesson, "林岚")
        await lesson.keyboard.press("Shift+Enter")
        self.assertEqual(await lesson.evaluate("document.activeElement.id"), "take")
        await lesson.keyboard.press("Enter")
        await lesson.locator('#pgmCanvas[data-scene="lower_third"]').wait_for()
        await lesson.get_by_role("button", name="退出彩排").click()
        await lesson.get_by_role("heading", name="已退出彩排").wait_for()
        await lesson.reload()
        self.assertTrue(await lesson.locator("#take").is_disabled())
        await lesson.close()
        after = self.state.snapshot()
        for key in ("revision", "program", "preview", "graphic"):
            self.assertEqual(after[key], before[key], key)
        self.assertEqual(after["lease"]["id"], before["lease"]["id"])
        self.assertEqual(self.writes[writes:], [])
        self.assertFalse(faults)

        # Positive control: the exact same shortcut CAN cut the armed fixture's real cue.
        await live.locator("#directorOutput").focus()
        await live.keyboard.press("Shift+Enter")
        await live.wait_for_function("document.getElementById('programSync').textContent.includes('等待舞台确认')")
        self.assertEqual(self.state.snapshot()["program"]["data"]["name"], "实际备播")
        self.assertEqual(len(self.writes), writes + 1)
        self.assertFalse(self.errors)

    async def test_other_operator_can_rehearse_without_claiming_or_releasing_anything(self):
        before, writes = self.state.snapshot(), len(self.writes)
        ctx = await self.browser.new_context()
        self.addAsyncCleanup(ctx.close)
        faults = []
        await observe_lesson(ctx, faults)
        page = await ctx.new_page()
        await page.route("**/*", self.route)
        await page.goto("http://console.test/console.html?actor=observer")
        await page.wait_for_function("document.getElementById('leaseStatusText').textContent.includes('其他编导')")
        async with ctx.expect_page() as opened:
            await page.get_by_role("link", name="练一次切播").click()
        lesson = await opened.value
        await nameplate(lesson, "练习用姓名")
        await lesson.locator("#take").click()
        await lesson.locator('#pgmCanvas[data-scene="lower_third"]').wait_for()
        await lesson.close()
        after = self.state.snapshot()
        self.assertEqual(self.writes[writes:], [])
        self.assertEqual(after["lease"]["id"], before["lease"]["id"])
        for key in ("revision", "program", "preview", "graphic"):
            self.assertEqual(after[key], before[key], key)
        self.assertFalse(faults)

    async def test_offline_desk_with_old_lease_record_can_still_open_static_lesson(self):
        ctx = await self.browser.new_context()
        self.addAsyncCleanup(ctx.close)
        faults, unavailable = [], []
        await observe_lesson(ctx, faults)
        await ctx.add_init_script("""if (location.pathname === '/console.html') {
            localStorage.setItem('kunyu_show_actor_v1','offline');
            localStorage.setItem('kunyu_show_lease_v1', JSON.stringify({id:'expired-fixture',actor:'offline',at:Date.now()}));
        }""")
        page = await ctx.new_page()
        await page.route("**/*", self.route)

        async def offline(route):
            unavailable.append(route.request.method)
            await route.fulfill(status=503, json={"msg": "offline fixture"})

        await page.route("**/api/**", offline)
        async with page.expect_response(lambda r: r.url.endswith("/api/show/state") and r.status == 503):
            await page.goto("http://console.test/console.html?actor=offline&note=fixture")
        saved = await page.evaluate("JSON.stringify(localStorage)")
        async with ctx.expect_page() as opened:
            await page.get_by_role("link", name="练一次切播").click()
        lesson = await opened.value
        await lesson.wait_for_url(URL)
        self.assertEqual(await lesson.evaluate("document.referrer"), "")
        await nameplate(lesson, "林岚")
        await lesson.locator("#take").click()
        await lesson.locator('#pgmCanvas[data-scene="lower_third"]').wait_for()
        await lesson.locator("#rollback").click()
        await lesson.locator("#nextLesson").wait_for()
        await lesson.close()
        self.assertTrue(all(method in ("GET", "HEAD") for method in unavailable), unavailable)
        self.assertEqual(await page.evaluate("JSON.stringify(localStorage)"), saved)
        self.assertFalse(faults)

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
            self.assertEqual(await page.locator("#extraSignals > summary").is_visible(), mode == "normal")
            self.assertEqual(await page.locator("#stateRecording").is_visible(), mode == "expert")
            self.assertEqual(await page.locator("#expertDetails > summary").is_visible(), mode == "expert")
            for selector in ["#eventLogPanel", ".trace-strip", ".cue-sheet"]:
                self.assertTrue(await page.locator(selector).is_hidden(), selector)
            if mode == "expert":
                await page.locator("#expertDetails > summary").press("Enter")
                for selector in ["#eventLogPanel", ".trace-strip", ".cue-sheet"]:
                    self.assertTrue(await page.locator(selector).is_visible(), selector)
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

