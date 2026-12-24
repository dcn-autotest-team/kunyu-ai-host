"""End-to-end private return through the actual director page, SQLite, HTTP and Chromium profile.
Substitutes a running host identity, not REST/SQLite/lease/cookie/browser state.
No GPU, physical auditorium or internet access is required.
"""
import asyncio
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch
from aiohttp import web
from aiohttp.test_utils import TestServer
from playwright.async_api import async_playwright, expect

from host.minutes.store import init_db, touch_meeting, close_meeting
from server import show_routes
from server.show_routes import setup_show_routes

class ReturnBrowser(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        root=Path(self.tmp.name);self.db=root/"meetings.db"
        init_db(self.db); touch_meeting("unique-run-A",db_path=self.db)
        self.brain=NS(state="discussing",_lock=threading.RLock(),_standby=False,current=0,item_started_at=1,
            minutes_engine=NS(store=NS(meeting_key="unique-run-A",db_path=self.db)))
        mod=NS(LIVE_STATES={"discussing","closing"},runner=NS(brain=self.brain,started_at=1))
        _p = patch.dict(sys.modules,{'host.runner':mod})
        _p.start()
        self.addCleanup(_p.stop)
        _p = patch.dict(os.environ,{"KUNYU_CONTROL_TOKEN":"fixture-control-only"})
        _p.start()
        self.addCleanup(_p.stop)
        _p = patch.object(show_routes,'MEETING_WATCH_SEC',3600)
        _p.start()
        self.addCleanup(_p.stop)
        self.events=[]
        self.command_bodies=[]
        @web.middleware
        async def capture(req,handler):
            if req.path.startswith('/api/show/') and req.method=='POST':
                if req.path.endswith('/command'):
                    body=await req.json()
                    self.events.append((req.path, body.get('action')))
                    self.command_bodies.append(body)
                else:
                    self.events.append((req.path, None))
            response=await handler(req)
            flag=getattr(self,'commit_then_disconnect',None)
            if flag and not getattr(self,'allow_reply',False) and req.path.endswith('/director-return') and response.status==200:
                # The real return handler committed SQLite + ShowState. Drop even Set-Cookie.
                req.transport.close()
                flag.set()
            return response
        app=web.Application(middlewares=[capture])
        self.state=setup_show_routes(app,state_path=str(root/"show.json"),audit_path=str(root/"audit"))
        app.router.add_static("/",path=str(Path(__file__).resolve().parents[1]/"web"))
        self.server=TestServer(app);await self.server.start_server();self.addAsyncCleanup(self.server.close)
        self.url=str(self.server.make_url("/console-next.html?rehearsal=1&remote=1&workspace=full&token=fixture-control-only"))
        self.pw=await async_playwright().start();self.addAsyncCleanup(self.pw.stop)
        self.home=str(root/"browser-profile"); self.ctx=None
        self.addAsyncCleanup(self.shutdown)
        await self.boot()
    async def boot(self):
        self.ctx=await self.pw.chromium.launch_persistent_context(self.home, headless=True,
             executable_path=os.environ.get('KUNYU_TEST_CHROMIUM') or None, http_credentials={'username':'fixture','password':'local'}, args=['--disable-dev-shm-usage'])
    async def shutdown(self):
        if self.ctx is not None:
            await self.ctx.close();self.ctx=None
    async def open(self):
        page=await self.ctx.new_page();await page.goto(self.url);return page

    async def test_click_consent_restart_browser_restore_after_lease_expiry_then_manual_release(self):
        page=await self.open()
        await expect(page.locator("#directorConsentAllow")).to_be_visible(timeout=5000)
        await page.locator("#directorConsentAllow").click()
        await expect(page.locator("#rbLease")).to_have_text("已接管")
        cookies=await self.ctx.cookies()
        assert any(c['name'].startswith('__Secure-kunyu_director') and c['httpOnly'] and c['secure'] for c in cookies)
        original=self.state.snapshot()
        self.assertEqual([v[1] for v in self.events if v[0].endswith('/command')],['lease_acquire'])
        other=await self.open()
        await expect(other.locator("#rbLease")).to_have_text("别人在控制")
        await other.close()
        cdp = await self.ctx.new_cdp_session(page)
        await cdp.send('Page.reload', {'ignoreCache': True})
        await expect(page.locator("#rbLease")).to_have_text("已接管")
        self.assertEqual(self.state.snapshot()['lease']['id'],original['lease']['id'])
        await self.shutdown() # actually exits the persistent Chromium process
        self.state._lease['expires_at']=self.state._now()-1 # deterministically exceeds the normal five-minute lease
        await self.boot(); reopened=await self.open()
        await expect(reopened.locator("#rbLease")).to_have_text("已接管",timeout=6500)
        returned=self.state.snapshot()
        self.assertNotEqual(returned['lease']['id'],original['lease']['id'])
        self.assertEqual(returned['lease']['actor'],original['lease']['actor'])
        for key in ('avatar','program','preview','audio','graphic','revision'):
            self.assertEqual(returned[key],original[key],key)
        self.assertEqual([v[1] for v in self.events if v[0].endswith('/command')],['lease_acquire'])
        self.assertIn(('/api/show/director-return',None),self.events)
        await reopened.locator("#rbRelease").click()
        await expect(reopened.locator("#rbLease")).not_to_have_text("已接管")
        await self.shutdown();await self.boot()
        again=await self.open();await expect(again.locator("#directorConsentAllow")).to_be_visible()
        self.assertIsNone(self.state.active_lease())

    async def test_hidden_pre_meeting_director_stops_renewing_until_visible_again(self):
        page=await self.ctx.new_page()
        await page.clock.install()
        await page.goto(self.url)
        await page.locator('#directorConsentAllow').click()
        await expect(page.locator('#rbLease')).to_have_text('已接管')
        original=self.state.active_lease()
        self.assertEqual(self.command_bodies[-1]['args'].get('ttl_sec'),30)
        await page.evaluate("""() => {
            Object.defineProperty(document, 'hidden', {configurable:true, value:true});
            document.dispatchEvent(new Event('visibilitychange'));
        }""")
        await page.clock.fast_forward(60000)
        await page.wait_for_timeout(100)
        # 会议开始前的隐藏标签页不再续约：短租约不被延长，遗留页会自然释放播控。
        self.assertEqual([a for p,a in self.events if p.endswith('/command')],['lease_acquire'])
        self.assertEqual(self.state.active_lease()['expires_at'],original['expires_at'])
        async with page.expect_response("**/api/show/command") as renewed:
            await page.evaluate("""() => {
                delete document.hidden;
                document.dispatchEvent(new Event('visibilitychange'));
            }""")
        await renewed.value
        self.assertEqual([a for p,a in self.events if p.endswith('/command')],['lease_acquire','lease_renew'])
        self.assertEqual(self.command_bodies[-1]['args'].get('ttl_sec'),30)
        await page.locator('#rbRelease').click()
        await expect(page.locator('#rbLease')).not_to_have_text('已接管')
        await page.clock.fast_forward(60000)
        self.assertIsNone(self.state.active_lease())
        self.assertEqual([a for p,a in self.events if p.endswith('/command')],['lease_acquire','lease_renew','lease_release'])

    async def test_hidden_director_renews_only_its_own_lease_during_meeting(self):
        self.state._meeting['running']=True
        page=await self.ctx.new_page()
        await page.clock.install()
        await page.goto(self.url)
        await page.locator('#directorConsentAllow').click()
        await expect(page.locator('#rbLease')).to_have_text('已接管')
        original=self.state.active_lease()
        self.assertEqual(self.command_bodies[-1]['args'].get('ttl_sec'),300)
        await page.evaluate("""() => {
            Object.defineProperty(document, 'hidden', {configurable:true, value:true});
            document.dispatchEvent(new Event('visibilitychange'));
        }""")
        await page.clock.fast_forward(60000)
        await page.wait_for_function("until => KunyuRehearsal.state.lease.expires_at > until",
                                     arg=original['expires_at'], timeout=4000)
        self.assertEqual(self.state.active_lease()['id'],original['id'])
        self.assertGreater(self.state.active_lease()['expires_at'],original['expires_at'])
        self.assertEqual([a for p,a in self.events if p.endswith('/command')],['lease_acquire','lease_renew'])
        self.assertEqual(self.command_bodies[-1]['args'].get('ttl_sec'),300)
        async with page.expect_response("**/api/show/command") as renewed:
            await page.evaluate("""() => {
                delete document.hidden;
                document.dispatchEvent(new Event('visibilitychange'));
            }""")
        await renewed.value
        await page.locator('#rbRelease').click()
        await expect(page.locator('#rbLease')).not_to_have_text('已接管')
        await page.clock.fast_forward(60000)
        self.assertIsNone(self.state.active_lease())
        self.assertEqual([a for p,a in self.events if p.endswith('/command')],['lease_acquire','lease_renew','lease_renew','lease_release'])

    async def test_meeting_start_upgrades_short_lease_before_it_can_lapse(self):
        page=await self.ctx.new_page()
        await page.clock.install()
        await page.goto(self.url)
        await page.locator('#directorConsentAllow').click()
        await expect(page.locator('#rbLease')).to_have_text('已接管')
        original=self.state.active_lease()
        self.assertEqual(self.command_bodies[-1]['args'].get('ttl_sec'),30)
        # 会议在会前 30s 短租约仍有效时开始：必须立刻升级为 300s，不能等 60s 续约间隔。
        self.state._meeting['running']=True
        await page.clock.fast_forward(3000)
        await page.wait_for_function("until => (KunyuRehearsal.state?.lease?.expires_at || 0) > until + 120000",
                                     arg=original['expires_at'], timeout=4000)
        self.assertEqual(self.state.active_lease()['id'],original['id'])
        self.assertEqual([a for p,a in self.events if p.endswith('/command')],['lease_acquire','lease_renew'])
        self.assertEqual(self.command_bodies[-1]['args'].get('ttl_sec'),300)
        # 会议持续超过 70s：原短租约的 30s 窗口早已过去，期间不得丢租约或被动重拿。
        for _ in range(7):
            await page.clock.fast_forward(10000)
            await page.wait_for_timeout(80)
        self.assertTrue(await page.evaluate("KunyuRehearsal.status().writable"))
        self.assertEqual(self.state.active_lease()['id'],original['id'])
        actions=[a for p,a in self.events if p.endswith('/command')]
        self.assertNotIn('lease_acquire',actions[1:])
        self.assertNotIn('lease_release',actions)
        self.assertTrue(all(b['args'].get('ttl_sec')==300 for b in self.command_bodies if b['action']=='lease_renew'))

    async def test_older_state_poll_does_not_undo_acknowledged_renewal(self):
        import asyncio
        page=await self.open()
        await page.locator('#directorConsentAllow').click()
        await expect(page.locator('#rbLease')).to_have_text('已接管')
        selected, release=asyncio.Event(),asyncio.Event()
        old_id=self.state.active_lease()['id']
        self.state._lease['expires_at']=self.state._now()+15000
        async def slow(route):
            result=await route.fetch()
            if not selected.is_set():
                selected.set()
                await release.wait()
            await route.fulfill(response=result)
        await page.route('**/api/show/state',slow)
        committed=None
        try:
            await page.evaluate("() => { window.heldPoll=KunyuRehearsal.refresh(); }")
            await asyncio.wait_for(selected.wait(),4)
            committed=await page.evaluate("() => KunyuRehearsal.command('lease_renew',{ttl_sec:300}).then(r=>r.state.lease.expires_at)")
        finally:
            release.set()
        await page.evaluate("() => window.heldPoll")
        self.assertEqual(await page.evaluate("() => KunyuRehearsal.state.lease.expires_at"),committed)
        self.assertEqual(self.state.active_lease()['id'],old_id)
        await expect(page.locator('#rbLease')).to_have_text('已接管')

    async def test_missing_custom_header_uses_standard_http_date(self):
        await self.ctx.add_init_script("const original=Date.now.bind(Date);Date.now=()=>original()+360000")
        page=await self.ctx.new_page()
        async def ordinary_date(route):
            original=await route.fetch()
            headers=dict(original.headers)
            headers.pop('x-kunyu-server-time-ms',None)
            assert headers.get('date')
            await route.fulfill(response=original,headers=headers)
        await page.route('**/api/show/**',ordinary_date)
        await page.goto(self.url)
        await page.locator('#directorConsentAllow').click()
        await expect(page.locator('#rbLease')).to_have_text('已接管')

    async def test_operator_wall_clock_ahead_or_behind_does_not_control_consent(self):
        # Neither a fast laptop nor a wall-clock correction should discard a healthy origin lease.
        await self.ctx.add_init_script("const realNow = Date.now.bind(Date); window.clockSkew=360000; Date.now=()=>realNow()+window.clockSkew;")
        page = await self.open()
        await page.locator('#directorConsentAllow').click()
        await expect(page.locator('#rbLease')).to_have_text('已接管')
        await page.evaluate("() => { window.clockSkew=-360000; return KunyuRehearsal.refresh() }")
        await expect(page.locator('#rbLease')).to_have_text('已接管')
        await page.locator('#rbRelease').click()
        self.assertIsNone(self.state.active_lease())
        await expect(page.locator('#rbLease')).not_to_have_text('已接管')
        self.assertEqual([v[1] for v in self.events if v[0].endswith('/command')], ['lease_acquire','lease_release'])

    async def test_closed_run_after_real_consent_never_regrants(self):
        page=await self.open(); await page.locator("#directorConsentAllow").click()
        await expect(page.locator("#rbLease")).to_have_text("已接管")
        await self.shutdown()
        self.state._lease['expires_at']=self.state._now()-1
        close_meeting("unique-run-A",db_path=self.db)
        self.brain.state="closed"
        await self.boot();again=await self.open()
        await expect(again.locator("#directorConsentAllow")).to_be_visible()
        self.assertIsNone(self.state.active_lease())
        self.assertEqual([v[1] for v in self.events if v[0].endswith('/command')],['lease_acquire'])

    async def test_other_profile_cannot_return_or_issue_cookie_for_existing_public_lease(self):
        import uuid
        page=await self.open();await page.locator("#directorConsentAllow").click()
        await expect(page.locator("#rbLease")).to_have_text("已接管")
        orig=self.state.snapshot()['lease'];base=str(self.server.make_url('')).rstrip('/')
        flag={'X-Control-Token':'fixture-control-only','X-Kunyu-Director-Return':'1'}
        other=await self.pw.request.new_context()
        self.addAsyncCleanup(other.dispose)
        # Separate authenticated profile has the same public show metadata but no private proof.
        self.assertEqual((await other.post(base+'/api/show/director-return',headers=flag)).status,403)
        self.assertEqual((await self.ctx.request.post(base+'/api/show/director-return',
                            headers={'X-Kunyu-Director-Return':'1'})).status,401)
        self.assertEqual((await self.ctx.request.post(base+'/api/show/director-return',
                            headers={**flag,'Sec-Fetch-Site':'cross-site'})).status,403)
        def cmd(act, lease, args):
            return {'command_id':uuid.uuid4().hex,'actor':'other-operator','action':act,'args':args,'lease_id':lease}
        renew=await other.post(base+'/api/show/command',headers=flag,data=cmd('lease_acquire',orig['id'],{}))
        self.assertEqual(renew.status,200)
        self.assertNotIn('set-cookie',renew.headers)
        self.assertEqual((await other.post(base+'/api/show/director-return',headers=flag)).status,403)
        # Legitimate confirmed manual takeover invalidates the first browser, including after expiry.
        swap=await other.post(base+'/api/show/command',headers=flag,data=cmd('lease_takeover','',{'expected_lease_id':orig['id']}))
        self.assertEqual(swap.status,200)
        self.assertIn('set-cookie',swap.headers)
        before=self.state.snapshot()['lease']
        self.assertEqual((await self.ctx.request.post(base+'/api/show/director-return',headers=flag)).status,403)
        self.state._lease['expires_at']=self.state._now()-1
        self.assertEqual((await self.ctx.request.post(base+'/api/show/director-return',headers=flag)).status,403)
        self.assertEqual(self.state.snapshot()['lease']['id'],before['id'])

    async def test_prefix_relay_cookie_and_real_browser_restart(self):
        import asyncio
        from deploy.relay.kunyu_path_proxy import Handler, ProxyConfig, ThreadingHTTPServer, _drop_upstream_connection
        addr=('127.0.0.1',self.server.port)
        class Relay(Handler):
            config=ProxyConfig('/kunyu',addr,('127.0.0.1',1),'fixture','local','http')
            def log_message(self,*args): pass
            def finish(self):
                try: super().finish()
                finally: _drop_upstream_connection('http',*addr)
        relay=ThreadingHTTPServer(('127.0.0.1',0),Relay)
        relay.daemon_threads=True
        threading.Thread(target=relay.serve_forever,daemon=True).start()
        self.addCleanup(relay.server_close)
        self.addAsyncCleanup(asyncio.to_thread,relay.shutdown)
        self.url=f'http://127.0.0.1:{relay.server_port}/kunyu/console-next.html?rehearsal=1&remote=1&workspace=full&token=fixture-control-only'
        page=await self.open()
        await page.locator('#directorConsentAllow').click()
        await expect(page.locator('#rbLease')).to_have_text('已接管')
        proof=next((c for c in await self.ctx.cookies() if c['name']=='__Secure-kunyu_director_return'),{})
        self.assertEqual(proof.get('path'),'/kunyu/api/show')
        self.assertTrue(proof.get('httpOnly') and proof.get('secure'))
        cookie_names={c['name'] for c in await self.ctx.cookies([self.url.replace('/kunyu/console-next.html','/outside')])}
        self.assertNotIn('__Secure-kunyu_director_return',cookie_names)
        first=self.state.snapshot()['lease'];await self.shutdown()
        self.state._lease['expires_at']=0
        await self.boot(); page=await self.open()
        await expect(page.locator('#rbLease')).to_have_text('已接管',timeout=7500)
        self.assertNotEqual(first['id'],self.state.snapshot()['lease']['id'])
        self.assertEqual(first['actor'],self.state.snapshot()['lease']['actor'])
        self.assertIn(('/api/show/director-return',None),self.events)

    async def test_lost_whole_resume_response_recovers_without_a_second_consent(self):
        import asyncio
        import sqlite3
        from contextlib import closing
        page=await self.open()
        await page.locator("#directorConsentAllow").click()
        await expect(page.locator("#rbLease")).to_have_text("已接管")
        orig=self.state.snapshot()
        cookie=next(c['value'] for c in await self.ctx.cookies() if c['name']=='__Secure-kunyu_director_return')
        with closing(sqlite3.connect(self.db)) as conn:
            digest=conn.execute("select proof_digest from director_return_grants").fetchone()[0]
        await self.shutdown()
        self.state._lease['expires_at']=self.state._now()-1
        self.commit_then_disconnect = asyncio.Event()
        await self.boot()
        await self.ctx.add_init_script("""window.__returnPrompts=0;new MutationObserver(rs=>{
            for(const r of rs) if(r.target.id==='directorConsent' && r.attributeName==='open' && r.oldValue===null)
                window.__returnPrompts++;
        }).observe(document,{subtree:true,attributes:true,attributeOldValue:true,attributeFilter:['open']})""")
        page=await self.open()
        await asyncio.wait_for(self.commit_then_disconnect.wait(),timeout=5)
        # Some Chromium builds retry a broken pooled socket inside one fetch.
        # Do not unblock until the JS fetch actually failed and its previous snapshot settled.
        # 编导台带 CSP（无 unsafe-eval）：字符串谓词一旦需要轮询就会走 eval 被拦，用函数形式。
        await page.wait_for_function("() => window.KunyuRehearsal?.state && !KunyuRehearsal.status().writable",timeout=7000)
        dropped=sum(path.endswith('/director-return') for path,_ in self.events)
        self.allow_reply=True
        first_resume=self.state.snapshot()['lease']['id']
        self.assertNotEqual(orig['lease']['id'], first_resume)
        initial=next(c['value'] for c in await self.ctx.cookies() if c['name']=='__Secure-kunyu_director_return')
        self.assertTrue(initial==cookie, "original proof remains available; never log its value")
        # The first return request committed on server; *no* HTTP headers/body reached browser.
        # Observe the actual UI through regular polls, without pressing any buttons.
        await expect(page.locator('#rbLease')).to_have_text("已接管",timeout=14000)
        self.assertEqual(await page.evaluate('window.__returnPrompts'),0)
        self.assertEqual(self.state.snapshot()['lease']['id'],first_resume)
        self.assertEqual(self.state.snapshot()['lease']['actor'],orig['lease']['actor'])
        self.assertEqual(sum(path.endswith('/director-return') for path,_ in self.events),dropped+1)
        self.assertEqual([action for _,action in self.events if action],['lease_acquire'])
        with closing(sqlite3.connect(self.db)) as conn:
            new_digest=conn.execute("select proof_digest from director_return_grants").fetchone()[0]
        self.assertTrue(digest==new_digest,"no second proof granted")
        for key in ('revision','program','preview','avatar','audio','graphic'):
            self.assertEqual(self.state.snapshot()[key],orig[key],key)

    async def test_same_actor_label_after_manual_takeover_is_not_authority(self):
        import uuid
        page=await self.open();await page.locator("#directorConsentAllow").click()
        await expect(page.locator("#rbLease")).to_have_text("已接管")
        prior=self.state.snapshot()['lease'];base=str(self.server.make_url('')).rstrip('/')
        await self.shutdown()
        other=await self.pw.request.new_context()
        self.addAsyncCleanup(other.dispose)
        flag={'X-Control-Token':'fixture-control-only','X-Kunyu-Director-Return':'1'}
        resp=await other.post(base+'/api/show/command',headers=flag,data={
              'command_id':uuid.uuid4().hex,'actor':prior['actor'],'action':'lease_takeover',
              'args':{'expected_lease_id':prior['id']},'lease_id':''})
        self.assertEqual(resp.status,200); self.assertIn('set-cookie',resp.headers)
        other_id=self.state.snapshot()['lease']['id']; self.assertNotEqual(other_id,prior['id'])
        await self.boot();page=await self.open()
        await expect(page.locator('#rbLease')).to_have_text("别人在控制")
        self.assertFalse(await page.evaluate("KunyuRehearsal.status().writable"))
        self.assertEqual(self.state.snapshot()['lease']['id'],other_id)
        self.assertEqual([act for _,act in self.events if act],['lease_acquire','lease_takeover'])

    async def test_meeting_reload_continues_same_lease_with_private_proof_and_requires_it(self):
        self.state._meeting['running']=True
        page=await self.open()
        await page.locator("#directorConsentAllow").click()
        await expect(page.locator("#rbLease")).to_have_text("已接管")
        original=self.state.snapshot()['lease']
        async with page.expect_response("**/api/show/director-return") as first:
            await page.reload()
        self.assertEqual((await first.value).status,200)
        await expect(page.locator("#rbLease")).to_have_text("已接管")
        self.assertEqual(self.state.snapshot()['lease']['id'],original['id'])
        self.assertEqual([v[1] for v in self.events if v[0].endswith('/command')],['lease_acquire'])
        # Removing the private HttpOnly proof must not mint local authority from the hint.
        await self.ctx.clear_cookies()
        async with page.expect_response("**/api/show/director-return") as denied:
            await page.reload()
        self.assertEqual((await denied.value).status,403)
        self.assertFalse(await page.evaluate("KunyuRehearsal.status().writable"))
        self.assertEqual(self.state.snapshot()['lease']['id'],original['id'])
        self.assertEqual([v[1] for v in self.events if v[0].endswith('/command')],['lease_acquire'])

    async def test_pre_meeting_pagehide_releases_after_clearing_local_state(self):
        page=await self.open()
        await page.locator("#directorConsentAllow").click()
        await expect(page.locator("#rbLease")).to_have_text("已接管")
        self.assertFalse(self.state.snapshot()['meeting']['running'])
        await page.evaluate("localStorage.removeItem('kunyu_director_return_hint_v1:/console-next.html')")
        await page.evaluate("window.dispatchEvent(new PageTransitionEvent('pagehide',{persisted:false}))")
        stored=await page.evaluate("""() => ({
            lease: sessionStorage.getItem('kunyu_console_tab_control_v2'),
            hint: localStorage.getItem('kunyu_director_return_hint_v1:/console-next.html'),
        })""")
        self.assertEqual(stored,{'lease':'','hint':None})
        for _ in range(80):
            if self.state.active_lease() is None: break
            await asyncio.sleep(0.05)
        self.assertIsNone(self.state.active_lease())
        self.assertEqual([a for p,a in self.events if p.endswith('/command')],
                         ['lease_acquire','lease_release'])

    async def test_pagehide_while_waiting_for_tab_lock_does_not_create_orphan_lease(self):
        page=await self.ctx.new_page()
        await page.add_init_script("""(() => {
            if (!navigator.locks) return;
            const realRequest=navigator.locks.request.bind(navigator.locks);
            window.__lockRequests=[];
            navigator.locks.request=function(name,opts,callback){
                const record={name,started:false};
                window.__lockRequests.push(record);
                return new Promise((resolve,reject)=>{
                    record.start=()=>{
                        record.started=true;
                        realRequest(name,opts,lock=>callback(lock)).then(resolve,reject);
                    };
                });
            };
        })();""")
        await page.goto(self.url)
        await expect(page.locator("#directorConsentAllow")).to_be_visible(timeout=5000)
        await page.locator("#directorConsentAllow").click()
        await page.wait_for_function("window.__lockRequests && window.__lockRequests.length === 1")
        await page.evaluate("window.dispatchEvent(new PageTransitionEvent('pagehide',{persisted:false}))")
        await page.evaluate("window.__lockRequests[0].start()")
        await page.wait_for_timeout(300)
        self.assertIsNone(self.state.active_lease())
        self.assertEqual([(p,a) for p,a in self.events if p.endswith('/command')],[])
