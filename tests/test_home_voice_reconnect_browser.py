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

    async def test_neutral_home_does_not_attach_show_agent_but_stage_does(self):
        await self._retained_blackout()
        await self.page.goto(self.server_url('/index.html'))
        await self.page.wait_for_function("window.__kunyuHomeNeutral === true")
        self.assertEqual(await self.page.evaluate("typeof ShowAgent"), 'undefined')
        self.assertTrue(await self.page.locator('#manageTrigger').is_visible())
        self.assertTrue(await self.page.locator('#showBlackout').is_hidden())

        await self.open_home(self.server_url('/index.html?show_control=1'))
        await self.page.wait_for_function('ShowAgent.status().accepted')
        await self.page.locator('#showBlackout').wait_for()
        bridge = self.app[SHOW_STAGE]
        self.assertTrue((await bridge.push_confirmed_output(self.state.snapshot()))['acked'])


if __name__ == '__main__':
    unittest.main()
