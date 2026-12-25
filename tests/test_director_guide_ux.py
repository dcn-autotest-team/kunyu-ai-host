"""Simple-desk UX regressions: rehearsal badge, timing, script fade, agenda sheet and safe actions."""
import asyncio, os, re, time, unittest
from playwright.async_api import async_playwright, expect
from tests.test_director_guide import Show, PLAN, ACTIVE


def long_plan():
    long = '开场致辞串词，继续说明本环节的安排和提醒。\n' * 80
    cues = [{**cue, 'content': long if i == 0 else cue['title'] + '串词'}
            for i, cue in enumerate(PLAN['cues'])]
    return {**PLAN, 'cues': cues}


class DirectorGuideUx(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.pw = await async_playwright().start()
        self.addAsyncCleanup(self.pw.stop)
        self.browser = await self.pw.chromium.launch(
            executable_path=os.getenv('KUNYU_TEST_CHROMIUM') or None)
        self.addAsyncCleanup(self.browser.close)

    async def close(self, show):
        show.release.set()
        show.allow_opening.set()
        if hasattr(show, 'context'):
            await show.context.close()

    async def test_local_rehearsal_badge_agenda_and_primary_action(self):
        show = Show(owner='me', saved=False)
        try:
            page = await show.open(self.browser, (390, 844))
            await expect(page.locator('#guideMode')).to_have_text('演练中')
            await expect(page.locator('#guidePosition')).to_have_role('button')
            await expect(page.locator('#guidePosition')).to_have_attribute('aria-haspopup', 'dialog')
            await expect(page.locator('#guideTiming')).to_contain_text('预计')
            await expect(page.locator('#guideSurfaceTag')).to_contain_text('待切换')
            # Rehearsal is paper/ink, not the live red; the normal action is not a red danger button.
            mode_color = await page.locator('#guideMode').evaluate('e => getComputedStyle(e).color')
            self.assertNotEqual(mode_color, 'rgb(200, 30, 43)')
            next_bg = await page.locator('#guideNext').evaluate('e => getComputedStyle(e).backgroundColor')
            self.assertNotIn('215, 0, 27', next_bg)
            # Top bar: captions is a switch-like chip; interrupt carries an icon but keeps its name.
            cap_track = await page.locator('#guideCaptions').evaluate(
                "e => getComputedStyle(e, '::before').backgroundImage")
            self.assertIn('radial-gradient', cap_track)
            await expect(page.locator('#guideInterrupt')).to_have_text('打断播报')
            await expect(page.locator('#guideInterrupt svg')).to_have_count(1)
            await expect(page.locator('#guideCueEdit')).to_be_visible()
            await expect(page.locator('#guideCueEdit')).to_have_text('改台词')
            # Onboarding collapses to a compact help button in the console.
            await expect(page.locator('.kon-launcher')).to_have_text('?')
            # Position opens a read-only agenda sheet; choosing a row previews without stage writes.
            await page.locator('#guidePosition').click()
            dialog = page.locator('#guideAgendaDialog')
            await expect(dialog).to_be_visible()
            rows = dialog.locator('#guideAgendaList button')
            await expect(rows.first).to_be_visible()
            self.assertGreaterEqual(await rows.count(), 2)
            await rows.nth(1).click()
            await expect(dialog).to_be_hidden()
            await expect(page.locator('#guidePosition')).to_contain_text('第 02／')
            # The hero "..." shortcut expands the existing detailed actions.
            await page.locator('#guideMore').click()
            await expect(page.locator('#guideDetails')).to_have_js_property('open', True)
            self.assertEqual(show.writes, [])
            self.assertEqual([e for e in show.errors if e != ('unmapped request', 'api/show/rehearsal-plan')], [])
            self.assertLessEqual(await page.evaluate('document.documentElement.scrollWidth - innerWidth'), 1)
        finally:
            await self.close(show)

    async def test_long_script_fade_and_timing_on_narrow_screen(self):
        show = Show(owner='me', saved=True, fault='healthy', custom=long_plan())
        try:
            page = await show.open(self.browser, (390, 844))
            await expect(page.locator('#guideScriptTitle')).to_have_text('计划台词')
            await expect(page.locator('#guideTiming')).to_contain_text('预计 5 分钟')
            await expect(page.locator('#guideTiming')).to_contain_text('全场计划 25:00')
            await expect(page.locator('#guideSurfaceTag')).to_have_text('计划画面 · 待切换')
            script = page.locator('#guideScript')
            clipped = await script.evaluate('e => e.scrollHeight > e.clientHeight + 2')
            self.assertTrue(clipped, 'fixture script should overflow the narrow panel')
            await expect(page.locator('#guideScriptFade')).to_be_visible()
            await script.evaluate('e => { e.scrollTop = e.scrollHeight; e.dispatchEvent(new Event("scroll")); }')
            await expect(page.locator('#guideScriptFade')).to_be_hidden()
            await expect(page.locator('#guideScript')).to_be_visible()
            self.assertEqual(show.writes, [])
            self.assertEqual(show.errors, [])
        finally:
            await self.close(show)

    async def test_live_timing_surface_relation_and_next_confirmation_hint(self):
        now = time.time()
        show = Show(owner='me', saved=True, live=True)
        show.host_timing = {
            'started_at': now - 600,
            'item_started_at': now - 125,
            'item_elapsed_sec': 125,
            'item_remaining_sec': 775,
        }
        try:
            page = await show.open(self.browser, (390, 844))
            show.release.set()
            await expect(page.locator('#guideMode')).to_have_text('会议进行中')
            await expect(page.locator('#guideSurfaceTag')).to_have_text('当前环节 · 已上屏')
            await expect(page.locator('#guideTiming')).to_contain_text(re.compile(r'本环节 02:\d\d / 05:00'))
            await expect(page.locator('#guideTiming')).to_contain_text(re.compile(r'剩余 12:\d\d'))
            await expect(page.locator('#guideTiming')).to_contain_text(re.compile(r'全场 10:\d\d'))
            await expect(page.locator('#guideNextHint')).to_contain_text('确认后才切换观众画面')
            await expect(page.locator('#guideNext')).to_have_text('下一步：季度回顾')
            # Live agenda is inspect-only; only the current cue stays enabled.
            await page.locator('#guidePosition').click()
            rows = page.locator('#guideAgendaList button')
            await expect(rows.nth(0)).to_be_enabled()
            await expect(rows.nth(1)).to_be_disabled()
            await page.locator('#guideAgendaClose').click()
            # Interrupt keeps the red danger treatment; ordinary next does not.
            next_bg = await page.locator('#guideNext').evaluate('e => getComputedStyle(e).backgroundColor')
            self.assertNotIn('215, 0, 27', next_bg)
            await page.locator('#guideInterrupt').click()
            confirm = page.locator('#guideInterruptConfirm')
            await expect(confirm).to_be_visible()
            self.assertEqual(await confirm.evaluate('e => getComputedStyle(e).backgroundColor'), 'rgb(200, 30, 43)')
            await page.locator('#guideInterruptCancel').click()
            self.assertEqual([e for e in show.errors if e != ('unmapped request', 'api/show/rehearsal-plan')], [])
            self.assertLessEqual(await page.evaluate('document.documentElement.scrollWidth - innerWidth'), 1)
        finally:
            await self.close(show)


if __name__ == '__main__':
    unittest.main()
