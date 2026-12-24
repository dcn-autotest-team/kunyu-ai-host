"""#927/#925: 议程页只做编辑/交接，播控条与接管播控入口已移除。

覆盖：
- 1440×900 与 390×844 下，`meeting-agenda.html`（含 `?rehearsal=1&remote=1`）不再渲染
  agendaLive / agendaAudio 等播控或彩排控件，也不出现「接管播控 / 交还播控 /
  开始正式主持 / 开始预览 / 一次播完」按钮；
- 页面不发送 `/api/show/command`，不占用 Show Control 租约；
- 可编辑的本场节目单才显示「更换主持人或音色」，无本场 rundown 时真正隐藏
  （hidden + display:none + 0×0 + 不可聚焦），保留 #925 的 hidden 回归。
"""
import json
import threading
import unittest
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

WEB = Path(__file__).resolve().parents[1] / 'web'

PLAN = {
    "schema": "kunyu-kickoff-plan/1",
    "cues": [
        {"id": "01", "kind": "fixed", "minutes": 3, "title": "正式开场",
         "owner": "鲲语", "content": "各位好，欢迎来到今天的会议。", "backup": ""},
        {"id": "02", "kind": "human", "minutes": 10, "title": "领导致辞",
         "owner": "嘉宾", "content": "接下来进入领导致辞。", "backup": ""},
    ],
}
RECORD = {
    "rundown_id": "run-bar",
    "meeting_key": "",
    "actor": "tester",
    "version": 1,
    "plan": dict(PLAN, stage_presenter="a924-glide-b",
                 stage_host={"avatar_id": "a924-glide-b", "voice": "v1"}),
    "updated_at": "2026-12-24T00:00:00Z",
    "updated_by": "tester",
}

PROBE = r"""() => {
  const out = {};
  for (const id of ['agendaHostEdit', 'agendaStatus']) {
    const e = document.getElementById(id);
    if (!e) { out[id] = null; continue; }
    const r = e.getBoundingClientRect(), cs = getComputedStyle(e);
    let focusable = false;
    try {
      e.focus({preventScroll: true});
      focusable = document.activeElement === e;
      if (focusable) e.blur();
    } catch (_) { /* ignore */ }
    out[id] = {
      hidden: e.hidden,
      display: cs.display,
      visibility: cs.visibility,
      disabled: !!e.disabled,
      w: Math.round(r.width),
      h: Math.round(r.height),
      focusable,
      text: (e.innerText || e.textContent || '').trim(),
    };
  }
  return out;
}"""

REMOVED = (
    '#agendaLive', '#agendaLiveState', '#agendaLiveConnect', '#agendaLiveRelease',
    '#agendaLiveFrame', '#agendaAudio', '#agendaVoiceAudition', '#agendaAudioStatus',
    '[data-a="start"]', '[data-a="auto"]', '[data-a="live"]', '[data-a="takeover"]',
    '[data-a="continue"]', '[data-a="stopped"]', '[data-a="resume"]', '[data-a="finish"]',
)


class Quiet(SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


class AgendaEditOnlyPage(unittest.TestCase):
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

    def _make_page(self, width=1440, height=900, with_plan=False):
        p = self.browser.new_page(viewport={'width': width, 'height': height})
        self.addCleanup(p.close)
        if with_plan:
            p.add_init_script(
                "try { sessionStorage.setItem('kunyu.rehearsal.rundown.v1', 'run-bar'); }"
                " catch (e) {}")
        state = {
            "revision": 1,
            "lease": None,
            "stage": {"online": False, "stale": False},
            "avatar": {"desired": "connected", "sessionid": "s1",
                       "conn": "connected", "speaking": False},
            "program": {"scene": "avatar_live"},
            "graphic": {"preview": None, "program": None},
            "meeting": {"running": False},
            "audio": {"muted": False},
        }
        env = {"state": state, "actions": [], "dialogs": [], "writes": []}

        def programme(route):
            route.fulfill(json={"code": 0, "data": {"voice": "v1", "default_voice": "v1"}})

        def avatars(route):
            route.fulfill(json={"code": 0, "data": {
                "avatars": [
                    {"avatar_id": "tpl_t16", "name": "原真人", "status": "completed",
                     "in_use": True, "renderable": True, "stage": True},
                    {"avatar_id": "a924-glide-b", "name": "T·AI·小泰",
                     "status": "completed", "in_use": False, "renderable": True},
                ],
                "procedural_presenters": [
                    {"id": "a924-glide-b", "name": "鲲泰双翼", "kind": "procedural-stage"},
                ],
            }})

        def voices(route):
            route.fulfill(json={"code": 0, "data": {
                "voices": ["v1"], "default": "v1", "display_names": {"v1": "音色一"}}})

        def show_state(route):
            route.fulfill(json={"code": 0, "data": json.loads(json.dumps(state))})

        def host_status(route):
            route.fulfill(json={"code": 0, "data": {
                "running": False, "brain": {"state": "idle", "speaking": False}}})

        def show_command(route):
            body = json.loads(route.request.post_data or '{}')
            action = body.get("action", "")
            env["actions"].append(action)
            if action in ("lease_acquire", "lease_takeover"):
                state["lease"] = {"id": "L1", "actor": body.get("actor", ""),
                                  "control_run": "run1",
                                  "expires_at": 9_000_000_000_000_000}
                state["revision"] += 1
            route.fulfill(json={"code": 0, "data": {"state": json.loads(json.dumps(state))}})

        def plan_route(route):
            if route.request.method == "GET":
                route.fulfill(json={"plan": RECORD, "version": 1})
                return
            route.fulfill(json={"plan": RECORD, "version": 2})

        p.on('request', lambda req: env["writes"].append((req.method, req.url))
             if req.method not in ('GET', 'HEAD') else None)
        p.route('**/api/programme', programme)
        p.route('**/api/avatar', avatars)
        p.route('**/api/avatar/*/stage', lambda r: r.fulfill(status=404, body='no image'))
        p.route('**/api/host/voices', voices)
        p.route('**/api/show/state', show_state)
        p.route('**/api/host/status', host_status)
        p.route('**/api/show/command', show_command)
        p.route('**/api/show/frame*', lambda r: r.fulfill(status=404, body='no frame'))
        p.route('**/api/agenda/video', lambda r: r.fulfill(status=409, body='edit only'))
        if with_plan:
            p.route('**/api/show/rehearsal-plan*', plan_route)
        else:
            p.route('**/api/show/rehearsal-plan*', lambda r: r.fulfill(
                json={"plan": None, "version": 0}))

        def on_dialog(dialog):
            env["dialogs"].append(dialog.message)
            dialog.dismiss()

        p.on('dialog', on_dialog)
        return p, env

    def _assert_hidden_button(self, p, info, eid):
        self.assertTrue(info[eid]['hidden'], info[eid])
        self.assertEqual(info[eid]['display'], 'none', info[eid])
        self.assertEqual((info[eid]['w'], info[eid]['h']), (0, 0), info[eid])
        self.assertFalse(info[eid]['focusable'], info[eid])
        expect(p.locator('#' + eid)).to_be_hidden()

    def _assert_visible_button(self, p, info, eid, text):
        self.assertFalse(info[eid]['hidden'], info[eid])
        self.assertNotEqual(info[eid]['display'], 'none', info[eid])
        self.assertGreater(info[eid]['w'], 0, info[eid])
        self.assertGreater(info[eid]['h'], 0, info[eid])
        self.assertTrue(info[eid]['focusable'], info[eid])
        self.assertEqual(info[eid]['text'], text, info[eid])
        expect(p.locator('#' + eid)).to_be_visible()

    def test_live_bar_and_dead_controls_are_gone_without_takeover(self):
        for width, height in ((1440, 900), (390, 844)):
            for query in ('', '?rehearsal=1&remote=1'):
                with self.subTest(viewport=(width, height), query=query):
                    p, env = self._make_page(width, height)
                    p.goto(self.url + 'meeting-agenda.html' + query)
                    expect(p.locator('#meetingAgendaDesk [data-v=summary]')).to_contain_text('12 个环节')
                    p.wait_for_timeout(300)
                    for selector in REMOVED:
                        expect(p.locator(selector)).to_have_count(0)
                    info = p.evaluate(PROBE)
                    self.assertIsNotNone(info['agendaHostEdit'])
                    self.assertIsNotNone(info['agendaStatus'])
                    self.assertFalse(info['agendaStatus']['hidden'])
                    self.assertGreater(info['agendaStatus']['w'], 0)
                    self.assertTrue(info['agendaStatus']['text'])
                    self.assertTrue(
                        '交给正式编导台' in info['agendaStatus']['text']
                        or '尚未交接' in info['agendaStatus']['text'], info['agendaStatus'])
                    labels = p.evaluate("""() => [...document.querySelectorAll('button')]
                      .filter(b => {
                        const r = b.getBoundingClientRect(), c = getComputedStyle(b);
                        return r.width > 0 && r.height > 0 && c.display !== 'none' && c.visibility !== 'hidden';
                      }).map(b => (b.innerText || '').trim())""")
                    for gone in ('接管播控', '交还播控', '开始正式主持', '开始预览',
                                 '一次播完（不逐项确认）', '试听音色'):
                        self.assertNotIn(gone, labels)
                    self.assertNotIn('彩排', p.evaluate('document.body.innerText'))
                    # 即使 URL 带 rehearsal/remote，也不能占用租约或发送舞台指令。
                    self.assertEqual(env['actions'], [])
                    self.assertIsNone(env['state']['lease'])
                    self.assertEqual([w for w in env['writes']
                                      if '/api/show/command' in w[1]], [])

    def test_host_edit_only_visible_for_editable_rundown_and_opens_dialog(self):
        # 无本场 rundown：按钮必须真正隐藏（1440 与 390 一致，保留 #925 回归）。
        for width, height in ((1440, 900), (390, 844)):
            with self.subTest(view='no-plan', viewport=(width, height)):
                p, env = self._make_page(width, height)
                p.goto(self.url + 'meeting-agenda.html')
                expect(p.locator('#meetingAgendaDesk [data-v=summary]')).to_contain_text('12 个环节')
                info = p.evaluate(PROBE)
                self._assert_hidden_button(p, info, 'agendaHostEdit')
                p.evaluate("() => document.getElementById('agendaHostEdit').click()")
                p.wait_for_timeout(200)
                self.assertEqual(p.locator('#planHostChoice').count(), 0)
                self.assertEqual(env['actions'], [])

        # 可编辑的本场节目单：桌面与窄屏都可见、可聚焦，点击打开本场主持人弹窗。
        p, env = self._make_page(1440, 900, with_plan=True)
        p.goto(self.url + 'meeting-agenda.html')
        expect(p.locator('#meetingAgendaDesk [data-v=summary]')).to_contain_text('2 个环节')
        expect(p.locator('#agendaHostEdit')).to_be_visible()
        info = p.evaluate(PROBE)
        self._assert_visible_button(p, info, 'agendaHostEdit', '更换主持人或音色')
        p.set_viewport_size({'width': 390, 'height': 844})
        info = p.evaluate(PROBE)
        self.assertFalse(info['agendaHostEdit']['hidden'])
        self.assertNotEqual(info['agendaHostEdit']['display'], 'none')
        self.assertTrue(info['agendaHostEdit']['focusable'])
        expect(p.locator('#agendaHostEdit')).to_be_visible()
        p.set_viewport_size({'width': 1440, 'height': 900})

        p.locator('#agendaHostEdit').click()
        dialog = p.locator('#planHostChoice')
        expect(dialog).to_be_visible()
        expect(p.locator('#planHostConfirm')).to_be_enabled()
        p.keyboard.press('Escape')
        expect(dialog).to_have_count(0)
        expect(p.locator('#agendaHostEdit')).to_be_focused()
        self.assertEqual(env['actions'], [])

        # ?rehearsal=1&remote=1 不再是独立播控模式：仍按可编辑本场节目单展示同一入口。
        live_page, live_env = self._make_page(1440, 900, with_plan=True)
        live_page.goto(self.url + 'meeting-agenda.html?rehearsal=1&remote=1')
        expect(live_page.locator('#meetingAgendaDesk [data-v=summary]')).to_contain_text('2 个环节')
        expect(live_page.locator('#agendaHostEdit')).to_be_visible()
        live_page.locator('#agendaHostEdit').click()
        expect(live_page.locator('#planHostChoice')).to_be_visible()
        live_page.keyboard.press('Escape')
        expect(live_page.locator('#planHostChoice')).to_have_count(0)
        self.assertEqual(live_env['actions'], [])


if __name__ == '__main__':
    unittest.main()
