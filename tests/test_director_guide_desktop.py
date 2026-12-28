"""Desktop simple-desk polish: timeline, warning strip, footer grouping and preview zoom."""
import asyncio, os, re, unittest
from playwright.async_api import async_playwright, expect
from tests.test_director_guide import Show


class SlowPlanShow(Show):
    """Hold the server rehearsal plan so the initial sync gate is observable."""

    def __init__(self, *args, plan_delay=2.5, **kwargs):
        super().__init__(*args, **kwargs)
        self.plan_delay = plan_delay
        self.plan_requested = asyncio.Event()

    async def serve(self, route):
        url = route.request.url
        if 'api/show/rehearsal-plan' in url and route.request.method == 'GET':
            self.plan_requested.set()
            await asyncio.sleep(self.plan_delay)
        return await super().serve(route)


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

    async def test_diag_page_matches_prototype_layout(self):
        show = Show(owner='me', saved=False)
        show.metrics = {
            'server': {'hostname': 'kuntai', 'cpu': {'percent': 24}, 'memory': {'percent': 58},
                       'disk': {'percent': 93},
                       'npu': {'cards': [
                           {'id': 0, 'name': '910B4-1', 'health': 'OK', 'temp_c': 42, 'hbm_percent': 28, 'aicore_percent': 0},
                           {'id': 1, 'name': '910B4-1', 'health': 'OK', 'temp_c': 41, 'hbm_percent': 22, 'aicore_percent': 0},
                           {'id': 2, 'name': '910B4-1', 'health': 'OK', 'temp_c': 44, 'hbm_percent': 34, 'aicore_percent': 18},
                           {'id': 3, 'name': '910B4-1', 'health': 'OK', 'temp_c': 43, 'hbm_percent': 31, 'aicore_percent': 2},
                           {'id': 4, 'name': '910B4-1', 'health': 'OK', 'temp_c': 58, 'hbm_percent': 88, 'aicore_percent': 46},
                           {'id': 5, 'name': '910B4-1', 'health': 'OK', 'temp_c': 45, 'hbm_percent': 42, 'aicore_percent': 12},
                           {'id': 6, 'name': '910B4-1', 'health': 'OK', 'temp_c': 40, 'hbm_percent': 19, 'aicore_percent': 0},
                           {'id': 7, 'name': '910B4-1', 'health': 'OK', 'temp_c': 41, 'hbm_percent': 21, 'aicore_percent': 0},
                       ]}},
            'links': [
                {'key': 'app', 'name': '应用服务', 'status': 'up', 'latency_ms': 14},
                {'key': 'render', 'name': '数字人渲染', 'status': 'up', 'latency_ms': 5},
                {'key': 'tts', 'name': 'TTS 语音合成', 'status': 'up', 'latency_ms': 6},
                {'key': 'asr', 'name': 'ASR 语音识别', 'status': 'degraded', 'latency_ms': 5},
                {'key': 'llm', 'name': 'LLM 大模型', 'status': 'down', 'latency_ms': None},
            ],
            'meeting': {'host': {'last_text': ''}},
        }
        try:
            page = await show.open(self.browser, (1440, 900))
            await page.locator('#dgSbOps > summary').click()
            await page.locator('[data-dg-nav="diag"]').click()
            diag = page.locator('#dgDiagView')
            await expect(diag.locator('.doc-title')).to_have_text('系统与算力诊断')
            await expect(page.locator('#dgDiagKicker')).to_have_text('实时状态 · 硬件遥测')
            await expect(page.locator('#dgDiagMeta')).to_have_text('只看异常：5 条链路与 8 张卡的显存水位。')
            await expect(page.locator('#dgDiagRefresh')).to_be_visible()
            await expect(page.locator('#dgSvcMeta')).to_have_text('3 在线 · 1 待命 · 1 未连')
            await expect(page.locator('#dgSvcList')).to_contain_text('控制面')
            await expect(page.locator('#dgSvcList')).to_contain_text('未连接')
            await expect(page.locator('#dgNpuTitle')).to_have_text('NPU 算力 · 8 卡')
            await expect(page.locator('#dgNpuMeta')).to_have_text('卡 4 显存告警')
            self.assertEqual(await page.locator('#directorGuide .host-bars').count(), 0)
            layout = await page.evaluate("""() => {
              const tile=document.querySelector('.npu-tile');
              const line=tile.querySelector('.npu-line');
              const track=line.querySelector('.bar-track');
              const top=tile.querySelector('.npu-top');
              const ts=getComputedStyle(tile);
              return {tileW:tile.getBoundingClientRect().width,
                      lineW:line.getBoundingClientRect().width,
                      trackW:track.getBoundingClientRect().width,
                      align:ts.alignItems, justify:ts.justifyContent,
                      topJustify:getComputedStyle(top).justifyContent,
                      cols:getComputedStyle(document.querySelector('#dgNpuGrid')).gridTemplateColumns.split(' ').length};
            }""")
            self.assertEqual(layout['cols'], 4, layout)
            self.assertEqual(layout['align'], 'stretch', layout)
            self.assertEqual(layout['topJustify'], 'space-between', layout)
            self.assertLess(layout['tileW'], layout['lineW'] + 40, layout)
            self.assertGreater(layout['trackW'], 24, layout)
            tile4 = page.locator('.npu-tile[data-dg-npu="4"]')
            await expect(tile4.locator('.npu-flag')).to_have_text('高显存')
            await expect(tile4).to_have_class(re.compile(r'\bis-crit\b'))
            before = len(show.metrics_calls)
            await page.locator('#dgDiagRefresh').click()
            for _ in range(20):
                if len(show.metrics_calls) > before:
                    break
                await asyncio.sleep(0.1)
            self.assertGreater(len(show.metrics_calls), before)
            self.assertIn('refresh=1', show.metrics_calls[-1])
        finally:
            await self.close(show)

    async def test_graphic_quick_bar_states_and_open_docs(self):
        show = Show(owner='me', saved=False)
        page = await show.open(self.browser, (1440, 900))
        try:
            bar = page.locator('#dgGraphicBar')
            await expect(bar).to_be_hidden()
            await expect(page.locator('#dgDockGraphic')).to_be_visible()
            await expect(page.locator('#dgDockGraphic')).to_have_text('推送资料…')

            original = show.state
            def with_live_deck():
                s = original()
                s['graphic'] = {
                    'preview': None,
                    'program': {
                        'id': 'deck-1', 'kind': 'deck', 'title': '年度规划汇报',
                        'page': 2, 'pages': 5, 'rundown_id': s.get('lease', {}).get('rundown_id') or '',
                    },
                }
                return s
            show.state = with_live_deck
            await page.evaluate('KunyuRehearsal.freshState()')
            await expect(page.locator('#dgGraphicDot')).to_be_visible()
            await expect(page.locator('#dgGraphicLabel')).to_contain_text('文稿 · 年度规划汇报')
            await expect(page.locator('#dgGraphicPage')).to_have_text('第 2 / 5 页')
            await expect(page.locator('#dgGraphicPrev')).to_be_visible()
            await expect(page.locator('#dgGraphicNext')).to_be_visible()
            await expect(page.locator('#dgGraphicClear')).to_be_visible()
            await expect(page.locator('#dgGraphicOpen')).to_have_text('切换资料')

            # Clicking 切换资料 opens the existing docs view cleanly.
            await page.locator('#dgGraphicOpen').click()
            await expect(page.locator('#dgDocsView')).to_be_visible()
        finally:
            await self.close(show)

    async def test_initial_load_waits_for_plan_instead_of_flashing_sample_page(self):
        show = SlowPlanShow(owner='me', saved=True)
        try:
            page = await show.open(self.browser, (1440, 900))
            await asyncio.wait_for(show.plan_requested.wait(), 5)
            # 节目单还没回来：保持中性等待层，不能先画出示例节目单或 PVW 封面。
            await expect(page.locator('body')).to_have_attribute('data-guide', 'boot')
            await expect(page.locator('#directorGuide')).to_be_hidden()
            self.assertIn('正在同步会议状态', await page.evaluate(
                "getComputedStyle(document.body, '::after').content"))
            self.assertEqual(await page.locator('#guideRundown button[data-guide-cue]').count(), 0)
            # 服务端节目单返回后直接进入最终页面，期间不出现示例节目单标题。
            await expect(page.locator('body')).not_to_have_attribute('data-guide', 'boot')
            await expect(page.locator('#guideTitle')).to_have_text('开场致辞')
            await expect(page.locator('#directorGuide')).to_be_visible()
            self.assertEqual(show.writes, [])
        finally:
            await self.close(show)

if __name__ == '__main__':
    unittest.main()
