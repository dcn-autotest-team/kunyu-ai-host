"""#925/#929: 议程页播控条按钮的 hidden 可见性、状态显隐与点击反馈。

覆盖：
- 桌面（1440×900）与窄屏（390×844）下，未接播控时「交还播控」「更换主持人或音色」
  必须真正隐藏（hidden + display:none + 0×0 + 不可聚焦），而不是被桌面 media rule 的
  display:inline-flex 覆盖成可见死按钮；
- 接管后「接管播控」消失、「交还播控」出现；取消/确认交还后状态与按钮同步；
- 只有可编辑的本场节目单才挂载「更换主持人或音色」；彩排/正式播控态不显示；
- 可见按钮可达（键盘可聚焦）、弹出确认框；隐藏/禁用按钮不产生任何静默命令。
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
  for (const id of ['agendaLive', 'agendaLiveState', 'agendaLiveConnect',
                    'agendaLiveRelease', 'agendaHostEdit']) {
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


class Quiet(SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


class AgendaLiveBarVisibility(unittest.TestCase):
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
        env = {"state": state, "actions": [], "dialogs": []}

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
                route.fulfill(json={"code": 0, "data": {
                    "lease_id": "L1", "state": json.loads(json.dumps(state))}})
                return
            if action == "lease_release":
                state["lease"] = None
                state["revision"] += 1
                route.fulfill(json={"code": 0, "data": {
                    "state": json.loads(json.dumps(state))}})
                return
            route.fulfill(json={"code": 0, "data": {"state": json.loads(json.dumps(state))}})

        def plan_route(route):
            if route.request.method == "GET":
                route.fulfill(json={"plan": RECORD, "version": 1})
                return
            body = json.loads(route.request.post_data or '{}')
            record = dict(RECORD, version=2, **body)
            route.fulfill(json={"plan": record, "version": 2})

        p.route('**/api/programme', programme)
        p.route('**/api/avatar', avatars)
        p.route('**/api/avatar/*/stage', lambda r: r.fulfill(status=404, body='no image'))
        p.route('**/api/host/voices', voices)
        p.route('**/api/show/state', show_state)
        p.route('**/api/host/status', host_status)
        p.route('**/api/show/command', show_command)
        p.route('**/api/show/frame*', lambda r: r.fulfill(status=404, body='no frame'))
        p.route('**/api/agenda/video', lambda r: r.fulfill(status=409, body='rehearsal only'))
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

    def test_not_connected_hides_release_and_host_edit_at_desktop_and_mobile(self):
        for width, height in ((1440, 900), (390, 844)):
            with self.subTest(viewport=(width, height)):
                p, env = self._make_page(width, height)
                p.goto(self.url + 'meeting-agenda.html')
                expect(p.locator('#agendaLiveState')).to_have_text('未接播控')
                info = p.evaluate(PROBE)
                self.assertFalse(info['agendaLive']['hidden'])
                self._assert_visible_button(p, info, 'agendaLiveConnect', '接管播控')
                self.assertFalse(info['agendaLiveConnect']['disabled'])
                self._assert_hidden_button(p, info, 'agendaLiveRelease')
                self.assertTrue(info['agendaLiveRelease']['disabled'])
                self._assert_hidden_button(p, info, 'agendaHostEdit')

                # Hidden/disabled controls must not fire commands or open a dialog.
                p.evaluate("""() => {
                    document.getElementById('agendaLiveRelease').click();
                    document.getElementById('agendaHostEdit').click();
                }""")
                p.wait_for_timeout(350)
                self.assertEqual(env['actions'], [])
                self.assertEqual(env['dialogs'], [])
                self.assertEqual(p.locator('dialog[open]').count(), 0)
                self.assertEqual(p.locator('#agendaLiveState').inner_text(), '未接播控')

    def test_takeover_and_release_visibility_desktop_and_mobile(self):
        for width, height in ((1440, 900), (390, 844)):
            with self.subTest(viewport=(width, height)):
                p, env = self._make_page(width, height)
                p.goto(self.url + 'meeting-agenda.html?rehearsal=1&remote=1')
                expect(p.locator('#agendaLiveState')).to_contain_text('未接管播控')
                info = p.evaluate(PROBE)
                self._assert_visible_button(p, info, 'agendaLiveConnect', '接管播控')
                self.assertFalse(info['agendaLiveConnect']['disabled'])
                self._assert_hidden_button(p, info, 'agendaLiveRelease')
                self._assert_hidden_button(p, info, 'agendaHostEdit')

                p.locator('#agendaLiveConnect').click()
                box = p.get_by_role('dialog', name='接管本场播控？')
                expect(box).to_be_visible()
                box.get_by_role('button', name='接管播控', exact=True).click()
                expect(p.locator('#agendaLiveState')).to_contain_text('已接管')
                expect(p.locator('#agendaLiveConnect')).to_be_hidden()
                expect(p.locator('#agendaLiveRelease')).to_be_visible()
                info = p.evaluate(PROBE)
                self._assert_hidden_button(p, info, 'agendaLiveConnect')
                self.assertTrue(info['agendaLiveConnect']['disabled'])
                self._assert_visible_button(p, info, 'agendaLiveRelease', '交还播控')
                self.assertFalse(info['agendaLiveRelease']['disabled'])
                self._assert_hidden_button(p, info, 'agendaHostEdit')
                self.assertEqual(env['actions'], ['lease_acquire'])

                # Clicking the now-hidden connect must not produce another command/dialog.
                p.evaluate("() => document.getElementById('agendaLiveConnect').click()")
                p.wait_for_timeout(300)
                self.assertEqual(env['actions'], ['lease_acquire'])
                self.assertEqual(p.locator('dialog[open]').count(), 0)

                # Cancel release: focus returns to the trigger, lease stays held.
                p.locator('#agendaLiveRelease').click()
                release_box = p.get_by_role('dialog', name='交还播控？')
                expect(release_box).to_be_visible()
                release_box.get_by_role('button', name='取消').click()
                expect(release_box).to_be_hidden()
                expect(p.locator('#agendaLiveRelease')).to_be_focused()
                self.assertEqual(env['actions'], ['lease_acquire'])
                expect(p.locator('#agendaLiveState')).to_contain_text('已接管')

                # Confirm release: connect returns, release disappears again.
                p.locator('#agendaLiveRelease').click()
                release_box = p.get_by_role('dialog', name='交还播控？')
                release_box.get_by_role('button', name='交还播控').click()
                expect(p.locator('#agendaLiveState')).to_contain_text('未接管播控')
                expect(p.locator('#agendaLiveConnect')).to_be_visible()
                expect(p.locator('#agendaLiveRelease')).to_be_hidden()
                info = p.evaluate(PROBE)
                self._assert_visible_button(p, info, 'agendaLiveConnect', '接管播控')
                self.assertFalse(info['agendaLiveConnect']['disabled'])
                self._assert_hidden_button(p, info, 'agendaLiveRelease')
                self.assertEqual(env['actions'], ['lease_acquire', 'lease_release'])

    def test_host_edit_only_visible_for_editable_rundown_and_opens_dialog(self):
        # 可编辑的本场节目单：挂载并可用（桌面与窄屏均可见，键盘可聚焦）。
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

        # 同一份 rundown 在正式播控（rehearsal=1&remote=1）下不可更换本场主持人。
        live_page, live_env = self._make_page(1440, 900, with_plan=True)
        live_page.goto(self.url + 'meeting-agenda.html?rehearsal=1&remote=1')
        expect(live_page.locator('#meetingAgendaDesk [data-v=summary]')).to_contain_text('2 个环节')
        live_info = live_page.evaluate(PROBE)
        self._assert_hidden_button(live_page, live_info, 'agendaHostEdit')
        expect(live_page.locator('#agendaHostEdit')).to_be_hidden()
        live_page.evaluate("() => document.getElementById('agendaHostEdit').click()")
        live_page.wait_for_timeout(300)
        self.assertEqual(live_page.locator('#planHostChoice').count(), 0)
        self.assertEqual(live_env['actions'], [])


if __name__ == '__main__':
    unittest.main()
