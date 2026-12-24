"""议程编辑页跟随节目设置：形象与音色同步自 /api/programme + /api/avatar。

覆盖：
- 独立打开 meeting-agenda.html 时显示当前节目形象/T16 与节目音色，状态行说明尚未交接；
- 内嵌在编导台时，子页通过父页转发同步节目设置；
- 本页只编辑/交接：#agendaAudio / #agendaVoiceAudition 等彩排音频控件已移除（#927）。
"""
import threading
import unittest
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from playwright.sync_api import sync_playwright, expect


class Quiet(SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


PROGRAMME = {'code': 0, 'data': {'voice': 'zh_spark_yanglan', 'default_voice': 'zh_meet_m01'}}
AVATARS = {'code': 0, 'data': {'avatars': [{
    'avatar_id': 'tpl_meeting_room_man', 'name': '坐姿会议室男主持（T16 模板）',
    'status': 'completed', 'in_use': True, 'renderable': True, 'stage': True,
}]}}
VOICES = {'code': 0, 'data': {'voices': ['zh_spark_yanglan'], 'default': 'zh_meet_m01',
                               'display_names': {'zh_spark_yanglan': '杨澜'}}}


class AgendaProgrammeSync(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = Path(__file__).resolve().parents[1] / 'web'
        server = ThreadingHTTPServer(('127.0.0.1', 0), partial(Quiet, directory=root))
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
        self.p.route('**/api/programme', lambda r: r.fulfill(json=PROGRAMME))
        self.p.route('**/api/avatar', lambda r: r.fulfill(json=AVATARS))
        self.p.route('**/api/avatar/*/stage',
                     lambda r: r.fulfill(body=b'\x89PNG\r\n\x1a\n', content_type='image/png'))
        self.p.route('**/api/host/voices', lambda r: r.fulfill(json=VOICES))

    def test_standalone_shows_programme_avatar_and_voice(self):
        p = self.p
        p.goto(self.url + 'meeting-agenda.html')
        expect(p.locator('#agendaProgrammeAvatar')).to_have_text('坐姿会议室男主持（T16 模板）')
        expect(p.locator('#agendaProgrammeVoice')).to_have_text('音色：杨澜')
        img = p.locator('#agendaProgrammeImage')
        expect(img).to_be_visible()
        self.assertIn('/api/avatar/tpl_meeting_room_man/stage', img.get_attribute('src'))
        expect(p.locator('#agendaStatus')).to_contain_text('交给正式编导台')
        for removed in ('#agendaAudio', '#agendaVoiceAudition', '#agendaAudioStatus',
                        '#agendaLive', '#agendaLiveConnect'):
            expect(p.locator(removed)).to_have_count(0)

    def test_embedded_agenda_gets_programme_through_parent(self):
        p = self.p
        p.goto(self.url + 'console-next.html?rehearsal=1&remote=1&workspace=full')
        p.locator('#meetingAgenda summary').click()
        frame = p.frame_locator('#meetingAgenda iframe')
        expect(frame.locator('#agendaProgrammeAvatar')).to_have_text('坐姿会议室男主持（T16 模板）')
        expect(frame.locator('#agendaProgrammeVoice')).to_have_text('音色：杨澜')
        expect(frame.locator('#agendaStatus')).to_be_visible()
        expect(frame.locator('#agendaStatus')).to_contain_text('交给正式编导台')
        expect(frame.locator('#agendaVoiceAudition')).to_have_count(0)
        expect(frame.locator('#agendaLive')).to_have_count(0)


if __name__ == '__main__':
    unittest.main()
