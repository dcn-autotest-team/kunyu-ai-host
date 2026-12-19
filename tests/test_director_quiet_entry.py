"""Formal director entry: real browser / ShowState and a protocol stage, no production I/O."""
import asyncio
import unittest
from tests import test_console_rehearsal as _fixture


class QuietDirector(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = _fixture.RehearsalAgainstRealState.asyncSetUp
    _stop_stage = _fixture.RehearsalAgainstRealState._stop_stage
    wait_text = _fixture.RehearsalAgainstRealState.wait_text
    async def state(self):
        reply = await self.page.request.get(self.base + '/api/show/state')
        return (await reply.json())['data']

    wait_state = _fixture.RehearsalAgainstRealState.wait_state

    async def start_stage(self, *args, **kwargs):
        await _fixture.RehearsalAgainstRealState.start_stage(self, *args, **kwargs)
        self.addAsyncCleanup(self.stage_ws.close)

    async def enter(self):
        await self.page.goto(self.base + '/console-next.html?rehearsal=1&remote=1&workspace=full')
        await self.wait_text('#rbLease', '未接管')
        await self.page.locator('#directorConsent').wait_for(state='visible')
        self.assertIsNone((await self.state())['lease'], '提出授权请求不能自动接管')
        await self.page.locator('#directorConsentSkip').click()
        await self.page.evaluate('KunyuRehearsal.refresh()')
        self.assertEqual(await self.page.locator('dialog[open]').count(),0, '选择仅查看后不重复打扰')
        await self.page.locator('#rbAcquire').click()
        await self.wait_text('#rbLease', '已接管')
        self.assertEqual(await self.page.locator('dialog[open]').count(), 0, '接管后不应再弹窗')

    async def authorize(self, label):
        await self.page.goto(self.base + '/console-next.html?rehearsal=1&remote=1&workspace=full')
        await self.page.locator('#directorConsent').wait_for(state='visible',timeout=3000)
        self.assertEqual(await self.page.locator('#directorConsentAllow').inner_text(), label)
        self.assertIsNone((await self.state())['lease'])
        self.assertEqual(self.commands,[])
        await self.page.locator('#directorConsentAllow').click()
        await self.wait_text('#rbLease','已接管')
        self.assertEqual(await self.page.locator('dialog[open]').count(),0)

    async def test_first_consent_prepares_once_preserves_programme_on_reload(self):
        await self.start_stage(conn='idle')
        before=await self.state()
        await self.authorize('授权并连接')
        await self.wait_state(lambda s:s['avatar']['desired']=='connected','consent prepares stage')
        await self.page.reload()
        await self.wait_text('#rbLease','已接管')
        await self.page.evaluate('KunyuRehearsal.refresh()')
        self.assertEqual(await self.page.locator('dialog[open]').count(),0)
        self.assertEqual([c['action'] for c in self.commands],['avatar_start'])
        after=await self.state()
        for key in ('program','preview','graphic','audio','captions'):
            self.assertEqual(after[key],before[key],key)
        self.assertEqual(self.errors,[])

    async def test_consent_never_reconnects_healthy_stage(self):
        await self.start_stage()
        before=await self.state()
        await self.authorize('授权接管')
        await self.page.evaluate('KunyuRehearsal.refresh()')
        after=await self.state()
        for key in ('avatar','program','preview','graphic','audio','captions'):
            self.assertEqual(after[key],before[key],key)
        self.assertEqual(self.commands,[])

    async def _open_first_stage(self, interrupt=None):
        # Real console and index handshake; only the avatar renderer is stubbed.
        actions = []
        ready = asyncio.Event()
        release = asyncio.Event()

        async def wait_for_click(route):
            ready.set()
            await release.wait()
            await route.continue_()

        await self.context.add_init_script("window.KUNYU_ICE_SERVERS=[]")
        await self.context.route('**/offer', lambda r: r.fulfill(status=503, json={'message':'fixture'}))
        await self.context.route('**/assets/js/show-agent.js*', wait_for_click)
        self.context.on('request', lambda q: actions.append(q.post_data_json['action'])
                        if q.method == 'POST' and q.url.endswith('/api/show/command') else None)
        await self.authorize('授权接管')
        before = await self.state()
        async with self.context.expect_page() as opened:
            await self.page.locator('#rbStageOpen').click()
        stage = await opened.value
        try:
            await asyncio.wait_for(ready.wait(), 5)
            if interrupt == 'lease_takeover':
                reply = await self.page.request.post(self.base + '/api/show/command', data={
                    'actor':'other', 'action':interrupt, 'command_id':'new-director',
                    'args':{'expected_lease_id':before['lease']['id']}})
                self.assertEqual(reply.status, 200)
            elif interrupt:
                await self.page.evaluate("action=>KunyuRehearsal.command(action,{})", interrupt)
        finally:
            release.set()
        await stage.wait_for_load_state()
        await self.wait_state(lambda s:s['stage']['online'] and s['stage']['applied_revision']==s['revision'],
                              'new index stage')
        if not interrupt:
            await self.wait_state(lambda s:s['avatar']['desired']=='connected','explicit open prepares')
        else:
            await self.page.evaluate('KunyuRehearsal.freshState()')
            await asyncio.sleep(.75)  # allow the first two deferred checks to observe the changed intent
        after = await self.state()
        self.assertEqual(actions.count('avatar_start'), 0 if interrupt else 1)
        self.assertNotIn('avatar_reconnect', actions)
        self.assertEqual(actions.count('lease_acquire'), 1)
        self.assertEqual(len(self.context.pages), 2)
        if interrupt == 'lease_takeover':
            self.assertNotEqual(before['lease']['id'], after['lease']['id'])
        else:
            self.assertEqual(before['lease']['id'], after['lease']['id'])
        if interrupt == 'panic':
            self.assertTrue(after['audio']['muted'])
        else:
            for key in ('program','preview','graphic','audio','captions'):
                self.assertEqual(before[key], after[key], key)
        if interrupt:
            self.assertEqual(after['avatar']['desired'], 'disconnected')
        self.assertEqual(self.errors, [])

    async def test_authorized_open_prepares_new_stage_once(self):
        await self._open_first_stage()

    async def test_authorized_open_respects_stop_while_loading(self):
        await self._open_first_stage('avatar_stop')

    async def test_authorized_open_respects_panic_while_loading(self):
        await self._open_first_stage('panic')

    async def test_authorized_open_respects_other_director_while_loading(self):
        await self._open_first_stage('lease_takeover')

    async def test_remote_screen_waits_for_visible_receipt_then_connects_once(self):
        await self.authorize('授权接管')
        self.assertTrue(await self.page.locator('#rbStageOpen').is_visible())
        screen = await self.browser.new_page(viewport={"width":360,"height":680})
        self.addAsyncCleanup(screen.close)
        offered = asyncio.Event()
        release = asyncio.Event()
        async def hold(route):
            offered.set()
            await release.wait()
            await route.fulfill(status=503,json={"message":"fixture"})
        await screen.route('**/offer',hold)
        await screen.add_init_script("window.KUNYU_ICE_SERVERS=[]")
        actions=[]
        self.page.on('request', lambda q: actions.append(q.post_data_json['action'])
                     if q.method=='POST' and q.url.endswith('/api/show/command') else None)
        try:
            await screen.goto(self.base+'/index.html')
            await asyncio.wait_for(offered.wait(),8)
            await self.page.evaluate('KunyuRehearsal.refresh()')
            self.assertEqual(actions,['avatar_start'])
            self.assertTrue(await screen.locator('#videoEmpty').is_visible())
            for selector in ('#videoStatus','.player-actions','#btnStop'):
                self.assertFalse(await screen.locator(selector).is_visible(),selector)
        finally:
            release.set()

    async def test_offline_consent_has_no_delayed_start(self):
        await self.authorize('授权接管')
        self.assertTrue(await self.page.locator('#rbStageOpen').is_visible())
        await self.start_stage(conn='idle')
        await self.page.evaluate('KunyuRehearsal.refresh()')
        self.assertEqual(self.commands,[])
        self.assertEqual(await self.page.locator('dialog[open]').count(),0)

    async def test_consent_closes_when_control_is_taken_elsewhere(self):
        await self.start_stage(conn='idle')
        await self.page.goto(self.base+'/console-next.html?rehearsal=1&remote=1&workspace=full')
        await self.page.locator('#directorConsent').wait_for(state='visible',timeout=3000)
        response=await self.http.post(self.base+'/api/show/command',json={'action':'lease_acquire','actor':'other','command_id':'race-owner','args':{}})
        self.assertEqual(response.status,200)
        lease=(await self.state())['lease']['id']
        await self.page.evaluate('KunyuRehearsal.refresh()')
        self.assertEqual(await self.page.locator('dialog[open]').count(),0)
        self.assertEqual((await self.state())['lease']['id'],lease)
        self.assertEqual(self.commands,[])

    async def test_waits_for_restore_decision_not_for_stale_local_id(self):
        # Simulate only the continuity adapter states: pending validation, then
        # settled/read-only with a stale local hint. The ShowState lease is real.
        async def install_adapter(route):
            reply = await route.fetch()
            client = await reply.text()
            await route.fulfill(response=reply,body=client+"""
;(() => {
 const real=KunyuRehearsal.status;window.restorePending=true;
 KunyuRehearsal.status=()=>({...real(),continuityPending:window.restorePending,leaseId:'stale-client-hint'});
})();
""")
        await self.page.route('**/assets/js/console-rehearsal.js*',install_adapter)
        await self.page.goto(self.base+'/console-next.html?rehearsal=1&remote=1&workspace=full')
        await self.wait_text('#rbLease','未接管')
        self.assertEqual(await self.page.locator('dialog[open]').count(),0)
        await self.page.evaluate('window.restorePending=false; KunyuRehearsal.refresh()')
        await self.page.locator('#directorConsent').wait_for(state='visible',timeout=3000)
        await self.page.keyboard.press('Escape')
        await self.page.evaluate('KunyuRehearsal.refresh()')
        self.assertEqual(await self.page.locator('dialog[open]').count(),0)
        self.assertIsNone((await self.state())['lease'])

    async def test_preview_and_local_rehearsal_never_offer_director_consent(self):
        for suffix in ('','?rehearsal=1','?remote=1'):
            await self.page.goto(self.base+'/console-next.html'+suffix)
            if suffix=='?rehearsal=1':
                await self.wait_text('#rbLease','未接管')
            self.assertEqual(await self.page.locator('dialog[open]').count(),0)
            self.assertIsNone((await self.state())['lease'])

    async def stage_after_consent(self):
        # A stage arriving independently after takeover must still require explicit preparation.
        await self.enter()
        await self.start_stage(conn='idle')
        await self.page.evaluate('KunyuRehearsal.freshState()')
        self.assertEqual(self.commands, [])

    async def test_existing_session_reused_without_commands(self):
        await self.start_stage()
        before=await self.state()
        await self.enter()
        after=await self.state()
        self.assertEqual(after['avatar']['sessionid'], 'sid-rehearsal')
        self.assertEqual(await self.page.locator('#rbConnect:visible').count(), 0)
        for key in ('program','preview','graphic','audio','captions','avatar'):
            self.assertEqual(after[key],before[key],key)
        self.assertEqual(self.commands, [])
        self.assertEqual(self.errors, [])

    async def test_explicit_start_stays_in_agenda_and_does_not_take_or_speak(self):
        await self.stage_after_consent()
        before=await self.state()
        self.assertEqual((await self.page.locator('#list h2').inner_text()).splitlines()[0], '会议议程')
        self.assertEqual(self.commands, [])
        await self.page.locator('#rbConnect').click()
        await self.wait_state(lambda s:s['avatar']['desired']=='connected','explicit avatar start')
        await self.page.evaluate('KunyuRehearsal.refresh()')
        self.assertEqual(await self.page.locator('#rbConnect:visible').count(),0)
        # 连接意图已记录、舞台还没出画：首次连接按钮让位给显式「重连画面」，且不自动重连。
        self.assertEqual(await self.page.locator('#rbReconnect:visible').count(),1)
        self.assertEqual(await self.page.locator('#rbReconnect').inner_text(),'重连画面')
        after=await self.state()
        for key in ('program','preview','graphic','audio','captions'):
            self.assertEqual(after[key],before[key],key)
        self.assertEqual([c['action'] for c in self.commands],['avatar_start'])
        self.assertEqual((await self.page.locator('#list h2').inner_text()).splitlines()[0], '会议议程')
        self.assertEqual(self.errors, [])

    async def test_reconnect_is_manual_and_keeps_start_state_intact(self):
        await self.stage_after_consent()
        await self.page.locator('#rbConnect').click()
        await self.wait_state(lambda s:s['avatar']['desired']=='connected','start')
        await self.page.evaluate('KunyuRehearsal.refresh()')
        reconnect=self.page.locator('#rbReconnect')
        self.assertTrue(await reconnect.is_visible())
        # 不点击就不发第二条命令，也不会自己把画面重连起来。
        await self.page.wait_for_timeout(200)
        self.assertEqual([c['action'] for c in self.commands],['avatar_start'])
        before=await self.state()
        await reconnect.click()
        for _ in range(100):
            if any(c['action']=='avatar_reconnect' for c in self.commands):
                break
            await asyncio.sleep(0.05)
        self.assertEqual([c['action'] for c in self.commands],['avatar_start','avatar_reconnect'])
        after=await self.state()
        for key in ('program','preview','graphic','audio','captions'):
            self.assertEqual(after[key],before[key],key)
        self.assertEqual(after['avatar']['desired'],'connected')
        self.assertEqual(self.errors, [])

    async def test_background_stage_offers_focus_instead_of_reconnect(self):
        await self.stage_after_consent()
        await self.page.locator('#rbConnect').click()
        await self.wait_state(lambda s:s['avatar']['desired']=='connected','start')
        await self.stage_ws.send_json({'type':'status','data':{'viewport':{'visible':False,'width':1280}}})
        await self.wait_state(lambda s:(s.get('stage') or {}).get('viewport',{}).get('visible') is False,'viewport hidden')
        await self.page.evaluate('KunyuRehearsal.refresh()')
        # 舞台在线但不可呈现：保留「打开/聚焦舞台页」，不出现「重连画面」，也不发命令。
        self.assertTrue(await self.page.locator('#rbStageOpen').is_visible())
        self.assertEqual(await self.page.locator('#rbStageOpen').inner_text(),'打开大屏')
        self.assertFalse(await self.page.locator('#rbReconnect').is_visible())
        await self.page.locator('[data-source=avatar]').click()
        self.assertIn('后台',await self.page.locator('#stageHidden').get_attribute('title'))
        self.assertEqual(await self.page.locator('.avatar-link small').inner_text(),'大屏待确认')
        self.assertNotIn('画面已连接',await self.page.locator('.avatar-link small').inner_text())
        self.assertEqual([c['action'] for c in self.commands],['avatar_start'])
        self.assertEqual(self.errors, [])

    async def test_offline_stage_has_one_setup_link_no_delayed_start(self):
        await self.enter()
        link=self.page.locator('#rbStageOpen')
        self.assertTrue(await link.is_visible())
        self.assertEqual(await link.get_attribute('href'), './index.html?show_control=1')
        self.assertEqual(await self.page.locator('#rbConnect:visible').count(),0)
        await self.start_stage(conn='idle')
        await self.page.evaluate('KunyuRehearsal.refresh()')
        self.assertFalse(await link.is_visible())
        self.assertEqual((await self.state())['avatar']['desired'],'disconnected')
        self.assertEqual(self.commands, [])

    async def test_observer_does_not_steal_another_lease(self):
        await self.start_stage()
        await self.http.post(self.base+'/api/show/command',json={'action':'lease_acquire','actor':'other','command_id':'other','args':{}})
        lease=(await self.state())['lease']
        await self.page.goto(self.base+'/console-next.html?rehearsal=1&remote=1&workspace=full')
        await self.wait_text('#rbLease','别人在控制')
        await self.page.evaluate('KunyuRehearsal.refresh()')
        self.assertEqual(await self.page.locator('dialog[open]').count(),0)
        self.assertFalse(await self.page.locator('#rbConnect').is_visible())
        self.assertEqual((await self.state())['lease']['id'],lease['id'])
        self.assertEqual(self.commands,[])

    async def test_panic_remains_muted_and_cannot_prepare_from_source_panel(self):
        await self.stage_after_consent()
        await self.page.evaluate("KunyuRehearsal.command('panic',{})")
        await self.page.evaluate('KunyuRehearsal.refresh()')
        self.assertFalse(await self.page.locator('#rbConnect').is_visible())
        await self.page.locator('[data-source=avatar]').click()
        self.assertTrue(await self.page.locator('.avatar-link button').is_disabled())
        self.assertTrue((await self.state())['audio']['muted'])
        self.assertFalse(any(c['action']=='avatar_start' for c in self.commands))

    async def test_reenter_after_stop_never_restarts(self):
        await self.stage_after_consent()
        await self.page.locator('#rbConnect').click()
        await self.wait_state(lambda s:s['avatar']['desired']=='connected','start')
        await self.page.evaluate("KunyuRehearsal.command('avatar_stop',{})")
        stopped=await self.state()
        await self.page.reload()
        await self.wait_text('#rbLease','已接管')
        await self.page.evaluate('KunyuRehearsal.refresh()')
        self.assertEqual(await self.page.locator('dialog[open]').count(),0)
        self.assertEqual((await self.state())['avatar']['desired'],'disconnected')
        self.assertEqual([c['action'] for c in self.commands],['avatar_start','avatar_stop'])
        for key in ('program','graphic','audio','captions'):
            self.assertEqual((await self.state())[key],stopped[key],key)
        self.assertEqual(self.errors, [])

    async def test_index_show_agent_load_failure_retries_then_marks_legacy(self):
        attempts=[]
        async def fail(route):
            attempts.append(route.request.url)
            await route.abort()
        await self.context.route('**/assets/js/show-agent.js*', fail)
        await self.page.goto(self.base+'/index.html?show_control=1')
        for _ in range(60):
            mark=await self.page.evaluate('window.__kunyuShowAgentLoad||null')
            if mark and mark.get('state')=='legacy': break
            await asyncio.sleep(.2)
        else: self.fail('show-agent did not reach the legacy mark')
        self.assertEqual(mark['reason'],'show_agent_load_failed')
        self.assertEqual(len(attempts),2)
        self.assertIn('load_retry=1',attempts[1])
        self.assertFalse(await self.page.evaluate('!!window.ShowAgent'))
        self.assertTrue(await self.page.evaluate('!!window.StageControl'))

    async def test_index_show_agent_load_is_marked_loaded(self):
        await self.page.goto(self.base+'/index.html?show_control=1')
        for _ in range(60):
            mark=await self.page.evaluate('window.__kunyuShowAgentLoad||null')
            if mark and mark.get('state') in ('loaded','executed'): break
            await asyncio.sleep(.2)
        else: self.fail('show-agent load state never settled')
        self.assertEqual(mark['state'],'loaded')

if __name__=='__main__':
    unittest.main()
