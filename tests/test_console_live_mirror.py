"""Consolidated console live-preview mirror regressions.

The live preview must show the real stage page through the read-only viewer
channel, and must never pretend a schematic is on air when the stage is gone.
"""
import asyncio
import os
import unittest

from playwright.async_api import async_playwright, expect

from tests.test_director_guide import Show, PLAN


def deck_plan():
    deck = dict(id='c' * 32, title='年度工作简报', startPage=1, pages=3)
    return {**PLAN, 'cues': [{**PLAN['cues'][0], 'deck': deck}, *PLAN['cues'][1:]]}


class ConsoleLiveMirror(unittest.IsolatedAsyncioTestCase):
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

    async def test_live_stage_online_shows_real_monitor_iframe(self):
        show = Show(owner='me', saved=True, live=True)
        try:
            page = await show.open(self.browser, (1440, 900))
            show.release.set()
            await expect(page.locator('#guideMode')).to_have_text('会议进行中')
            frame = page.locator('#guideLive')
            await expect(frame).to_be_visible()
            await expect(page.locator('#guideSurfaceTag')).to_have_text('当前环节 · 已上屏')
            src = await frame.evaluate('e => e.src')
            self.assertRegex(src, r'^https://novice\.test/kunyu/index\.html\?role=viewer&director_monitor=1')
            # 示意层与私有翻页在真实画面激活时让位。
            await expect(page.locator('#guideArt')).to_be_hidden()
            await expect(page.locator('#guideCard')).to_be_hidden()
            await expect(page.locator('#agendaProgrammeStage')).to_be_hidden()
            await expect(page.locator('#guideDeckPager')).to_be_hidden()
            self.assertEqual(show.writes, [])
            self.assertEqual([e for e in show.errors if e != ('unmapped request', 'api/show/rehearsal-plan')], [])
        finally:
            await self.close(show)

    async def test_live_background_stage_keeps_real_mirror(self):
        show = Show(owner='me', saved=True, live=True)
        original = show.state

        def background():
            state = original()
            state['stage'] = dict(state['stage'], viewport=dict(visible=False, width=1920, height=1080))
            return state

        show.state = background
        try:
            page = await show.open(self.browser, (1440, 900))
            show.release.set()
            await expect(page.locator('#guideMode')).to_have_text('会议进行中')
            await expect(page.locator('#guideLive')).to_be_visible()
            await expect(page.locator('#guideSurfaceTag')).to_have_text('后台大屏 · 实况')
            self.assertNotIn('大屏离线', await page.locator('#guideSurfaceTag').text_content())
        finally:
            await self.close(show)

    async def test_live_deck_mirror_hides_private_pager(self):
        show = Show(owner='me', saved=True, live=True, custom=deck_plan())
        try:
            page = await show.open(self.browser, (1440, 900))
            show.release.set()
            await expect(page.locator('#guideLive')).to_be_visible()
            await expect(page.locator('#guideDeckPager')).to_be_hidden()
            self.assertEqual(show.writes, [])
        finally:
            await self.close(show)

    async def test_live_stage_offline_falls_back_and_never_claims_onair(self):
        show = Show(owner='me', saved=True, live=True)
        original = show.state

        def offline():
            state = original()
            state['stage'] = dict(state['stage'], online=False, stale=True)
            return state

        show.state = offline
        try:
            page = await show.open(self.browser, (1440, 900))
            show.release.set()
            await expect(page.locator('#guideMode')).to_have_text('会议进行中')
            await expect(page.locator('#guideSurfaceTag')).to_have_text('大屏离线 · 示意')
            await expect(page.locator('#guideLive')).to_have_count(0)
            self.assertNotIn('已上屏', await page.locator('#guideSurfaceTag').text_content())
        finally:
            await self.close(show)

    async def test_stage_going_offline_tears_down_iframe(self):
        show = Show(owner='me', saved=True, live=True)
        original = show.state
        try:
            page = await show.open(self.browser, (1440, 900))
            show.release.set()
            await expect(page.locator('#guideLive')).to_be_visible()
            await expect(page.locator('#guideSurfaceTag')).to_have_text('当前环节 · 已上屏')

            def offline():
                state = original()
                state['stage'] = dict(state['stage'], online=False, stale=True)
                return state

            show.state = offline
            await page.evaluate('KunyuRehearsal.freshState()')
            await expect(page.locator('#guideLive')).to_have_count(0)
            await expect(page.locator('#guideSurfaceTag')).to_have_text('大屏离线 · 示意')
            await expect(page.locator('#guideSurface')).to_be_visible()
        finally:
            await self.close(show)

    async def test_local_stage_iframe_blocks_second_viewer_iframe(self):
        show = Show(owner='me', saved=True, live=True)
        try:
            page = await show.open(self.browser, (1440, 900))
            show.release.set()
            await expect(page.locator('#guideLive')).to_be_visible()
            await page.evaluate("""() => {
                const f = document.createElement('iframe');
                f.id = 'localStage';
                document.body.append(f);
                window.KunyuDirectorGuide.sync();
            }""")
            await expect(page.locator('#guideLive')).to_have_count(0)
        finally:
            await self.close(show)

    async def test_preview_audio_button_defaults_off_and_toggles_iframe(self):
        show = Show(owner='me', saved=True, live=True)
        try:
            page = await show.open(self.browser, (1440, 900))
            show.release.set()
            await expect(page.locator('#guideLive')).to_be_visible()
            btn = page.locator('#guideLiveAudio')
            await expect(btn).to_be_visible()
            await expect(btn).to_have_text('开启预览声音')
            await expect(btn).to_have_attribute('aria-pressed', 'false')
            await btn.click()
            await expect(btn).to_have_text('预览声音：开')
            await expect(btn).to_have_attribute('aria-pressed', 'true')
            await expect(btn).to_have_attribute('title', '点击关闭编导台预览声音')
            frame = await (await page.query_selector('#guideLive')).content_frame()
            await frame.wait_for_function("window.__directorMsgs.some(m => m.type === 'monitor-audio' && m.on === true)")
            await btn.click()
            await expect(btn).to_have_text('开启预览声音')
            await expect(btn).to_have_attribute('aria-pressed', 'false')
            await frame.wait_for_function("window.__directorMsgs.some(m => m.type === 'monitor-audio' && m.on === false)")
        finally:
            await self.close(show)

    async def test_live_mirror_can_be_disabled_for_rollback(self):
        show = Show(owner='me', saved=True, live=True)
        try:
            page = await show.open(self.browser, (1440, 900),
                                    entry='https://novice.test/kunyu/console-next.html?rehearsal=1&remote=1&output=local&live_mirror=0')
            show.release.set()
            await expect(page.locator('#guideMode')).to_have_text('会议进行中')
            await expect(page.locator('#guideLive')).to_have_count(0)
            await expect(page.locator('#guideSurfaceTag')).to_have_text('大屏离线 · 示意')
        finally:
            await self.close(show)


if __name__ == '__main__':
    unittest.main()
