"""Actual stage + director clicks, with the initial show snapshot held locally."""
import asyncio
import os
import unittest
from pathlib import Path

from aiohttp import web
from aiohttp.test_utils import TestServer
from playwright.async_api import async_playwright, expect
from server.show_routes import setup_show_routes, SHOW_STAGE
from server.show_state import ShowState

WEB = Path(__file__).resolve().parents[1] / 'web'


class InitialDisplay(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.release = asyncio.Event()
        self.hold_script = False
        self.paths = []
        self.errors = []

        @web.middleware
        async def pause_snapshot(request, handler):
            if (request.path in ('/api/show/state', '/api/show/ws')
                    or self.hold_script and request.path == '/assets/js/show-agent.js'):
                await self.release.wait()
            if request.method == 'POST':
                self.paths.append(request.path)
            return await handler(request)

        app = web.Application(middlewares=[pause_snapshot])
        self.state = ShowState(state_path='', audit_path='')
        setup_show_routes(app, state=self.state)
        self.bridge = app[SHOW_STAGE]
        app.router.add_static('/', WEB)
        self.server = TestServer(app)
        await self.server.start_server()
        self.addAsyncCleanup(self.server.close)
        self.addCleanup(self.release.set)
        self.base = str(self.server.make_url('/'))
        pw = await async_playwright().start()
        self.addAsyncCleanup(pw.stop)
        self.browser = await pw.chromium.launch(executable_path=os.getenv('KUNYU_TEST_CHROMIUM'))
        self.addAsyncCleanup(self.browser.close)

    async def stage(self, width, auto=False):
        self.hold_script = auto
        p = await self.browser.new_page(viewport={'width': width, 'height': 850},
                                        is_mobile=width < 640, has_touch=width < 640)
        p.set_default_timeout(5000)
        p.on('pageerror', lambda error: self.errors.append(str(error)))
        await p.goto(self.base + ('index.html' if auto else 'index.html?show_control=1'),
                     wait_until='domcontentloaded')
        if not auto:
            await p.wait_for_function('window.__kunyuBigscreenToggleHook')
        return p

    async def test_first_state_is_not_a_remote_exit(self):
        p = await self.stage(390)
        await p.locator('button.brand').tap()
        await p.wait_for_function('document.fullscreenElement === document.documentElement')
        self.release.set()
        await p.wait_for_function('document.body.hasAttribute("data-show-caption-mode")')
        self.assertTrue(await p.evaluate('!!document.fullscreenElement && !bigscreen.hidden'))
        # A client reconnect sees the same display baseline; it is not a new command.
        old = self.bridge.stage_ws
        await old.close()
        async def reconnected():
            while self.bridge.stage_ws is None or self.bridge.stage_ws is old:
                await asyncio.sleep(.05)
        await asyncio.wait_for(reconnected(), timeout=9)
        await p.wait_for_function('ShowAgent.status().transport === "ws" && ShowAgent.status().bigscreen')
        self.assertTrue(await p.evaluate('!!document.fullscreenElement && !bigscreen.hidden'))
        await p.locator('#bigscreen button.bigscreen-exit:visible').tap()
        await p.wait_for_function('!document.fullscreenElement && bigscreen.hidden')
        self.assertNotIn('/offer', self.paths)
        self.assertNotIn('/api/rtc/stage-resume', self.paths)
        self.assertEqual(self.errors, [])

    async def test_enter_before_bridge_and_real_director_override(self):
        p = await self.stage(1366, auto=True)
        self.assertFalse(await p.evaluate('!!window.ShowAgent'))
        await p.locator('button.brand').click()
        await p.wait_for_function('document.fullscreenElement === document.documentElement')
        self.release.set()
        await p.wait_for_function('document.body.hasAttribute("data-show-caption-mode")')
        self.assertTrue(await p.evaluate('!!document.fullscreenElement && !bigscreen.hidden'))

        desk = await self.browser.new_page(viewport={'width': 1366, 'height': 950})
        desk.set_default_timeout(6000)
        desk.on('pageerror', lambda error: self.errors.append(str(error)))
        await desk.goto(self.base + 'console-next.html?rehearsal=1&remote=1')
        await desk.locator('#directorConsentSkip').click()
        await desk.locator('#rbAcquire').click()
        await expect(desk.locator('#rbLease')).to_contain_text('已接管')
        if await desk.locator('#avatarPrompt').is_visible():
            await desk.locator('#avatarLater').click()
        big = desk.locator('[data-output="舞台大屏"]')
        await big.click()
        await expect(big).to_have_attribute('aria-pressed', 'true')
        await p.wait_for_function('!bigscreen.hidden')
        await big.click()
        await expect(big).to_have_attribute('aria-pressed', 'false')
        await p.wait_for_function('bigscreen.hidden && !document.fullscreenElement')
        self.assertIn('/api/show/command', self.paths)
        self.assertNotIn('/offer', self.paths)
        self.assertEqual(self.errors, [])

    async def test_explicit_local_exit_is_sticky_even_if_first_snapshot_says_on(self):
        # A state saved by a previous session must not put the local operator
        # right back into fullscreen after they explicitly left.
        self.state._display['bigscreen'] = True
        p = await self.stage(390)
        await p.locator('button.brand').click()
        await p.wait_for_function('!!document.fullscreenElement')
        await p.evaluate('window.kunyuAllowAutoBigscreen = () => true')
        await p.keyboard.press('Escape')
        await p.wait_for_function('!document.fullscreenElement && bigscreen.hidden')
        self.release.set()
        await p.wait_for_function('document.body.hasAttribute("data-show-caption-mode")')
        self.assertTrue(await p.evaluate('bigscreen.hidden && !document.fullscreenElement'))
        self.assertEqual(self.errors, [])

    async def test_untouched_display_follows_active_session_first_snapshot(self):
        self.state._display['bigscreen'] = True
        p = await self.stage(1366)
        await p.evaluate('window.kunyuAllowAutoBigscreen = () => true')
        self.release.set()
        await p.wait_for_function('document.body.hasAttribute("data-show-caption-mode")')
        self.assertTrue(await p.evaluate('!bigscreen.hidden && document.body.classList.contains("bigscreen-on")'))
        self.assertEqual(self.errors, [])


if __name__ == '__main__':
    unittest.main()
