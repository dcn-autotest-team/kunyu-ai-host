"""Formal director entry: real browser / ShowState and a protocol stage, no production I/O."""
import unittest
from tests import test_console_rehearsal as _fixture


class QuietDirector(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = _fixture.RehearsalAgainstRealState.asyncSetUp
    _stop_stage = _fixture.RehearsalAgainstRealState._stop_stage
    wait_text = _fixture.RehearsalAgainstRealState.wait_text
    state = _fixture.RehearsalAgainstRealState.state
    wait_state = _fixture.RehearsalAgainstRealState.wait_state

    async def start_stage(self, *args, **kwargs):
        await _fixture.RehearsalAgainstRealState.start_stage(self, *args, **kwargs)
        self.addAsyncCleanup(self.stage_ws.close)

    async def enter(self):
        await self.page.goto(self.base + '/console-next.html?rehearsal=1&remote=1')
        await self.wait_text('#rbLease', '未接管')
        self.assertEqual(await self.page.locator('dialog[open]').count(), 0, '新开编导页不应弹窗')
        await self.page.locator('#rbAcquire').click()
        await self.wait_text('#rbLease', '已接管')
        self.assertEqual(await self.page.locator('dialog[open]').count(), 0, '接管后不应再弹窗')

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
