"""#927: 议程页只做编辑/交接；接管播控与正式主持入口已移除。

#797 已移除独立彩排入口，#927 采用「编辑议程/交接」方案：
- 即使带 `?rehearsal=1&remote=1`，页面也不渲染播控状态条/接管播控/正式主持控件；
- 页面不加载 console-rehearsal / meeting-agenda-live / meeting-agenda-runner 客户端，
  不发 `/api/show/command` 或 `/api/host/speak`，不占用 Show Control 租约；
- 只保留「编辑节目单」和流程条「交给正式编导台」。
"""
import json
import threading
import unittest
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

WEB = Path(__file__).resolve().parents[1] / 'web'
REMOVED_MARKERS = (
    'agendaLive', 'agendaAudio', 'agendaVoiceAudition', 'agenda-audio',
    'console-rehearsal.js', 'meeting-agenda-live.js', 'meeting-agenda-runner.js',
    'data-a="start"', 'data-a="auto"', 'data-a="live"', 'data-a="takeover"',
)


class Quiet(SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


class AgendaEditOnlyStatic(unittest.TestCase):
    def test_html_and_js_no_longer_wire_show_control(self):
        html = (WEB / 'meeting-agenda.html').read_text(encoding='utf-8')
        for marker in REMOVED_MARKERS:
            self.assertNotIn(marker, html, marker)
        page = (WEB / 'assets/js/meeting-agenda-page.js').read_text(encoding='utf-8')
        for marker in ('window.KunyuRehearsal ||', '/api/show/command', '/api/host/speak',
                       'say_text', 'lease_acquire', 'lease_takeover', 'live.takeover',
                       '接管播控', '开始正式主持'):
            self.assertNotIn(marker, page, marker)
        desk = (WEB / 'assets/js/meeting-agenda-desk.js').read_text(encoding='utf-8')
        for marker in ('data-a="start"', 'data-a="auto"', 'data-a="live"',
                       'data-a="takeover"', '开始正式主持', '开始预览', '一次播完', '彩排'):
            self.assertNotIn(marker, desk, marker)


class AgendaEditOnlyBrowser(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        server = ThreadingHTTPServer(('127.0.0.1', 0), partial(Quiet, directory=WEB))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        cls.addClassCleanup(server.server_close)
        cls.addClassCleanup(server.shutdown)
        cls.url = f'http://127.0.0.1:{server.server_port}/'
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        cls.browser = pw.chromium.launch(args=['--no-sandbox'])
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.p = self.browser.new_page()
        self.addCleanup(self.p.close)
        self.actions = []
        self.writes = []
        state = {
            "revision": 1, "lease": None,
            "stage": {"online": True, "stale": False},
            "avatar": {"desired": "connected", "sessionid": "s1",
                       "conn": "connected", "speaking": False},
            "program": {"scene": "avatar_live"}, "graphic": {"preview": None, "program": None},
            "meeting": {"running": False}, "audio": {"muted": False},
        }
        p = self.p
        p.on('request', lambda req: self.writes.append((req.method, req.url))
             if req.method not in ('GET', 'HEAD') else None)

        def show_command(route):
            body = json.loads(route.request.post_data or '{}')
            self.actions.append(body.get('action', ''))
            route.fulfill(json={"code": 0, "data": {"state": state}})

        p.route('**/api/programme', lambda r: r.fulfill(json={"code": 0, "data": {
            "voice": "v1", "default_voice": "v1"}}))
        p.route('**/api/avatar', lambda r: r.fulfill(json={"code": 0, "data": {"avatars": []}}))
        p.route('**/api/host/voices', lambda r: r.fulfill(json={"code": 0, "data": {
            "voices": ["v1"], "default": "v1"}}))
        p.route('**/api/show/state', lambda r: r.fulfill(json={"code": 0, "data": state}))
        p.route('**/api/host/status', lambda r: r.fulfill(json={"code": 0, "data": {
            "running": False, "brain": {"state": "idle", "speaking": False}}}))
        p.route('**/api/show/command', show_command)

    def test_rehearsal_query_cannot_take_lease_or_show_live_controls(self):
        p = self.p
        p.goto(self.url + 'meeting-agenda.html?rehearsal=1&remote=1')
        expect(p.locator('#meetingAgendaDesk [data-v=summary]')).to_contain_text('12 个环节')
        p.wait_for_timeout(400)
        for selector in ('#agendaLive', '#agendaLiveConnect', '#agendaLiveRelease',
                         '#agendaLiveState', '#agendaAudio', '#agendaVoiceAudition',
                         '[data-a=start]', '[data-a=auto]', '[data-a=live]'):
            expect(p.locator(selector)).to_have_count(0)
        buttons = p.evaluate("""() => [...document.querySelectorAll('button')]
          .filter(b => { const r = b.getBoundingClientRect(), c = getComputedStyle(b);
            return r.width > 0 && r.height > 0 && c.display !== 'none' && c.visibility !== 'hidden'; })
          .map(b => (b.innerText || '').trim())""")
        for gone in ('接管播控', '交还播控', '开始正式主持', '开始预览', '一次播完（不逐项确认）'):
            self.assertNotIn(gone, buttons)
        self.assertEqual(self.actions, [])
        self.assertEqual([w for w in self.writes if '/api/show/command' in w[1]], [])
        self.assertEqual([w for w in self.writes if '/api/host/speak' in w[1]], [])


if __name__ == '__main__':
    unittest.main()
