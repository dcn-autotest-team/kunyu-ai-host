"""Programme document uploads remain attached to exactly their original cue. Loopback only."""
import json
import os
import threading
import unittest
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from playwright.sync_api import expect, sync_playwright


WEB = Path(__file__).resolve().parents[1] / 'web'
DECK = {'id': 'a' * 32, 'title': '嘉宾演示', 'pages': 4}


class Fixture(SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        self.rfile.read(int(self.headers.get('Content-Length', 0)))
        self.server.writes.append((self.path, self.headers.get('X-Control-Token')))
        self.server.started.set()
        if not self.server.finish.wait(5):
            self.send_error(503)
            return
        data = json.dumps(self.server.body).encode()
        self.send_response(self.server.code)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_GET(self):
        if self.path.startswith('/kunyu/'):
            self.path = self.path[len('/kunyu'):]
        if self.path.startswith('/api/show/decks/') and self.path.endswith('.jpg'):
            self.send_response(200)
            self.send_header('Content-Type', 'image/svg+xml')
            self.end_headers()
            self.wfile.write(b'<svg xmlns="http://www.w3.org/2000/svg" width="96" height="54"/>')
            return
        super().do_GET()


class CueDocument(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        exe = os.getenv('KUNYU_TEST_CHROMIUM') or os.getenv('CHROMIUM_BIN')
        cls.browser = pw.chromium.launch(**({'executable_path': exe} if exe else {}))
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        server = self.server = ThreadingHTTPServer(('127.0.0.1', 0), partial(Fixture, directory=WEB))
        server.started = threading.Event()
        server.finish = threading.Event()
        server.writes = []
        server.code = 201
        server.body = DECK
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.addCleanup(server.finish.set)
        self.p = self.browser.new_page(viewport={'width': 390, 'height': 844})
        self.addCleanup(self.p.close)
        self.p.goto(f'http://127.0.0.1:{server.server_port}/kunyu/kickoff.html')
        self.p.evaluate("localStorage.setItem('kunyu_control_token_v1','fixture-only')")
        self.p.locator('#mode-edit').click()
        self.row('01')

    def row(self, cue):
        self.p.locator(f'[data-cue-id="{cue}"]').click()

    def upload(self, name='讲演.pdf'):
        self.p.locator('#cue-deck-file').set_input_files(
            {'name': name, 'mimeType': 'application/pdf', 'buffer': b'fixture'})

    def handoff(self):
        self.p.locator('#plan-to-agenda').click()
        self.p.locator("dialog.ma-confirm[open] [data-a=yes]").click()
        self.p.wait_for_url('**/meeting-agenda.html#handoff')
        return self.p.evaluate("""() => JSON.parse(sessionStorage.getItem(
            'kunyu.meeting-agenda.last-handoff')).cues""")

    def test_switch_during_upload_and_choose_start_page(self):
        self.upload()
        self.assertTrue(self.server.started.wait(4))
        self.row('02')
        self.p.locator('#plan-to-agenda').click()
        expect(self.p.locator('#notice')).to_contain_text('正在转换')
        self.server.finish.set()
        self.row('01')
        expect(self.p.locator('#cue-deck-name')).to_contain_text('嘉宾演示 · 4 页')
        self.p.locator('#cue-deck-page').select_option('3')
        expect(self.p.locator('#cue-deck-thumb')).to_have_attribute('src', self.p.url.rsplit('/',1)[0] +
            '/api/show/decks/' + DECK['id'] + '/3.jpg')
        self.row('02')
        expect(self.p.locator('#cue-deck-name')).not_to_contain_text('嘉宾演示')
        rows = self.handoff()
        self.assertEqual(rows[0]['deck'], {**DECK, 'startPage': 3})
        self.assertNotIn('deck', rows[1])
        self.assertEqual(self.server.writes, [('/kunyu/api/show/decks', 'fixture-only')])

    def test_failed_replace_keeps_original_and_remove_is_local(self):
        self.server.finish.set()
        self.upload()
        expect(self.p.locator('#cue-deck-name')).to_contain_text('嘉宾演示')
        self.server.code, self.server.body = 422, {'message': '转换失败'}
        self.upload('替换.pptx')
        expect(self.p.locator('#cue-deck-note')).to_contain_text('原文稿已保留')
        self.assertIn('转换失败', self.p.locator('#cue-deck-note').inner_text())
        expect(self.p.locator('#cue-deck-name')).to_contain_text('嘉宾演示')
        self.p.locator('#cue-deck-remove').click()
        self.assertNotIn('deck', self.handoff()[0])
        self.assertEqual(len(self.server.writes), 2)

    def test_replacing_template_cancels_old_upload_for_reused_id(self):
        self.upload('开场.ppt')
        self.assertTrue(self.server.started.wait(4))
        self.p.locator('#template-select').select_option('blank')
        self.p.locator('#template-apply').click()
        self.p.locator("dialog.ma-confirm[open] [data-a=yes]").click()
        self.server.finish.set()
        self.row('01')
        rows = self.handoff()
        self.assertEqual(len(rows), 1)
        self.assertNotIn('deck', rows[0])
        self.assertEqual(len(self.server.writes), 1)

    def test_unsupported_type_is_local_and_never_creates_material(self):
        self.upload('表格.xlsx')
        expect(self.p.locator('#cue-deck-note')).to_contain_text('请选择 PPT、PPTX 或 PDF')
        self.assertNotIn('deck', self.handoff()[0])
        self.assertFalse(self.server.writes)
