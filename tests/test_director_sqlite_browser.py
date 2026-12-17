"""SQLite -> HTTP through /kunyu -> Chromium, a real editor save; synthetic host identity only."""
import copy
import os
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from aiohttp import ClientSession, web
from aiohttp.test_utils import TestServer
from playwright.async_api import expect
from host.minutes import director,store
from server import meeting_session
from tests import test_console_rehearsal as fixture


class SqliteBrowser(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await fixture.RehearsalAgainstRealState.asyncSetUp(self)
        self.db=Path(self._tmp.name)/'meetings.db'
        store.touch_meeting('A','browser',db_path=self.db)
        self.run=(object(),self.db,'A')
        _p = patch.object(meeting_session,'live_context',side_effect=lambda:self.run)
        _p.start()
        self.addCleanup(_p.stop)
        _p = patch.dict(os.environ,KUNYU_CONTROL_TOKEN='isolated-fixture-token')
        _p.start()
        self.addCleanup(_p.stop)
        self.headers={'X-Control-Token':'isolated-fixture-token'}
        self.up=ClientSession(); self.addAsyncCleanup(self.up.close)
        self.paths=[];self.stage_writes=[]
        async def proxy(req):
            path=req.path
            if path.endswith('/api/show/meeting-session'):
                self.paths.append((req.method,path))
                if path!='/kunyu/api/show/meeting-session':return web.Response(status=404)
            if path.endswith('/api/show/command') and req.method=='POST':
                data=await req.json();self.stage_writes.append(data['action'])
            upstream=path.removeprefix('/kunyu') if path.startswith('/kunyu/') else path
            async with self.up.request(req.method,self.base+upstream,params=req.query,
                headers={k:v for k,v in req.headers.items() if k.lower() in ('x-control-token','content-type','x-show-actor')},
                data=await req.read()) as response:
                return web.Response(status=response.status,body=await response.read(),
                    headers={k:v for k,v in response.headers.items() if k.lower() in ('content-type','cache-control')})
        app=web.Application();app.router.add_route('*','/{path:.*}',proxy)
        proxy_server=TestServer(app);await proxy_server.start_server();self.addAsyncCleanup(proxy_server.close)
        self.url=str(proxy_server.make_url('/kunyu/console-next.html?rehearsal=1&remote=1&workspace=full'))
        # A fake fixture token models the operator's already configured client, not a login workaround.
        await self.context.add_init_script("if(location.pathname.includes('console-next'))localStorage.setItem('kunyu_control_token_v1','isolated-fixture-token')")
        await self.page.goto(self.url)
        await expect(self.page.locator('#rbAcquire')).to_be_visible()
        await self.page.wait_for_function("document.querySelector('#directorConsent')?.open || window.KunyuDirectorMeetingReturn?.initialSettled===true")
        consent=self.page.locator('#directorConsentAllow')
        if await consent.is_visible():
            await consent.click()
        else:
            await self.page.locator('#rbAcquire').click()
        await expect(self.page.locator('#rbLease')).to_contain_text('已接管')
        self.plan=await self.page.evaluate("""id=>JSON.parse(KunyuKickoffCore.exportPlan([
          {...KunyuKickoffCore.template[0],id:'c-a',title:'会议甲开场'},
          {...KunyuKickoffCore.template[1],id:'c-b',title:'会议甲讲者',deck:{id,title:'议题报告',pages:2,startPage:1}}
        ]))""",self.deck_id)
        self.lease=await self.page.evaluate("KunyuRehearsal.status().leaseId")
        async with self.up.put(self.base+'/api/show/meeting-session',headers=self.headers,json=dict(
                meeting_key='A',actor=await self.page.evaluate("sessionStorage.getItem('kunyu_show_actor_v1')"),lease_id=self.lease,expected_version=0,rundown_id='r-A',plan=self.plan)) as res:
            self.assertEqual(res.status,200,await res.text())
        await self.page.evaluate("""(id)=>KunyuRehearsal.command('graphic_preview',{
          graphic:{kind:'deck',source:'slides',layout:'full',id,title:'议题报告',text:'报告',pages:2,page:2,rundown_id:'r-A',cue_id:'c-b'}})""",self.deck_id)
        await self.page.evaluate("KunyuRehearsal.command('graphic_take',{})")
        await self.page.reload()
        await expect(self.page.locator('#list')).to_contain_text('会议甲讲者')

    async def test_full_editor_save_close_reopen(self):
        await self.page.locator('.desk-open').click()
        editor=self.page.frame_locator('#deskFrame')
        await editor.locator('[data-cue-id=c-b]').click()
        await editor.locator('#edit-title').fill('经营分析：甲场定稿')
        await editor.locator('#plan-handoff').click()
        await expect(self.page.locator('#message')).to_contain_text('本场节目单已保存')
        saved=director.read(self.db,'A')
        self.assertEqual(saved['plan']['cues'][1]['title'],'经营分析：甲场定稿')
        self.assertEqual(saved['version'],2)
        self.assertEqual(saved['minutes_ref'],'A')
        self.assertEqual((saved['program']['deck_id'],saved['program']['page']),(self.deck_id,2))
        self.paths.clear();self.stage_writes.clear()
        await self.page.close()
        self.page=await self.context.new_page()
        await self.page.goto(self.url)
        await expect(self.page.locator('#list')).to_contain_text('经营分析：甲场定稿')
        await expect(self.page.locator('#pgNum')).to_contain_text('第 2 / 2 页')
        await expect(self.page.locator('[data-rundown-cue=c-b] .rundown-cue-mark')).to_have_attribute('data-mode','program')
        self.assertEqual(set(self.paths),{('GET','/kunyu/api/show/meeting-session')})
        await self.page.goto(self.base+'/console-next.html?rehearsal=1&remote=1&workspace=full')
        await expect(self.page.locator('#list')).to_contain_text('经营分析：甲场定稿')
        await expect(self.page.locator('#pgNum')).to_contain_text('第 2 / 2 页')
        self.assertFalse(set(self.stage_writes)-{'lease_release','lease_renew'})  # baseline lease client is owned separately
        self.assertFalse(await self.page.evaluate("Object.values(localStorage).some(v=>v.includes('经营分析'))"))

    async def test_stale_editor_cannot_overwrite_other_commit(self):
        await self.page.locator('.desk-open').click()
        editor=self.page.frame_locator('#deskFrame')
        await editor.locator('[data-cue-id=c-b]').click()
        await editor.locator('#edit-title').fill('未提交的旧版')
        newer=copy.deepcopy(self.plan);newer['cues'][1]['title']='另一编导刚刚保存的版本'
        async with self.up.put(self.base+'/api/show/meeting-session',headers=self.headers,json=dict(
             meeting_key='A',actor=await self.page.evaluate("sessionStorage.getItem('kunyu_show_actor_v1')"),lease_id=await self.page.evaluate("KunyuRehearsal.status().leaseId"),expected_version=1,rundown_id='r-A',plan=newer)) as res:
            self.assertEqual(res.status,200,await res.text())
        await editor.locator('#plan-handoff').click()
        await expect(self.page.locator('#message')).to_contain_text('未覆盖服务器')
        self.assertEqual(director.read(self.db,'A')['plan']['cues'][1]['title'],'另一编导刚刚保存的版本')
        self.assertIn('未提交的旧版',await self.page.locator('#list').inner_text())

    async def seed_previous_meeting(self):
        old=copy.deepcopy(self.plan)
        old['cues'][1]['title']='旧会私有缓存'
        await self.page.evaluate("""plan=>sessionStorage.setItem('kunyu.demo.workspace',JSON.stringify({
            meetingWorkspaceKey:'OLD',rundownId:'OLD',drafts:[],plan:JSON.stringify(plan)}))""",old)

    async def test_no_configured_director_token_does_not_restore_prev_meeting_cache(self):
        # 未配置控制令牌的内网部署允许读取本场，但不得复用旧会草稿。
        await self.seed_previous_meeting()
        with patch.dict(os.environ,{'KUNYU_CONTROL_TOKEN':'','EVENT_CONTROL_TOKEN':''}):
            async with self.page.expect_response(lambda r:r.url.endswith('/api/show/meeting-session')) as pending:
                await self.page.reload()
            self.assertEqual((await pending.value).status,200)
            await expect(self.page.locator('#list')).to_contain_text('会议甲讲者')
            await expect(self.page.locator('#list')).not_to_contain_text('旧会私有缓存')
            self.assertEqual(director.read(self.db,'A')['version'],1)

    async def test_denied_meeting_session_does_not_restore_prev_meeting_cache(self):
        # 网关丢失凭据时，仍由实际配置了令牌的服务端判断权限，保留拒读路径覆盖。
        await self.seed_previous_meeting()
        async def omit_token(route):
            headers=await route.request.all_headers()
            headers.pop('x-control-token',None)
            await route.continue_(headers=headers)
        await self.page.route('**/api/show/meeting-session*',omit_token)
        async with self.page.expect_response(lambda r:r.url.endswith('/api/show/meeting-session')) as pending:
            await self.page.reload()
        self.assertEqual((await pending.value).status,401)
        await expect(self.page.locator('#meetingPlanStatus')).to_contain_text('未获准读取')
        await expect(self.page.locator('#list')).not_to_contain_text('旧会私有缓存')
        await expect(self.page.locator('#list')).not_to_contain_text('会议甲讲者')
        self.assertEqual(director.read(self.db,'A')['version'],1)

    async def test_private_identity_cannot_write_successor(self):
        await self.page.locator('.desk-open').click()
        editor=self.page.frame_locator('#deskFrame')
        await editor.locator('[data-cue-id=c-b]').click()
        await editor.locator('#edit-title').fill('不能存入乙场')
        store.close_meeting('A',db_path=self.db)
        store.touch_meeting('B','browser',db_path=self.db)
        self.run=(object(),self.db,'B')
        await editor.locator('#plan-handoff').click()
        await expect(self.page.locator('#message')).to_contain_text('未覆盖服务器')
        self.assertEqual(director.read(self.db,'B')['version'],0)
        self.assertIsNone(director.read(self.db,'B')['plan'])

    async def test_first_consent_waits_for_bound_programme(self):
        if not await self.page.locator('#directorConsent').count():
            self.skipTest('requires director first-entry prompt')
        import asyncio
        # Explicit handback ensures the next fresh page is a new request for control.
        await self.page.evaluate('KunyuRehearsal.release()')
        await self.page.close()
        read_started, release_read=asyncio.Event(),asyncio.Event()
        async def slow_read(route):
            if route.request.method=='GET' and not release_read.is_set():
                read_started.set()
                await release_read.wait()
            await route.continue_()
        await self.context.route('**/kunyu/api/show/meeting-session',slow_read)
        self.page=await self.context.new_page();self.stage_writes.clear()
        try:
            await self.page.goto(self.url)
            await asyncio.wait_for(read_started.wait(),3)
            await expect(self.page.locator('#rbLease')).to_contain_text('未接管')
            self.assertFalse(await self.page.locator('#directorConsent').is_visible())
        finally:
            release_read.set()
        await expect(self.page.locator('#list')).to_contain_text('会议甲讲者')
        await expect(self.page.locator('#directorConsent')).to_be_visible()
        await self.page.locator('#directorConsentAllow').click()
        await expect(self.page.locator('#rbLease')).to_contain_text('已接管')
        self.assertEqual(self.stage_writes,['lease_acquire'])
        await expect(self.page.locator('#pgNum')).to_contain_text('第 2 / 2 页')

    async def _save_without_response(self, supersede=False):
        # Forward the real PUT: SQLite commits successfully. Drop the HTTP
        # response before the browser sees it, without reissuing a PUT.
        import asyncio
        written = asyncio.Event()
        async def cut(route):
            if route.request.method != 'PUT':
                return await route.continue_()
            real = await route.fetch()
            self.assertEqual(real.status, 200, await real.text())
            if supersede:
                # Simulate an intervening save of the *same* plan: do not
                # mistake a later revision for this exact save.
                copy_of_put = route.request.post_data_json
                copy_of_put['expected_version'] += 1
                async with self.up.put(self.base+'/api/show/meeting-session',
                        headers=self.headers, json=copy_of_put) as other:
                    self.assertEqual(other.status, 200, await other.text())
            await route.abort('failed')
            written.set()
        await self.context.route('**/kunyu/api/show/meeting-session', cut)
        self.paths.clear();self.stage_writes.clear()
        await self.page.locator('.desk-open').click()
        editor=self.page.frame_locator('#deskFrame')
        await editor.locator('[data-cue-id=c-b]').click()
        await editor.locator('#edit-title').fill('断线前的定稿')
        await editor.locator('#plan-handoff').click()
        await asyncio.wait_for(written.wait(), 8)
        await self.context.unroute('**/kunyu/api/show/meeting-session', cut)

    async def test_lost_save_ack_matches_sqlite_and_next_edit_works(self):
        await self._save_without_response()
        await expect(self.page.locator('#message')).to_contain_text('本场节目单已同步',timeout=12000)
        await expect(self.page.locator('#saveMeetingPlan')).to_be_hidden()
        self.assertEqual(director.read(self.db,'A')['version'],2)
        self.assertEqual(sum(m=='PUT' for m,_ in self.paths),1)
        self.assertFalse(set(self.stage_writes)-{'lease_renew'})
        await self.page.locator('.desk-open').click()
        editor=self.page.frame_locator('#deskFrame')
        await editor.locator('[data-cue-id=c-b]').click()
        await editor.locator('#edit-title').fill('断线恢复后仍能修改')
        await editor.locator('#plan-handoff').click()
        await expect(self.page.locator('#message')).to_contain_text('本场节目单已保存')
        saved=director.read(self.db,'A')
        self.assertEqual((saved['version'],saved['plan']['cues'][1]['title']),(3,'断线恢复后仍能修改'))

    async def test_lost_save_ack_later_identical_revision_remains_conflict(self):
        await self._save_without_response(supersede=True)
        await expect(self.page.locator('#meetingPlanStatus')).to_contain_text('勿覆盖其他修改',timeout=12000)
        await expect(self.page.locator('#saveMeetingPlan')).to_be_disabled()
        self.assertEqual(director.read(self.db,'A')['version'],3)
        self.assertEqual(sum(m=='PUT' for m,_ in self.paths),1)
        self.assertFalse(set(self.stage_writes)-{'lease_renew'})

    async def test_intervening_commit_before_put_view_does_not_confirm_our_save(self):
        # Hold the first writer after COMMIT but before the route reads its
        # response. A second, authorized writer really commits the next revision.
        import asyncio
        import threading
        committed, resume = threading.Event(), threading.Event()
        original=director.save_plan
        def after_commit(path,key,version,rundown,serialized,**kwargs):
            original(path,key,version,rundown,serialized,**kwargs)
            if version==1:
                committed.set()
                if not resume.wait(6):
                    raise TimeoutError('second writer did not finish')
        with patch.object(director,'save_plan',after_commit):
            await self.page.locator('.desk-open').click()
            editor=self.page.frame_locator('#deskFrame')
            await editor.locator('[data-cue-id=c-b]').click()
            await editor.locator('#edit-title').fill('本页保留的定稿')
            await editor.locator('#plan-handoff').click()
            try:
                self.assertTrue(await asyncio.to_thread(committed.wait,5))
                existing=director.read(self.db,'A')
                rival=copy.deepcopy(existing['plan'])
                rival['cues'][1]['title']='同场另一编导的内容'
                actor=await self.page.evaluate("sessionStorage.getItem('kunyu_show_actor_v1')")
                async with self.up.put(self.base+'/api/show/meeting-session', headers=self.headers,
                        json=dict(meeting_key='A',expected_version=2,rundown_id=existing['rundown_id'],
                                  lease_id=self.lease,actor=actor,plan=rival)) as response:
                    self.assertEqual(response.status,200,await response.text())
            finally:
                resume.set()
        await expect(self.page.locator('#meetingPlanStatus')).to_contain_text('勿覆盖其他修改',timeout=12000)
        await expect(self.page.locator('#saveMeetingPlan')).to_be_disabled()
        await expect(self.page.locator('#list')).to_contain_text('本页保留的定稿')
        saved=director.read(self.db,'A')
        self.assertEqual((saved['version'],saved['plan']['cues'][1]['title']),(3,'同场另一编导的内容'))
