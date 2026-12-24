"""#903: panic/blackout may directly supersede an on-air command awaiting its receipt."""
import asyncio
import tempfile
import unittest
from pathlib import Path

from server.show_state import ShowCommandError, ShowState


class Lane:
    """Blocks only the first output receipt at one target revision."""

    def __init__(self, block_revision=None):
        self.stage_ws = object()
        self.block_revision = block_revision
        self.begin = asyncio.Event()
        self.release = asyncio.Event()
        self.snapshots = []
        self.commands = []

    def online(self):
        return True

    async def push_state(self, state):
        self.snapshots.append(state)
        return True

    async def _hold(self, revision):
        if revision == self.block_revision:
            self.begin.set()
            await self.release.wait()

    async def push_confirmed_output(self, state):
        await self._hold(state.get("revision"))
        return {"stage_online": True, "delivered": True, "acked": True,
                "effect_ms": 1, "error": None}

    async def send_command(self, action, args, revision):
        self.commands.append((action, args, revision))
        await self._hold(revision)
        return {"stage_online": True, "delivered": True, "acked": True,
                "effect_ms": 1, "error": None, "result": {}}


class SafetyDuringOutput(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.now = 100000
        self.s = ShowState(state_path=str(Path(self.tmp.name) / "state.json"),
                           audit_path="", clock=lambda: self.now)
        self.seq = 0
        self.lease = ""
        self.lease = (await self.cmd("lease_acquire", {}))["lease_id"]

    async def cmd(self, action, args=None, *, deliver=None, expected=None,
                  actor="director", lease=None, command_id=None, **extra):
        self.seq += 1
        payload = {
            "action": action,
            "args": {} if args is None else args,
            "actor": actor,
            "command_id": command_id or "cmd-%d" % self.seq,
            "lease_id": self.lease if lease is None else lease,
            "expected_revision": (self.s.snapshot()["revision"]
                                  if expected is None else expected),
        }
        payload.update(extra)
        return await self.s.execute(payload, deliver=deliver)

    async def prepare_inflight(self, action):
        if action == "take":
            await self.cmd("preview_set", {"scene": "holding", "data": {"title": "待播"}})
        elif action == "graphic_take":
            await self.cmd("graphic_preview", {"text": "资料", "kind": "material"})
        elif action == "graphic_clear":
            await self.cmd("graphic_preview", {"text": "资料", "kind": "material"})
            await self.cmd("graphic_take", {})
        before = self.s.snapshot()["revision"]
        lane = Lane(block_revision=before + 1)
        command_id = "pending-" + action
        task = asyncio.create_task(self.cmd(
            action, deliver=lane, expected=before, command_id=command_id))
        await asyncio.wait_for(lane.begin.wait(), 2)
        self.assertEqual(self.s.snapshot()["revision"], before + 1)
        return before, lane, command_id, task

    async def safety(self, cut, before, lane, command_id, **overrides):
        action, args = (("panic", {}) if cut == "panic"
                        else ("program_set", {"scene": "blackout"}))
        extra = {
            "safety_after": {"command_id": command_id, "revision": before + 1},
        }
        extra.update(overrides)
        return await self.cmd(action, args, deliver=lane, expected=before, **extra)

    async def test_all_four_pending_actions_accept_both_urgent_cuts(self):
        for action in ("take", "graphic_take", "graphic_clear", "avatar_start"):
            for cut in ("panic", "blackout"):
                with self.subTest(action=action, cut=cut):
                    self.s = ShowState(state_path="", audit_path="",
                                       clock=lambda: self.now)
                    self.lease = (await self.cmd("lease_acquire", {}))["lease_id"]
                    before, lane, command_id, task = await self.prepare_inflight(action)
                    try:
                        result = await asyncio.wait_for(
                            self.safety(cut, before, lane, command_id), 2)
                    finally:
                        lane.release.set()
                    self.assertEqual(result["revision"], before + 2)
                    self.assertEqual(result["state"]["revision"], before + 2)
                    self.assertEqual(result["state"]["program"]["scene"],
                                     "holding" if cut == "panic" else "blackout")
                    self.assertEqual(result["state"]["audio"]["muted"], cut == "panic")
                    superseded = await asyncio.wait_for(task, 2)
                    self.assertTrue(superseded["degraded"])
                    self.assertFalse(superseded["ack"]["acked"])
                    self.assertIn("安全操作", superseded["ack"]["error"])
                    self.assertEqual(superseded["revision"], before + 2)
                    self.assertEqual(self.s.snapshot()["revision"], before + 2)
                    self.assertEqual(self.s.snapshot()["program"]["scene"],
                                     "holding" if cut == "panic" else "blackout")
                    self.assertEqual(self.s.snapshot()["audio"]["muted"], cut == "panic")

    async def test_blackout_keeps_audio_playing(self):
        before, lane, command_id, task = await self.prepare_inflight("take")
        try:
            result = await self.safety("blackout", before, lane, command_id)
        finally:
            lane.release.set()
            await asyncio.wait_for(task, 2)
        self.assertEqual(result["state"]["program"]["scene"], "blackout")
        self.assertFalse(result["state"]["audio"]["muted"])

    async def test_supersede_requires_same_command_lease_actor_and_meeting(self):
        before, lane, command_id, task = await self.prepare_inflight("take")
        self.addCleanup(lane.release.set)
        rejected = [
            dict(safety_after={"command_id": "different", "revision": before + 1}),
            dict(actor="someone-else"),
            dict(expected=before - 1),
            dict(safety_after={"command_id": command_id, "revision": before + 2}),
        ]
        for extra in rejected:
            expected = extra.pop("expected", before)
            actor = extra.pop("actor", "director")
            with self.subTest(extra=extra, expected=expected, actor=actor):
                with self.assertRaises(ShowCommandError) as error:
                    await self.cmd("panic", {}, deliver=lane, expected=expected,
                                   actor=actor, **extra)
                self.assertEqual(error.exception.status, 409)
        lane.release.set()
        await asyncio.wait_for(task, 2)
        self.assertEqual(self.s.snapshot()["program"]["scene"], "holding")

    async def test_cross_meeting_and_control_boundary_reject_supersede(self):
        for field in ("instance_id", "running", "event_id"):
            with self.subTest(field=field):
                self.s = ShowState(state_path="", audit_path="", clock=lambda: self.now)
                self.lease = (await self.cmd("lease_acquire", {}))["lease_id"]
                before, lane, command_id, task = await self.prepare_inflight("take")
                value = {"instance_id": "next", "running": True, "event_id": "next"}[field]
                self.s.update_meeting({field: value})
                try:
                    with self.assertRaises(ShowCommandError) as error:
                        await self.safety("panic", before, lane, command_id)
                    self.assertEqual(error.exception.status, 409)
                finally:
                    lane.release.set()
                    await asyncio.wait_for(task, 2)

    async def test_receipt_already_returned_or_cancelled_cannot_be_superseded(self):
        before, lane, command_id, task = await self.prepare_inflight("take")
        lane.release.set()
        await asyncio.wait_for(task, 2)
        with self.assertRaises(ShowCommandError) as error:
            await self.safety("panic", before, lane, command_id)
        self.assertEqual(error.exception.status, 409)

        self.s = ShowState(state_path="", audit_path="", clock=lambda: self.now)
        self.lease = (await self.cmd("lease_acquire", {}))["lease_id"]
        before, lane, command_id, task = await self.prepare_inflight("take")
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        with self.assertRaises(ShowCommandError) as error:
            await self.safety("panic", before, lane, command_id)
        self.assertEqual(error.exception.status, 409)

    async def test_unrelated_inflight_command_or_inexact_blackout_is_not_rebound(self):
        before = self.s.snapshot()["revision"]
        lane = Lane(block_revision=None)
        entered, release = asyncio.Event(), asyncio.Event()

        async def blocked_push(state):
            entered.set()
            await release.wait()
            return True
        lane.push_state = blocked_push
        task = asyncio.create_task(self.cmd(
            "preview_set", {"scene": "holding", "data": {"title": "仅待播"}},
            deliver=lane, expected=before, command_id="preview-pending"))
        await asyncio.wait_for(entered.wait(), 2)
        # preview_set is not an on-air output receipt and cannot authorize panic.
        with self.assertRaises(ShowCommandError) as error:
            await self.cmd(
                "panic", {}, deliver=Lane(), expected=before,
                safety_after={"command_id": "preview-pending", "revision": before + 1})
        self.assertEqual(error.exception.status, 409)
        release.set()
        await asyncio.wait_for(task, 2)

        self.s = ShowState(state_path="", audit_path="", clock=lambda: self.now)
        self.lease = (await self.cmd("lease_acquire", {}))["lease_id"]
        before, lane, command_id, task = await self.prepare_inflight("take")
        try:
            # Extra blackout data is not the guarded urgent form; no rebase allowed.
            with self.assertRaises(ShowCommandError) as error:
                await self.cmd(
                    "program_set", {"scene": "blackout", "data": {"note": "换场"}},
                    deliver=lane, expected=before,
                    safety_after={"command_id": command_id, "revision": before + 1})
            self.assertEqual(error.exception.status, 409)
        finally:
            lane.release.set()
            await asyncio.wait_for(task, 2)


if __name__ == "__main__":
    unittest.main()
