"""Real, isolated browser; inspect geometry and hit targets, not just guide strings."""
import unittest
from urllib.parse import urlsplit

from tests import test_console_stage_safety as safety


@unittest.skipIf(safety.async_playwright is None, "Playwright required")
class SpotlightTour(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.writes = []
        await safety.ConsoleSafety.asyncSetUp(self)
        self.writes.clear()  # fixture explicitly claimed control; nothing else may write

    async def route(self, route):
        if route.request.method not in ("GET", "HEAD"):
            self.writes.append((route.request.method, route.request.url))
        path = urlsplit(route.request.url)
        if path.hostname == "console.test" and path.path in {
                "/assets/theme.css", "/assets/theme.js", "/assets/kutai-logo-white.png", "/assets/kutai-logo.png",
                "/assets/js/stage-sidebar.js", "/vendor/markdown-it/15.0.3/markdown-it.umd.min.js"}:
            return await route.fulfill(path=str(safety.WEB / path.path[1:]))
        await safety.ConsoleSafety.route(self, route)

    async def geometry(self, current, width):
        # set_viewport_size resolves before the next rendered resize; check the
        # dimensions the operator sees, not stale bounds between two frames.
        await self.page.evaluate("() => new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)))")
        # Verify actual paint stacking: the control is not covered by the shade or tip.
        result = await self.page.locator("#" + current).evaluate("""b => {
          const stop=b.closest('[data-spot-stop]'), tip=document.querySelector('#practiceCoach');
          const r=b.getBoundingClientRect(), t=tip.getBoundingClientRect();
          const point=document.elementFromPoint(r.left+r.width/2,r.top+r.height/2);
          return {bound:!!stop && stop.contains(tip), active:stop?.dataset.current,
            click:b.contains(point), vertical:t.top >= r.bottom-1 && t.top-r.bottom < 75,
            view:r.top>=0 && r.bottom<=innerHeight+1 && t.bottom<=innerHeight+1,
            x:t.left>=-1 && t.right<=innerWidth+1 && document.documentElement.scrollWidth<=innerWidth+1,
            described:b.getAttribute('aria-describedby'), narrow:innerWidth};
        }""")
        self.assertEqual(result, {"bound": True, "active": "true", "click": True,
                                  "vertical": True, "view": True, "x": True,
                                  "described": "practiceStep practiceHint", "narrow": width}, current)
        self.assertTrue(await self.page.locator("#practiceFloor").evaluate(
            "e => parseFloat(getComputedStyle(e,'::before').opacity)>0.4"))
        self.assertTrue(await self.page.locator("#btnPanic").is_visible())
        self.assertTrue(await self.page.locator("#programSync").is_visible())

    async def run_journey(self, width, keyboard=False):
        p = self.page
        await p.set_viewport_size({"width": width, "height": 844})
        await p.emulate_media(reduced_motion="reduce")
        self.assertFalse(await p.locator("#directorPractice").is_visible())
        before = self.state.snapshot()
        await p.locator("#practiceStart").click()
        self.assertTrue(await p.locator("#practiceFloor").count())
        for i, name in enumerate(["practicePickGuest", "practicePreview", "practiceTake", "practiceCheck", "practiceWithdraw"]):
            await self.geometry(name, width)
            self.assertEqual(await p.locator("#practiceProgress [aria-current=step]").count(), 1)
            if i == 0:
                await p.locator("#practicePickHold").click()
                self.assertIn("不是嘉宾名牌", await p.locator("#practiceHint").inner_text())
                self.assertTrue(await p.locator("#practicePickGuest").is_visible())
            if i == 3:
                await p.locator("#practiceWrong").click()
                self.assertIn("模拟观众屏", await p.locator("#practiceHint").inner_text())
            if keyboard:
                await p.locator("#" + name).focus()
                await p.keyboard.press("Shift+Enter")
                self.assertIn(f"{i+1} / 5", await p.locator("#practiceStep").inner_text())
                await p.keyboard.press("Enter")
            else:
                await p.locator("#" + name).click()
        self.assertIn("练习完成", await p.locator("#practiceStep").inner_text())
        self.assertIn("主持人", await p.locator("#practicePgm").inner_text())
        self.assertEqual(self.writes, [])
        after = self.state.snapshot()
        for k in ("revision", "preview", "program", "graphic"):
            self.assertEqual(after[k], before[k], k)
        self.assertEqual(self.errors, [])

    async def test_desktop_click_all_five_hit_targets(self):
        await self.run_journey(1440)

    async def test_phone_keyboard_complete_all_five(self):
        await self.run_journey(390, keyboard=True)

    async def test_skip_resume_back_restart_resize_and_escape(self):
        p=self.page
        await p.locator("#practiceStart").click()
        self.assertTrue(await p.locator("#practiceFloor").count())
        await p.locator("#practicePickGuest").click()
        await p.locator("#practiceCoachToggle").click()
        self.assertEqual(await p.locator("#practiceFloor").get_attribute("data-spotlight"), "false")
        self.assertIn("2 / 5", await p.locator("#practiceStep").inner_text())
        await p.locator("#practicePreview").click()
        await p.locator("#practiceCoachToggle").click()
        await p.set_viewport_size({"width": 390,"height": 844})
        await p.locator("#practiceTake").focus()
        await self.geometry("practiceTake",390)
        await p.locator("#practiceBack").click()
        self.assertIn("尚未", await p.locator("#practicePvw").inner_text())
        await p.locator("#practiceRestart").click()
        self.assertIn("1 / 5", await p.locator("#practiceStep").inner_text())
        await p.keyboard.press("Escape")
        self.assertTrue(await p.locator("#directorPractice").is_hidden())
        self.assertTrue(await p.locator("#practiceStart").evaluate("b=>b===document.activeElement"))
        self.assertEqual(self.writes, [])

    async def test_first_visit_read_only_never_claims_or_writes(self):
        # A completely fresh browser profile, while the existing fixture operator has a lease.
        ctx = await self.browser.new_context(viewport={"width":390,"height":844})
        self.addAsyncCleanup(ctx.close)
        p = await ctx.new_page()
        await p.route("**/*", self.route)
        before = self.state.snapshot()
        await p.goto("http://console.test/console.html?actor=practice-viewer")
        await p.wait_for_function("document.getElementById('leaseStatusText').textContent.includes('其他编导')")
        self.assertTrue(await p.locator("#directorPractice").is_hidden())
        await p.locator("#practiceStart").click()
        for selector in ["practicePickGuest","practicePreview","practiceTake","practiceCheck","practiceWithdraw"]:
            await p.locator("#" + selector).click()
        self.assertIn("练习完成", await p.locator("#practiceStep").inner_text())
        self.assertEqual(self.writes, [])
        after = self.state.snapshot()
        self.assertEqual(after["lease"]["id"],before["lease"]["id"])
        for k in ("revision","program","preview","graphic"):
            self.assertEqual(after[k],before[k],k)

    async def test_offline_custom_name_never_leaves_the_exercise(self):
        ctx = await self.browser.new_context(viewport={"width": 320, "height": 568})
        self.addAsyncCleanup(ctx.close)
        page = await ctx.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        await page.route("**/*", self.route)

        async def offline(route):
            if route.request.method not in ("GET", "HEAD"):
                self.writes.append((route.request.method, route.request.url))
            await route.fulfill(status=503, json={"msg": "offline fixture"})

        await page.route("**/api/**", offline)
        await page.goto("http://console.test/console.html?actor=offline-viewer")
        await page.locator("#practiceStart").click()
        await page.locator("#practicePickGuest").click()
        name = "甲乙丙丁戊己庚辛壬癸甲乙丙丁戊己"
        await page.get_by_role("textbox", name="练习嘉宾姓名").fill(name)
        await page.locator("#practicePreview").click()
        await page.locator("#practiceTake").click()
        self.assertIn(name, await page.locator("#practicePgm").inner_text())
        width = await page.evaluate("document.documentElement.scrollWidth")
        self.assertLessEqual(width, 321, await page.evaluate("""() => [...document.querySelectorAll('body *')]
            .filter(el => el.getBoundingClientRect().right > innerWidth + 1)
            .slice(0, 10).map(el => el.id || el.className || el.tagName)"""))
        await page.locator("#practiceCheck").click()
        await page.locator("#practiceWithdraw").click()
        self.assertIn("练习完成", await page.locator("#practiceStep").inner_text())
        await page.reload()
        self.assertTrue(await page.locator("#directorPractice").is_hidden())
        self.assertNotIn(name, await page.evaluate("JSON.stringify(localStorage) + JSON.stringify(sessionStorage)"))
        self.assertEqual(self.writes, [])
        self.assertEqual(errors, [])

    async def test_forced_colors_fallback_and_uncovered_safety_keys(self):
        p=self.page
        await p.emulate_media(forced_colors="active",reduced_motion="reduce")
        await p.locator("#practiceStart").click()
        self.assertTrue(await p.locator("#practiceFloor").evaluate(
            "e => getComputedStyle(e,'::before').opacity === '0'"))
        self.assertTrue(await p.locator('[data-spot-stop][data-current=true]').evaluate(
            "e => parseFloat(getComputedStyle(e).outlineWidth)>=2"))
        self.assertTrue(await p.locator("#practicePickGuest").evaluate(
            "e => getComputedStyle(e).transitionDuration==='0s' && e.getAttribute('aria-describedby').includes('practiceHint')"))
        for sel in ("#btnPanic","#programSync"):
            await p.locator(sel).scroll_into_view_if_needed()
            self.assertTrue(await p.locator(sel).evaluate("""e => {
                const r=e.getBoundingClientRect(), p=document.elementFromPoint(r.x+r.width/2,r.y+r.height/2);
                return e.contains(p) && !e.closest('#practiceFloor');
            }"""),sel)
        self.assertEqual(self.writes,[])
