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
        ):
            with self.subTest(path=path):
                page = self.open(path)
                nav = self.assert_step(page, step)
                expect(nav.locator('.kt-flow-next')).to_be_visible()
                expect(nav.locator(f'[data-step-key="{step}"] .kt-flow-chip')).to_have_count(1)

    def test_console_next_has_no_flow_strip_but_keeps_stage_entry(self):
        # 2026-12-11 用户要求：编导台顶部不再挂会议主线流程条，保留自己的舞台入口。
        page = self.open('console-next.html?rehearsal=1&remote=1&workspace=full')
        expect(page.locator('nav[data-meeting-flow]')).to_have_count(0)
        expect(page.locator('#directorPhaseClock')).to_be_visible()
        link = page.locator('#rbStageOpen')
        self.assertEqual(link.get_attribute('href'), './index.html')
        self.assertEqual(link.get_attribute('target'), 'kunyu-flow-stage')

    def test_next_labels_match_the_line(self):
        page = self.open('kickoff.html')
        expect(page.locator('.kt-flow-next')).to_contain_text('去编辑议程')
        expect(page.locator('[data-step-key="agenda"] .kt-flow-label')).to_have_text('编辑议程')
        page = self.open('meeting-agenda.html')
        expect(page.locator('.kt-flow-next')).to_contain_text('交给正式编导台')

    def test_kickoff_next_hands_off_to_agenda_rehearsal(self):
        page = self.open('kickoff.html')
        expect(page.locator('#plan-to-agenda')).to_be_visible()
        expect(page.locator('#plan-handoff')).to_be_visible()
        page.locator('.kt-flow-next').click()
        page.locator("dialog.ma-confirm[open] [data-a=yes]").click()
        page.wait_for_url(lambda url: 'meeting-agenda.html' in url and '#handoff' in url, timeout=10000)
        expect(page.locator('[data-v=summary]')).to_contain_text('12 个环节')
        expect(page.locator('nav[data-meeting-flow] .kt-flow-next')).to_be_visible()
        expect(page.locator('nav[data-meeting-flow] .kt-flow-next')).to_contain_text('交给正式编导台')
        expect(page.locator('nav[data-meeting-flow] .kt-flow-step[data-step-key="agenda"]')).to_have_attribute(
            'aria-current', 'step')
        page.locator('nav[data-meeting-flow] .kt-flow-details').click()
        expect(page.locator('nav[data-meeting-flow] .kt-flow-step[data-step-key="kickoff"] .kt-flow-chip')).to_have_text(
            '已编排')
        expect(page.locator('nav[data-meeting-flow] .kt-flow-step[data-step-key="agenda"] .kt-flow-chip')).to_have_text(
            '待交接')

    def test_agenda_step_handoff_state_persists_and_edit_resets(self):
        page = self.open('kickoff.html')
        page.locator('.kt-flow-next').click()
        page.locator("dialog.ma-confirm[open] [data-a=yes]").click()
        page.wait_for_url(lambda url: 'meeting-agenda.html' in url and '#handoff' in url, timeout=10000)
        expect(page.locator('[data-v=summary]')).to_contain_text('12 个环节')
        nav = page.locator('nav[data-meeting-flow]')
        nav.locator('.kt-flow-details').click()
        expect(nav.locator('[data-step-key="agenda"] .kt-flow-chip')).to_have_text('待交接')
        expect(nav.locator('[data-step-key="kickoff"] .kt-flow-chip')).to_have_text('已编排')

        # 「交给正式编导台」后，第②步变为“已交接”，并在刷新/回到其他带流程条的页面时保持。
        nav.locator('.kt-flow-next').click()
        page.locator("dialog.ma-confirm[open] [data-a=yes]").click()
        page.wait_for_url(lambda url: 'console-next.html' in url, timeout=10000)
        page.goto(self.url + 'minutes.html')
        nav = page.locator('nav[data-meeting-flow]')
        nav.locator('.kt-flow-details').click()
        expect(nav.locator('[data-step-key="agenda"] .kt-flow-chip')).to_have_text('已交接')
        expect(nav.locator('[data-step-key="kickoff"] .kt-flow-chip')).to_have_text('已编排')
        page.reload()
        nav = page.locator('nav[data-meeting-flow]')
        nav.locator('.kt-flow-details').click()
        expect(nav.locator('[data-step-key="agenda"] .kt-flow-chip')).to_have_text('已交接')

        page.goto(self.url + 'meeting-agenda.html?from=console')
        expect(page.locator('[data-v=summary]')).to_contain_text('12 个环节')
        nav = page.locator('nav[data-meeting-flow]')
        nav.locator('.kt-flow-details').click()
        expect(nav.locator('[data-step-key="agenda"] .kt-flow-chip')).to_have_text('已交接')

        # 交接后又在议程页改了节目单：旧的交接单不能继续冒充“已交接”。
        page.locator('[data-a=editor]').click()
        editor = page.locator('.ma-editor')
        expect(editor).to_be_visible()
        editor.locator('[data-v=name]').fill('正式开场（已改）')
        editor.locator('[data-a=save]').click()
        editor.locator('[data-a=close]').click()
        expect(editor).to_be_hidden()
        expect(nav.locator('[data-step-key="agenda"] .kt-flow-chip')).to_have_text('待交接')
        self.assertIsNone(page.evaluate("localStorage.getItem('kunyu.meeting-flow.handoff.v1')"))
        self.assertIsNone(page.evaluate("sessionStorage.getItem('kunyu.meeting-flow.rehearsed.v1')"))

    def test_agenda_page_has_no_takeover_or_rehearsal_controls(self):
        page = self.open('meeting-agenda.html?rehearsal=1&remote=1')
        expect(page.locator('[data-v=summary]')).to_contain_text('12 个环节')
        for selector in ('#agendaLive', '#agendaLiveConnect', '#agendaLiveRelease',
                         '#agendaLiveState', '#agendaLiveFrame', '#agendaAudio',
                         '#agendaVoiceAudition', '#agendaAudioStatus',
                         '[data-a=start]', '[data-a=auto]', '[data-a=live]',
                         '[data-a=takeover]', '[data-a=continue]', '[data-a=stopped]',
                         '[data-a=resume]', '[data-a=finish]'):
            expect(page.locator(selector)).to_have_count(0)
        labels = page.evaluate("""() => [...document.querySelectorAll('button')]
          .filter(b => { const r = b.getBoundingClientRect(), c = getComputedStyle(b);
            return r.width > 0 && r.height > 0 && c.display !== 'none' && c.visibility !== 'hidden'; })
          .map(b => (b.innerText || '').trim())""")
        for gone in ('接管播控', '交还播控', '开始正式主持', '开始预览', '一次播完（不逐项确认）'):
            self.assertNotIn(gone, labels)
        self.assertNotIn('彩排', page.evaluate('document.body.innerText'))

    def test_kickoff_direct_handoff_still_available(self):
        page = self.open('kickoff.html')
        page.locator('#plan-handoff').click()
        page.locator("dialog.ma-confirm[open] [data-a=yes]").click()
        page.wait_for_url(lambda url: 'console-next.html' in url, timeout=10000)
        expect(page.locator('#list li[data-rundown-cue]')).to_have_count(12)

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
        self.open('minutes.html')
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
        for path in ('kickoff.html', 'meeting-agenda.html', 'minutes.html'):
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

    def test_stage_has_no_strip_but_keeps_window_name(self):
        # 2026-12-11 用户要求：大屏页不再挂会议主线流程条；仍占窗口名，供其它页「打开或聚焦舞台页」复用标签页。
        stage = (WEB / 'index.html').read_text(encoding='utf-8')
        self.assertNotIn('data-meeting-flow=', stage)
        self.assertNotIn('/assets/meeting-flow.css', stage)
        self.assertNotIn('/assets/js/meeting-flow.js', stage)
        self.assertIn("kunyu-flow-stage", stage)

    def test_minutes_is_wired(self):
        minutes = (WEB / 'minutes.html').read_text(encoding='utf-8')
        host = (WEB / 'host.html').read_text(encoding='utf-8')
        console = (WEB / 'console-next.html').read_text(encoding='utf-8')
        self.assertIn('data-meeting-flow="minutes"', minutes)
        self.assertNotIn('data-meeting-flow=', host)
        self.assertNotIn('data-meeting-flow', console)
        self.assertNotIn('assets/js/meeting-flow.js', console)
        self.assertIn('/assets/meeting-flow.css', minutes)
        self.assertIn('/assets/js/meeting-flow.js', minutes)

    def test_minutes_renders_the_strip(self):
        page = self.open('minutes.html')
        self.assert_step(page, 'minutes')
        expect(page.locator('.kt-flow-next')).to_have_count(0)

    def test_stage_menu_opens_minutes_in_new_tab(self):
        page = self.open('index.html')
        page.locator('#manageTrigger').click()
        menu = page.locator('#manageDropdown a[href*="minutes.html"]').first
        expect(menu).to_have_count(1)
        with page.expect_popup() as popup:
            menu.click()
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
        self.open('minutes.html')
        nav = page.locator('nav[data-meeting-flow]')
        expect(nav.locator('.kt-flow-step[data-step-key="stage"] .kt-flow-chip')).to_have_text('进行中')
        expect(nav.locator('.kt-flow-now')).to_contain_text('项目进展')

    def test_first_step_has_no_back_link(self):
        page = self.open('kickoff.html')
        expect(page.locator('.kt-flow-prev')).to_have_count(0)

    def test_every_later_step_has_a_back_link(self):
        for path, key, prev_key in (
            ('meeting-agenda.html', 'agenda', 'kickoff'),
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
        page.locator("dialog.ma-confirm[open] [data-a=yes]").click()

    def test_back_from_agenda_keeps_the_handed_off_plan(self):
        page = self.open('kickoff.html')
        self.build_plan(page, '开场（5分钟）\n项目进展（15分钟）\n答疑（5分钟）')
        expect(page.locator('#cue-list button[data-cue-id]')).to_have_count(3)
        page.locator('.kt-flow-next').click()
        page.locator("dialog.ma-confirm[open] [data-a=yes]").click()
        page.wait_for_url(lambda url: 'meeting-agenda.html' in url, timeout=10000)
        page.locator('.kt-flow-prev').click()
        page.wait_for_url(lambda url: 'kickoff.html' in url, timeout=10000)
        expect(page.locator('#cue-list button[data-cue-id]')).to_have_count(3)
        expect(page.locator('#notice')).to_contain_text('已从议程彩排返回')

    def test_past_steps_are_clickable(self):
        page = self.open('minutes.html')
        page.locator('.kt-flow-step[data-step-key="kickoff"] .kt-flow-step-body').click()
        page.wait_for_url(lambda url: 'kickoff.html' in url, timeout=10000)

    def test_future_steps_stay_read_only(self):
        page = self.open('kickoff.html')
        nav = page.locator('nav[data-meeting-flow]')
        # 下一步（②议程）可点；③④⑤ 只显示状态，避免误跳丢运行单。
        expect(nav.locator('.kt-flow-step[data-step-key="agenda"] a')).to_have_count(1)
        for key in ('console', 'stage', 'minutes'):
            expect(nav.locator(f'.kt-flow-step[data-step-key="{key}"] a')).to_have_count(0)

    def test_back_from_minutes_opens_or_focuses_stage(self):
        page = self.open('minutes.html')
        with page.expect_popup() as popup:
            page.locator('.kt-flow-prev').click()
        stage = popup.value
        stage.wait_for_url(lambda url: 'index.html' in url, timeout=10000)
        # 大屏页已不挂流程条，回退只验证页面打开；舞台监看仍应就位。
        expect(stage.locator('.stage-layout')).to_be_visible()

    def test_old_stage_mount_is_not_revived_by_new_assets(self):
        page = self.open('index.html')
        page.evaluate("""() => {
            const stale = document.createElement('nav');
            stale.dataset.meetingFlow = 'stage';
            document.body.prepend(stale);
        }""")
        page.add_script_tag(url=self.url + 'assets/js/meeting-flow.js')
        expect(page.locator('nav[data-meeting-flow]')).to_have_count(0)
        self.assertEqual(page.evaluate('window.name'), 'kunyu-flow-stage')

    def test_progress_disclosure_is_local_and_keyboard_accessible(self):
        page = self.p
        writes = []
        page.on('request', lambda req: writes.append(req.url) if req.method != 'GET' else None)
        page.route('**/api/show/state', lambda route: route.fulfill(json=api_payload({
            'stage': {'online': True},
        })))
        page.route('**/api/host/status', lambda route: route.fulfill(json=api_payload({
            'running': False, 'last_minutes_path': 'earlier.md',
        })))
        self.open('minutes.html')
        nav = self.assert_step(page, 'minutes')
        toggle = nav.get_by_role('button', name='进度详情')
        status = nav.locator('[data-step-key="stage"] .kt-flow-chip')
        expect(status).to_have_text('上场已结束')
        expect(status).to_be_hidden()
        before = len(writes)
        toggle.focus()
        page.keyboard.press('Space')
        expect(toggle).to_have_attribute('aria-expanded', 'true')
        expect(status).to_be_visible()
        expect(nav.locator('.kt-flow-note')).to_be_visible()
        page.keyboard.press('Enter')
        expect(toggle).to_have_attribute('aria-expanded', 'false')
        expect(status).to_be_hidden()
        self.assertEqual(len(writes), before)

    def test_mobile_step_targets_and_keyboard_back(self):
        page = self.p
        for width in (320, 390, 768, 981, 1366):
            with self.subTest(width=width):
                page.set_viewport_size({'width': width, 'height': 900})
                self.open('minutes.html')
                nav = self.assert_step(page, 'minutes')
                layout = nav.evaluate("""el => {
                    const r = n => n.getBoundingClientRect();
                    const list = [...el.querySelectorAll('.kt-flow-step-body')].map(r);
                    return [el.scrollWidth <= el.clientWidth,
                        list.every((n,i) => n.height >= 44 && n.width >= 40 &&
                            (!i || list[i-1].right <= n.left + 1)),
                        r(el.querySelector('.kt-flow-details')).right <= r(el.querySelector('.kt-flow-actions')).left + 1];
                }""")
                self.assertEqual(layout, [True, True, True])
        page.set_viewport_size({'width': 390, 'height': 844})
        past = page.locator('[data-step-key="kickoff"] a')
        past.focus()
        page.keyboard.press('Enter')
        page.wait_for_url('**/kickoff.html?from=minutes')
        expect(page.locator('[data-step-key="kickoff"]')).to_have_attribute('aria-current', 'step')

    def test_poll_failure_does_not_hide_actions_or_fake_wrap_up(self):
        page = self.p
        page.route('**/api/show/state', lambda r: r.fulfill(status=503, body=''))
        page.route('**/api/host/status', lambda r: r.fulfill(status=503, body=''))
        self.open('meeting-agenda.html')
        nav = self.assert_step(page, 'agenda')
        nav.get_by_role('button', name='进度详情').click()
        expect(nav.locator('.kt-flow-stale')).to_be_visible()
        expect(nav.locator('[data-step-key="stage"] .kt-flow-chip')).to_be_hidden()
        expect(nav.locator('.kt-flow-next')).to_be_visible()
        expect(nav.locator('.kt-flow-prev')).to_be_visible()

    def test_print_hides_the_strip(self):
        page = self.open('minutes.html')
        page.emulate_media(media='print')
        expect(page.locator('nav[data-meeting-flow]')).to_be_hidden()


if __name__ == '__main__':
    unittest.main()
