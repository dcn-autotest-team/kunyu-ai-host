"""Preparation stays private: show editable cues and feedback without searching the page."""
import os
import unittest
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

WEB = Path(__file__).resolve().parents[1] / 'web'


class PrepareEntry(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        exe = os.getenv('KUNYU_TEST_CHROMIUM') or os.getenv('CHROMIUM_BIN')
        cls.browser = pw.chromium.launch(**({'executable_path': exe} if exe else {}))
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.p = self.browser.new_page()
        self.addCleanup(self.p.close)
        self.writes, self.errors = [], []
        self.p.on('pageerror', lambda err: self.errors.append(str(err)))
        self.p.route('**/*', self.serve)
        self.p.set_default_timeout(2500)
        self.addCleanup(lambda: self.assertEqual((self.writes, self.errors), ([], [])))

    def serve(self, route):
        req = route.request
        path = urlsplit(req.url).path.removeprefix('/kunyu/').lstrip('/')
        if req.method != 'GET':
            self.writes.append(path)
        elif (WEB / path).is_file():
            return route.fulfill(path=str(WEB / path))
        route.fulfill(status=404)

    def test_entry_shows_current_program_and_template_without_overflow(self):
        p = self.p
        for w,h in ((320,720),(390,844),(1366,800)):
            with self.subTest(width=w):
                p.set_viewport_size({'width': w, 'height': h})
                p.goto('http://127.0.0.1/kunyu/kickoff.html?edit=1')
                expect(p.locator('#edit-title')).to_have_value('正式开场')
                self.assertEqual(p.evaluate('document.documentElement.scrollWidth'), w)
                drawer = p.locator('.tool-drawer summary').first.bounding_box()
                self.assertGreaterEqual(drawer['height'], 44)
                self.assertGreaterEqual(drawer['width'], 100)
                for sel in ('#template-select', '#cue-list button[aria-pressed=true]'):
                    box = p.locator(sel).bounding_box()
                    self.assertLessEqual(box['y'] + box['height'], h)

    def test_blank_edit_save_reload_and_rehearse(self):
        p = self.p
        p.set_viewport_size({'width': 390, 'height': 844})
        p.goto('http://127.0.0.1/kunyu/kickoff.html?edit=1')
        p.locator('#edit-title').fill('保留这份草稿')
        p.locator('#template-select').select_option('blank')
        p.locator('#edit-content').fill('旧稿不应残留')
        p.locator('#template-apply').click()
        p.locator('dialog.ma-confirm[open] [data-a=no]').click()
        expect(p.locator('#edit-title')).to_have_value('保留这份草稿')
        expect(p.locator('#edit-content')).to_have_value('旧稿不应残留')
        p.locator('#template-apply').click()
        p.locator('dialog.ma-confirm[open] [data-a=yes]').click()
        expect(p.locator('#edit-content')).not_to_have_value('旧稿不应残留', timeout=400)
        expect(p.locator('#edit-title')).to_be_enabled(timeout=400)
        expect(p.locator('#edit-title')).to_be_in_viewport(timeout=400)
        expect(p.locator('#edit-title')).not_to_be_focused()
        p.locator('#edit-title').fill('本场开场')
        p.locator('#edit-content').fill('先说这一句')
        p.locator('#edit-form button[type=submit]').click()
        expect(p.locator('#save-feedback')).to_contain_text('已保存', timeout=400)
        expect(p.locator('#save-feedback')).to_be_in_viewport(timeout=400)
        p.locator('#edit-minutes').fill('6')
        expect(p.locator('#save-feedback')).to_be_empty()
        p.reload()
        expect(p.locator('#edit-title')).to_have_value('本场开场')
        expect(p.locator('#edit-minutes')).to_have_value('6')
        p.locator('#plan-to-agenda').click()
        p.locator('dialog.ma-confirm[open] [data-a=yes]').click()
        p.wait_for_url('**/meeting-agenda.html#handoff')
        expect(p.locator('[data-v=list]')).to_contain_text('本场开场')
        expect(p.locator('[data-v=summary]')).to_contain_text('6 分钟')
        self.assertIsNone(p.evaluate("sessionStorage.getItem('kunyu.console.agenda')"))

    def test_import_selects_first_row_and_storage_failure_is_not_success(self):
        p = self.p
        p.set_viewport_size({'width': 320, 'height': 720})
        p.goto('http://127.0.0.1/kickoff.html?edit=1')
        p.get_by_text('从已有节目单开始', exact=True).click()
        p.locator('#source-lines').fill('开幕致辞（5分钟）\n主题发言（15分钟）')
        p.locator('#source-build').click()
        p.locator('dialog.ma-confirm[open] [data-a=yes]').click()
        expect(p.locator('#edit-title')).to_have_value('开幕致辞', timeout=400)
        expect(p.locator('#edit-title')).to_be_in_viewport(timeout=400)
        p.evaluate("""() => {
            const set = Storage.prototype.setItem;
            Storage.prototype.setItem = function(key, value) {
                if (key === 'kunyu.kickoff.local-draft.v1') throw new Error('quota');
                return set.call(this, key, value);
            };
        }""")
        p.locator('#edit-title').fill('新版开场')
        p.locator('#edit-form button[type=submit]').click()
        expect(p.locator('#save-feedback')).to_contain_text('仅在当前页面', timeout=400)
        expect(p.locator('#save-feedback')).not_to_contain_text('已保存')
        expect(p.locator('#save-feedback')).to_be_in_viewport(timeout=400)
        p.locator('#cue-list button').last.click()
        expect(p.locator('#save-feedback')).to_be_empty()
