"""Primary-only presenter receipts, concurrency and real meeting boundaries."""
import asyncio
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from server.show_state import ShowState, ShowCommandError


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
                     command_id=str(old),actor='a',lease_id=self.lease,expected_revision=0)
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

    async def covered(self):
        self.s._display["presenter"] = "a924-glide-b"
        await self.cmd("program_set", dict(scene="holding", data={"cover_id":"builtin-1"}, confirm=True))
        await self.cmd("preview_set", dict(scene="avatar_live", data={}))
        await self.cmd("avatar_start", {})
        self.s.update_stage_status(dict(page="index.html", viewport=dict(visible=True, width=720, height=540),
            conn="connected", sessionid="feed-1", applied_revision=self.s.snapshot()["revision"],
            video=dict(presented=False, width=720, height=540, frames=10)))
        return dict(presenter="native", confirm=True, take_preview=True, sessionid="feed-1",
                    control_run=self.s.snapshot()["lease"]["control_run"], meeting_instance=self.s.meeting_instance_id())

    def trial(self, proof=True):
        lane=Lane()
        original=lane.send_command
        async def stage(action, args, revision):
            self.assertEqual(action,"presenter_set")
            self.assertTrue(args["prepare_covered"])
            result=await original(action,args,revision)
            if proof:
                result["result"]={"prepared":True,"presenter":args["presenter"]}
            return result
        async def output(state):
            self.assertTrue(state["confirm_presenter"])
            pushed=await lane.push_state(state)
            return dict(acked=pushed,delivered=pushed,error=None if pushed else "unconfirmed")
        lane.push_confirmed_output=output
        lane.send_command=stage
        return lane

    async def test_covered_host_is_one_visible_decision_no_intermediate_take_or_repeat(self):
        args=await self.covered()
        before=self.s.snapshot()
        lane=self.trial()
        pending=asyncio.create_task(self.cmd("presenter_set",args,lane))
        await asyncio.wait_for(lane.begin.wait(),2)
        self.assertEqual(self.s.snapshot()["program"],before["program"])
        lane.release.set()
        result=await pending
        self.assertTrue(result["ack"]["acked"])
        self.assertEqual([(s["program"]["scene"],self.presenter(s)) for s in lane.snapshots],
                         [("holding","a924-glide-b"),("avatar_live","native")])
        self.assertEqual(result["revision"],before["revision"]+1)
        replay=await self.s.execute(dict(action="presenter_set",args=args,command_id=str(self.n),
            actor='a',lease_id=self.lease,expected_revision=before["revision"]),deliver=lane)
        self.assertTrue(replay["duplicate"])
        self.assertEqual(len(lane.snapshots),2)
        await self.cmd("rollback",{})
        self.assertEqual(self.s.snapshot()["program"]["data"],before["program"]["data"])

    async def test_covered_host_late_receipt_never_replaces_a_newer_decision(self):
        for reason in ("timeout","old-client","fanout","meeting","preview","media","blackout","primary","panic"):
            with self.subTest(reason=reason):
                args=await self.covered()
                before=self.s.snapshot()
                lane=self.trial(reason!="old-client")
                pending=asyncio.create_task(self.cmd("presenter_set",args,lane))
                await asyncio.wait_for(lane.begin.wait(),2)
                if reason=="timeout":lane.bad="timeout"
                if reason=="fanout":lane.fail_push_after_ack=True
                if reason=="primary":lane.stage_ws=object()
                if reason=="meeting":self.s.update_meeting(dict(instance_id="next"))
                if reason=="media":self.s.update_stage_status(dict(sessionid="new-feed"))
                if reason=="preview":await self.cmd("preview_set",dict(scene="holding"))
                if reason=="blackout":await self.cmd("program_set",dict(scene="blackout",confirm=True))
                if reason=="panic":await self.cmd("panic",{})
                lane.release.set()
                self.assertTrue((await pending)["degraded"])
                current=self.s.snapshot()
                if reason=="fanout":
                    # Losing the visible receipt is not evidence that the audience still sees the cover.
                    self.assertEqual(current["program"]["scene"],"avatar_live")
                    self.assertEqual(self.presenter(current),"native")
                    self.assertEqual(current["revision"],before["revision"]+1)
                    self.assertEqual(len(lane.snapshots),2)
                    continue
                if reason=="blackout":self.assertEqual(current["program"]["scene"],"blackout")
                elif reason=="panic":self.assertTrue(current["audio"]["muted"])
                else:self.assertEqual(current["program"],before["program"])
                self.assertEqual(self.presenter(current),"a924-glide-b")

    async def test_unready_media_and_other_scenes_are_not_host_trials(self):
        for reason in ("no-frame","hidden","bound-cue","stale","slides"):
            with self.subTest(reason=reason):
                args=await self.covered()
                if reason=="no-frame":self.s.update_stage_status(dict(video=dict(frames=0)))
                if reason=="hidden":self.s.update_stage_status(dict(viewport=dict(visible=False)))
                if reason=="stale":self.s.update_stage_status(dict(applied_revision=0))
                if reason=="bound-cue":await self.cmd("preview_set",dict(scene="avatar_live",data=dict(rundown_id="r",cue_id="c")))
                if reason=="slides":await self.cmd("graphic_preview",dict(text="资料",kind="material"))
                self.s.update_stage_status(dict(applied_revision=self.s.snapshot()["revision"]) if reason!="stale" else {})
                lane=self.trial();lane.release.set()
                with self.assertRaises(ShowCommandError):
                    await self.cmd("presenter_set",args,lane)
                self.assertFalse(lane.begin.is_set())
                self.assertEqual(self.s.snapshot()["program"]["scene"],"holding")

    async def test_prepared_is_not_displayed_and_newer_blackout_wins_during_final_receipt(self):
        args=await self.covered()
        lane=self.trial()
        lane.release.set()
        began=asyncio.Event()
        resume=asyncio.Event()
        output=lane.push_confirmed_output
        async def hold(state):
            began.set()
            await resume.wait()
            return await output(state)
        lane.push_confirmed_output=hold
        pending=asyncio.create_task(self.cmd("presenter_set",args,lane))
        await asyncio.wait_for(began.wait(),2)
        self.assertFalse(pending.done())
        self.assertEqual(self.s.snapshot()["program"]["scene"],"avatar_live")
        await self.cmd("program_set",dict(scene="blackout",confirm=True))
        revision=self.s.snapshot()["revision"]
        resume.set()
        result=await pending
        self.assertTrue(result["degraded"])
        self.assertFalse(result["ack"]["acked"])
        self.assertNotIn("stage_result",result)
        self.assertEqual(self.s.snapshot()["program"]["scene"],"blackout")
        self.assertEqual(self.s.snapshot()["revision"],revision)

    async def test_only_the_current_covered_take_can_be_preempted_during_its_receipt(self):
        # The operator still sees R while the primary is acknowledging R+1.
        for edge in ("blackout", "panic", "meeting", "other-edit", "receipt-already-arrived", "late"):
            with self.subTest(edge=edge):
                args = await self.covered()
                before = self.s.snapshot()["revision"]
                lane = self.trial()
                lane.release.set()
                sent, resume = asyncio.Event(), asyncio.Event()
                lane.awaiting_presenter_output = lambda rev: (
                    rev == before + 1 and sent.is_set() and not resume.is_set() and edge != "receipt-already-arrived")
                async def hold(state):
                    if state.get("confirm_presenter"):
                        sent.set()
                        await asyncio.wait_for(resume.wait(), 2)
                    return dict(acked=True, delivered=True, error=None)
                lane.push_confirmed_output = hold
                task = asyncio.create_task(self.cmd("presenter_set", args, lane))
                await asyncio.wait_for(sent.wait(), 2)
                command = str(self.n)
                self.assertEqual(self.s.snapshot()["revision"], before + 1)
                gesture = dict(actor="a", lease_id=self.lease, expected_revision=before,
                               action="panic" if edge == "panic" else "program_set",
                               args={} if edge == "panic" else {"scene": "blackout"},
                               command_id="safety-" + edge,
                               safety_after={"command_id": command, "revision": before + 1})
                try:
                    if edge == "meeting":
                        self.s.update_meeting(dict(instance_id="next"))
                    if edge == "other-edit":
                        await self.cmd("preview_set", {"scene": "holding"})
                    if edge == "late":
                        resume.set()
                        await task
                    if edge in ("blackout", "panic"):
                        result = await self.s.execute(gesture, deliver=lane)
                        self.assertEqual(result["revision"], before + 2)
                    else:
                        with self.assertRaises(ShowCommandError) as conflict:
                            await self.s.execute(gesture, deliver=lane)
                        self.assertEqual(conflict.exception.status, 409)
                finally:
                    resume.set()
                    receipt = await task
                self.assertEqual(receipt["ack"]["acked"], edge in ("late", "receipt-already-arrived"))
                after = self.s.snapshot()
                self.assertEqual(after["program"]["scene"],
                                 {"blackout":"blackout", "panic":"holding"}.get(edge, "avatar_live"))
                self.assertEqual(after["audio"]["muted"], edge == "panic")
                if edge == "panic":
                    await self.cmd("recover", {})
