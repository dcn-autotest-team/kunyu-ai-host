"""Browser regressions for exact programme handoff; no external media or live control."""
import os
import threading
import unittest
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from playwright.sync_api import expect, sync_playwright


WEB = Path(__file__).resolve().parents[1] / 'web'


class Quiet(SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


class EditorHandoff(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        server = ThreadingHTTPServer(('127.0.0.1', 0), partial(Quiet, directory=WEB))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        cls.addClassCleanup(server.server_close)
        cls.addClassCleanup(server.shutdown)
        cls.url = f'http://127.0.0.1:{server.server_port}/'
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        exe = os.environ.get('KUNYU_TEST_CHROMIUM')
        cls.browser = pw.chromium.launch(**({'executable_path': exe} if exe else {}))
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.p = self.browser.new_page()
        self.addCleanup(self.p.close)
        self.writes = []
        def api(route):
            if route.request.method not in ('HEAD', 'GET'):
                self.writes.append(route.request.url)
            route.fulfill(json={'code': 0, 'data': {}})
        self.p.route('**/api/**', api)
        self.addCleanup(lambda: self.assertEqual(self.writes, []))

    def embedded(self):
        p = self.p
        p.route('**/handoff-fixture', lambda route: route.fulfill(content_type='text/html',
            body='<script>window.messages=[];onmessage=e=>messages.push(e.data)</script>'
                 '<iframe id="child" src="kickoff.html?desk=1"></iframe>'))
        p.goto(self.url+'handoff-fixture')
        p.wait_for_function("messages.some(m=>m.type==='agenda:ready')")
        return p.frame_locator('#child')

    def send(self, value):
        self.p.evaluate("""data=>document.querySelector('#child').contentWindow.postMessage(
            {type:'agenda:init',plan:data,selected:'b'},location.origin)""", value)

    def test_no_default_or_invalid_plan_can_be_handed_back(self):
        f = self.embedded()
        expect(f.locator('#plan-handoff')).to_be_disabled()
        expect(f.locator('#cue-list')).to_be_hidden()
        f.locator('#plan-handoff').evaluate("button=>button.dispatchEvent(new Event('click'))")
        self.send('not a programme')
        expect(f.locator('#notice')).to_contain_text('未载入')
        expect(f.locator('#plan-handoff')).to_be_disabled()
        self.assertFalse(self.p.evaluate("messages.some(m=>m.type==='agenda:done')"))
        self.assertEqual(self.p.evaluate("sessionStorage.length"), 0)

    def test_parent_handoff_one_click_keeps_order_selection_scripts_and_failed_drafts(self):
        f = self.embedded()
        plan = f.locator('body').evaluate("""()=>KunyuKickoffCore.exportPlan(
            ['b','a'].map((id,i)=>({...KunyuKickoffCore.template[i],id,title:'议程'+id})))""")
        self.send('invalid')
        self.send(plan)
        expect(f.locator('#edit-title')).to_have_value('议程b')
        expect(f.locator('#desk-plan-identity')).to_have_text('本场节目单 · 2 个环节')
        expect(f.locator('#template-select')).to_be_hidden()
        expect(f.locator('#cue-add')).to_be_visible()
        f.locator('#edit-content').fill('这句只给下一场')
        f.locator('[data-cue-id="a"]').click()
        f.locator('#edit-minutes').fill('')
        f.locator('#plan-handoff').click()
        expect(f.locator('#edit-minutes')).to_be_focused()
        self.assertFalse(self.p.evaluate("messages.some(m=>m.type==='agenda:done')"))
        f.locator('#edit-minutes').fill('27')
        f.locator('#plan-handoff').click()
        self.p.wait_for_function("messages.some(m=>m.type==='agenda:done')")
        data = self.p.evaluate("""()=>{const x=messages.find(m=>m.type==='agenda:done');
            return [x.replacedPlan,x.selected,JSON.parse(x.plan).cues.map(c=>[c.id,c.content,c.minutes])]}""")
        self.assertEqual(data[:2], [False, 'a'])
        self.assertEqual(data[2][0], ['b', '这句只给下一场', 5])
        self.assertEqual((data[2][1][0],data[2][1][2]), ('a',27))
        self.assertFalse(self.p.evaluate("Boolean(sessionStorage.getItem('kunyu.console.agenda'))"))

    def test_next_carries_drafts_to_actual_rehearsal_only_after_confirmation(self):
        p = self.p
        p.goto(self.url+'kickoff.html')
        self.assertEqual(p.get_by_text('带去议程彩排', exact=False).count(), 1)
        p.locator('#mode-edit').click()
        p.locator('[data-cue-id="02"]').click()
        p.locator('#edit-title').fill('会场 A 独立议程')
        p.locator('#edit-content').fill('只念本场台本')
        p.locator('#edit-minutes').fill('21')
        p.locator('#plan-to-agenda').click()
        p.locator("dialog.ma-confirm[open] [data-a=no]").click()
        expect(p.locator('#edit-title')).to_have_value('会场 A 独立议程')
        self.assertFalse(p.evaluate("Boolean(sessionStorage.getItem('kunyu.meeting-agenda.incoming'))"))
        p.locator('#plan-to-agenda').click()
        p.locator("dialog.ma-confirm[open] [data-a=yes]").click()
        p.wait_for_url('**/meeting-agenda.html#handoff')
        expect(p.locator('[data-v="list"]')).to_contain_text('会场 A 独立议程')
        expect(p.locator('[data-v="summary"]')).to_contain_text('181 分钟')
        row = p.evaluate("JSON.parse(sessionStorage.getItem('kunyu.meeting-agenda.last-handoff')).cues[1]")
        self.assertEqual((row['id'], row['title'], row['content']), ('02','会场 A 独立议程','只念本场台本'))
        self.assertIsNone(p.evaluate("sessionStorage.getItem('kunyu.console.agenda')"))


if __name__ == '__main__':
    unittest.main()
