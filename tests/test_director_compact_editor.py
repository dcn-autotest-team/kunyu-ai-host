"""Mobile single-save/503/CAS regressions. Browser-driven, /kunyu/, fixture-only."""
import copy
import mimetypes
import os
import unittest
from urllib.parse import urlsplit

from playwright.async_api import async_playwright, expect

from tests.test_director_guide import BASE, PLAN, RUN, WEB, Show, rewrite_text


class CompactFixture(Show):
    def __init__(self, fault='success'):
        super().__init__(owner='me', saved=True, fault='healthy')
        self.failure = fault
        self.record = dict(version=2, rundown_id=RUN, meeting_key='', plan=copy.deepcopy(PLAN))
        self.saves = []

    async def serve(self, route):
        req = route.request
        url = urlsplit(req.url)
        key = url.path.removeprefix('/kunyu/')
        if (url.scheme, url.netloc) != ('https', 'novice.test') or not url.path.startswith('/kunyu/'):
            return await route.abort()
        if key == 'api/show/rehearsal-plan':
            if req.method == 'GET':
                return await route.fulfill(json={'plan': self.record})
            if req.method == 'PUT':
                body = req.post_data_json
                self.saves.append(body)
                if self.failure == 'unavailable' and len(self.saves) == 1:
                    return await route.fulfill(status=503, json={'message': '仅测试：网络失败'})
                if self.failure == 'conflict':
                    self.record.update(version=3, updated_by='另一位编导')
                    self.record['plan']['cues'][0]['title'] = '他人新版'
                    return await route.fulfill(status=409, json={'current_version': 3, 'updated_by': '另一位编导'})
                assert body['version'] == self.record['version']
                self.record.update(version=body['version'] + 1, plan=body['plan'])
                return await route.fulfill(json={'version': self.record['version']})
        if req.method == 'GET' and key in ('api/templates', 'api/programme', 'api/host/voices'):
            return await route.fulfill(json={'code': 0, 'data': {}, 'templates': []})
        if req.method == 'GET' and key == 'kickoff.html':
            path = WEB / key
            mime = mimetypes.guess_type(path)[0]
            return await route.fulfill(content_type=mime, body=rewrite_text(path.read_bytes(), '/kunyu', mime, BASE))
        return await super().serve(route)


class CompactEditor(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        engine = os.environ.get('KUNYU_DIRECTOR_BROWSER', 'chromium')
        pw = await async_playwright().start()
        self.addAsyncCleanup(pw.stop)
        self.browser = await getattr(pw, engine).launch(
            executable_path=os.environ.get('KUNYU_TEST_' + engine.upper()) or None)
        self.addAsyncCleanup(self.browser.close)

    async def prepare(self, fault='success'):
        show = CompactFixture(fault)
        page = await show.open(self.browser, (320, 640))
        self.addAsyncCleanup(show.context.close)
        await page.locator('#guideDetailTitle').tap()
        await page.locator('#guideEdit').tap()
        frame = page.frame_locator('#deskFrame')
        await expect(page.locator('#saveCompactDesk')).to_be_enabled()
        return show, page, frame

    async def test_one_docked_save_for_two_cue_edits(self):
        show, page, frame = await self.prepare()
        await frame.locator('#edit-title').fill('新开场')
        await frame.locator('#edit-content').fill('来宾们好。')
        await frame.locator('button[data-cue-id="review"]').tap()
        await frame.locator('#edit-title').fill('新季度回顾')
        await expect(frame.locator('#plan-handoff')).to_be_hidden()
        await expect(frame.locator('#edit-form button[type=submit]')).to_be_hidden()
        save = page.get_by_role('button', name='保存并返回', exact=True)
        x = await save.bounding_box()
        self.assertGreaterEqual(x['height'], 44)
        self.assertLessEqual(x['y'] + x['height'], 640)
        await save.tap()
        await expect(page.locator('#planDesk')).to_be_hidden()
        await expect(page.locator('#guideStatus')).to_contain_text('已同步')
        self.assertEqual([x['title'] for x in show.saves[0]['plan']['cues'][::2]], ['新开场', '新季度回顾'])
        self.assertEqual(len(show.saves), 1)
        self.assertEqual(show.writes, [])

    async def test_no_auto_start_when_server_save_fails_then_manual_retry(self):
        show, page, frame = await self.prepare('unavailable')
        await frame.locator('#edit-title').fill('未同步的稿')
        await page.locator('#saveCompactDesk').tap()
        await expect(page.locator('#guideStatus')).to_contain_text('仅保存到本机')
        await expect(page.locator('#guideNext')).not_to_contain_text('开始会议')
        self.assertEqual(len(show.saves), 1)
        if not await page.locator('#guideDetails').evaluate('e=>e.open'):await page.locator('#guideDetailTitle').tap()
        await page.locator('#guideRetrySync').tap()
        await expect(page.locator('#guideStatus')).to_contain_text('已同步')
        self.assertEqual([b['version'] for b in show.saves], [2, 2])
        self.assertEqual(show.writes, [])

    async def test_cas_collision_can_only_review_no_silent_overwrite(self):
        show, page, frame = await self.prepare('conflict')
        await frame.locator('#edit-title').fill('我修改的台词')
        await page.locator('#saveCompactDesk').tap()
        await expect(page.locator('#guideStatus')).to_contain_text('未覆盖新版')
        if not await page.locator('#guideDetails').evaluate('e=>e.open'):await page.locator('#guideDetailTitle').tap()
        await page.locator('#guideReviewSync').tap()
        review = page.locator('#kunyuPlanConflict')
        await expect(review).to_be_visible()
        await expect(review.get_by_role('button', name='保留本地')).to_have_count(0)
        await expect(review.get_by_role('button', name='下载本机稿')).to_be_visible()
        await review.get_by_role('button', name='载入新版').tap()
        await expect(page.locator('#guideTitle')).to_have_text('他人新版')
        backup = await page.evaluate("(id)=>sessionStorage.getItem('kunyu.compact-conflict.'+id)",RUN)
        self.assertIn('我修改的台词', backup)
        self.assertEqual(len(show.saves), 1)
        self.assertEqual(show.writes, [])


if __name__ == '__main__':
    unittest.main()
