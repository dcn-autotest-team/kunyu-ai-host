"""Run-scoped storage through the actual aiohttp director + show command entrypoints."""
import asyncio
import json
import os
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from host.minutes import director, store
from server import meeting_session as api
from server.show_routes import setup_show_routes

DECK = 'a' * 32
PLAN = {'schema':'kunyu-kickoff-plan/1','cues':[dict(id='c1',kind='human',minutes=4,
    title='答疑',owner='张',content='提醒时间',backup='',deck=dict(id=DECK,title='测试',pages=4,startPage=2))]}
URL = '/api/show/meeting-session'


class Checkpoints(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / 'meetings.db'
        # 同一客户端的两场会必须有不同的 started_at（#511 按秒判重）。
        for k, started in (('runA', '2026-12-16T09:00:00'),
                           ('runB', '2026-12-16T09:05:00')):
            store.touch_meeting(k, 'shared-browser', started_at=started,
                                db_path=self.path)
        self.ctx = (object(),self.path,'runA')
        # Python 3.10 没有 TestCase.enterContext（3.11 才有）
        for patcher in (
            patch.object(api, 'live_context', side_effect=lambda: self.ctx),
            patch.dict(os.environ, KUNYU_CONTROL_TOKEN='test-session-token',
                       MEETING_DB=str(self.path)),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.app = web.Application()
        self.state=setup_show_routes(self.app,state_path=self.tmp.name+'/show.json',
                                     audit_path=self.tmp.name+'/audit.jsonl')
        self.headers={'X-Control-Token':'test-session-token'}
        self.client = TestClient(TestServer(self.app))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)
        self.seq = 0
        self.lease = (await self.command('lease_acquire',{}))['state']['lease']['id']

    async def command(self,action,args):
        self.seq += 1
        res=await self.client.post('/api/show/command',headers=self.headers,json={
            'action':action,'args':args,'actor':'tester','command_id':'command-'+str(self.seq),
            'expected_revision':self.state.snapshot()['revision'],'lease_id':getattr(self,'lease',None)})
        got=await res.json()
        self.assertEqual(res.status,200,got)
        return got['data']

    async def put(self,**overrides):
        data=dict(meeting_key='runA',actor='tester',expected_version=0,rundown_id='showA',lease_id=self.lease,plan=PLAN)
        data.update(overrides)
        return await self.client.put(URL,json=data,headers=self.headers)

    async def get(self):
        return (await (await self.client.get(URL,headers=self.headers)).json())['data']

    async def test_new_client_get_has_plan_notes_page_without_stage_commands(self):
        self.assertEqual((await self.put()).status,200)
        src = Path(self.tmp.name) / 'deck' / DECK
        src.mkdir(parents=True)
        (src/'meta.json').write_text('{"pages":4}')
        with patch('server.deck_routes.ROOT',src.parent):
            await self.command('graphic_preview',{'graphic':dict(id=DECK,kind='deck',layout='full',
                title='Test deck',text='Test deck',pages=4,page=2,rundown_id='showA',cue_id='c1')})
            await self.command('graphic_take',{})
            await self.command('graphic_page',{'target':'program','page':3})
        revision=self.state.snapshot()['revision']
        from aiohttp import ClientSession
        async with ClientSession() as second:
            got=(await (await second.get(self.client.make_url(URL),headers=self.headers)).json())['data']
        self.assertEqual((got['plan'],got['version'],got['rundown_id'],got['minutes_ref']),
                         (PLAN,1,'showA','runA'))
        self.assertEqual((got['program']['deck_id'],got['program']['page'],got['program']['cue_id']),(DECK,3,'c1'))
        self.assertNotIn(self.lease,json.dumps(got))
        self.assertEqual(self.state.snapshot()['revision'],revision)
        with closing(store.connect(self.path)) as con:
            self.assertEqual(con.execute('SELECT count(*) FROM meetings').fetchone()[0],2)
            self.assertEqual(con.execute('SELECT agenda_json FROM meetings WHERE meeting_key="runA"').fetchone()[0],'[]')

    async def test_close_and_same_client_new_run_no_replay_or_leak(self):
        self.assertEqual((await self.put()).status,200)
        store.close_meeting('runA',db_path=self.path)
        self.assertIsNone(await self.get())
        self.assertEqual((await self.put(expected_version=1)).status,409)
        self.ctx=(object(),self.path,'runB')
        self.assertIsNone((await self.get())['plan'])
        self.assertEqual((await self.put()).status,409)
        self.assertEqual(director.read(self.path,'runA')['status'],'closed')
        self.assertTrue(director.read(self.path,'runA')['ended_at'])

    async def test_missing_host_and_token_never_leak_plan(self):
        self.assertEqual((await self.put()).status,200)
        self.assertEqual((await self.client.get(URL)).status,401)
        with patch.dict(os.environ,{'KUNYU_CONTROL_TOKEN':'','EVENT_CONTROL_TOKEN':''}):
            # 未配置令牌时按 no-op 放行（单客户内网部署的既有行为）。
            self.assertEqual((await self.client.get(URL)).status,200)
        self.ctx=None
        self.assertIsNone(await self.get())
        self.assertEqual((await self.put()).status,409)

    async def test_conflict_concurrent_and_wrong_lease_denied(self):
        self.assertEqual((await self.put(lease_id='wrong')).status,403)
        self.assertEqual((await self.put(actor='other-director')).status,403)
        self.assertEqual((await self.put(actor=None)).status,403)
        result=await asyncio.gather(self.put(),self.put())
        self.assertEqual(sorted(r.status for r in result),[200,409])
        self.assertEqual((await self.get())['version'],1)

    async def test_archive_exact_run_and_minutes_after_close_with_host_gone(self):
        self.assertEqual((await self.put()).status,200)
        for key in ('runA','runB'):
            with closing(store.connect(self.path)) as con:
                con.execute('INSERT INTO minutes_docs(meeting_key,markdown) VALUES(?,?)',
                            (key,'private notes for '+key))
        self.assertEqual((await self.client.get(URL+'/runA',headers=self.headers)).status,404)
        store.close_meeting('runA',db_path=self.path)
        self.ctx=None
        self.assertIsNone(await self.get())
        old=await self.client.get(URL+'/runA',headers=self.headers)
        data=(await old.json())['data']
        self.assertEqual((data['plan'],data['status'],data['minutes_ready']),(PLAN,'closed',True))
        self.assertNotIn('private notes',json.dumps(data))
        self.assertEqual((await self.client.get(URL+'/runA/minutes')).status,401)
        md=await self.client.get(URL+'/runA/minutes',headers=self.headers)
        self.assertEqual(await md.text(),'private notes for runA')
        self.assertEqual((await self.client.get(URL+'/shared-browser/minutes',headers=self.headers)).status,404)
        self.assertEqual((await self.client.get(URL+'/runB/minutes',headers=self.headers)).status,404)

    async def test_invalid_plan_does_not_overwrite(self):
        self.assertEqual((await self.put()).status,200)
        for bad in (dict(PLAN,lease_id='do-not-store'),dict(PLAN,cues=[dict(PLAN['cues'][0],id='../a')]),
                    dict(PLAN,cues=[dict(PLAN['cues'][0],deck=dict(PLAN['cues'][0]['deck'],url='/private'))])):
            self.assertEqual((await self.put(expected_version=1,plan=bad)).status,400)
        big=await self.client.put(URL,headers=self.headers,data=b' '*80001)
        self.assertEqual(big.status,413)
        self.assertEqual((await self.get())['version'],1)

    async def test_content_limit_uses_unicode_code_points(self):
        """#914: 4000 字台词按 Unicode 码点校验，emoji 不被 UTF-16 双倍计长，4001 仍拒绝。"""
        cue = PLAN['cues'][0]
        version = 0
        for text in ('讲' * 4000, '😀' * 4000):
            plan = dict(PLAN, cues=[dict(cue, content=text)])
            self.assertEqual((await self.put(expected_version=version, plan=plan)).status, 200)
            version += 1
            self.assertEqual((await self.get())['plan']['cues'][0]['content'], text)
            over = dict(PLAN, cues=[dict(cue, content=text[0] * 4001)])
            self.assertEqual((await self.put(expected_version=version, plan=over)).status, 400)
            self.assertEqual((await self.get())['version'], version)
        self.assertEqual((await self.get())['plan']['cues'][0]['content'], '😀' * 4000)

    async def test_old_page_response_cannot_overwrite_new_or_resurrect_end(self):
        base=dict(program={'scene':'avatar_live','data':{'credential':'private'}},graphic={'program':
            {'kind':'deck','id':DECK,'page':4,'layout':'full','cue_id':'c1','rundown_id':'rA','source':'private'}})
        director.write_program(self.path,'runA',dict(base,revision=9))
        director.write_program(self.path,'runA',dict(revision=8,program={'scene':'blackout'}))
        self.assertEqual((await self.get())['program'],dict(scene='avatar_live',deck_id=DECK,page=4,cue_id='c1',rundown_id='rA'))
        store.close_meeting('runA',db_path=self.path)
        with self.assertRaises(director.Conflict):
            director.write_program(self.path,'runA',dict(revision=10,program={'scene':'blackout'}))
