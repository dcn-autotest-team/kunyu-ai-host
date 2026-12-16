"""Actual stage + director clicks, with the initial show snapshot held locally."""
import asyncio
import os
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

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
        self.relay = False
        self.paths = []
        self.commands = []
        self.offer_received = asyncio.Event()
        self.release_offer = asyncio.Event()
        self.errors = []

        @web.middleware
        async def pause_snapshot(request, handler):
            if (request.path in ('/api/show/state', '/api/show/ws')
                    or self.hold_script and request.path == '/assets/js/show-agent.js'):
                await self.release.wait()
            if request.method == 'POST':
                self.paths.append(request.path)
                if request.path == '/api/show/command':
                    self.commands.append((await request.json())['action'])
                if request.path == '/offer':
                    # Hold the direct offer in flight while the director toggles
                    # the screen. There is no GPU/RTC service in this fixture.
                    self.offer_received.set()
                    await self.release_offer.wait()
            if self.relay and request.path == '/index.html':
                # Same marker as the relay. Keep the real ticket, control and
                # programme WebSockets on the local test server.
                html = (WEB / 'index.html').read_text(encoding='utf-8')
                html = html.replace('<head>', '<head><meta name="kunyu-base-path" content="/">', 1)
                return web.Response(text=html, content_type='text/html')
            return await handler(request)

        app = web.Application(middlewares=[pause_snapshot])
        self.state = ShowState(state_path='', audit_path='')
        app['rtc_manager'] = SimpleNamespace(open_stage_stream=self.open_stream,
                                             close_stage_stream=AsyncMock())
        setup_show_routes(app, state=self.state)
        self.bridge = app[SHOW_STAGE]
        app.router.add_static('/', WEB)
        self.server = TestServer(app)
        await self.server.start_server()
        self.addAsyncCleanup(self.server.close)
        self.addCleanup(self.release.set)
        self.addCleanup(self.release_offer.set)
        self.base = str(self.server.make_url('/'))
        pw = await async_playwright().start()
        self.addAsyncCleanup(pw.stop)
        self.browser = await pw.chromium.launch(executable_path=os.getenv('KUNYU_TEST_CHROMIUM'))
        self.addAsyncCleanup(self.browser.close)

    async def open_stream(self, peer, viewer, resume, strict=False):
        from aiortc import AudioStreamTrack, VideoStreamTrack
        from av import AudioFrame

        class SilentAudio(AudioStreamTrack):
            async def recv(self):
                await super().recv()  # pace at 20 ms
                frame = AudioFrame(format='s16', layout='mono', samples=320)
                frame.sample_rate = 16000
                frame.planes[0].update(bytes(frame.planes[0].buffer_size))
                return frame

        peer.tracks.update(video=VideoStreamTrack(), audio=SilentAudio())
        return 'stage-one', {'sessionid': 'stage-one', 'viewer_instance': 1, 'audio_owner': True}

    async def stage(self, width, auto=False, *, relay=False):
        self.hold_script = auto
        self.relay = relay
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
        await self.check_director_display(relay=False)

    async def test_screen_toggle_preserves_playing_same_origin_media(self):
        await self.check_director_display(relay=True)

    async def check_director_display(self, *, relay):
        p = await self.stage(1366, auto=True, relay=relay)
        self.assertFalse(await p.evaluate('!!window.ShowAgent'))
        await p.locator('button.brand').click()
        await p.wait_for_function('document.fullscreenElement === document.documentElement')
        self.release.set()
        await p.wait_for_function('document.body.hasAttribute("data-show-caption-mode")')
        self.assertTrue(await p.evaluate('!!document.fullscreenElement && !bigscreen.hidden'))

        desk = await self.browser.new_page(viewport={'width': 1366, 'height': 950})
        desk.set_default_timeout(6000)
        desk.on('pageerror', lambda error: self.errors.append(str(error)))
        await desk.goto(self.base + 'console-next.html?rehearsal=1&remote=1&workspace=full')
        await desk.locator('#directorConsentSkip').click()
        # Local fullscreen must not start media. Acquiring control, however,
        # auto-connects the visible audience once, independent of display_set.
        if relay:
            await p.wait_for_function("window.ShowAgent?.mediaAvailable() && window.KunyuStageMedia?.supported()")
        self.assertEqual(self.commands, [])
        self.assertNotIn('/api/show/media-ticket', self.paths)
        self.assertNotIn('/offer', self.paths)
        await desk.locator('#rbAcquire').click()
        await expect(desk.locator('#rbLease')).to_contain_text('已接管')
        if relay:
            await p.wait_for_function("""drivingState === 'live' && sessionid === 'stage-one'
                && pc.connectionState === 'connected' && bigscreenVideo.videoWidth > 2
                && bigscreenEmpty.style.display === 'none'""")
        else:
            await asyncio.wait_for(self.offer_received.wait(), timeout=5)
        await p.evaluate('window.firstStagePeer = pc; window.firstStageStream = video.srcObject')

        async def assert_media_unchanged(toggles):
            self.assertEqual(self.commands, ['lease_acquire', 'avatar_start'] + ['display_set'] * toggles)
            self.assertEqual(self.paths.count('/offer'), 0 if relay else 1)
            self.assertEqual(self.paths.count('/api/show/media-ticket'), 1 if relay else 0)
            self.assertNotIn('/api/rtc/stage-resume', self.paths)
            self.assertTrue(await p.evaluate('pc !== null && pc === firstStagePeer'))
            if relay:
                self.assertTrue(await p.evaluate("""pc.connectionState === 'connected'
                    && video.srcObject === firstStageStream && drivingState === 'live'
                    && sessionid === 'stage-one'"""))
            else:
                self.assertEqual(await p.evaluate('pc.signalingState'), 'have-local-offer')

        await assert_media_unchanged(0)
        big = desk.locator('[data-output="舞台大屏"]')
        await big.click()
        await expect(big).to_have_attribute('aria-pressed', 'true')
        await p.wait_for_function('!bigscreen.hidden')
        await assert_media_unchanged(1)
        if relay:
            self.assertTrue(await p.evaluate('bigscreenVideo.srcObject === firstStageStream'))
        await big.click()
        await expect(big).to_have_attribute('aria-pressed', 'false')
        await p.wait_for_function('bigscreen.hidden && !document.fullscreenElement')
        if relay:
            frames = await p.evaluate('video.getVideoPlaybackQuality().totalVideoFrames')
            await p.wait_for_function("n => video.getVideoPlaybackQuality().totalVideoFrames > n", arg=frames)
        await assert_media_unchanged(2)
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
