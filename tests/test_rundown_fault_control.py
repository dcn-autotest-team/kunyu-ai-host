"""Regression probes for an interrupted single-cue take; do not contact venue services."""
import asyncio
import os
import sqlite3
import unittest
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from host.minutes import director as db
from server import rundown_advance as advance, show_routes as show
from server.show_state import ShowCommandError
from tests import test_rundown_advance as source


class InterruptedTake(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = source.CueHandoff.asyncSetUp
    go = source.CueHandoff.go
    save = source.CueHandoff.save

    def claim(self):
        with db.transaction(self.path, self.key) as con:
            return db.last_step(con, self.key)

    def untouched(self):
        self.assertEqual(self.brain.current, 0)
        self.assertTrue(self.brain._say_queue.empty())

    async def test_two_authorized_consoles_one_inflight_one_receipt(self):
        app = web.Application()
        app[show.SHOW_STATE], app[show.SHOW_STAGE] = self.state, self.stage
        advance.setup(app)
        receipt = self.stage.push_confirmed_output
        entered, release = asyncio.Event(), asyncio.Event()

        async def delayed(snap):
            entered.set()
            await release.wait()
            return await receipt(snap)
        self.stage.push_confirmed_output = delayed
        route = "/api/show/rundown/advance"
        headers = {"X-Control-Token": "isolated-regression"}
        with patch.dict(os.environ, KUNYU_CONTROL_TOKEN=headers["X-Control-Token"]):
            async with TestClient(TestServer(app)) as client:
                refused = await client.post(route, json=self.p)
                self.assertEqual(refused.status, 401)
                self.assertFalse(entered.is_set())
                first = asyncio.create_task(client.post(route, headers=headers, json=self.p))
                try:
                    await asyncio.wait_for(entered.wait(), 3)
                    duplicate = await client.post(route, headers=headers, json=self.p)
                    self.assertEqual(duplicate.status, 409)
                    self.assertEqual((await duplicate.json())["code"], "in_progress")
                    self.untouched()
                finally:
                    release.set()
                accepted = await first
                self.assertEqual(accepted.status, 200)
                replay = await client.post(route, headers=headers, json=self.p)
                self.assertEqual(await replay.json(), await accepted.json())
        self.assertEqual(self.brain._say_queue.qsize(), 1)
        self.assertEqual(len(self.stage.received), 1)

    async def test_standby_then_handback_invalidates_take_even_if_ready_again(self):
        def hold():
            self.brain.set_standby(True)
            self.brain.set_standby(False)
        self.stage.on_receipt = hold
        with patch.object(self.brain, "_post"), self.assertRaises(ShowCommandError):
            await self.go()
        self.untouched()
        self.assertIsNone(self.claim())
        # A new click after checking the current display is safe: never queued.
        self.stage.on_receipt = None
        await self.go(expected_revision=self.state.snapshot()["revision"])
        self.assertEqual(self.brain._say_queue.qsize(), 1)

    async def test_operator_interrupt_during_ack_cancels_older_take(self):
        self.stage.on_receipt = self.brain.interrupt
        with patch.object(self.brain, "_post"), self.assertRaises(ShowCommandError):
            await self.go()
        self.untouched()
        self.assertIsNone(self.claim())

    async def test_manual_jump_back_to_same_slot_does_not_revive_old_click(self):
        def operator_jump():
            self.brain.jump_to(2, speak=False)
            self.brain.jump_to(0, speak=False)
        self.stage.on_receipt = operator_jump
        with self.assertRaises(ShowCommandError):
            await self.go()
        self.untouched()
        self.assertIsNone(self.claim())

    async def test_standby_during_ack_does_not_poison_next_explicit_attempt(self):
        self.stage.on_receipt = lambda: self.brain.set_standby(True)
        with patch.object(self.brain, "_post"), self.assertRaises(ShowCommandError):
            await self.go()
        self.untouched()
        self.assertIsNone(self.claim())
        self.stage.on_receipt = None
        self.brain.set_standby(False)
        await self.go(expected_revision=self.state.snapshot()["revision"])
        self.assertEqual(self.brain._say_queue.qsize(), 1)

    async def test_lost_storage_after_queue_then_resave_cannot_reissue_same_step(self):
        original = db.write_step
        def lose_done(con, key, step, **kwargs):
            original(con, key, step, **kwargs)
            if step["done"]:
                raise sqlite3.OperationalError("injected before final COMMIT")
        with patch.object(db, "write_step", side_effect=lose_done):
            with self.assertRaises(ShowCommandError) as failure:
                await self.go()
        self.assertEqual(failure.exception.code, "rundown_uncertain")
        self.assertIsNone(failure.exception.data["advanced"])
        self.assertFalse(self.claim()["done"])
        self.assertEqual(self.brain._say_queue.get_nowait()[0], "串词b")
        # A restored host can still point at A when the terminal checkpoint failed.
        self.brain.jump_to(0, speak=False)
        self.save(1)
        with self.assertRaises(ShowCommandError):
            await self.go(plan_version=2, expected_revision=self.state.snapshot()["revision"])
        self.untouched()
        self.assertEqual(len(self.stage.received), 1)

    async def test_error_before_reservation_commit_does_not_queue_or_block_new_click(self):
        original = db.write_step
        def fail(con, key, step):
            original(con, key, step)
            raise sqlite3.OperationalError("injected before claim COMMIT")
        with patch.object(db, "write_step", side_effect=fail):
            with self.assertRaises(ShowCommandError):
                await self.go()
        self.assertIsNone(self.claim())
        self.untouched()
        await self.go(expected_revision=self.state.snapshot()["revision"])
        self.assertEqual(self.brain._say_queue.qsize(), 1)

    async def test_new_lease_same_name_cannot_continue_old_click(self):
        async def replace(snapshot):
            self.state._lease.update(expires_at=0)
            replacement = await self.state.execute(
                dict(action="lease_acquire", actor="director", command_id="new-same-actor"))
            self.assertNotEqual(replacement["lease_id"], self.p["lease_id"])
            return dict(delivered=True, acked=True, error=None)
        self.stage.push_confirmed_output = replace
        with self.assertRaises(ShowCommandError):
            await self.go()
        self.untouched()
        self.assertIsNone(self.claim())

    async def test_takeover_another_operator_cannot_continue_old_click(self):
        async def replace(snapshot):
            await self.state.execute(dict(action="lease_takeover", actor="successor",
                args={"expected_lease_id": self.p["lease_id"]}, command_id="next-operator"))
            return dict(delivered=True, acked=True, error=None)
        self.stage.push_confirmed_output = replace
        with self.assertRaises(ShowCommandError):
            await self.go()
        self.untouched()
        self.assertIsNone(self.claim())

    async def test_changed_meeting_cannot_receive_old_click(self):
        self.stage.on_receipt = lambda: setattr(self, "ctx", (self.brain, self.path, "different"))
        with self.assertRaises(ShowCommandError):
            await self.go()
        self.untouched()
        self.assertIsNone(self.claim())


    async def test_mute_unmute_during_receipt_cannot_revive_old_click(self):
        def hold():
            self.brain.mute()
            self.brain.unmute()
        self.stage.on_receipt = hold
        with patch.object(self.brain, "_post"), self.assertRaises(ShowCommandError):
            await self.go()
        self.untouched()
        self.assertIsNone(self.claim())

    async def test_show_interrupt_without_revision_bump_cancels_older_take(self):
        async def cut(snap):
            result = await self.state.execute(dict(action="interrupt", command_id="cut",
                lease_id=self.p["lease_id"], expected_revision=snap["revision"]),
                executor=lambda action, args: {"type": action})
            self.assertEqual(result["revision"], snap["revision"])
            return dict(delivered=True, acked=True, error=None)
        self.stage.push_confirmed_output = cut
        with self.assertRaises(ShowCommandError):
            await self.go()
        self.untouched()
        self.assertIsNone(self.claim())

    async def test_asr_partial_does_not_cancel_operator_take(self):
        self.stage.on_receipt = lambda: self.brain.on_delta("嘉宾正在讲话")
        self.assertTrue((await self.go())["advanced"])
        self.assertEqual(self.brain._say_queue.qsize(), 1)

    async def test_lease_expiry_during_minutes_flush_never_advances(self):
        self.brain._minutes_flush = lambda *args: self.state._lease.update(expires_at=0)
        with self.assertRaises(ShowCommandError):
            await self.go()
        self.untouched()
        self.assertIsNone(self.claim())

    async def test_interrupt_after_reservation_commit_releases_only_unplayed_claim(self):
        original = self.brain.advance
        def cut(*args, **kwargs):
            self.brain.interrupt()
            return original(*args, **kwargs)
        with patch.object(self.brain, "_post"), patch.object(self.brain, "advance", side_effect=cut):
            with self.assertRaises(ShowCommandError):
                await self.go()
        self.untouched()
        self.assertIsNone(self.claim())
        await self.go(expected_revision=self.state.snapshot()["revision"])
        self.assertEqual(self.brain._say_queue.qsize(), 1)

    async def test_interrupt_during_sqlite_prepare_prevents_stage_change(self):
        original = advance.prepare
        def cut(*args):
            result = original(*args)
            self.brain.interrupt()
            return result
        with patch.object(self.brain, "_post"), patch.object(advance, "prepare", side_effect=cut):
            with self.assertRaises(ShowCommandError):
                await self.go()
        self.untouched()
        self.assertFalse(self.stage.received)

    async def test_changed_stage_identity_during_ack_does_not_accept_receipt(self):
        self.stage.on_receipt = lambda: setattr(self.stage, "media_key", "new-stage")
        with self.assertRaises(ShowCommandError):
            await self.go()
        self.untouched()
        self.assertIsNone(self.claim())


    def drain(self, on_post=None, on_wait=None):
        """Run the real worker to its sentinel, observing outbound calls without a renderer."""
        posts = []
        def observed(endpoint, payload):
            posts.append((endpoint, payload["text"] if "text" in payload else None))
            if on_post:
                on_post(endpoint, payload)
        self.brain._say_queue.put(None)
        with patch.object(self.brain, "_post", side_effect=observed), \
                patch.object(self.brain, "_wait_speaking_done", side_effect=on_wait), patch("host.brain.TURN_GAP", 0):
            self.brain._say_worker()
        self.assertFalse(self.brain.error)
        self.assertEqual(self.brain._say_queue.unfinished_tasks, 0)
        return posts

    async def command(self, action, **args):
        return await self.state.execute(dict(action=action, command_id="test-" + action + str(self.state.snapshot()["revision"]),
            expected_revision=self.state.snapshot()["revision"], lease_id=self.p["lease_id"],
            actor="director", args=args), executor=lambda name, params: {"type": name})

    async def test_queued_voice_survives_preview_and_lease_renew(self):
        await self.go()
        await self.command("preview_set", scene="avatar_live", data={})
        await self.command("lease_renew")
        self.assertEqual(self.drain(), [("/human", "串词b")])

    async def test_show_stop_preempts_queued_voice_not_subsequent_manual_line(self):
        await self.go()
        await self.command("interrupt")
        self.brain.speak("现场补充", kind="manual")
        self.assertEqual(self.drain(), [("/human", "现场补充")])

    async def test_manual_override_preempts_queued_voice(self):
        await self.go()
        await self.command("say_text", text="现场纠正", interrupt=True)
        self.assertFalse(self.drain())

    async def test_panic_preempts_queued_voice_even_after_rollback(self):
        await self.go()
        await self.command("panic")
        await self.command("rollback")
        self.assertFalse(self.drain())

    async def test_show_mute_unmute_preempts_queued_voice(self):
        await self.go()
        await self.command("audio_set", muted=True)
        await self.command("audio_set", muted=False)
        self.assertFalse(self.drain())

    async def test_expired_lease_drops_queued_voice(self):
        await self.go()
        self.state._lease.update(expires_at=0)
        self.assertFalse(self.drain())

    async def test_replaced_primary_drops_queued_voice(self):
        await self.go()
        self.stage.stage_ws = object()
        self.assertFalse(self.drain())

    async def test_rebound_meeting_drops_queued_voice(self):
        await self.go()
        self.ctx = self.brain, self.path, "other"
        self.assertFalse(self.drain())

    async def test_renderer_retry_does_not_cross_operator_cut(self):
        from host.brain import SessionUnavailable
        await self.go()
        first = True
        def lost(*args):
            nonlocal first
            if first:
                first = False
                self.state._lease.update(expires_at=0)
                raise SessionUnavailable("unavailable")
        with patch("host.brain.SAY_RETRY_SECONDS", 5), patch("host.brain.time.sleep"):
            self.assertEqual(self.drain(lost), [("/human", "串词b")])

    async def test_declining_next_step_restores_prior_completed_claim(self):
        previous = await self.go()
        self.brain._say_queue.get_nowait()
        self.brain._say_queue.task_done()
        prior = self.claim()
        original = self.brain.advance
        def cut(*args, **kwargs):
            self.brain.mute()
            return original(*args, **kwargs)
        with patch.object(self.brain, "_post"), patch.object(self.brain, "advance", side_effect=cut):
            with self.assertRaises(ShowCommandError):
                await self.go(expected_revision=previous["revision"], from_cue_id="b", to_cue_id="c")
        self.assertEqual(self.brain.current, 1)
        self.assertEqual(self.claim(), prior)
        self.assertTrue(self.brain._say_queue.empty())

    async def test_plan_edit_after_reservation_can_be_rechecked_without_restart(self):
        from contextlib import contextmanager
        original = db.transaction
        updated = False
        @contextmanager
        def edit_after_claim(path, key):
            nonlocal updated
            with original(path, key) as con:
                yield con
                step = db.last_step(con, key)
            if not updated and step and not step["done"]:
                updated = True
                self.save(1)
        with patch.object(db, "transaction", edit_after_claim), self.assertRaises(ShowCommandError):
            await self.go()
        self.untouched()
        self.assertIsNone(self.claim())
        await self.go(expected_revision=self.state.snapshot()["revision"], plan_version=2)
        self.assertEqual(self.drain(), [("/human", "串词b")])


    async def test_completed_step_not_replayed_by_restoring_old_cursor_and_resaving(self):
        await self.go()
        self.assertTrue(self.claim()["done"])
        self.assertEqual(self.drain(), [("/human", "串词b")])
        self.brain.jump_to(0, speak=False)
        self.save(1)
        with self.assertRaises(ShowCommandError):
            await self.go(plan_version=2, expected_revision=self.state.snapshot()["revision"])
        self.untouched()
        self.assertEqual(len(self.stage.received), 1)

    async def test_resume_after_lease_ends_during_retrieval_cannot_reissue_tail(self):
        from unittest.mock import Mock
        floor = Mock()
        floor.tick.return_value = True
        def expired():
            self.state._lease.update(expires_at=0)
            return "剩下的串词"
        floor.resume_text.side_effect = expired
        self.brain.floor_v2, self.brain.floor = True, floor
        await self.go()
        self.assertEqual(self.drain(on_wait=lambda sid: self.brain._floor_tick()), [("/human", "串词b")])
        floor.resume_text.assert_called_once()

    async def test_last_dispatch_check_prevents_crossing_an_interrupted_send(self):
        await self.go()
        def trace(name, **data):
            if name == "tts_posted":
                self.state._lease.update(expires_at=0)
        with patch("host.brain.trace.event", side_effect=trace):
            self.assertFalse(self.drain())
