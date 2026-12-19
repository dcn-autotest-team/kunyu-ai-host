"""首页状态线：控制面真正接纳后才算“接上”，断线提示只给真断线。

回归背景（2026-12-15）：公网路径代理（deploy/relay/kunyu_path_proxy.py）
只改写 Host，不转发浏览器的 Origin。无令牌部署下舞台 WS 会先返回 101，
再被服务端以 4403（same-origin）拒绝；show-agent 若把 onopen 当成已连接，
首页就会在从未接上的情况下显示「待机 · 连接中断，正在重连…」。
修好后：被拒绝的握手不再弹断线提示；已经接上之后的真实离线/服务端断开
仍必须显示断线提示，并在恢复后回到正常。
"""
import os
import threading
import unittest
from pathlib import Path

from aiohttp import web
from aiohttp.test_utils import TestServer

try:
    from playwright.async_api import async_playwright
except ImportError:  # pragma: no cover - environment without browser deps
    async_playwright = None

from deploy.relay.kunyu_path_proxy import Handler as PathProxyHandler
from deploy.relay.kunyu_path_proxy import ProxyConfig, ThreadingHTTPServer
from server.show_routes import SHOW_STAGE, setup_show_routes
from server.show_state import ShowState

ROOT = Path(__file__).resolve().parents[1]
WS_LOG = """
window.__wslog = [];
const NativeWebSocket = window.WebSocket;
window.WebSocket = class extends NativeWebSocket {
    constructor(url, protocols) {
        super(url, protocols);
        const record = {url: String(url), open: false, close: null};
        (window.__wslog || (window.__wslog = [])).push(record);
        this.addEventListener('open', () => { record.open = true; });
        this.addEventListener('close', event => {
            record.close = {code: event.code, reason: event.reason, wasClean: event.wasClean};
        });
    }
};
window.WebSocket.CONNECTING = 0;
window.WebSocket.OPEN = 1;
window.WebSocket.CLOSING = 2;
window.WebSocket.CLOSED = 3;
"""


class _QuietProxyHandler(PathProxyHandler):
    """Keep the proxy's per-request access log out of the test output."""

    def log_message(self, fmt, *args):
        pass

    def log_error(self, fmt, *args):
        pass


@unittest.skipUnless(async_playwright, 'Playwright not installed')
class HomeStatusReconnect(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        @web.middleware
        async def local_only(request, handler):
            if request.method != 'GET':
                return web.Response(status=403)
            if request.path == '/api/host/status':
                return web.json_response({'code': 0, 'data': {'running': False}})
            if request.path.startswith('/api/') and request.path not in ('/api/show/ws', '/api/show/state'):
                return web.json_response({'code': 0, 'data': {}})
            return await handler(request)

        self.app = web.Application(middlewares=[local_only])
        self.state = ShowState(state_path='', audit_path='')
        setup_show_routes(self.app, state=self.state)
        self.app.router.add_static('/', ROOT / 'web')
        self.server = TestServer(self.app)
        await self.server.start_server()
        self.addAsyncCleanup(self.server.close)

        # The real public path proxy: it sets Host to the upstream app but
        # forwards the browser Origin untouched, which is the production
        # shape that makes the stage WS fail same-origin after the upgrade.
        _QuietProxyHandler.config = ProxyConfig(
            '/kunyu', ('127.0.0.1', self.server.port), ('127.0.0.1', 9),
            '', '', 'http', 'http')
        self.proxy = ThreadingHTTPServer(('127.0.0.1', 0), _QuietProxyHandler)
        self.proxy.daemon_threads = True
        self.addCleanup(self.proxy.server_close)
        self.addCleanup(self.proxy.shutdown)
        threading.Thread(target=self.proxy.serve_forever, daemon=True).start()

        self.pw = await async_playwright().start()
        self.addAsyncCleanup(self.pw.stop)
        self.browser = await self.pw.chromium.launch(
            executable_path=os.getenv('KUNYU_TEST_CHROMIUM'))
        self.addAsyncCleanup(self.browser.close)
        self.context = await self.browser.new_context(viewport={'width': 390, 'height': 844})
        self.addAsyncCleanup(self.context.close)
        self.page = await self.context.new_page()
        self.addAsyncCleanup(self.page.close)
        self.page.set_default_timeout(8000)

    def proxy_url(self, path):
        return 'http://127.0.0.1:%d/kunyu%s' % (self.proxy.server_address[1], path)

    def server_url(self, path):
        return str(self.server.make_url(path))

    async def open_home(self, url, *, ws_log=False):
        if ws_log:
            await self.page.add_init_script(WS_LOG)
        await self.page.goto(url)
        await self.page.wait_for_function(
            "window.ShowAgent && typeof ShowAgent.status === 'function'")

    async def record_notices(self):
        await self.page.evaluate("""() => {
            window.__notices = [];
            const original = window.flashMonitorNotice;
            window.flashMonitorNotice = (text, opts) => {
                window.__notices.push(String(text));
                return original(text, opts);
            };
        }""")

    async def notice(self):
        return await self.page.evaluate("""() => ({
            text: document.getElementById('monitorNotice').textContent,
            cls: document.getElementById('monitorNotice').className,
        })""")

    async def test_rejected_handshake_is_not_reported_as_disconnect(self):
        await self.open_home(self.proxy_url('/index.html'), ws_log=True)
        # Prove the refusal actually happened: the socket opened, then the
        # server closed it with the same-origin code.
        await self.page.wait_for_function(
            """() => (window.__wslog || []).some(
                r => r.open && r.close && r.close.code === 4403)""")
        # Old behavior showed a sticky "连接中断…" about 1s after the close.
        await self.page.wait_for_timeout(2600)
        current = await self.notice()
        self.assertNotIn('连接中断', current['text'])
        self.assertNotIn('is-warn', current['cls'])
        # The page keeps working from HTTP state polling; nothing was ever
        # accepted over the refused control socket.
        self.assertFalse(await self.page.evaluate("ShowAgent.status().accepted"))
        self.assertEqual(await self.page.evaluate(
            "document.getElementById('monitorLiveText').textContent"), '待机')
        # The director needs the real refusal reason, not a generic "network".
        self.assertIn('same-origin Origin', await self.page.evaluate(
            "ShowAgent.status().control_error"))
        self.assertEqual(await self.page.evaluate(
            "ShowAgent.status().control_error_code"), 4403)

    async def test_offline_shows_disconnect_and_online_recovers(self):
        await self.open_home(self.server_url('/index.html?show_control=1'))
        await self.page.wait_for_function("ShowAgent.status().transport === 'ws'")
        await self.record_notices()
        self.assertEqual((await self.notice())['text'], '')

        await self.context.set_offline(True)
        await self.page.wait_for_function("""() => {
            const el = document.getElementById('monitorNotice');
            return /断开|重连/.test(el.textContent) && el.classList.contains('is-warn');
        }""", timeout=5000)
        self.assertIn('断开', (await self.notice())['text'])
        # Hold the real outage; the warning must stay on screen.
        await self.page.wait_for_timeout(1500)
        self.assertTrue((await self.notice())['cls'].find('is-warn') >= 0)

        await self.context.set_offline(False)
        await self.page.wait_for_function(
            "() => (window.__notices || []).includes('已重新连接')", timeout=20000)
        await self.page.wait_for_function("ShowAgent.status().transport === 'ws'")
        await self.page.wait_for_function(
            "() => !document.getElementById('monitorNotice').classList.contains('is-warn')",
            timeout=6000)

    async def test_server_disconnect_still_warns_and_recovers(self):
        await self.open_home(self.server_url('/index.html?show_control=1'))
        await self.page.wait_for_function("ShowAgent.status().transport === 'ws'")
        await self.record_notices()
        stage = self.app[SHOW_STAGE].stage_ws
        self.assertIsNotNone(stage)
        await stage.close(code=1001, message=b'server restart')
        await self.page.wait_for_function("""() => {
            const el = document.getElementById('monitorNotice');
            return el.textContent.includes('连接中断') && el.classList.contains('is-warn');
        }""", timeout=5000)
        await self.page.wait_for_function("ShowAgent.status().transport === 'ws'")
        await self.page.wait_for_function(
            "() => (window.__notices || []).includes('已重新连接')", timeout=10000)

    async def _issue(self, action, *, deliver=None, **args):
        snapshot = self.state.snapshot()
        await self.state.execute({
            'command_id': os.urandom(8).hex(), 'action': action, 'actor': 'director',
            'lease_id': (snapshot['lease'] or {}).get('id'),
            'expected_revision': snapshot['revision'], 'args': args,
        }, deliver=deliver)

    async def _retained_blackout(self):
        await self._issue('lease_acquire')
        await self._issue('program_set', scene='blackout')
        await self._issue('lease_release')
        self.state.reset_after_meeting()
        self.assertEqual(self.state.snapshot()['program']['scene'], 'blackout')
        self.assertIsNone(self.state.snapshot()['lease'])

    async def _use_home(self):
        await self.page.locator('#coverExperience').click()
        self.assertIn('编排节目单', await self.page.locator('#manageDropdown :focus').inner_text())
        await self.page.keyboard.press('Escape')
        await self.page.locator('#manageDropdown').wait_for(state='hidden')

    async def test_retained_blackout_is_not_a_home_output_receipt(self):
        await self.open_home(self.server_url('/index.html'))
        await self.page.wait_for_function('ShowAgent.status().accepted')
        await self.page.locator('#coverExperience').wait_for()
        # Real late WS delivery; the ordinary home must neither go black nor
        # claim an output receipt, even when the server explicitly requests it.
        await self._retained_blackout()
        bridge = self.app[SHOW_STAGE]
        snapshot = self.state.snapshot()
        result = await bridge.push_confirmed_output(snapshot)
        self.assertTrue(result['delivered'])
        self.assertFalse(result['acked'])
        self.assertIsNone(await self.page.evaluate('ShowAgent.status().applied_revision'))
        self.assertIsNone(self.state.snapshot()['stage']['applied_revision'])
        await self._use_home()

        # Entering the actual projection must paint that very same blackout.
        await self.page.get_by_role('button', name='进入大屏模式', exact=True).click()
        await self.page.locator('#showBlackout').wait_for()
        self.assertEqual(await self.page.evaluate(
            'document.elementFromPoint(innerWidth/2, innerHeight/2).id'), 'showBlackout')
        self.assertTrue((await bridge.push_confirmed_output(snapshot))['acked'])
        self.assertEqual(self.state.snapshot()['stage']['applied_revision'], snapshot['revision'])
        await self.page.keyboard.press('Escape')
        await self.page.locator('#showBlackout').wait_for(state='hidden')
        await self._use_home()
        self.assertIsNone(self.state.snapshot()['stage']['applied_revision'])
        self.assertEqual(self.state.snapshot()['program'], snapshot['program'])

        await bridge.stage_ws.close(code=1001, message=b'server restart')
        await self.page.wait_for_function('!ShowAgent.status().accepted')
        await self.page.wait_for_function(
            'ShowAgent.status().accepted && ShowAgent.status().applied_revision === null')
        await self._use_home()
        await self.page.reload()
        await self.page.wait_for_function(
            'window.ShowAgent && ShowAgent.status().accepted && ShowAgent.status().applied_revision === null')
        await self._use_home()

    async def test_blackout_on_personal_home_ignores_stage_context_but_output_surfaces_keep_it(self):
        await self._retained_blackout()
        await self.open_home(self.server_url('/index.html'))
        await self.page.wait_for_function('ShowAgent.status().accepted')
        bridge = self.app[SHOW_STAGE]
        revision = self.state.snapshot()['revision']
        # A real lease command on a personal home is stage context, not a local
        # output surface. It must not paint the retained blackout or ack it.
        await self._issue('lease_acquire', deliver=bridge)
        self.assertEqual(self.state.snapshot()['revision'], revision)
        await self.page.locator('#showBlackout').wait_for(state='hidden')
        self.assertFalse((await bridge.push_confirmed_output(self.state.snapshot()))['acked'])
        await self._use_home()
        self.assertIsNone(await self.page.evaluate('ShowAgent.status().applied_revision'))

        # Incomplete or meeting-bound snapshots are no more evidence of a local
        # output than the full one: repeated reconciliation must not repaint it.
        partial = self.state.snapshot()
        del partial['preflight']
        self.assertTrue(await bridge.push_state(partial))
        await self.page.locator('#showBlackout').wait_for(state='hidden')
        self.state.update_meeting({'running': True, 'state': 'live'})
        self.assertTrue(await bridge.push_state())
        await self.page.locator('#showBlackout').wait_for(state='hidden')
        self.state.update_meeting({'running': False, 'state': 'closed'})
        self.assertTrue(await bridge.push_state())
        await self.page.locator('#showBlackout').wait_for(state='hidden')
        await self._use_home()

        # Safety surfaces keep covering the very same blackout state.
        await self.open_home(self.server_url('/index.html?show_control=1'))
        await self.page.locator('#showBlackout').wait_for()
        self.assertTrue((await bridge.push_confirmed_output(self.state.snapshot()))['acked'])
        await self.page.keyboard.press('Escape')
        await self.page.locator('#showBlackout').wait_for(state='hidden')
        await self.open_home(self.server_url('/index.html?role=viewer'))
        await self.page.locator('#showBlackout').wait_for()
        await self.open_home(self.server_url('/index.html?role=display'))
        await self.page.locator('#showBlackout').wait_for()

    async def test_unregistered_home_does_not_mirror_another_stage_blackout(self):
        await self._issue('lease_acquire', ttl_sec=90)
        await self._issue('audio_set', muted=True)
        await self._issue('program_set', scene='blackout')
        primary = await self.browser.new_page()
        self.addAsyncCleanup(primary.close)
        await primary.goto(self.server_url('/index.html?show_control=1'))
        await primary.wait_for_function('window.ShowAgent && ShowAgent.status().accepted')
        bridge = self.app[SHOW_STAGE]
        self.assertTrue((await bridge.push_confirmed_output(self.state.snapshot()))['acked'])
        await self.open_home(self.proxy_url('/index.html'), ws_log=True)
        await self.page.wait_for_function('''() => window.__wslog.some(r => r.close?.code === 4403)
            && ShowAgent.status().server_muted && ShowAgent.status().applied_revision === null''')
        self.assertFalse(await self.page.evaluate("ShowAgent.status().ever_connected"))
        await self._use_home()
        self.assertTrue(await primary.locator('#showBlackout').is_visible())
        self.assertTrue((await bridge.push_confirmed_output(self.state.snapshot()))['acked'])

    async def test_proxy_poll_retains_audio_safety_without_blanking_home(self):
        await self._issue('lease_acquire')
        await self._issue('audio_set', muted=True)
        await self._issue('program_set', scene='blackout')
        await self._issue('lease_release')
        await self.open_home(self.proxy_url('/index.html'))
        await self.page.wait_for_function(
            "ShowAgent.status().transport === 'poll' && ShowAgent.status().server_muted")
        self.assertIsNone(await self.page.evaluate('ShowAgent.status().applied_revision'))
        await self._use_home()

    async def test_inherited_hidden_material_is_not_a_local_output_or_a_visible_card(self):
        await self._issue('lease_acquire')
        await self._issue('display_set', bigscreen=True)
        await self._issue('graphic_preview', text='PRIVATE-FIXTURE', title='Fixture', layout='full')
        await self._issue('graphic_take')
        await self._issue('program_set', scene='blackout')
        await self._issue('lease_release')
        retained = self.state.snapshot()
        self.assertIsNone(retained['lease'])
        self.assertEqual(retained['graphic']['program']['text'], 'PRIVATE-FIXTURE')
        await self.open_home(self.server_url('/index.html'))
        await self.page.wait_for_function('ShowAgent.status().accepted')
        await self._use_home()
        self.assertNotIn('PRIVATE-FIXTURE', await self.page.locator('body').inner_text())
        self.assertIsNone(self.state.snapshot()['stage']['applied_revision'])
        await self.page.locator('button.brand').click()
        await self.page.locator('#showBlackout').wait_for()
        self.assertTrue((await self.app[SHOW_STAGE].push_confirmed_output(retained))['acked'])
        await self.page.keyboard.press('Escape')
        await self._use_home()
        self.assertNotIn('PRIVATE-FIXTURE', await self.page.locator('body').inner_text())
        # A real lease on a personal home must not repaint the blackout or
        # reveal the retained material.
        await self._issue('lease_acquire', deliver=self.app[SHOW_STAGE])
        await self.page.locator('#showBlackout').wait_for(state='hidden')
        await self._use_home()
        self.assertNotIn('PRIVATE-FIXTURE', await self.page.locator('body').inner_text())
        # The same retained material stays behind the safety black on an
        # actual output surface.
        await self.open_home(self.server_url('/index.html?show_control=1'))
        await self.page.locator('#showBlackout').wait_for()
        self.assertNotIn('PRIVATE-FIXTURE', await self.page.locator('body').inner_text())
        self.assertEqual(self.state.snapshot()['graphic']['program'], retained['graphic']['program'])

    async def test_inherited_bigscreen_blackout_is_not_a_local_projection(self):
        await self._issue('lease_acquire')
        await self._issue('display_set', bigscreen=True)
        await self._issue('program_set', scene='blackout')
        await self._issue('lease_release')
        self.state.reset_after_meeting()
        before = self.state.snapshot()
        self.assertTrue(before['display']['bigscreen'])
        self.assertIsNone(before['lease'])
        url = self.server_url('/index.html')
        await self.open_home(url)
        await self.page.wait_for_function('ShowAgent.status().accepted')
        await self._use_home()
        self.assertIsNone(self.state.snapshot()['stage']['applied_revision'])

        # A previous session ID alone is not local intent either.
        await self.page.evaluate("sessionStorage.setItem('kunyu_stage_sid_v1', 'old-stage-session')")
        await self.page.reload()
        await self.page.wait_for_function('window.ShowAgent && ShowAgent.status().accepted')
        await self._use_home()
        await self.page.locator('button.brand').click()
        await self.page.locator('#showBlackout').wait_for()
        bridge = self.app[SHOW_STAGE]
        self.assertTrue((await bridge.push_confirmed_output(self.state.snapshot()))['acked'])
        await self.page.keyboard.press('Escape')
        await self._use_home()
        self.assertIsNone(self.state.snapshot()['stage']['applied_revision'])

        # A real takeover on the personal home is still stage context, not a
        # local projection; the retained blackout must not come back while the
        # page stays unblocked.
        await self._issue('lease_acquire', deliver=bridge)
        self.assertEqual(self.state.snapshot()['revision'], before['revision'])
        await self.page.locator('#showBlackout').wait_for(state='hidden')
        await self._use_home()
        # Output surfaces keep the safety black for the same revision and after
        # their control socket reconnects.
        await self.open_home(self.server_url('/index.html?show_control=1'))
        await self.page.locator('#showBlackout').wait_for()
        await bridge.stage_ws.close(code=1001, message=b'restart')
        await self.page.wait_for_function('!ShowAgent.status().accepted')
        await self.page.wait_for_function('ShowAgent.status().accepted')
        self.assertTrue(await self.page.locator('#showBlackout').is_visible())

    async def test_refused_home_not_assigned_to_missing_stage(self):
        await self._issue('lease_acquire', ttl_sec=90)
        await self._issue('display_set', bigscreen=True)
        await self._issue('audio_set', muted=True)
        await self._issue('program_set', scene='blackout')
        self.assertFalse(self.state.snapshot()['stage']['connected'])
        url = self.proxy_url('/index.html')
        await self.open_home(url, ws_log=True)
        await self.page.wait_for_function('''() => window.__wslog.some(r => r.close?.code === 4403)
            && ShowAgent.status().server_muted''')
        await self._use_home()
        self.assertFalse(await self.page.evaluate('ShowAgent.status().ever_connected'))
        self.assertIsNone(await self.page.evaluate('ShowAgent.status().applied_revision'))
        self.assertIsNone(self.state.snapshot()['stage']['applied_revision'])

        # The public fallback must not reveal a confidential graphic behind
        # the blackout. Wait for proof the updated poll reached the browser.
        await self._issue('avatar_start')
        await self._issue('graphic_preview', text='CONCEALED-CUE', title='Fixture', layout='full')
        await self._issue('graphic_take')
        self.state.update_meeting({'running': True, 'state': 'live'})
        self.assertEqual(self.state.snapshot()['program']['scene'], 'blackout')
        self.assertEqual(self.state.snapshot()['graphic']['program']['text'], 'CONCEALED-CUE')
        await self.page.wait_for_function("ShowAgent.meetingState() === 'live'")
        self.assertNotIn('CONCEALED-CUE', await self.page.locator('body').inner_text())
        self.assertIsNone(await self.page.evaluate('ShowAgent.status().applied_revision'))
        await self._use_home()
        await self.open_home(url + '?program_output=1')
        await self.page.locator('#showBlackout').wait_for()

    async def test_blackout_reconciliation_does_not_repaint_a_personal_home(self):
        now = self.state.snapshot()['updated_at']
        self.state._clock = lambda: now
        await self._issue('lease_acquire', ttl_sec=300)
        await self._issue('program_set', scene='blackout')
        await self.open_home(self.server_url('/index.html'), ws_log=True)
        await self.page.wait_for_function('ShowAgent.status().accepted')
        # A blackout programme on a personal home is not a local output.
        await self.page.locator('#showBlackout').wait_for(state='hidden')
        await self._use_home()
        viewer = await self.browser.new_page()
        self.addAsyncCleanup(viewer.close)
        await viewer.goto(self.server_url('/index.html?role=viewer'))
        await viewer.wait_for_function('window.ShowAgent && ShowAgent.status().viewer && ShowAgent.status().accepted')
        await viewer.locator('#showBlackout').wait_for()
        revision = self.state.snapshot()['revision']

        # No release command: the authoritative server clock crosses a real
        # lease's expiry, not the client clock. Repeated same-revision
        # reconciliations must not repaint the unblocked home.
        now += 300_001
        self.assertTrue(await self.app[SHOW_STAGE].push_state())
        await self.page.locator('#showBlackout').wait_for(state='hidden')
        self.assertFalse(await self.page.locator('#showBlackout').is_visible())
        await self._use_home()
        self.assertIsNone(self.state.snapshot()['stage']['applied_revision'])
        self.assertTrue(await viewer.locator('#showBlackout').is_visible())

        # Preparing or cancelling a meeting without a lease doesn't change the
        # programme revision; it also must not repaint the home.
        self.state.update_meeting({'running': False, 'state': 'starting', 'phase': 'starting'})
        self.assertTrue(await self.app[SHOW_STAGE].push_state())
        await self.page.locator('#showBlackout').wait_for(state='hidden')
        self.state.update_meeting({'running': False, 'state': 'cancelled', 'phase': None})
        self.assertTrue(await self.app[SHOW_STAGE].push_state())
        await self.page.locator('#showBlackout').wait_for(state='hidden')
        await self._use_home()
        self.assertEqual(self.state.snapshot()['revision'], revision)
        self.assertEqual(await self.page.evaluate("window.__wslog.filter(r=>r.url.includes('/api/show/ws')).length"), 1)
        self.assertTrue(await viewer.locator('#showBlackout').is_visible())

    async def test_meeting_lifecycle_does_not_repaint_blackout_on_personal_home(self):
        await self._retained_blackout()
        self.state.update_meeting({'running': False, 'state': 'starting', 'phase': 'starting'})
        await self.open_home(self.server_url('/index.html'))
        await self.page.wait_for_function('ShowAgent.status().accepted')
        await self.page.locator('#showBlackout').wait_for(state='hidden')
        self.state.update_meeting({'running': False, 'state': 'cancelled', 'phase': None})
        self.assertTrue(await self.app[SHOW_STAGE].push_state())
        await self.page.locator('#showBlackout').wait_for(state='hidden')
        await self._use_home()
        self.assertIsNone(self.state.snapshot()['stage']['applied_revision'])

        # An output surface still covers the same blackout state.
        await self.open_home(self.server_url('/index.html?show_control=1'))
        await self.page.locator('#showBlackout').wait_for()

    def _residual_home_blackout(self, revision, *, bigscreen=False, note='遗留在首页的黑场'):
        """A persisted blackout with leftover fields from the previous meeting."""
        state = self.state.snapshot()
        state['revision'] = revision
        state['program']['scene'] = 'blackout'
        state['program']['data'] = {'note': note}
        state['display']['bigscreen'] = bigscreen
        state['lease'] = {'id': 'old-lease-505', 'actor': 'director', 'acquired_at': 1,
                          'expires_at': 1, 'control_run': 1}
        state['avatar'].update({
            'desired': 'disconnected', 'conn': 'connected', 'sessionid': 'old-home-session',
            'speaking': False, 'recording': False, 'stalled': False})
        state['avatar'].setdefault('video', {})['presented'] = True
        state['meeting'].update({'running': True, 'state': 'live', 'phase': 'live'})
        state['stage'].update({'online': True, 'connected': True, 'stale': False,
                               'monitor_active': True})
        state['stage']['frame'] = {'available': True, 'age_sec': 0.1}
        state['preflight'] = {
            'status': 'GO',
            'checks': [{'id': cid, 'label': cid, 'ok': True, 'critical': False, 'detail': ''}
                       for cid in ('stage', 'avatar', 'frame', 'lease', 'audio', 'captions', 'meeting')],
        }
        return state

    async def _wait_blackout_note(self, note):
        await self.page.wait_for_function(
            "note => document.getElementById('showBlackoutNote').textContent === note", arg=note)

    async def test_residual_blackout_state_never_covers_a_personal_home(self):
        errors = []
        self.page.on('pageerror', lambda err: errors.append(str(err)))
        self.page.on('console', lambda msg: errors.append(msg.text) if msg.type == 'error' else None)
        await self.open_home(self.server_url('/index.html'))
        await self.page.wait_for_function('ShowAgent.status().accepted')
        bridge = self.app[SHOW_STAGE]
        revision = self.state.snapshot()['revision']
        revision += 1
        # Opening the home and then receiving the previous meeting's blackout
        # (old lease, old session, monitor and preflight fields) must not cover it.
        self.assertTrue(await bridge.push_state(
            self._residual_home_blackout(revision, note='残留黑场-0')))
        await self._wait_blackout_note('残留黑场-0')
        await self.page.locator('#showBlackout').wait_for(state='hidden')
        # A second reconciliation at the same revision must not flip it either.
        self.assertTrue(await bridge.push_state(
            self._residual_home_blackout(revision, note='残留黑场-0b')))
        await self.page.wait_for_timeout(100)
        await self.page.locator('#showBlackout').wait_for(state='hidden')
        for index, delay in enumerate((2000, 3000, 5000), start=1):
            await self.page.wait_for_timeout(delay)
            revision += 1
            note = '残留黑场-%d' % index
            self.assertTrue(await bridge.push_state(
                self._residual_home_blackout(revision, note=note)))
            await self._wait_blackout_note(note)
            await self.page.locator('#showBlackout').wait_for(state='hidden')
        await self._use_home()
        self.assertIsNone(await self.page.evaluate('ShowAgent.status().applied_revision'))

        # A real bigscreen switch is an output surface and must show the black.
        revision += 1
        self.assertTrue(await bridge.push_state(
            self._residual_home_blackout(revision, bigscreen=True, note='残留黑场-大屏')))
        await self._wait_blackout_note('残留黑场-大屏')
        await self.page.locator('#bigscreen').wait_for(state='visible')
        await self.page.locator('#showBlackout').wait_for()
        # Esc stays the local fallback and a stale snapshot can't re-show it.
        await self.page.keyboard.press('Escape')
        await self.page.locator('#showBlackout').wait_for(state='hidden')
        revision += 1
        self.assertTrue(await bridge.push_state(
            self._residual_home_blackout(revision, note='残留黑场-恢复')))
        await self._wait_blackout_note('残留黑场-恢复')
        await self.page.locator('#showBlackout').wait_for(state='hidden')
        await self._use_home()
        self.assertEqual(errors, [])


if __name__ == '__main__':
    unittest.main()
