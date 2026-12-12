"""议程彩排跟随数字人：形象与音色同步自 /api/programme + /api/avatar。

覆盖：
- 独立打开 meeting-agenda.html 时显示当前节目形象/T16 与节目音色；
- 「试听音色」走 /api/tts/preview，听到的是节目音色而不是浏览器本地语音；
- 彩排时数字人画面走 /api/agenda/video，画面上叠加同段串词字幕；
- 会议进行中（409）时退回节目音色音频，不占用 18830；
- 内嵌在编导台时，子页通过父页转发拿音频（沙箱 iframe 不直连同源接口）。
"""
import io
import json
import os
import shutil
import subprocess
import tempfile
import threading
import unittest
import wave
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote

from playwright.sync_api import sync_playwright, expect


class Quiet(SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


def silent_wav(seconds=0.12, rate=24000):
    buf = io.BytesIO()
    with wave.open(buf, 'wb') as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b'\x00\x00' * int(rate * seconds))
    return buf.getvalue()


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
        cls.wav = silent_wav()
        cls.video = None
        if shutil.which('ffmpeg'):
            path = Path(tempfile.mkstemp(suffix='.webm')[1])
            cls.addClassCleanup(lambda: os.path.exists(path) and os.unlink(path))
            subprocess.run([
                'ffmpeg', '-y', '-loglevel', 'error',
                '-f', 'lavfi', '-i', 'color=c=0x223344:s=640x360:d=2',
                '-f', 'lavfi', '-i', 'sine=frequency=440:duration=2',
                '-c:v', 'libvpx', '-b:v', '200k', '-c:a', 'libopus', '-shortest',
                str(path),
            ], check=True, timeout=30)
            cls.video = path.read_bytes()
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        cls.browser = pw.chromium.launch(args=['--no-sandbox'])
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.p = self.browser.new_page()
        self.addCleanup(self.p.close)
        self.tts_calls = []
        self.p.route('**/api/programme', lambda r: r.fulfill(json=PROGRAMME))
        self.p.route('**/api/avatar', lambda r: r.fulfill(json=AVATARS))
        self.p.route('**/api/avatar/*/stage',
                     lambda r: r.fulfill(body=b'\x89PNG\r\n\x1a\n', content_type='image/png'))
        self.p.route('**/api/host/voices', lambda r: r.fulfill(json=VOICES))
        self.p.route('**/api/tts/preview', self._preview)
        self.p.route('**/api/agenda/video', self._video_live)

    def _video_live(self, route):
        # 默认按“会议进行中”返回，彩排应退回节目音色音频（不依赖 GPU/编解码）。
        route.fulfill(status=409, json={'code': 'meeting_live',
                                       'message': '会议正在进行，彩排暂不生成数字人画面'})

    def _preview(self, route):
        self.tts_calls.append(route.request.post_data_json)
        route.fulfill(body=self.wav, content_type='audio/wav')

    def test_standalone_shows_programme_avatar_and_voice(self):
        p = self.p
        p.goto(self.url + 'meeting-agenda.html')
        expect(p.locator('#agendaProgrammeAvatar')).to_have_text('坐姿会议室男主持（T16 模板）')
        expect(p.locator('#agendaProgrammeVoice')).to_have_text('音色：杨澜（zh_spark_yanglan）')
        img = p.locator('#agendaProgrammeImage')
        expect(img).to_be_visible()
        self.assertIn('/api/avatar/tpl_meeting_room_man/stage', img.get_attribute('src'))
        expect(p.locator('#agendaAudioStatus')).to_have_text('默认静音：数字人口型与字幕照常。')

    def test_audition_uses_programme_tts(self):
        p = self.p
        p.goto(self.url + 'meeting-agenda.html')
        p.get_by_role('button', name='试听音色').click()
        expect(p.locator('#agendaAudioStatus')).to_contain_text('试听完成')
        self.assertEqual(len(self.tts_calls), 1)
        self.assertEqual(self.tts_calls[0]['text'], '大家好，我是今天的主持人，现在开始今天的会议。')

    def test_embedded_agenda_gets_programme_through_parent(self):
        p = self.p
        p.goto(self.url + 'console-next.html')
        p.locator('#meetingAgenda summary').click()
        frame = p.frame_locator('#meetingAgenda iframe')
        expect(frame.locator('#agendaProgrammeAvatar')).to_have_text('坐姿会议室男主持（T16 模板）')
        expect(frame.locator('#agendaProgrammeVoice')).to_have_text('音色：杨澜（zh_spark_yanglan）')
        frame.get_by_role('button', name='试听音色').click()
        expect(frame.locator('#agendaAudioStatus')).to_contain_text('试听完成')
        self.assertEqual(self.tts_calls[0]['text'], '大家好，我是今天的主持人，现在开始今天的会议。')

    def test_rehearsal_speaks_with_programme_voice(self):
        p = self.p
        p.goto(self.url + 'meeting-agenda.html')
        p.locator('#agendaAudio').check()
        expect(p.locator('#agendaAudioStatus')).to_contain_text('数字人将按节目音色出声')
        p.get_by_role('button', name='开始本机彩排').click()
        for _ in range(100):
            if self.tts_calls:
                break
            p.wait_for_timeout(50)
        self.assertEqual(len(self.tts_calls), 1)
        self.assertIn('各位来宾', self.tts_calls[0]['text'])

    def test_rehearsal_plays_avatar_video_with_captions(self):
        if not self.video:
            self.skipTest('本机没有 ffmpeg，无法生成浏览器可播放的画面夹具')
        p = self.p
        calls = []

        def video(route):
            calls.append(json.loads(route.request.post_data))
            route.fulfill(body=self.video, content_type='video/mp4')

        p.unroute('**/api/agenda/video')
        p.route('**/api/agenda/video', video)
        plan = {'schema': 'kunyu-kickoff-plan/1', 'cues': [{
            'id': '01', 'kind': 'fixed', 'minutes': 5, 'title': '开场',
            'owner': '', 'content': '各位来宾，欢迎参加今天的会议。',
            'topic': '', 'backup': '', 'question': '', 'backupQuestion': '',
        }]}
        p.goto(self.url + 'meeting-agenda.html#plan=' + quote(json.dumps(plan)))
        p.get_by_role('button', name='开始本机彩排').click()
        expect(p.locator('#agendaProgrammeVideo')).to_be_visible(timeout=10000)
        expect(p.locator('#agendaProgrammeCaption')).to_be_visible()
        expect(p.locator('#agendaProgrammeCaptionText')).to_contain_text('各位来宾')
        self.assertEqual(calls[0]['text'], '各位来宾，欢迎参加今天的会议。')
        self.assertEqual(self.tts_calls, [])

    def _local_video(self):
        if not self.video:
            self.skipTest('需要 ffmpeg 生成带音轨的彩排夹具')
        p = self.p
        writes = []
        p.on('request', lambda req: writes.append(req.url) if req.method not in ('GET', 'HEAD') else None)
        self.addCleanup(lambda: self.assertEqual(writes, [self.url + 'api/agenda/video']))
        p.route('**/api/agenda/video', lambda r: r.fulfill(body=self.video, content_type='video/webm'))
        p.goto(self.url + 'meeting-agenda.html')
        # Measure the local media element after its mute gate, not the checkbox or API status.
        p.locator('#agendaProgrammeVideo').evaluate("""v => {
            v.defaultPlaybackRate = 0.5;
            const ctx = new AudioContext(), meter = ctx.createAnalyser();
            ctx.createMediaElementSource(v).connect(meter).connect(ctx.destination);
            window.peak = () => {
                const samples = new Float32Array(meter.fftSize);
                meter.getFloatTimeDomainData(samples);
                return Math.max(...samples.map(Math.abs));
            };
        }""")
        return p.locator('#agendaAudio')

    def _check_output(self, audible):
        for _ in range(80):
            t, peak = self.p.evaluate('() => [agendaProgrammeVideo.currentTime, peak()]')
            if t > 0.10 and (peak > 0.01 if audible else peak == 0):
                return t
            self.p.wait_for_timeout(25)
        self.fail(f'本机输出不符：预期有声={audible}，播放时间={t}，峰值={peak}')

    def test_rehearsal_sound_switches_inside_same_clip_without_stage_or_replay(self):
        p, sound = self.p, self._local_video()
        expect(sound).not_to_be_checked()
        p.get_by_role('button', name='开始本机彩排').click()
        first = self._check_output(False)
        self.assertTrue(sound.is_enabled())
        expect(p.locator('#agendaVoiceAudition')).to_be_disabled()
        sound.check()
        sounding = self._check_output(True)
        self.assertGreater(sounding, first)
        sound.uncheck()
        self.assertGreater(self._check_output(False), sounding)
        expect(p.locator('#agendaProgrammeCaption')).to_be_visible()
        p.locator('[data-a=takeover]').click()
        expect(p.locator('#agendaProgrammeVideo')).to_be_hidden()
        self.assertTrue(p.locator('#agendaProgrammeVideo').evaluate('v => v.paused'))

    def test_rehearsal_blocked_sound_is_retryable_without_new_render(self):
        p, sound = self.p, self._local_video()
        p.locator('#agendaProgrammeVideo').evaluate("""v => {
            const play = v.play.bind(v);
            v.play = () => {
                v.play = play;
                return Promise.reject(new DOMException('blocked', 'NotAllowedError'));
            };
        }""")
        sound.check()
        p.locator('[data-a=auto]').click()
        self._check_output(False)
        expect(p.locator('#agendaAudioStatus')).to_contain_text('浏览器')
        self.assertFalse(sound.is_checked())
        self.assertTrue(sound.is_enabled())
        sound.check()
        self._check_output(True)

    def test_rehearsal_late_play_rejection_cannot_restart_after_takeover(self):
        p, sound = self.p, self._local_video()
        p.locator('#agendaProgrammeVideo').evaluate("""v => {
            window.attempts = 0;
            v.play = () => {
                ++window.attempts;
                return new Promise((_, reject) => {
                    window.refuse = () => reject(new DOMException('blocked', 'NotAllowedError'));
                });
            };
        }""")
        sound.check()
        p.locator('[data-a=start]').click()
        expect(p.locator('#agendaProgrammeVideo')).to_be_visible()
        p.locator('[data-a=takeover]').click()
        p.evaluate('() => refuse()')
        self.assertEqual(p.evaluate('() => attempts'), 1)
        expect(sound).to_be_checked()
        expect(p.locator('#agendaProgrammeVideo')).to_be_hidden()

    def test_audio_fallback_can_be_muted_while_playing(self):
        p = self.p
        self.wav = silent_wav(seconds=5)
        p.goto(self.url + 'meeting-agenda.html')
        p.evaluate("""() => {
            const AudioClass = window.Audio;
            window.Audio = class extends AudioClass {
                constructor() { super(); window.localVoice = this; }
            };
        }""")
        sound = p.locator('#agendaAudio')
        sound.check()
        p.locator('[data-a=start]').click()
        expect(p.locator('#agendaProgrammeCaption')).to_be_visible()
        self.assertTrue(sound.is_enabled())
        sound.uncheck()
        self.assertTrue(p.evaluate('() => localVoice.muted'))
        sound.check()
        self.assertFalse(p.evaluate('() => localVoice.muted'))
        self.assertEqual(len(self.tts_calls), 1)
        p.locator('[data-a=takeover]').click()
        self.assertTrue(p.evaluate('() => localVoice.paused'))

    def test_one_shot_auto_plays_through_without_confirmation(self):
        p = self.p
        def cue(cid, kind, title, content=''):
            return {'id': cid, 'kind': kind, 'minutes': 5, 'title': title, 'owner': '',
                    'content': content, 'topic': '', 'backup': '', 'question': '',
                    'backupQuestion': ''}
        plan = {'schema': 'kunyu-kickoff-plan/1', 'cues': [
            cue('01', 'fixed', '开场', '开场词。'),
            cue('02', 'human', '嘉宾发言', '请嘉宾登台。'),
            cue('03', 'break', '茶歇'),
            cue('04', 'fixed', '收尾', '本场结束。'),
        ]}
        p.goto(self.url + 'meeting-agenda.html#plan=' + quote(json.dumps(plan)))
        button = p.get_by_role('button', name='一次播完（不逐项确认）')
        expect(button).to_be_visible()
        button.click()
        expect(p.locator('[data-v=mode]')).to_contain_text('一次播完 · 已结束', timeout=15000)
        expect(p.locator('[data-v=notice]')).to_contain_text('本轮已结束。')
        expect(p.locator('[data-a=continue]')).to_be_hidden()

    def test_one_shot_can_be_switched_on_at_a_manual_hold(self):
        p = self.p
        def cue(cid, kind, title, content):
            return {'id': cid, 'kind': kind, 'minutes': 5, 'title': title, 'owner': '',
                    'content': content, 'topic': '', 'backup': '', 'question': '',
                    'backupQuestion': ''}
        plan = {'schema': 'kunyu-kickoff-plan/1', 'cues': [
            cue('01', 'fixed', '开场', '开场词。'),
            cue('02', 'human', '嘉宾发言', '请嘉宾登台。'),
            cue('03', 'fixed', '收尾', '本场结束。'),
        ]}
        p.goto(self.url + 'meeting-agenda.html#plan=' + quote(json.dumps(plan)))
        p.get_by_role('button', name='开始本机彩排').click()
        expect(p.locator('[data-a=continue]')).to_be_visible()
        p.get_by_role('button', name='一次播完（不逐项确认）').click()
        expect(p.locator('[data-v=mode]')).to_contain_text('一次播完 · 已结束', timeout=15000)
        expect(p.locator('[data-a=continue]')).to_be_hidden()

    def test_programme_unavailable_keeps_rehearsal_usable(self):
        p = self.p
        p.unroute('**/api/programme')
        p.route('**/api/programme', lambda r: r.fulfill(status=503, body='down'))
        p.goto(self.url + 'meeting-agenda.html')
        expect(p.locator('#agendaProgrammeVoice')).to_contain_text('未同步')
        expect(p.locator('#agendaAudio')).to_be_visible()
        expect(p.locator('#agendaAudio')).not_to_be_disabled()


if __name__ == '__main__':
    unittest.main()
