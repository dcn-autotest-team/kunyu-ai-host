"""Agenda page -> real show control: takeover, live cue, observed finish, advance.

Runs the real page scripts against a mocked Show Control endpoint set. No real
services, no network, no render card.
"""
import json
import shutil
import subprocess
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
        native = []
        def on_dialog(dialog):
            native.append(dialog.message)
            dialog.dismiss()
        p.on('dialog', on_dialog)
        self.addCleanup(lambda: self.assertEqual(native, []))

    def _open(self, query='?rehearsal=1&remote=1'):
        plan = quote(json.dumps(PLAN, ensure_ascii=False), safe='')
        self.p.goto(self.url + 'meeting-agenda.html' + query + '#plan=' + plan)
        expect(self.p.locator('[data-v="summary"]')).to_contain_text('2 个环节')

    def test_live_takeover_then_cue_plays_and_advances(self):
        p = self.p
        self._open()
        expect(p.locator('#agendaLive')).to_be_visible()
        expect(p.locator('#agendaLiveState')).to_contain_text('未接管播控')

        p.locator('#agendaLiveConnect').click()
        p.get_by_role('button', name='接管播控', exact=True).last.click()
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

    def test_cancel_is_safe_and_the_dialog_fits_both_themes(self):
        p = self.p
        self._open()
        trigger = p.locator('#agendaLiveConnect')
        box = p.get_by_role('dialog', name='接管本场播控？')
        for width in (320, 390, 1366):
            for theme in ('light', 'dark'):
                with self.subTest(width=width, theme=theme):
                    p.set_viewport_size({'width': width, 'height': 760})
                    p.evaluate('theme => document.documentElement.dataset.theme = theme', theme)
                    trigger.click()
                    expect(box).to_contain_text('编导台将变为只读')
                    expect(box.get_by_role('button', name='取消')).to_be_focused()
                    self.assertTrue(box.evaluate("""d => d.matches(':modal') &&
                        d.scrollWidth <= d.clientWidth && d.getBoundingClientRect().left >= 0 &&
                        d.getBoundingClientRect().right <= innerWidth &&
                        [...d.querySelectorAll('button')].every(b=>b.offsetHeight>=44)"""))
                    p.keyboard.press('Escape' if theme == 'dark' else 'Enter')
                    expect(box).to_be_hidden()
                    expect(trigger).to_be_focused()
                    self.assertEqual(self.actions, [])

    def test_explicit_confirmation_only_once_and_release_cancel(self):
        p = self.p
        self._open()
        p.locator('#agendaLiveConnect').evaluate('b => { b.click(); b.click() }')
        expect(p.locator('dialog[open]')).to_have_count(1)
        p.keyboard.press('Tab')
        yes = p.get_by_role('button', name='接管播控', exact=True).last
        expect(yes).to_be_focused()
        yes.evaluate('b => { b.click(); b.click() }')
        release = p.locator('#agendaLiveRelease')
        expect(release).to_be_visible()
        self.assertEqual(self.actions, ['lease_acquire'])
        release.click()
        box = p.get_by_role('dialog', name='交还播控？')
        box.get_by_role('button', name='取消').click()
        expect(release).to_be_focused()
        self.assertEqual(self.actions, ['lease_acquire'])
        release.click()
        box.get_by_role('button', name='交还播控').click()
        expect(p.locator('#agendaLiveConnect')).to_be_visible()
        self.assertEqual(self.actions, ['lease_acquire', 'lease_release'])

    def test_lease_changed_while_asking_requires_new_confirmation(self):
        p = self.p
        self._open()
        p.locator('#agendaLiveConnect').click()
        expect(p.locator('.ma-confirm')).to_be_visible()
        with self.lock:
            self.show['lease'] = {'id':'L2', 'actor':'其他编导', 'expires_at':9_000_000_000_000_000}
            self.show['revision'] += 1
        p.evaluate('KunyuRehearsal.refresh()')
        expect(p.locator('#agendaLiveState')).to_contain_text('其他编导')
        p.get_by_role('button', name='接管播控', exact=True).last.click()
        expect(p.locator('#agendaAudioStatus')).to_contain_text('重新确认')
        self.assertEqual(self.actions, [])

    def test_nested_editor_cancel_keeps_draft_and_pagehide_cancels_takeover(self):
        p = self.p
        self._open()
        p.locator('[data-a=editor]').click()
        name = p.locator('[data-v=name]')
        name.fill('未保存的片段')
        close = p.locator('[data-a=close]')
        close.click()
        expect(p.locator('dialog[open]')).to_have_count(2)
        p.keyboard.press('Escape')
        expect(close).to_be_focused()
        expect(name).to_have_value('未保存的片段')
        close.click()
        p.get_by_role('button', name='放弃修改').click()
        expect(p.locator('dialog[open]')).to_have_count(0)
        p.locator('#agendaLiveConnect').click()
        p.evaluate("window.dispatchEvent(new Event('pagehide'))")
        expect(p.locator('dialog[open]')).to_have_count(0)
        self.assertEqual(self.actions, [])

    def _open_local_preview(self, video=True):
        if not shutil.which('ffmpeg'):
            self.skipTest('ffmpeg is required for the local media fixture')
        p = self.p
        p.set_viewport_size({'width': 390, 'height': 840})
        args = ['ffmpeg', '-loglevel', 'error', '-f', 'lavfi', '-i', 'sine=d=4']
        if video:
            args += ['-f', 'lavfi', '-i', 'color=red:s=320x180:d=4', '-c:v', 'libvpx', '-threads', '1']
        clip = subprocess.check_output(args + ['-c:a', 'libopus', '-f', 'webm', '-'], timeout=15)
        def frame(route):
            route.fulfill(content_type='image/svg+xml', headers={'X-Frame-Ts': '71'},
                          body='<svg xmlns="http://www.w3.org/2000/svg" width="320" height="180">'
                               '<rect width="320" height="180" fill="black"/></svg>')
        p.route('**/api/show/frame*', frame)
        p.route('**/api/agenda/video', lambda r: r.fulfill(content_type='video/webm', body=clip))
        p.route('**/api/avatar/*/stage', frame)
        self._open()
        p.locator('#agendaLiveConnect').click()
        p.get_by_role('button', name='接管播控', exact=True).last.click()
        expect(p.locator('#agendaLiveState')).to_contain_text('已接管 · 大屏在线')
        expect(p.locator('#agendaLiveFrame')).to_be_visible()
        p.locator('#agendaAudio').check()
        p.evaluate("""() => {
            const v = agendaProgrammeVideo;
            window.early = false;
            new MutationObserver(() => {
                if (agendaAudioStatus.textContent.includes('正在串讲') &&
                    (!v.videoWidth || v.readyState < 2 || v.paused)) window.early = true;
            }).observe(agendaAudioStatus, {childList: true});
        }""")
        p.get_by_role('button', name='开始本机彩排').click()
        p.locator('#agendaProgrammeStage').scroll_into_view_if_needed()
        for _ in range(100):
            if p.evaluate('agendaProgrammeVideo.currentTime > 0.72'):
                break
            p.wait_for_timeout(40)
        self.assertTrue(p.evaluate('agendaProgrammeVideo.currentTime > 0.72'))
        return p

    def test_local_preview_above_stage_until_stop(self):
        p = self._open_local_preview()
        expect(p.locator('#agendaAudioStatus')).to_contain_text('正在串讲')
        self.assertFalse(p.evaluate('window.early'))
        # DOM visibility alone also passes when an opaque stage snapshot covers the video.
        self.assertTrue(p.locator('#agendaProgrammeVideo').evaluate("""v => {
            const r = v.getBoundingClientRect();
            return v.videoWidth > 0 && document.elementFromPoint(r.x+r.width/2, r.y+r.height/3) === v;
        }"""))
        p.locator('[data-a=takeover]').click()
        expect(p.locator('#agendaLiveFrame')).to_be_visible()
        self.assertTrue(p.evaluate('agendaProgrammeVideo.paused && !agendaProgrammeVideo.src'))
        self.assertEqual(self.actions, ['lease_acquire'])

    def test_audio_only_clip_keeps_poster_and_does_not_claim_video(self):
        p = self._open_local_preview(video=False)
        expect(p.locator('#agendaAudioStatus')).to_contain_text('暂无画面')
        expect(p.locator('#agendaProgrammeImage')).to_be_visible()
        expect(p.locator('#agendaProgrammeCaption')).to_be_visible()
        expect(p.locator('#agendaLiveFrame')).to_be_hidden()
        self.assertFalse(p.evaluate('window.early || agendaProgrammeVideo.muted'))
        self.assertEqual(self.actions, ['lease_acquire'])

    def test_without_params_the_page_stays_isolated(self):
        p = self.p
        self._open(query='')
        expect(p.locator('#agendaLiveState')).to_contain_text('隔离彩排 · 未接播控')
        expect(p.locator('#agendaLiveConnect')).to_have_text('接管播控')
        # No lease/takeover traffic while the page is in isolated mode.
        # (The shared flow strip may still read show state for its status chip.)
        self.assertEqual(self.actions, [])


if __name__ == '__main__':
    unittest.main()
