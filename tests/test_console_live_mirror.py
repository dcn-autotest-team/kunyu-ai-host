"""Console read-only program-mirror regressions.

The live preview is a pure projection of authoritative ShowState: no second
stage page, no iframe, no RTC/display peer and no viewer-leave beacon. Live
captions come from ``captions.current`` (show/clear lifecycle) instead of the
historical ``captions.recent`` list, and stage layout/status follow the same
snapshot at the same revision.
"""
import asyncio
import io
import os
import unittest
from urllib.parse import urlsplit

from PIL import Image
from playwright.async_api import async_playwright, expect

from tests.test_director_guide import Show


def frame_jpeg(color):
    buf = io.BytesIO()
    Image.new('RGB', (160, 90), color).save(buf, format='JPEG')
    return buf.getvalue()


class DelayedFrameShow(Show):
    def __init__(self, *args, frame_delay=0.0, **kwargs):
        super().__init__(*args, **kwargs)
        self.frame_delay = frame_delay
        self.frame_requests = 0
        self.frame_served = 0
        self.frame_aborted = 0

    async def serve(self, route):
        url = urlsplit(route.request.url)
        if url.path == '/kunyu/api/show/frame':
            self.frame_requests += 1
            number = self.frame_requests
            try:
                await asyncio.sleep(self.frame_delay)
                body = frame_jpeg((40 * number % 256, 60, 180))
                await route.fulfill(
                    status=200, content_type='image/jpeg', headers={
                        'X-Frame-Ts': str(1700000000000 + number),
                        'X-Frame-Hash': 'frame-%d' % number,
                        'X-Frame-Width': '160', 'X-Frame-Height': '90',
                        'X-Frame-Source': 'stage',
                    }, body=body)
                self.frame_served += 1
            except Exception:
                self.frame_aborted += 1
            return
        return await super().serve(route)


def table_text():
    return ('| 项目 | 数值 |\n| --- | --- |\n'
            + '\n'.join('| ROW%02d | 数值%02d |' % (i, i) for i in range(1, 13)))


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

    def with_state(self, show, mutate):
        original = show.state

        def state():
            snapshot = original()
            mutate(snapshot)
            return snapshot

        show.state = state

    async def test_live_preview_is_state_projection_without_second_stage(self):
        show = Show(owner='me', saved=True, live=True)
        try:
            page = await show.open(self.browser, (1440, 900))
            show.release.set()
            await expect(page.locator('#guideMode')).to_have_text('会议进行中')
            await expect(page.locator('#guideSurface')).to_be_visible()
            await expect(page.locator('#guideSurfaceTag')).to_have_text('当前环节 · 已上屏')
            # 不再挂第二份 index.html；当前小泰由同一套本地渲染器直接投影。
            self.assertEqual(await page.locator('#guideLive').count(), 0)
            self.assertEqual(await page.locator('#guideSurface iframe').count(), 0)
            await expect(page.locator('#agendaProgrammeStage canvas[data-tai]')).to_be_visible()
            await expect(page.locator('#guideLiveAudio')).to_be_visible()
            await expect(page.locator('#guideLiveAudio')).to_have_text('开启预览声音')
            self.assertEqual(show.writes, [])
            self.assertEqual([e for e in show.errors if e != ('unmapped request', 'api/show/rehearsal-plan')], [])
        finally:
            await self.close(show)

    async def test_current_caption_projects_and_clears_without_replaying_recent(self):
        show = Show(owner='me', saved=True, live=True)

        def cap_state(snapshot):
            snapshot['captions'] = {
                'visible': True, 'mode': 'all',
                'current': {'text': '各位嘉宾，精彩的分享暂告一段落，现在是茶歇时间。请各位注意时间，稍后见。',
                            'speaker': '鲲语', 'from_user': False, 't': 1, 'seq': 1},
                'recent': [{'t': 1, 'speaker': '鲲语', 'text': '上一环节已经说完的旧句', 'final': True}],
            }
        self.with_state(show, cap_state)
        try:
            page = await show.open(self.browser, (1440, 900))
            show.release.set()
            caption = page.locator('#guideMirrorCaption')
            await expect(caption).to_be_visible()
            await expect(caption).to_contain_text('小泰')
            await expect(caption).to_contain_text('请各位注意时间')
            await expect(caption).to_contain_text('稍后见')
            await expect(caption).not_to_contain_text('上一环节')

            def cleared(snapshot):
                cap_state(snapshot)
                snapshot['captions']['current'] = None
            self.with_state(show, cleared)
            await expect(caption).to_be_hidden(timeout=3000)
            # recent 仍保留旧句，但 current=null 表示舞台已清除，不得复活历史字幕。
            await page.wait_for_timeout(400)
            await expect(caption).to_be_hidden()
        finally:
            await self.close(show)

    async def test_caption_scope_and_visibility_rules(self):
        show = Show(owner='me', saved=True, live=True)

        def host_only_guest(snapshot):
            snapshot['captions'] = {
                'visible': True, 'mode': 'host_only',
                'current': {'text': '嘉宾的现场发言', 'speaker': '会场', 'from_user': True, 't': 2, 'seq': 1},
            }
        self.with_state(show, host_only_guest)
        try:
            page = await show.open(self.browser, (1440, 900))
            show.release.set()
            await expect(page.locator('#guideMirrorCaption')).to_be_hidden()

            def off(snapshot):
                snapshot['captions'] = {
                    'visible': True, 'mode': 'off',
                    'current': {'text': '不该显示', 'speaker': '小泰', 'from_user': False, 't': 3, 'seq': 2},
                }
            self.with_state(show, off)
            await page.wait_for_timeout(500)
            await expect(page.locator('#guideMirrorCaption')).to_be_hidden()
        finally:
            await self.close(show)

    async def test_background_stage_keeps_real_preview_and_label(self):
        show = Show(owner='me', saved=True, live=True)

        def background(snapshot):
            snapshot['stage'] = dict(snapshot.get('stage') or {},
                                     viewport=dict(visible=False, width=1920, height=1080))
        self.with_state(show, background)
        try:
            page = await show.open(self.browser, (1440, 900))
            show.release.set()
            await expect(page.locator('#guideSurface')).to_be_visible()
            await expect(page.locator('#guideSurfaceTag')).to_have_text('后台大屏 · 实况')
            await expect(page.locator('#agendaProgrammeStage canvas[data-tai]')).to_be_visible()
            self.assertNotIn('大屏离线', await page.locator('#guideSurfaceTag').text_content())
        finally:
            await self.close(show)

    async def test_live_stage_offline_never_claims_onair(self):
        show = Show(owner='me', saved=True, live=True)

        def offline(snapshot):
            snapshot['stage'] = dict(snapshot.get('stage') or {}, online=False, stale=True)
        self.with_state(show, offline)
        try:
            page = await show.open(self.browser, (1440, 900))
            show.release.set()
            await expect(page.locator('#guideMode')).to_have_text('会议进行中')
            await expect(page.locator('#guideSurfaceTag')).to_have_text('大屏离线 · 示意')
            await expect(page.locator('#guideSurface')).to_be_visible()
            self.assertNotIn('已上屏', await page.locator('#guideSurfaceTag').text_content())
        finally:
            await self.close(show)

    async def test_live_preview_follows_bigscreen_and_scene_without_reload(self):
        show = Show(owner='me', saved=True, live=True)
        try:
            page = await show.open(self.browser, (1440, 900))
            show.release.set()
            await expect(page.locator('#guideSurfaceTag')).to_have_text('当前环节 · 已上屏')

            def bigscreen_material(snapshot):
                snapshot['stage'] = dict(snapshot.get('stage') or {}, bigscreen=True)
                snapshot['graphic'] = {
                    'preview': None,
                    'program': {'id': 'g' * 12, 'title': '年度经营数据', 'kind': 'material',
                                'layout': 'full', 'text': '第一行\n第二行', 'page': 1, 'pages': 2},
                }
            self.with_state(show, bigscreen_material)
            await expect(page.locator('#guideSurface')).to_have_attribute('data-bigscreen', '1', timeout=3000)
            await expect(page.locator('#guideMirrorGraphic')).to_be_visible()
            await expect(page.locator('#guideMirrorGraphic')).to_contain_text('年度经营数据')
            await expect(page.locator('#guideMirrorGraphic')).to_contain_text('第一行')

            def blackout(snapshot):
                snapshot['graphic'] = {'preview': None, 'program': None}
                snapshot['program'] = {'scene': 'blackout', 'data': {'note': '现场调整中'}}
            self.with_state(show, blackout)
            await expect(page.locator('#guideMirrorSafety')).to_be_visible(timeout=3000)
            await expect(page.locator('#guideMirrorSafety')).to_contain_text('现场调整中')
            await expect(page.locator('#guideMirrorGraphic')).to_be_hidden()
            self.assertEqual(show.writes, [])
        finally:
            await self.close(show)

    async def test_preview_audio_uses_readonly_audio_channel_not_rtc(self):
        show = Show(owner='me', saved=True, live=True)
        try:
            page = await show.open(self.browser, (1440, 900))
            show.release.set()
            await expect(page.locator('#guideLiveAudio')).to_be_visible()
            await page.evaluate("""() => {
                window.__previewSockets = [];
                window.WebSocket = class {
                    constructor(url) {
                        window.__previewSockets.push(String(url));
                        this.url = String(url); this.readyState = 1;
                        setTimeout(() => { this.onopen && this.onopen(); }, 0);
                    }
                    close() { this.readyState = 3; this.onclose && this.onclose(); }
                };
            }""")
            btn = page.locator('#guideLiveAudio')
            await btn.click()
            await expect(btn).to_have_text('预览声音：开')
            await expect(btn).to_have_attribute('aria-pressed', 'true')
            sockets = await page.evaluate('window.__previewSockets')
            self.assertEqual(len(sockets), 1)
            self.assertIn('/api/show/audio', sockets[0])
            self.assertNotIn('role=viewer', sockets[0])
            await btn.click()
            await expect(btn).to_have_text('开启预览声音')
            await expect(btn).to_have_attribute('aria-pressed', 'false')
            self.assertEqual(show.writes, [])
        finally:
            await self.close(show)

    async def test_mirror_projects_only_current_program_graphic_page(self):
        show = Show(owner='me', saved=True, live=True)
        text = table_text()

        def graphic_page(page):
            def mutate(snapshot):
                snapshot['graphic'] = {
                    'preview': None,
                    'program': {'id': 'g' * 12, 'title': '年度经营数据', 'kind': 'material',
                                'layout': 'full', 'text': text, 'page': page, 'pages': 4,
                                'page_rows': 3, 'taken_at': 10 + page},
                }
            return mutate

        self.with_state(show, graphic_page(1))
        try:
            page = await show.open(self.browser, (1440, 900))
            show.release.set()
            panel = page.locator('#guideMirrorGraphic')
            body = panel.locator('.gm-graphic-text')
            await expect(panel).to_be_visible()
            await expect(body).to_contain_text('ROW01')
            await expect(body).not_to_contain_text('ROW04')
            await expect(panel.locator('.gm-graphic-page')).to_have_text('1 / 4')
            self.assertEqual(await body.locator('.ss-table tbody tr').count(), 3)

            self.with_state(show, graphic_page(2))
            await expect(body).to_contain_text('ROW04', timeout=3000)
            await expect(body).not_to_contain_text('ROW01')
            await expect(body).not_to_contain_text('ROW07')
            await expect(panel.locator('.gm-graphic-page')).to_have_text('2 / 4')
            self.assertEqual(await body.locator('.ss-table tbody tr').count(), 3)

            self.with_state(show, graphic_page(3))
            await expect(body).to_contain_text('ROW07', timeout=3000)
            await expect(body).not_to_contain_text('ROW04')
            await expect(body).not_to_contain_text('ROW10')
            await expect(panel.locator('.gm-graphic-page')).to_have_text('3 / 4')

            self.with_state(show, graphic_page(1))
            await expect(body).to_contain_text('ROW01', timeout=3000)
            await expect(body).not_to_contain_text('ROW07')
            self.assertEqual(show.writes, [])
        finally:
            await self.close(show)

    async def test_slow_valid_frames_project_without_hard_abort(self):
        for delay, budget in ((2.0, 9000), (0.75, 6000)):
            show = DelayedFrameShow(owner='me', saved=True, live=True, frame_delay=delay)

            def native(snapshot):
                snapshot['display'] = dict(snapshot.get('display') or {}, presenter='tpl_t16')
            self.with_state(show, native)
            try:
                page = await show.open(self.browser, (1440, 900))
                show.release.set()
                await page.wait_for_function(
                    "() => window.KunyuDirectorMirror?.frameVisible?.() === true", timeout=budget)
                pixels = await page.locator('#guideMirrorFrame').evaluate("""c => {
                    const d = c.getContext('2d').getImageData(0, 0, 1, 1).data;
                    return [d[0], d[1], d[2]];
                }""")
                self.assertGreater(sum(pixels), 0, 'rendered frame must not be blank: %r' % (delay,))
                for _ in range(40):
                    if show.frame_served >= 2:
                        break
                    await asyncio.sleep(0.25)
                self.assertGreaterEqual(show.frame_served, 2, 'delay=%s served=%s' % (delay, show.frame_served))
                self.assertEqual(show.frame_aborted, 0, 'delay=%s aborted=%s' % (delay, show.frame_aborted))
                self.assertEqual(show.writes, [])
            finally:
                await self.close(show)


if __name__ == '__main__':
    unittest.main()
