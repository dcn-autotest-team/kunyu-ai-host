"""Formal director entry: real browser / ShowState and a protocol stage, no production I/O."""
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
        await self.page.goto(self.base + '/console-next.html?rehearsal=1&remote=1')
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
        await self.page.goto(self.base + '/console-next.html?rehearsal=1&remote=1')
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

    async def test_offline_consent_has_no_delayed_start(self):
        await self.authorize('授权接管')
        self.assertTrue(await self.page.locator('#rbStageOpen').is_visible())
        await self.start_stage(conn='idle')
        await self.page.evaluate('KunyuRehearsal.refresh()')
        self.assertEqual(self.commands,[])
        self.assertEqual(await self.page.locator('dialog[open]').count(),0)

    async def test_consent_closes_when_control_is_taken_elsewhere(self):
        await self.start_stage(conn='idle')
        await self.page.goto(self.base+'/console-next.html?rehearsal=1&remote=1')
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
        await self.page.goto(self.base+'/console-next.html?rehearsal=1&remote=1')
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
        await self.start_stage(conn='idle')
        before=await self.state()
        await self.enter()
        self.assertEqual((await self.page.locator('#list h2').inner_text()).splitlines()[0], '会议议程')
        self.assertEqual(self.commands, [])
        await self.page.locator('#rbConnect').click()
        await self.wait_state(lambda s:s['avatar']['desired']=='connected','explicit avatar start')
        await self.page.evaluate('KunyuRehearsal.refresh()')
        self.assertEqual(await self.page.locator('#rbConnect:visible').count(),0)
        after=await self.state()
        for key in ('program','preview','graphic','audio','captions'):
            self.assertEqual(after[key],before[key],key)
        self.assertEqual([c['action'] for c in self.commands],['avatar_start'])
        self.assertEqual((await self.page.locator('#list h2').inner_text()).splitlines()[0], '会议议程')
        self.assertEqual(self.errors, [])

    async def test_offline_stage_has_one_setup_link_no_delayed_start(self):
        await self.enter()
        link=self.page.locator('#rbStageOpen')
        self.assertTrue(await link.is_visible())
        self.assertEqual(await link.get_attribute('href'), './index.html')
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
        await self.page.goto(self.base+'/console-next.html?rehearsal=1&remote=1')
        await self.wait_text('#rbLease','别人在控制')
        await self.page.evaluate('KunyuRehearsal.refresh()')
        self.assertEqual(await self.page.locator('dialog[open]').count(),0)
        self.assertFalse(await self.page.locator('#rbConnect').is_visible())
        self.assertEqual((await self.state())['lease']['id'],lease['id'])
        self.assertEqual(self.commands,[])

    async def test_panic_remains_muted_and_cannot_prepare_from_source_panel(self):
        await self.start_stage(conn='idle')
        await self.enter()
        await self.page.evaluate("KunyuRehearsal.command('panic',{})")
        await self.page.evaluate('KunyuRehearsal.refresh()')
        self.assertFalse(await self.page.locator('#rbConnect').is_visible())
        await self.page.locator('[data-tab=sources]').click()
        self.assertTrue(await self.page.locator('.avatar-link button').is_disabled())
        self.assertTrue((await self.state())['audio']['muted'])
        self.assertFalse(any(c['action']=='avatar_start' for c in self.commands))

    async def test_reenter_after_stop_never_restarts(self):
        await self.start_stage(conn='idle')
        await self.enter()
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

if __name__=='__main__':
    unittest.main()
