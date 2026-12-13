"""Real host page, loopback only. Starts are captured, then rejected before creating a meeting.
KUNYU_TEST_CHROMIUM=/path/to/chromium python tests/verify_host_rundown.py
"""
import asyncio
import hashlib
import json
import os
import unittest
from pathlib import Path
from urllib.parse import urlencode

from aiohttp import web
from aiohttp.test_utils import TestServer
from playwright.async_api import async_playwright, expect

ROOT = Path(__file__).resolve().parents[1]


class BoundHost(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.seen = []
        cues = [dict(id=i, title='问答', minutes=m, kind='human', owner='李老师', topic='',
                     content=i+'的台词', backup='', question='', backupQuestion='')
                for i, m in [('leader', 90), ('skip', 0), ('guest', 3)]]
        self.plan = dict(schema='kunyu-kickoff-plan/1', cues=cues)
        self.hash = hashlib.sha256(json.dumps(self.plan, sort_keys=True, ensure_ascii=False,
                                  separators=(',', ':')).encode()).hexdigest()
        self.query = urlencode(dict(rundown_id='formal-1', plan_sha256=self.hash))
        self.record = dict(rundown_id='formal-1', meeting_key='', version=4, plan=self.plan)
        self.active = False
        async def api(req):
            if req.path.endswith('/meeting-session'):
                self.assertEqual(req.headers.get('X-Control-Token'), 'QA')
                return web.json_response({'code':0,'data': self.record})
            if req.path.endswith('rehearsal-plan'):
                self.assertEqual(req.headers.get('X-Control-Token'), 'QA')
                return web.json_response({'plan': self.record})
            if req.method == 'POST' and req.path in ('/api/meeting/start','/api/host/start','/api/meeting/prepare'):
                self.seen.append((req.path,await req.json()))
                return web.json_response({'code':'qa_stop','message':'STOP BEFORE PLAY'},status=409)
            if req.path.endswith('/status'):
                brain = {'state':'discussing','agenda':[{'id':'other','title':'另一场','minutes':5}],
                         'current':0} if self.active else None
                return web.json_response({'code':0,'data':{'brain':brain,'running':self.active}})
            if req.path.endswith('/event/pack'):
                return web.json_response({'code':0,'data':{'meeting_id':'legacy','agenda':[
                    {'id':'pack-cue','title':'活动包','minutes':4,'script':'保留原词'}]}})
            if req.path.endswith('/devices'):
                return web.json_response({'code':0,'server_capture':True,'devices':[]})
            return web.json_response({'code':0,'data':{}})
        app = web.Application()
        app.router.add_route('*','/kunyu/api/{path:.*}',api)
        app.router.add_route('*','/api/{path:.*}',api)
        app.router.add_static('/kunyu/', ROOT/'web')
        app.router.add_static('/', ROOT/'web')
        self.server = TestServer(app); await self.server.start_server()
        self.addAsyncCleanup(self.server.close)
        pw = await async_playwright().start(); self.addAsyncCleanup(pw.stop)
        b = await pw.chromium.launch(executable_path=os.environ.get('KUNYU_TEST_CHROMIUM'),
                                     args=['--no-sandbox'])
        self.addAsyncCleanup(b.close)
        self.p = await b.new_page()
        await self.p.add_init_script("""localStorage.setItem('kunyu_control_token_v1','QA');
          localStorage.setItem('kunyu_host_agenda_v1','[{"title":"不应播的私人草稿","minutes":1}]')""")
    async def open(self, extra=''):
        await self.p.goto(str(self.server.make_url('/kunyu/host.html'))+'?'+self.query+extra)
        return self.p
    async def primed(self):
        p = await self.open()
        await expect(p.locator('#agendaSub')).to_contain_text('已锁定')
        await expect(p.locator('#agendaList')).to_contain_text('90 分钟')
        await expect(p.locator('#agendaList .kt-agenda-row')).to_have_count(2)
        # Media transport itself is not under test here. A separate full browser journey
        # negotiates WebRTC; this probe represents an already-open picture.
        await p.evaluate("() => setSession('1601')")
        return p
    def check(self, endpoint):
        self.assertEqual(len(self.seen),1)
        route, payload=self.seen[0]; self.assertEqual(route,endpoint)
        self.assertEqual(payload['event'], {'rundown_id':'formal-1','plan_sha256':self.hash})
        self.assertEqual([c['id'] for c in payload['agenda']], ['leader','guest'])
        self.assertEqual([c['minutes'] for c in payload['agenda']],[90,3])
        self.assertEqual([c['script'] for c in payload['agenda']],['leader的台词','guest的台词'])
        self.assertEqual([c['speaker'] for c in payload['agenda']],['李老师','李老师'])
    async def test_capture(self):
        p=await self.primed(); await p.locator('#btnStart').click()
        await p.wait_for_function('!starting'); self.check('/api/host/start')
    async def test_instance_capture(self):
        p=await self.open(); await expect(p.locator('#agendaSub')).to_contain_text('已锁定')
        await p.evaluate('() => startLoopback()'); self.check('/api/meeting/start')
    async def test_playback(self):
        p=await self.primed()
        await p.locator('#hostStartOptions summary').click()
        await p.locator('#btnPlaybackOnly').click()
        await p.wait_for_function('!starting'); self.check('/api/host/start')
        self.assertEqual(self.seen[0][1]['capture'],'none')
        self.assertIn('不应播的私人草稿',await p.evaluate("localStorage.getItem('kunyu_host_agenda_v1')"))
    async def test_preparation(self):
        p=await self.primed()
        await p.locator('#hostStartOptions summary').click()
        await p.locator('#btnPrepareStart').click()
        await p.wait_for_function('!preparing'); self.check('/api/meeting/prepare')
    async def test_stale_or_live_never_starts(self):
        p=await self.primed()
        self.plan['cues'][0]['content']+='后改'
        await p.locator('#hostStartOptions summary').click()
        await p.locator('#btnPlaybackOnly').click(); await p.wait_for_function('!starting')
        self.assertFalse(self.seen)
        self.plan['cues'][0]['content']='leader的台词'
        self.active=True
        await p.evaluate('() => startPlaybackOnly()')
        self.assertFalse(self.seen)
        await p.reload(); await expect(p.locator('#agendaList')).to_contain_text('另一场')
        self.assertFalse(self.seen)
    async def test_unbound_private_draft_and_event_pack_are_unchanged(self):
        base = str(self.server.make_url('/kunyu/host.html'))
        await self.p.goto(base)
        await self.p.evaluate("() => setSession('1601')")
        await self.p.locator('#hostStartOptions summary').click()
        await self.p.locator('#btnPlaybackOnly').click()
        await self.p.wait_for_function('!starting')
        self.assertEqual(self.seen[-1][1]['agenda'],[{'title':'不应播的私人草稿','minutes':1}])
        self.assertNotIn('event', self.seen[-1][1])
        await self.p.goto(base+'?event_pack=test-pack')
        await self.p.wait_for_function('eventPackCache && eventPackCache.agenda')
        await self.p.evaluate("() => setSession('1601')")
        await self.p.locator('#hostStartOptions summary').click()
        await self.p.locator('#btnPlaybackOnly').click()
        await self.p.wait_for_function('!starting')
        self.assertEqual(self.seen[-1][1]['agenda'][0]['id'],'pack-cue')
        self.assertEqual(self.seen[-1][1]['event']['meeting_id'],'legacy')
    async def test_live_workspace_key_is_resume_only(self):
        self.record.update(meeting_key='existing',status='live',version=7)
        p=await self.open('&meeting_key=existing')
        await expect(p.locator('#agendaSub')).to_contain_text('已锁定')
        # Even if the host status poll says idle, this link is for an existing
        # meeting and must not start a replacement one with its old plan.
        await p.evaluate("() => setSession('1601')")
        await p.locator('#hostStartOptions summary').click()
        await p.locator('#btnPlaybackOnly').click()
        await p.wait_for_function('!starting')
        self.assertFalse(self.seen)
        await self.open('&meeting_key=another')
        await expect(p.locator('#agendaSub')).to_contain_text('请从编导台重新打开')
        self.assertFalse(self.seen)
    async def test_wrong_record_or_invalid_link_never_falls_back(self):
        self.record['meeting_key']='another'
        p=await self.open('&oneclick=1&capture=app&autostart=1')
        await expect(p.locator('#agendaSub')).to_contain_text('请从编导台重新打开')
        await expect(p.locator('#btnPlaybackOnly')).to_be_disabled()
        self.assertNotIn('不应播的私人草稿',await p.locator('#agendaList').inner_text())
        await asyncio.sleep(1.1)
        self.assertFalse(self.seen)

if __name__ == '__main__':
    unittest.main()
