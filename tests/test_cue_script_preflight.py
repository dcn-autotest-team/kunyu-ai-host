"""Only prepare material on loopback. The rehearsal handoff has no route to a real venue."""
import io
import json
import os
import threading
import unittest
import zipfile
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from xml.sax.saxutils import escape

from playwright.sync_api import expect, sync_playwright

WEB = Path(__file__).resolve().parents[1] / "web"


def docx(text):
    out = io.BytesIO()
    with zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED) as z:
        z.writestr('word/document.xml', '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>'
                   + ''.join('<w:p><w:r><w:t>' + escape(s) + '</w:t></w:r></w:p>' for s in text.splitlines())
                   + '</w:body></w:document>')
    return {'name': '现场稿.docx', 'mimeType': 'application/vnd.openxmlformats-officedocument.wordprocessingml.document', 'buffer': out.getvalue()}


class Quiet(SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


class AuthorMaterials(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        server = ThreadingHTTPServer(('127.0.0.1', 0), partial(Quiet, directory=WEB))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        cls.addClassCleanup(server.server_close)
        cls.addClassCleanup(server.shutdown)
        cls.base = f'http://127.0.0.1:{server.server_port}'
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        exe = os.getenv('KUNYU_TEST_CHROMIUM') or os.getenv('CHROMIUM_BIN')
        cls.browser = pw.chromium.launch(**({'executable_path': exe} if exe else {}))
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.p = self.browser.new_page(viewport={'width': 390, 'height': 844})
        self.addCleanup(self.p.close)
        self.writes = []
        self.p.on('request', lambda r: self.writes.append(r.url) if r.method not in ('GET', 'HEAD') else None)
        self.addCleanup(lambda: self.assertEqual(self.writes, []))
        self.p.goto(self.base + '/kickoff.html?edit=1')
        self.p.set_default_timeout(3500)

    def row(self, id):
        return self.p.locator(f'[data-cue-id="{id}"]')

    def test_word_review_is_local_editable_and_cue_scoped(self):
        p=self.p
        expect(p.locator('#edit-title')).to_have_value('正式开场')
        original=p.locator('#edit-content').input_value()
        p.locator('#cue-word-file').set_input_files(docx('草稿不是台词\n<script>不执行</script>'))
        expect(p.locator('#cue-word-copy')).to_have_value('草稿不是台词\n<script>不执行</script>')
        self.assertEqual(p.locator('#edit-content').input_value(), original)
        p.locator('#cue-word-copy').fill('现在介绍议程。')
        self.row('02').click()
        p.locator('#plan-to-agenda').click()
        expect(p.locator('#edit-title')).to_have_value('正式开场')
        expect(p.locator('#notice')).to_contain_text('采用或取消')
        p.locator('#cue-word-apply').click()
        p.locator('#edit-minutes').fill('7')
        p.locator('#edit-topic').fill('依次介绍嘉宾')
        p.locator('#plan-to-agenda').click()
        p.locator("dialog.ma-confirm[open] [data-a=yes]").click()
        p.wait_for_url('**/meeting-agenda.html#handoff')
        cues=p.evaluate("JSON.parse(sessionStorage.getItem('kunyu.meeting-agenda.last-handoff')).cues")
        self.assertEqual((cues[0]['content'],cues[0]['minutes'],cues[0]['topic']),('现在介绍议程。',7,'依次介绍嘉宾'))
        self.assertNotEqual(cues[1]['content'],'现在介绍议程。')

    def test_incomplete_host_row_located_and_skip_allowed(self):
        p=self.p
        p.locator('#edit-content').fill('   ')
        expect(self.row('01')).to_contain_text('待补台词')
        self.row('02').click()
        p.locator('#plan-to-agenda').click()
        expect(p.locator('#edit-content')).to_be_focused()
        expect(p.locator('#notice')).to_contain_text('正式开场')
        self.assertIsNone(p.evaluate("sessionStorage.getItem('kunyu.meeting-agenda.incoming')"))
        p.locator('#edit-minutes').fill('0')
        p.locator('#plan-to-agenda').click()
        p.locator("dialog.ma-confirm[open] [data-a=yes]").click()
        p.wait_for_url('**/meeting-agenda.html#handoff')

    def test_long_word_copy_not_silently_truncated_or_attached(self):
        p=self.p
        orig=p.locator('#edit-content').input_value()
        p.locator('#cue-word-file').set_input_files(docx('测'*4001))
        expect(p.locator('#cue-word-copy')).to_have_value('测'*4001)
        expect(p.locator('#cue-word-apply')).to_be_disabled()
        p.locator('#cue-word-cancel').click()
        self.assertEqual(p.locator('#edit-content').input_value(),orig)
        self.assertEqual(p.evaluate('document.documentElement.scrollWidth'), 390)

    def test_reused_cue_id_cannot_inherit_inflight_docx(self):
        p=self.p
        p.evaluate("window.KunyuAgendaSource={readWord:()=>new Promise(r=>window.finishRead=r)}")
        p.locator('#cue-word-file').set_input_files(docx('上一场'))
        p.wait_for_function('typeof window.finishRead==="function"')
        p.locator('#template-select').select_option('blank')
        p.locator('#template-apply').click()
        p.locator("dialog.ma-confirm[open] [data-a=yes]").click()
        self.row('01').click()
        p.evaluate("finishRead('已弃用的上一场台词')")
        expect(p.locator('#cue-word-review')).to_be_hidden()
        expect(p.locator('#edit-content')).to_have_value('')

if __name__ == '__main__':
    unittest.main()
