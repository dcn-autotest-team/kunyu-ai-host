"""会议主线流程条：五步状态轨、kickoff→agenda 交接、窄屏与离线降级。"""
import threading
import time
import unittest
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from playwright.sync_api import sync_playwright, expect

WEB = Path(__file__).resolve().parents[1] / 'web'


class Quiet(SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


def api_payload(data):
    return {'code': 0, 'data': data}


class MeetingFlow(unittest.TestCase):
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

    def open(self, path, **kwargs):
        self.p.goto(self.url + path, **kwargs)
        return self.p

    def assert_step(self, page, key):
        nav = page.locator('nav[data-meeting-flow]')
        expect(nav).to_be_visible()
        expect(nav.locator('.kt-flow-step')).to_have_count(5)
        current = nav.locator(f'.kt-flow-step[data-step-key="{key}"]')
        expect(current).to_have_attribute('aria-current', 'step')
        return nav

    def test_flow_strip_on_operator_pages(self):
        for path, step in (
            ('kickoff.html', 'kickoff'),
            ('meeting-agenda.html', 'agenda'),
            ('console-next.html?rehearsal=1&remote=1', 'console'),
        ):
            with self.subTest(path=path):
                page = self.open(path)
                nav = self.assert_step(page, step)
                expect(nav.locator('.kt-flow-next')).to_be_visible()
                expect(nav.locator(f'[data-step-key="{step}"] .kt-flow-chip')).to_have_count(1)

    def test_next_labels_match_the_line(self):
        page = self.open('kickoff.html')
        expect(page.locator('.kt-flow-next')).to_contain_text('带去议程彩排')
        page = self.open('meeting-agenda.html')
        expect(page.locator('.kt-flow-next')).to_contain_text('交给正式编导台')
        page = self.open('console-next.html?rehearsal=1&remote=1')
        expect(page.locator('.kt-flow-next')).to_contain_text('去大屏开会')

    def test_kickoff_next_hands_off_to_agenda_rehearsal(self):
        page = self.open('kickoff.html')
        expect(page.locator('#plan-to-agenda')).to_be_visible()
        expect(page.locator('#plan-handoff')).to_be_visible()
        page.on('dialog', lambda dialog: dialog.accept())
        page.locator('.kt-flow-next').click()
        page.wait_for_url(lambda url: 'meeting-agenda.html' in url and '#handoff' in url, timeout=10000)
        expect(page.locator('[data-v=summary]')).to_contain_text('12 个环节')
        expect(page.locator('#agendaHandoff')).to_be_visible()
        expect(page.locator('nav[data-meeting-flow] .kt-flow-step[data-step-key="agenda"]')).to_have_attribute(
            'aria-current', 'step')
        expect(page.locator('nav[data-meeting-flow] .kt-flow-step[data-step-key="kickoff"] .kt-flow-chip')).to_have_text(
            '已编排')

    def test_kickoff_direct_handoff_still_available(self):
        page = self.open('kickoff.html')
        page.on('dialog', lambda dialog: dialog.accept())
        page.locator('#plan-handoff').click()
        page.wait_for_url(lambda url: 'console-next.html' in url, timeout=10000)
        expect(page.locator('#list .line')).to_have_count(12)

    def test_live_status_chips(self):
        page = self.p
        page.route('**/api/show/state', lambda route: route.fulfill(json=api_payload({
            'revision': 7,
            'lease': {'id': 'lease-test', 'expires_at': int(time.time() * 1000) + 60000},
            'stage': {'online': True},
        })))
        page.route('**/api/host/status', lambda route: route.fulfill(json=api_payload({
            'running': True,
            'last_minutes_path': 'meeting_host/minutes/20261210-test.md',
            'brain': {'current': 0, 'state': 'discussing', 'agenda': [{'title': '项目进展'}]},
        })))
        self.open('console-next.html?rehearsal=1&remote=1')
        nav = page.locator('nav[data-meeting-flow]')
        expect(nav.locator('.kt-flow-step[data-step-key="console"] .kt-flow-chip')).to_have_text('接管中')
        expect(nav.locator('.kt-flow-step[data-step-key="stage"] .kt-flow-chip')).to_have_text('进行中')
        expect(nav.locator('.kt-flow-step[data-step-key="minutes"] .kt-flow-chip')).to_have_text('有纪要')

    def test_offline_status_is_silent(self):
        errors = []
        page = self.p
        page.on('pageerror', lambda error: errors.append(str(error)))
        page.goto(self.url + 'kickoff.html')
        nav = self.assert_step(page, 'kickoff')
        expect(nav.locator('.kt-flow-chip:visible')).to_have_count(0)
        self.assertEqual(errors, [])

    def test_mobile_no_horizontal_overflow(self):
        for path in ('kickoff.html', 'meeting-agenda.html', 'console-next.html?rehearsal=1&remote=1', 'index.html'):
            with self.subTest(path=path):
                page = self.open(path)
                page.set_viewport_size({'width': 390, 'height': 844})
                self.assertLessEqual(
                    page.evaluate('document.documentElement.scrollWidth'),
                    page.evaluate('window.innerWidth'))
                nav = page.locator('nav[data-meeting-flow]')
                self.assertLessEqual(nav.evaluate('el => el.scrollWidth'), nav.evaluate('el => el.clientWidth'))

    def test_embedded_modes_hide_the_strip(self):
        self.open('meeting-agenda.html?embedded=1')
        expect(self.p.locator('nav[data-meeting-flow]')).to_have_count(0)
        self.open('kickoff.html?desk=1')
        expect(self.p.locator('nav[data-meeting-flow]')).to_have_count(0)
        expect(self.p.locator('#plan-to-agenda')).to_be_hidden()

    def test_stage_and_minutes_are_wired(self):
        stage = (WEB / 'index.html').read_text(encoding='utf-8')
        minutes = (WEB / 'minutes.html').read_text(encoding='utf-8')
        host = (WEB / 'host.html').read_text(encoding='utf-8')
        self.assertIn('data-meeting-flow="stage"', stage)
        self.assertIn('data-meeting-flow="minutes"', minutes)
        self.assertNotIn('data-meeting-flow=', host)
        for text in (stage, minutes):
            self.assertIn('/assets/meeting-flow.css', text)
            self.assertIn('/assets/js/meeting-flow.js', text)

    def test_stage_and_minutes_render_the_strip(self):
        for path, step in (('index.html', 'stage'), ('minutes.html', 'minutes')):
            with self.subTest(path=path):
                page = self.open(path)
                self.assert_step(page, step)
                expect(page.locator('.kt-flow-next')).to_have_count(0 if step == 'minutes' else 1)

    def test_console_next_opens_stage_in_new_tab(self):
        page = self.open('console-next.html?rehearsal=1&remote=1')
        with page.expect_popup() as popup:
            page.locator('.kt-flow-next').click()
        stage = popup.value
        stage.wait_for_load_state('domcontentloaded')
        self.assertIn('index.html', stage.url)
        expect(stage.locator('nav[data-meeting-flow] [aria-current=step]')).to_contain_text('开会')

    def test_stage_next_opens_minutes_in_new_tab(self):
        page = self.open('index.html')
        with page.expect_popup() as popup:
            page.locator('.kt-flow-next').click()
        minutes = popup.value
        minutes.wait_for_load_state('domcontentloaded')
        self.assertIn('minutes.html', minutes.url)

    def test_show_meeting_running_lights_stage_chip(self):
        page = self.p
        page.route('**/api/show/state', lambda route: route.fulfill(json=api_payload({
            'revision': 9,
            'meeting': {'running': True, 'item_title': '项目进展'},
            'stage': {'online': True},
        })))
        page.route('**/api/host/status', lambda route: route.fulfill(json=api_payload({
            'running': False,
            'last_minutes_path': '',
        })))
        self.open('index.html')
        nav = page.locator('nav[data-meeting-flow]')
        expect(nav.locator('.kt-flow-step[data-step-key="stage"] .kt-flow-chip')).to_have_text('进行中')
        expect(nav.locator('.kt-flow-now')).to_contain_text('项目进展')

    def test_first_step_has_no_back_link(self):
        page = self.open('kickoff.html')
        expect(page.locator('.kt-flow-prev')).to_have_count(0)

    def test_every_later_step_has_a_back_link(self):
        for path, key, prev_key in (
            ('meeting-agenda.html', 'agenda', 'kickoff'),
            ('console-next.html?rehearsal=1&remote=1', 'console', 'agenda'),
            ('index.html', 'stage', 'console'),
            ('minutes.html', 'minutes', 'stage'),
        ):
            with self.subTest(path=path):
                page = self.open(path)
                back = self.assert_step(page, key).locator('.kt-flow-prev')
                expect(back).to_be_visible()
                expect(back).to_have_attribute('data-prev-key', prev_key)
                expect(back).to_contain_text('上一步')

    def build_plan(self, page, lines):
        # 编排工具只在编排模式显示；「从已有节目单开始」是折叠抽屉，先展开再填环节。
        # 环节必须带时长：议程彩排的前置校验会拒绝「尚无启用的环节」的交接（PR#59）。
        page.locator('#mode-edit').click()
        page.evaluate("document.querySelector('details.tool-drawer').open = true")
        page.locator('#source-lines').fill(lines)
        page.locator('#source-build').click()

    def test_back_from_agenda_keeps_the_handed_off_plan(self):
        page = self.open('kickoff.html')
        page.on('dialog', lambda dialog: dialog.accept())
        self.build_plan(page, '开场（5分钟）\n项目进展（15分钟）\n答疑（5分钟）')
        expect(page.locator('#cue-list button[data-cue-id]')).to_have_count(3)
        page.locator('.kt-flow-next').click()
        page.wait_for_url(lambda url: 'meeting-agenda.html' in url, timeout=10000)
        page.locator('.kt-flow-prev').click()
        page.wait_for_url(lambda url: 'kickoff.html' in url, timeout=10000)
        expect(page.locator('#cue-list button[data-cue-id]')).to_have_count(3)
        expect(page.locator('#notice')).to_contain_text('已从议程彩排返回')

    def test_back_from_console_restores_the_agenda(self):
        page = self.open('kickoff.html')
        page.on('dialog', lambda dialog: dialog.accept())
        self.build_plan(page, '开场（5分钟）\n项目进展（15分钟）')
        page.locator('.kt-flow-next').click()
        page.wait_for_url(lambda url: 'meeting-agenda.html' in url, timeout=10000)
        page.locator('#agendaHandoff').click()
        page.wait_for_url(lambda url: 'console-next.html' in url, timeout=10000)
        page.locator('.kt-flow-prev').click()
        page.wait_for_url(lambda url: 'meeting-agenda.html' in url, timeout=10000)
        expect(page.locator('[data-v=summary]')).to_contain_text('2 个环节')

    def test_past_steps_are_clickable(self):
        page = self.open('console-next.html?rehearsal=1&remote=1')
        page.locator('.kt-flow-step[data-step-key="kickoff"] .kt-flow-step-body').click()
        page.wait_for_url(lambda url: 'kickoff.html' in url, timeout=10000)

    def test_future_steps_stay_read_only(self):
        page = self.open('kickoff.html')
        nav = page.locator('nav[data-meeting-flow]')
        # 下一步（②议程）可点；③④⑤ 只显示状态，避免误跳丢运行单。
        expect(nav.locator('.kt-flow-step[data-step-key="agenda"] a')).to_have_count(1)
        for key in ('console', 'stage', 'minutes'):
            expect(nav.locator(f'.kt-flow-step[data-step-key="{key}"] a')).to_have_count(0)

    def test_back_from_stage_opens_or_focuses_console(self):
        page = self.open('index.html')
        with page.expect_popup() as popup:
            page.locator('.kt-flow-prev').click()
        console = popup.value
        console.wait_for_url(lambda url: 'console' in url, timeout=10000)
        expect(console.locator('.kt-flow-step[data-step-key="console"]')).to_have_attribute('aria-current', 'step')

    def test_print_hides_the_strip(self):
        page = self.open('minutes.html')
        page.emulate_media(media='print')
        expect(page.locator('nav[data-meeting-flow]')).to_be_hidden()


if __name__ == '__main__':
    unittest.main()
