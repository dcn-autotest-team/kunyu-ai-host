"""Desktop simple-desk polish: timeline, warning strip, footer grouping and preview zoom."""
import asyncio, os, re, unittest
from playwright.async_api import async_playwright, expect
from tests.test_director_guide import Show


class DirectorGuideDesktop(unittest.IsolatedAsyncioTestCase):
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

    async def test_desktop_timeline_warning_footer_and_preview_zoom(self):
        show = Show(owner='me', saved=False)
        try:
            page = await show.open(self.browser, (1440, 900))
            await expect(page.locator('#guideRundownTotal')).to_have_text('共 3 小时')
            rows = page.locator('#guideRundown button[data-guide-cue]')
            await expect(rows).to_have_count(12)
            await expect(rows.nth(0)).to_contain_text('0:00 起')
            await expect(rows.nth(0)).to_contain_text('5 分钟')
            await expect(rows.nth(1)).to_contain_text('0:05 起')
            await expect(rows.nth(1)).to_contain_text('20 分钟')
            await expect(rows.nth(2)).to_contain_text('0:25 起')
            await expect(rows.nth(2)).to_contain_text('30 分钟')
            await expect(rows.nth(1)).to_have_class(re.compile(r'\bis-next\b'))
            badge = page.locator('#guideRundown .is-next .dg-cue-state')
            await expect(badge).to_have_text('下一项')
            self.assertEqual(await badge.evaluate("e => getComputedStyle(e).borderRadius"), '999px')
            self.assertNotEqual(await badge.evaluate("e => getComputedStyle(e).backgroundColor"),
                                'rgba(0, 0, 0, 0)')

            # The unconfirmed-plan hint becomes an amber strip anchored next to the action.
            status = page.locator('#guideStatus')
            await expect(status).to_have_attribute('data-tone', 'warn')
            await expect(status).to_contain_text('先修改并保存本场节目单')
            gap = await page.evaluate("""() => {
              const caption=document.querySelector('.dg-footer-caption').getBoundingClientRect();
              const button=document.querySelector('#guideNext');
              const b=button.getBoundingClientRect();
              const head=document.querySelector('#directorGuide .dg-head').getBoundingClientRect();
              const card=document.querySelector('#directorGuide .dg-card').getBoundingClientRect();
              return {inTop:!!button.closest('.dg-head'), buttonRight:b.right, headRight:head.right,
                captionBottom:caption.bottom, cardTop:card.top,
                statusLeft:document.querySelector('#guideStatus').getBoundingClientRect().left,
                captionLeft:caption.left};
            }""")
            self.assertTrue(gap['inTop'], gap)
            self.assertLessEqual(gap['buttonRight'], gap['headRight'] + 1, gap)
            self.assertLessEqual(gap['captionBottom'], gap['cardTop'] + 1, gap)
            self.assertGreaterEqual(gap['statusLeft'], gap['captionLeft'], gap)

            # Top bar right side: live tools, hairline, compact utility icons, primary action.
            header = await page.evaluate("""() => {
              const q=s=>document.querySelector(s), r=e=>e.getBoundingClientRect();
              const tools=q('.dg-head-tools'), utils=q('.dg-head-utils'), help=q('.kon-launcher'),
                clock=q('#dgClock'), theme=q('#dgThemeBtn'), next=q('#guideNext');
              return {helpInUtils:!!help&&help.parentElement===utils, helpInTools:!!help&&!!help.closest('.dg-head-tools'),
                helpW:help?r(help).width:0, helpH:help?r(help).height:0, sep:!!q('.dg-head-sep'),
                order:r(clock).left<r(help).left&&r(help).left<r(theme).left&&r(theme).right<=r(next).left,
                toolsH:r(tools).height, nextH:r(next).height};
            }""")
            self.assertTrue(header['helpInUtils'], header)
            self.assertFalse(header['helpInTools'], header)
            self.assertLessEqual(header['helpW'], 28.5, header)
            self.assertLessEqual(header['helpH'], 28.5, header)
            self.assertTrue(header['sep'], header)
            self.assertTrue(header['order'], header)
            self.assertLessEqual(header['toolsH'], 34, header)
            self.assertGreaterEqual(header['nextH'], 44, header)

            # Wide left rail and slightly wider script column; no horizontal overflow.
            layout = await page.evaluate("""() => {
              const list=document.querySelector('#directorGuide .dg-rundown').getBoundingClientRect();
              const content=document.querySelector('#directorGuide .dg-content').getBoundingClientRect();
              const stage=document.querySelector('#guideSurface').getBoundingClientRect();
              const copy=document.querySelector('#directorGuide .dg-copy').getBoundingClientRect();
              return {rail:list.width, gap:content.left-list.right, stage:stage.width, copy:copy.width,
                overflow:document.documentElement.scrollWidth-innerWidth};
            }""")
            self.assertGreaterEqual(layout['rail'], 220, layout)
            self.assertLessEqual(layout['overflow'], 1, layout)
            self.assertGreater(layout['stage'], layout['copy'], layout)

            # Preview zoom fills the viewport and Escape returns to the card.
            surface = page.locator('#guideSurface')
            await page.locator('#guideEnlarge').click()
            await expect(page.locator('#guideEnlarge')).to_have_attribute('aria-pressed', 'true')
            await expect(surface).to_have_class(re.compile(r'\bis-expanded\b'))
            box = await surface.bounding_box()
            self.assertEqual((round(box['x']), round(box['y']), round(box['width']), round(box['height'])),
                             (0, 0, 1440, 900))
            await page.keyboard.press('Escape')
            await expect(page.locator('#guideEnlarge')).to_have_attribute('aria-pressed', 'false')
            self.assertNotIn('is-expanded', await surface.get_attribute('class') or '')

            # Long next-step titles clamp inside the top bar instead of pushing it off-screen.
            long_next = await page.evaluate("""() => {
              const label=document.querySelector('#guideNext .dg-next-label');
              if (label) label.textContent='下一步：'+'很长的环节名称'.repeat(6);
              const next=document.querySelector('#guideNext').getBoundingClientRect();
              const head=document.querySelector('#dgTopbar').getBoundingClientRect();
              const l=document.querySelector('#guideNext .dg-next-label');
              return {w:next.width, right:next.right, headRight:head.right,
                clipped:!!l&&l.scrollWidth>l.clientWidth,
                overflow:document.documentElement.scrollWidth-innerWidth};
            }""")
            self.assertLessEqual(long_next['w'], 261, long_next)
            self.assertLessEqual(long_next['right'], long_next['headRight'], long_next)
            self.assertTrue(long_next['clipped'], long_next)
            self.assertLessEqual(long_next['overflow'], 1, long_next)

            # Narrow view still hides the timeline metadata without overflow.
            await page.set_viewport_size({'width': 390, 'height': 844})
            await expect(page.locator('#directorGuide .dg-cue-start').first).to_be_hidden()
            self.assertLessEqual(await page.evaluate('document.documentElement.scrollWidth-innerWidth'), 1)
            self.assertEqual(show.writes, [])
            self.assertEqual([e for e in show.errors if e != ('unmapped request', 'api/show/rehearsal-plan')], [])
        finally:
            await self.close(show)


if __name__ == '__main__':
    unittest.main()
