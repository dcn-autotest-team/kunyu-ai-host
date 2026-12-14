"""Primary-only presenter receipts, concurrency and real meeting boundaries."""
import asyncio
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from server.show_state import ShowState


class Lane:
    def __init__(self):
        self.stage_ws=object();self.begin=asyncio.Event();self.release=asyncio.Event()
        self.bad=None;self.snapshots=[];self.fail_push_after_ack=False;self.ack_sent=False
    def online(self): return True
    async def push_state(self,s):
        self.snapshots.append(s)
        return not(self.ack_sent and self.fail_push_after_ack)
    async def send_command(self,action,args,revision):
        self.begin.set();await self.release.wait()
        self.ack_sent=True
        return dict(stage_online=True,delivered=True,acked=self.bad!='timeout',error='timeout' if self.bad=='timeout' else None,
            result=dict(applied=True,presenter=self.bad or args['presenter']))
class Transaction(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.path=str(Path(self.tmp.name)/'state.json')
        self.now=100000
        self.s=ShowState(state_path=self.path,audit_path='',clock=lambda:self.now)
        self.s._display['presenter']='native'
        self.n=0;self.lease='';self.lease=(await self.cmd('lease_acquire',{}))['lease_id']
    async def cmd(self,action,args,lane=None):
        self.n+=1
        return await self.s.execute(dict(action=action,args=args,actor='a',command_id=str(self.n),lease_id=self.lease,
            expected_revision=self.s.snapshot()['revision']),deliver=lane)
    async def pick(self,lane=None,name='a924-glide-b'):
        if lane is None:lane=Lane();lane.release.set()
        return await self.cmd('presenter_set',dict(presenter=name,confirm=True),lane)
    @staticmethod
    def presenter(s):return s['display'].get('presenter','native')
    def assert_restored(self,expected='native'):
        self.assertEqual(self.presenter(self.s.snapshot()),expected)
        self.assertEqual(self.presenter(ShowState(state_path=self.path,audit_path='').snapshot()),'a924-glide-b')
    async def test_pending_never_public_or_durable_and_wrong_ack(self):
        d=Lane();task=asyncio.create_task(self.pick(d));await d.begin.wait()
        try:
            self.assert_restored()
            self.assertNotIn('presenter',json.loads(Path(self.path).read_text())['display'])
            self.assertTrue(all(self.presenter(s)=='native' for s in d.snapshots))
        finally:d.bad='native';d.release.set();r=await task
        self.assertTrue(r['degraded']);self.assertFalse(r['ack']['acked']);self.assert_restored()
    async def test_failed_return_to_native_preserves_confirmed_wings_in_live_process_but_not_after_restart(self):
        self.assertFalse((await self.pick())['degraded'])
        for error in ('timeout','a924-glide-b'):
            d=Lane();d.bad=error;d.release.set();r=await self.pick(d,'native')
            self.assertTrue(r['degraded']);self.assert_restored('a924-glide-b')
    async def test_authority_lost_and_lease_expiry_with_same_revision_and_primary_replaced(self):
        for how in ('release','expiry','new_primary'):
            d=Lane();task=asyncio.create_task(self.pick(d));await d.begin.wait()
            if how=='release':await self.cmd('lease_release',{})
            elif how=='expiry':self.now+=16000
            else:d.stage_ws=object()
            d.release.set();r=await task
            self.assertTrue(r['degraded'],how);self.assert_restored()
            if how!='new_primary':self.lease=(await self.cmd('lease_acquire',{}))['lease_id']
    async def test_graphic_take_during_switch_wins_and_is_not_rolled_back(self):
        await self.cmd('graphic_preview',dict(text='会议资料',kind='material'))
        d=Lane();task=asyncio.create_task(self.pick(d));await d.begin.wait()
        await self.cmd('graphic_take',{});v=self.s.snapshot()['revision']
        d.release.set();r=await task
        self.assertTrue(r['degraded']);self.assert_restored()
        self.assertEqual(self.s.snapshot()['graphic']['program']['text'],'会议资料')
        self.assertEqual(self.s.snapshot()['revision'],v)
    async def test_newer_presenter_wins_even_if_older_fails_last(self):
        a=Lane();old=asyncio.create_task(self.pick(a));await a.begin.wait()
        self.assertFalse((await self.pick())['degraded']);v=self.s.snapshot()['revision']
        a.bad='native';a.release.set();self.assertTrue((await old)['degraded'])
        self.assert_restored('a924-glide-b');self.assertEqual(self.s.snapshot()['revision'],v)
    async def test_failed_final_fanout_restores_only_preceding_selection(self):
        a=Lane();a.fail_push_after_ack=True;a.release.set()
        self.assertTrue((await self.pick(a))['degraded']);self.assert_restored()
    async def test_formal_meeting_stop_or_replacement_never_replays_previous_host(self):
        runner=SimpleNamespace(brain=SimpleNamespace(state='discussing'),started_at=101)
        with patch.dict(sys.modules,{'host.runner':SimpleNamespace(runner=runner)}):
            await self.pick();self.assert_restored('a924-glide-b')
            self.s.update_meeting({'running':False})  # ordinary stale UI telemetry must not end this real host
            self.assert_restored('a924-glide-b')
            runner.brain=SimpleNamespace(state='discussing');runner.started_at=102
            self.assert_restored('a924-glide-b')
            self.assertTrue(self.s.reset_after_meeting())  # a GET saw the transition first; watcher must still broadcast it
            await self.pick();runner.brain.state='closed'
            self.assertTrue(self.s.reset_after_meeting());self.assert_restored('a924-glide-b')
    async def test_boundary_during_pending_without_another_programme_change(self):
        a=Lane();old=asyncio.create_task(self.pick(a));await a.begin.wait()
        self.s.reset_after_meeting();a.release.set()
        self.assertTrue((await old)['degraded']);self.assert_restored('a924-glide-b')

    async def test_repeat_success_id_after_new_decision_returns_current_snapshot_not_an_old_take(self):
        await self.pick();old=self.n
        await self.pick(name='native')
        payload=dict(action='presenter_set',args=dict(presenter='a924-glide-b',confirm=True),
                     command_id=str(old),lease_id=self.lease,expected_revision=0)
        r=await self.s.execute(payload,deliver=Lane())
        self.assertTrue(r['duplicate']);self.assertTrue(r['degraded'])
        self.assertEqual(self.presenter(r['state']),'native');self.assertNotIn('stage_result',r)

    async def test_delayed_previous_meeting_watcher_keeps_newly_confirmed_presenter(self):
        runner=SimpleNamespace(brain=SimpleNamespace(state='discussing'),started_at=1)
        with patch.dict(sys.modules,{'host.runner':SimpleNamespace(runner=runner)}):
            await self.pick(name='native')
            runner.brain=SimpleNamespace(state='discussing');runner.started_at=2
            self.assert_restored('a924-glide-b')
            await self.pick(name='native');v=self.s.snapshot()['revision']
            self.assertTrue(self.s.reset_after_meeting())
            self.assert_restored('native')
            self.assertEqual(self.s.snapshot()['revision'],v)
