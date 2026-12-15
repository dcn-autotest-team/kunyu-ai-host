"""首页大屏对账：真实本地 Show WS，禁用媒体与所有业务写入。"""
import asyncio
import os
import unittest
from pathlib import Path

from aiohttp import ClientSession, web
from aiohttp.test_utils import TestServer
from playwright.async_api import async_playwright, expect

from server.show_routes import SHOW_STAGE, setup_show_routes
from server.show_state import ShowState


class StageDisplayLifecycle(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.writes = []
        self.running = False
        self.now = 1_800_000_000_000

        @web.middleware
        async def local_only(request, handler):
            if request.method != 'GET':
                if request.path != '/api/rtc/viewer-leave':
                    self.writes.append(request.path)
                return web.Response(status=403)
            if request.path == '/api/host/status':
                if self.running is None:
                    return web.Response(status=503)
                return web.json_response({'code': 0, 'data': {'running': self.running}})
            if request.path.startswith('/api/') and request.path not in ('/api/show/ws', '/api/show/state'):
                return web.json_response({'code': 0, 'data': {}})
            return await handler(request)

        app = web.Application(middlewares=[local_only])
        self.state = ShowState(state_path='', audit_path='', clock=lambda: self.now)
        setup_show_routes(app, state=self.state)
        self.bridge = app[SHOW_STAGE]
        app.router.add_static('/', Path(__file__).resolve().parents[1] / 'web')
        self.server = TestServer(app)
        await self.server.start_server()
        self.addAsyncCleanup(self.server.close)
        pw = await async_playwright().start()
        self.addAsyncCleanup(pw.stop)
        browser = await pw.chromium.launch(executable_path=os.getenv('KUNYU_TEST_CHROMIUM'))
        self.addAsyncCleanup(browser.close)
        self.page = await browser.new_page(viewport={'width': 390, 'height': 844})
        self.page.set_default_timeout(4000)
        self.lease = (await self.command('lease_acquire', ttl_sec=15))['lease_id']
        await self.command('audio_set', muted=True)
        await self.command('display_set', bigscreen=True)

    async def command(self, action, **args):
        return await self.state.execute(dict(
            command_id=action, actor='fixture', args=args, action=action,
            lease_id=getattr(self, 'lease', None), expected_revision=self.state.snapshot()['revision']))

    async def open_home(self, query='', *, old_sid=True):
        if old_sid:
            await self.page.add_init_script("sessionStorage.setItem('kunyu_stage_sid_v1', 'old-session')")
        await self.page.goto(str(self.server.make_url('/index.html' + query)))
        await self.page.wait_for_function("window.ShowAgent?.status().applied_revision >= 2")

    async def check_home(self):
        await expect(self.page.locator('#homeVoiceStart')).to_be_visible(timeout=2500)
        self.assertTrue(await self.page.evaluate(
            """() => bigscreen.hidden && !ShowAgent.isDisplay() && !ShowAgent.mediaAvailable()
                     && !document.body.classList.contains('audience-standby')
                     && document.getElementById('audio').muted"""))
        self.assertTrue(self.state.snapshot()['display']['bigscreen'])
        self.assertTrue(self.state.snapshot()['audio']['muted'])
        self.assertEqual(self.writes, [])

    async def test_expired_lease_old_sid_local_entry_exit_and_refresh(self):
        self.now += 16_000  # 服务端仍保留过期租约；浏览器时钟无权判断租约。
        self.assertIsNotNone(self.state.snapshot()['lease'])
        await self.open_home()
        await self.check_home()
        await self.page.locator('button.brand').click()
        await expect(self.page.locator('#bigscreen')).to_be_visible()
        await self.page.locator('#bigscreen button', has_text='退出大屏').click()
        await self.check_home()
        await self.page.reload()
        await self.page.wait_for_function("window.ShowAgent?.status().applied_revision >= 2")
        await self.check_home()
        # 与旧期望同值的新现场指令也必须生效，不得被首页恢复逻辑吞掉。
        reply = await self.bridge.send_command('display_set', {'bigscreen': True}, self.state.snapshot()['revision'])
        self.assertTrue(reply['acked'])
        await expect(self.page.locator('#bigscreen')).to_be_visible()

    async def test_active_lease_and_explicit_projection_keep_their_display(self):
        await self.open_home()
        await expect(self.page.locator('#bigscreen')).to_be_visible()
        await self.command('lease_release')
        async with self.page.expect_response(lambda r: r.url.endswith('/api/show/state')):
            await self.page.evaluate('ShowAgent.syncNow()')
        await expect(self.page.locator('#bigscreen')).to_be_visible()
        await self.open_home('?program_output=1')
        await expect(self.page.locator('#bigscreen')).to_be_visible()
        await expect(self.page.locator('#homeVoiceStart')).to_be_hidden()
        self.assertEqual(self.writes, [])

    async def test_only_accepted_operator_recovers_after_a_real_4008(self):
        await self.command('lease_release')
        async with ClientSession() as client:
            primary = await client.ws_connect(self.server.make_url(
                '/api/show/ws?role=stage&page=index&owner=primary&visible=1'),
                headers={"X-Kunyu-Stage": "1"})
            self.assertEqual((await primary.receive_json())['type'], 'hello')
            await self.open_home(old_sid=False)
            await self.page.wait_for_function("ShowAgent.isDisplay()")
            await expect(self.page.locator('#homeVoiceStart')).to_be_hidden()
            self.assertEqual(self.bridge.stage_owner, 'primary')
            await primary.close()
            for _ in range(200):
                if self.bridge.stage_ws is None:
                    break
                await asyncio.sleep(0.01)
            self.assertIsNone(self.bridge.stage_ws)
        # 模拟标签页回到前台，走原有重新注册路径；媒体服务未配置，不发媒体 key。
        self.running = None
        async with self.page.expect_response(lambda r: r.url.endswith('/api/host/status') and r.status == 503):
            await self.page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        await self.page.wait_for_function("""!ShowAgent.isDisplay()
            && !document.body.classList.contains('audience-standby')""")
        await expect(self.page.locator('#homeVoiceStart')).to_be_hidden()
        self.running = False
        await self.page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        await self.check_home()
