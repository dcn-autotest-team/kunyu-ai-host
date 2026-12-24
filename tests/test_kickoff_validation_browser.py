"""#917 kickoff 编排页真实 Chromium 回归：中文校验、导入提示与删除禁用原因。"""
import json
import os
import unittest
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

WEB = Path(__file__).resolve().parents[1] / 'web'
TITLE_EMPTY = '环节名称不能为空（不能只有空格）。'
MINUTES = '时长需在 0–180 分钟之间（整数）。'
REMOVE_ONE = '节目单至少保留 1 个环节'

MISSING_TITLE = json.dumps({
    'schema': 'kunyu-kickoff-plan/1',
    'cues': [{'id': '01', 'kind': 'human', 'minutes': 5, 'owner': '', 'topic': '',
              'content': '', 'backup': '', 'question': '', 'backupQuestion': ''}],
}, ensure_ascii=False)
BLANK_TITLE = json.dumps({
    'schema': 'kunyu-kickoff-plan/1',
    'cues': [{'id': '01', 'kind': 'human', 'minutes': 5, 'title': '   ', 'owner': '负责人',
              'topic': '', 'content': '第1环节台词', 'backup': '', 'question': '', 'backupQuestion': ''}],
}, ensure_ascii=False)
VALID_PLAN = json.dumps({
    'schema': 'kunyu-kickoff-plan/1',
    'cues': [
        {'id': '01', 'kind': 'fixed', 'title': '开场致辞', 'minutes': 5, 'owner': '小泰',
         'topic': '', 'content': '各位来宾大家好。', 'backup': '', 'question': '', 'backupQuestion': ''},
        {'id': '02', 'kind': 'human', 'title': '主题分享', 'minutes': 15, 'owner': '分享嘉宾',
         'topic': '', 'content': '', 'backup': '', 'question': '', 'backupQuestion': ''},
    ],
}, ensure_ascii=False)


class KickoffValidation(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        exe = os.getenv('KUNYU_TEST_CHROMIUM') or os.getenv('CHROMIUM_BIN')
        cls.browser = pw.chromium.launch(**({'executable_path': exe} if exe else {}))
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.p = self.browser.new_page(viewport={'width': 1440, 'height': 900}, locale='zh-CN')
        self.addCleanup(self.p.close)
        self.errors = []
        self.p.on('pageerror', lambda err: self.errors.append(str(err)))
        self.p.route('**/*', self.serve)
        self.p.set_default_timeout(3000)
        self.addCleanup(lambda: self.assertEqual(self.errors, []))

    @staticmethod
    def serve(route):
        req = route.request
        path = urlsplit(req.url).path.removeprefix('/kunyu/').lstrip('/')
        if path.startswith('api/'):
            return route.fulfill(status=200, content_type='application/json',
                                 body='{"code":0,"data":{}}')
        if req.method != 'GET':
            return route.fulfill(status=405)
        file = WEB / path
        if file.is_file():
            return route.fulfill(path=str(file))
        return route.fulfill(status=404)

    def open_edit(self, width=1440, height=900):
        p = self.p
        p.set_viewport_size({'width': width, 'height': height})
        p.goto('http://127.0.0.1/kunyu/kickoff.html', wait_until='domcontentloaded')
        p.wait_for_function('window.KunyuKickoffCore && window.KunyuDialog')
        p.locator('#mode-edit').click()
        expect(p.locator('#edit-title')).to_be_enabled()
        return p

    def test_whitespace_title_and_invalid_minutes_show_inline_chinese(self):
        p = self.open_edit()
        save = p.locator('#edit-form button[type=submit]')
        title = p.locator('#edit-title')
        expect(save).to_be_disabled()

        title.fill('   ')
        expect(save).to_be_enabled()
        save.click()
        expect(p.locator('#notice')).to_have_text(TITLE_EMPTY)
        self.assertEqual(title.get_attribute('aria-invalid'), 'true')
        self.assertEqual(title.evaluate('e=>({message:e.validationMessage,valid:e.validity.valid})'),
                         {'message': TITLE_EMPTY, 'valid': False})
        self.assertTrue(title.evaluate('e=>e===document.activeElement'))
        self.assertIn('正式开场', p.locator('#cue-list>li').first.inner_text())
        self.assertNotIn('title', p.locator('#notice').inner_text())
        self.assertNotIn('120', p.locator('#notice').inner_text())

        # Both fields invalid: report the title first, then minutes after fixing it.
        p.locator('#edit-minutes').fill('181')
        save.click()
        expect(p.locator('#notice')).to_have_text(TITLE_EMPTY)
        self.assertTrue(title.evaluate('e=>e===document.activeElement'))

        title.fill('正式开场（已修正）')
        self.assertIsNone(title.get_attribute('aria-invalid'))
        save.click()
        expect(p.locator('#notice')).to_have_text(MINUTES)
        self.assertEqual(p.locator('#edit-minutes').get_attribute('aria-invalid'), 'true')
        p.locator('#edit-minutes').fill('5')
        save.click()
        expect(p.locator('#notice')).to_have_text('已保存修改，节目单和时间已更新。')
        self.assertIn('正式开场（已修正）', p.locator('#cue-list>li').first.inner_text())
        expect(save).to_be_disabled()

        minutes = p.locator('#edit-minutes')
        for value in ('-1', '181', '1.5', ''):
            minutes.fill(value)
            save.click()
            expect(p.locator('#notice')).to_have_text(MINUTES)
            self.assertEqual(minutes.get_attribute('aria-invalid'), 'true')
            self.assertEqual(minutes.evaluate('e=>e.validationMessage'), MINUTES)
            minutes.fill('5')
            expect(p.locator('#notice')).to_contain_text('编辑内容与已保存的节目单一致')
        minutes.click()
        p.keyboard.press('Control+a')
        p.keyboard.type('abc')
        self.assertEqual(minutes.input_value(), '')
        save.click()
        expect(p.locator('#notice')).to_have_text(MINUTES)
        self.assertEqual(minutes.get_attribute('aria-invalid'), 'true')

        for value, text in (('0', '已保存为 0 分钟'), ('1', '已保存修改'), ('180', '已保存修改')):
            minutes.fill(value)
            save.click()
            expect(p.locator('#notice')).to_contain_text(text)
            self.assertIsNone(minutes.get_attribute('aria-invalid'))

    def test_import_messages_blank_template_reason_and_valid_import(self):
        p = self.open_edit()
        for name, payload in (('missing-title.json', MISSING_TITLE), ('blank-title.json', BLANK_TITLE)):
            p.locator('#plan-import').set_input_files({
                'name': name, 'mimeType': 'application/json', 'buffer': payload.encode('utf-8')})
            expect(p.locator('#notice')).to_have_text('未打开节目单，原节目单保留：' + TITLE_EMPTY)
            expect(p.locator('#cue-list>li')).to_have_count(12)
            expect(p.locator('#total-duration')).to_have_text('180 分钟')

        p.locator('#plan-import').set_input_files({
            'name': 'valid.json', 'mimeType': 'application/json',
            'buffer': VALID_PLAN.encode('utf-8')})
        confirm = p.locator('dialog.ma-confirm[open]')
        expect(confirm).to_be_visible()
        confirm.locator('[data-a=yes]').click()
        expect(p.locator('#cue-list>li')).to_have_count(2)
        expect(p.locator('#total-duration')).to_have_text('20 分钟')

        p.locator('#template-select').select_option(label='从空白开始')
        p.locator('#template-apply').click()
        confirm = p.locator('dialog.ma-confirm[open]')
        expect(confirm).to_be_visible()
        confirm.locator('[data-a=yes]').click()
        expect(p.locator('#cue-list>li')).to_have_count(1)
        remove = p.locator('#cue-delete')
        expect(remove).to_be_disabled()
        self.assertEqual(remove.evaluate(
            "b=>({disabled:b.disabled,title:b.title,aria:b.getAttribute('aria-description')})"),
            {'disabled': True, 'title': REMOVE_ONE, 'aria': REMOVE_ONE})

    def test_multi_cue_delete_still_works(self):
        p = self.open_edit()
        remove = p.locator('#cue-delete')
        p.locator('#cue-list button[data-cue-id="02"]').click()
        expect(remove).to_be_enabled()
        self.assertEqual(remove.get_attribute('title'), '')
        remove.click()
        confirm = p.locator('dialog.ma-confirm[open]')
        expect(confirm).to_be_visible()
        confirm.locator('[data-a=yes]').click()
        expect(p.locator('#cue-list>li')).to_have_count(11)
        expect(p.locator('#notice')).to_have_text('已移除这个环节。')
        p.locator('#cue-list button[data-cue-id="01"]').click()
        expect(remove).to_be_enabled()

    def test_mobile_390_inline_error_and_delete_reason_without_overflow(self):
        p = self.open_edit(width=390, height=844)
        p.locator('#edit-title').fill('   ')
        p.locator('#edit-form button[type=submit]').click()
        expect(p.locator('#notice')).to_have_text(TITLE_EMPTY)
        self.assertEqual(p.locator('#edit-title').get_attribute('aria-invalid'), 'true')
        self.assertEqual(p.evaluate('document.documentElement.scrollWidth'), 390)

        p.locator('#template-select').select_option(label='从空白开始')
        p.locator('#template-apply').click()
        confirm = p.locator('dialog.ma-confirm[open]')
        expect(confirm).to_be_visible()
        confirm.locator('[data-a=yes]').click()
        expect(p.locator('#cue-list>li')).to_have_count(1)
        expect(p.locator('#cue-delete')).to_be_disabled()
        expect(p.locator('#cue-delete')).to_have_attribute('title', REMOVE_ONE)
        self.assertEqual(p.evaluate('document.documentElement.scrollWidth'), 390)

    def test_content_limit_4000_code_points_without_silent_truncation(self):
        """#914: 编排页台词与节目单一致 4000 码点；emoji 不双倍计数，超限保留并明确报错。"""
        p = self.open_edit()
        content = p.locator('#edit-content')
        save = p.locator('#edit-form button[type=submit]')
        notice = p.locator('#notice')
        self.assertEqual(content.evaluate('e=>e.maxLength'), -1)
        for text in ('讲' * 4000, '😀' * 4000, '😀中' * 2000):
            content.fill(text)
            self.assertEqual(content.input_value(), text)
            save.click()
            expect(notice).to_have_text('已保存修改，节目单和时间已更新。')
        for text in ('讲' * 4001, '😀' * 4001):
            content.fill(text)
            self.assertEqual(content.input_value(), text)
            save.click()
            expect(notice).to_have_text('本环节台词不能超过 4000 字符。')
            self.assertEqual(content.input_value(), text)
