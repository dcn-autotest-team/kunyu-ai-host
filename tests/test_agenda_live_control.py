"""Agenda page -> real show control: takeover, live cue, observed finish, advance.

Runs the real page scripts against a mocked Show Control endpoint set. No real
services, no network, no render card.
"""
import json
import threading
import unittest
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote

from playwright.sync_api import expect, sync_playwright

WEB = Path(__file__).resolve().parents[1] / 'web'
PLAN = {
    "schema": "kunyu-kickoff-plan/1",
    "cues": [
        {"id": "01", "kind": "fixed", "minutes": 3, "title": "正式开场",
         "owner": "鲲语", "content": "各位好，欢迎来到今天的年度启动会。", "backup": ""},
        {"id": "02", "kind": "human", "minutes": 10, "title": "领导致辞",
         "owner": "嘉宾", "content": "接下来进入领导致辞。", "backup": ""},
    ],
}


class Quiet(SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


class AgendaLiveControl(unittest.TestCase):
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
        self.lock = threading.Lock()
        self.said = []
        self.actions = []
        self.frame_requests = 0
        self.video_requests = 0
        self.show_reads = 0
        self.true_left = 0
        self.show = {
            "revision": 1,
            "lease": None,
            "stage": {"online": True, "stale": False},
            "avatar": {"desired": "connected", "sessionid": "s1",
                       "conn": "connected", "speaking": False},
            "program": {"scene": "avatar_live"},
            "graphic": {"preview": None, "program": None},
            "meeting": {"running": False},
            "audio": {"muted": False},
        }
        self.host = {"running": False, "brain": {"state": "idle", "speaking": False}}
        self._mock_apis()

    def _mock_apis(self):
        p = self.p

        def programme(route):
            route.fulfill(json={"code": 0, "data": {"voice": "v1", "default_voice": "v1"}})

        def avatars(route):
            route.fulfill(json={"code": 0, "data": {"avatars": [
                {"avatar_id": "a1", "name": "主持人", "in_use": True,
                 "renderable": True, "stage": True}]}})

        def voices(route):
            route.fulfill(json={"code": 0, "data": {
                "voices": ["v1"], "default": "v1", "display_names": {"v1": "音色一"}}})

        def show_state(route):
            with self.lock:
                self.show_reads += 1
                data = json.loads(json.dumps(self.show))
                if self.true_left > 0:
                    self.true_left -= 1
                    data["avatar"]["speaking"] = True
                    if self.true_left == 0:
                        self.show["avatar"]["speaking"] = False
                else:
                    data["avatar"]["speaking"] = False
            route.fulfill(json={"code": 0, "data": data})

        def host_status(route):
            route.fulfill(json={"code": 0, "data": self.host})

        def show_command(route):
            body = json.loads(route.request.post_data or '{}')
            action = body.get("action", "")
            with self.lock:
                self.actions.append(action)
                if action in ("lease_acquire", "lease_takeover"):
                    self.show["lease"] = {"id": "L1", "actor": body.get("actor", ""),
                                          "control_run": "run1",
                                          "expires_at": 9_000_000_000_000_000}
                    self.show["revision"] += 1
                    route.fulfill(json={"code": 0, "data": {
                        "lease_id": "L1", "state": self.show}})
                    return
                if action == "say_text":
                    self.said.append(body.get("args", {}).get("text", ""))
                    self.show["avatar"]["speaking"] = True
                    self.true_left = 3
                    self.show["revision"] += 1
                    route.fulfill(json={"code": 0, "data": {
                        "state": self.show, "ack": {"acked": True, "delivered": True}}})
                    return
                if action == "interrupt":
                    self.true_left = 0
                    self.show["avatar"]["speaking"] = False
                    self.show["revision"] += 1
                    route.fulfill(json={"code": 0, "data": {"state": self.show}})
                    return
            route.fulfill(json={"code": 0, "data": {"state": self.show}})

        def show_frame(route):
            with self.lock:
                self.frame_requests += 1
            route.fulfill(status=404, body='no frame')

        def agenda_video(route):
            with self.lock:
                self.video_requests += 1
            route.fulfill(status=409, body='rehearsal only')

        p.route('**/api/programme', programme)
        p.route('**/api/avatar', avatars)
        p.route('**/api/host/voices', voices)
        p.route('**/api/show/state', show_state)
        p.route('**/api/host/status', host_status)
        p.route('**/api/show/command', show_command)
        p.route('**/api/show/frame*', show_frame)
        p.route('**/api/agenda/video', agenda_video)
        p.on('dialog', lambda dialog: dialog.accept())

    def _open(self, query='?rehearsal=1&remote=1'):
        plan = quote(json.dumps(PLAN, ensure_ascii=False), safe='')
        self.p.goto(self.url + 'meeting-agenda.html' + query + '#plan=' + plan)
        expect(self.p.locator('[data-v="summary"]')).to_contain_text('2 个环节')

    def test_live_takeover_then_cue_plays_and_advances(self):
        p = self.p
        self._open()
        expect(p.locator('#agendaLive')).to_be_visible()
        expect(p.locator('#agendaLiveState')).to_contain_text('未接管正式播控')

        p.locator('#agendaLiveConnect').click()
        expect(p.locator('#agendaLiveState')).to_contain_text('已接管 · 大屏在线')
        expect(p.locator('#agendaLiveConnect')).to_be_hidden()
        expect(p.locator('#agendaLiveRelease')).to_be_visible()

        start = p.get_by_role('button', name='开始正式主持')
        expect(start).to_be_visible()
        start.click()
        # The desk uses its own modal confirm (not the browser dialog).
        p.locator('.ma-confirm button[data-a="yes"]').click()

        # Cue 01 is fixed: it must go through say_text, be observed finishing,
        # and the runner must advance to cue 02's manual hold (not finish/guess).
        expect(p.locator('[data-a="continue"]')).to_be_visible(timeout=15000)
        with self.lock:
            self.assertIn(PLAN['cues'][0]['content'], self.said)
            self.assertIn('say_text', self.actions)
        # The agenda page is a show-control client here, not the isolated MP4 page.
        self.assertEqual(self.video_requests, 0)

    def test_without_params_the_page_stays_isolated(self):
        p = self.p
        self._open(query='')
        expect(p.locator('#agendaLiveState')).to_contain_text('隔离彩排 · 未接正式播控')
        expect(p.locator('#agendaLiveConnect')).to_have_text('启用正式播控')
        # No lease/takeover traffic while the page is in isolated mode.
        # (The shared flow strip may still read show state for its status chip.)
        self.assertEqual(self.actions, [])


if __name__ == '__main__':
    unittest.main()
