"""#892: meeting watcher must settle only the ended meeting identity.

The 2s watcher detects A ending (or a new brain B replacing A). After the
``capture_phase`` await it used to read ``runner.brain`` again and close/clear
B's registry record, stage audio and title card. These tests use the real
``MeetingRegistry``, ``ShowState``, ``StageBridge`` and ``_meeting_watch_loop``;
only timers, the host runner module, closure metrics and media peers are fakes.
"""
import asyncio
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from aiohttp import web

from server import meeting_routes, meeting_session, show_routes
from server.meeting_registry import MeetingRegistry
from server.show_routes import SHOW_STAGE, SHOW_STATE, StageBridge, _meeting_watch_loop
from server.show_state import ShowState

A = "meeting_test_A"
B = "meeting_test_B"
SESSION = "program_session_1"


class SlowPeer:
    def __init__(self):
        self.enter = asyncio.Event()
        self.release = asyncio.Event()
        self.closed = False

    async def close(self):
        self.enter.set()
        await self.release.wait()
        self.closed = True


class MeetingWatchScopeTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.registry = MeetingRegistry(root=root / "registry")
        self.state = ShowState(state_path=str(root / "state.json"),
                               audit_path=str(root / "audit.jsonl"))
        self.bridge = StageBridge(self.state)
        self.app = web.Application()
        self.app[SHOW_STATE] = self.state
        self.app[SHOW_STAGE] = self.bridge
        self.app["meeting_registry"] = self.registry
        self.runner = SimpleNamespace(brain=None, started_at=1)
        self.host_module = SimpleNamespace(
            LIVE_STATES=("discussing", "closing"), runner=self.runner)
        self.updates = []
        self.phase_calls = 0
        self.phase_gate = None
        self.phase_blocked = asyncio.Event()
        self.broadcast_gate = None
        self.broadcast_entered = asyncio.Event()
        self.revoke_calls = 0
        self.seq = 0
        self.lease = None
        self.clip_a = object()
        self.clip_b = object()

        original_update = self.state.update_meeting

        def logged_update(data, now_ms=None):
            if isinstance(data, dict):
                self.updates.append(dict(data))
            return original_update(data, now_ms)

        self.state.update_meeting = logged_update

        original_revoke = self.bridge.stage_audio.revoke

        def logged_revoke(*args, **kwargs):
            self.revoke_calls += 1
            return original_revoke(*args, **kwargs)

        self.bridge.stage_audio.revoke = logged_revoke

        original_broadcast = self.bridge.broadcast_state

        async def rate_limited_broadcast(payload=None):
            gate = self.broadcast_gate
            if gate is not None and not self.broadcast_entered.is_set():
                self.broadcast_entered.set()
                await gate.wait()
            return await original_broadcast(payload)

        self.bridge.broadcast_state = rate_limited_broadcast

        patches = [
            patch.dict(sys.modules, {"host.runner": self.host_module}),
            patch.object(show_routes, "MEETING_WATCH_SEC", 0.005),
            patch.object(meeting_session, "capture_phase", self._capture_phase),
            patch.object(meeting_routes, "_finalize_closed_meeting_metrics", AsyncMock()),
        ]
        for item in patches:
            item.start()
            self.addCleanup(item.stop)
        self.task = None

    async def asyncTearDown(self):
        if self.task is not None:
            self.task.cancel()
            try:
                await self.task
            except asyncio.CancelledError:
                pass
        if self.phase_gate is not None:
            self.phase_gate.set()
        if self.broadcast_gate is not None:
            self.broadcast_gate.set()

    async def _capture_phase(self, previous):
        self.phase_calls += 1
        gate = self.phase_gate
        if gate is not None:
            self.phase_blocked.set()
            await gate.wait()
        return None

    @staticmethod
    def brain(state, sessionid, meeting_id):
        return SimpleNamespace(state=state, sessionid=sessionid, meeting_id=meeting_id)

    def start_loop(self):
        self.task = asyncio.create_task(_meeting_watch_loop(self.app))
        return self.task

    async def wait_for(self, predicate, timeout=2.0):
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while not predicate():
            if loop.time() > deadline:
                self.fail("condition not reached before timeout")
            await asyncio.sleep(0.005)

    async def wait_primed(self, calls=1):
        await self.wait_for(lambda: self.phase_calls >= calls)

    async def block_next_iteration(self):
        self.phase_blocked.clear()
        self.phase_gate = asyncio.Event()

    def release_iteration(self):
        gate = self.phase_gate
        self.phase_gate = None
        if gate is not None:
            gate.set()

    async def publish(self, record, *, running, state):
        await meeting_routes._publish_meeting(
            self.app, record, running=running, state=state)

    async def ensure_lease(self):
        if self.lease is None:
            self.seq += 1
            result = await self.state.execute({
                "action": "lease_acquire", "args": {"ttl_sec": 300},
                "actor": "test", "command_id": "lease-%d" % self.seq,
            })
            self.lease = result["lease_id"]
        return self.lease

    async def set_title(self, name):
        lease = await self.ensure_lease()
        self.seq += 1
        await self.state.execute({
            "action": "program_set",
            "args": {"scene": "lower_third",
                     "data": {"name": name, "note": "kunyu:title-card"},
                     "confirm": True},
            "actor": "test", "command_id": "title-%d" % self.seq,
            "lease_id": lease,
            "expected_revision": self.state.snapshot()["revision"],
        })

    def grant_audio(self, clip, lease):
        lane = self.bridge.stage_audio
        lane.ws = object()
        lane.clip = clip
        lane.lease = lease
        lane.request_id = lease

    def assert_audio_kept(self, clip, lease):
        lane = self.bridge.stage_audio
        self.assertIs(lane.clip, clip)
        self.assertEqual(lane.lease, lease)
        self.assertEqual(lane.request_id, lease)

    async def test_quick_changeover_archives_a_and_preserves_b(self):
        rec_a = self.registry.create(instance_id=A, program_session_id=SESSION)
        self.runner.brain = self.brain("discussing", SESSION, A)
        await self.block_next_iteration()
        self.start_loop()
        await self.wait_for(self.phase_blocked.is_set)
        await self.publish(rec_a, running=True, state="discussing")
        await self.set_title("A场名牌")
        self.grant_audio(self.clip_a, "A-lease")

        # B starts before the watcher tick, reusing the programme session.
        rec_b = self.registry.create(instance_id=B, program_session_id=SESSION)
        self.runner.brain = self.brain("discussing", SESSION, B)
        self.runner.started_at = 2
        await self.publish(rec_b, running=True, state="discussing")
        await self.set_title("B场名牌")
        self.grant_audio(self.clip_b, "B-lease")
        before_release = len(self.updates)

        self.release_iteration()
        await self.wait_for(lambda: self.registry.get(A)["state"] == "closed")
        await self.wait_primed(self.phase_calls + 2)

        self.assertEqual(self.registry.get(B)["state"], "live")
        self.assertEqual(self.registry.active()["instance_id"], B)
        meeting = self.state.snapshot()["meeting"]
        self.assertEqual(meeting["instance_id"], B)
        self.assertTrue(meeting["running"])
        self.assertEqual(meeting["state"], "discussing")
        program = self.state.snapshot()["program"]
        self.assertEqual(program["scene"], "lower_third")
        self.assertEqual(program["data"]["name"], "B场名牌")
        self.assert_audio_kept(self.clip_b, "B-lease")
        self.assertEqual(self.revoke_calls, 0)
        late = [u for u in self.updates[before_release:]
                if u.get("instance_id") == A and u.get("state") == "closed"]
        self.assertEqual(late, [])

    async def test_same_meeting_instance_new_brain_takeover_keeps_show(self):
        record = self.registry.create(instance_id=A, program_session_id=SESSION)
        self.runner.brain = self.brain("discussing", SESSION, A)
        await self.block_next_iteration()
        self.start_loop()
        await self.wait_for(self.phase_blocked.is_set)
        await self.publish(record, running=True, state="discussing")
        await self.set_title("接管后的画面")
        self.grant_audio(self.clip_b, "B-lease")

        # Same meeting instance resumed on a new brain object/session.
        self.runner.brain = self.brain("discussing", "program_session_2", A)
        self.runner.started_at = 2
        self.release_iteration()
        await self.wait_primed(self.phase_calls + 2)

        self.assertEqual(self.registry.get(A)["state"], "live")
        self.assertEqual(self.state.meeting_instance_id(), A)
        self.assertTrue(self.state.snapshot()["meeting"]["running"])
        self.assertEqual(self.state.snapshot()["program"]["data"]["name"], "接管后的画面")
        self.assert_audio_kept(self.clip_b, "B-lease")
        self.assertEqual(self.revoke_calls, 0)
        self.assertFalse(any(u.get("state") == "closed" for u in self.updates))

    async def test_new_meeting_started_during_capture_phase_is_preserved(self):
        rec_a = self.registry.create(instance_id=A, program_session_id=SESSION)
        self.runner.brain = self.brain("discussing", SESSION, A)
        self.start_loop()
        await self.wait_primed()
        await self.publish(rec_a, running=True, state="discussing")
        await self.set_title("A场名牌")
        self.grant_audio(self.clip_a, "A-lease")

        await self.block_next_iteration()
        self.runner.brain.state = "closed"
        await self.wait_for(self.phase_blocked.is_set)
        # B starts while the watcher is awaiting capture_phase for old A.
        rec_b = self.registry.create(instance_id=B, program_session_id=SESSION)
        self.runner.brain = self.brain("discussing", SESSION, B)
        self.runner.started_at = 2
        await self.publish(rec_b, running=True, state="discussing")
        await self.set_title("B场名牌")
        self.grant_audio(self.clip_b, "B-lease")
        self.release_iteration()

        await self.wait_for(lambda: self.registry.get(A)["state"] == "closed")
        await self.wait_primed(self.phase_calls + 2)
        self.assertEqual(self.registry.get(B)["state"], "live")
        self.assertEqual(self.state.meeting_instance_id(), B)
        self.assertTrue(self.state.snapshot()["meeting"]["running"])
        self.assertEqual(self.state.snapshot()["program"]["data"]["name"], "B场名牌")
        self.assert_audio_kept(self.clip_b, "B-lease")
        self.assertEqual(self.revoke_calls, 0)

    async def test_new_meeting_started_during_media_release_is_preserved(self):
        rec_a = self.registry.create(instance_id=A, program_session_id=SESSION)
        self.runner.brain = self.brain("discussing", SESSION, A)
        self.start_loop()
        await self.wait_primed()
        await self.publish(rec_a, running=True, state="discussing")
        await self.set_title("A场名牌")
        self.grant_audio(self.clip_a, "A-lease")
        peer = SlowPeer()
        hold = {"peer": peer, "timer": SimpleNamespace(cancel=lambda: None)}
        self.bridge.media_viewer = peer
        self.bridge._media_hold = hold

        self.runner.brain.state = "closed"
        await self.wait_for(peer.enter.is_set)
        # B starts while old cleanup is awaiting peer release.
        rec_b = self.registry.create(instance_id=B, program_session_id=SESSION)
        self.runner.brain = self.brain("discussing", SESSION, B)
        self.runner.started_at = 2
        await self.publish(rec_b, running=True, state="discussing")
        await self.set_title("B场名牌")
        self.grant_audio(self.clip_b, "B-lease")
        peer.release.set()

        await self.wait_for(lambda: peer.closed)
        await self.wait_primed(self.phase_calls + 3)
        self.assertEqual(self.registry.get(A)["state"], "closed")
        self.assertEqual(self.registry.get(B)["state"], "live")
        self.assertEqual(self.state.meeting_instance_id(), B)
        self.assertTrue(self.state.snapshot()["meeting"]["running"])
        self.assertEqual(self.state.snapshot()["program"]["data"]["name"], "B场名牌")
        self.assert_audio_kept(self.clip_b, "B-lease")

    async def test_new_meeting_started_during_old_publish_is_preserved(self):
        rec_a = self.registry.create(instance_id=A, program_session_id=SESSION)
        self.runner.brain = self.brain("discussing", SESSION, A)
        self.start_loop()
        await self.wait_primed()
        await self.publish(rec_a, running=True, state="discussing")
        await self.set_title("A场名牌")
        self.grant_audio(self.clip_a, "A-lease")

        self.broadcast_entered.clear()
        self.broadcast_gate = asyncio.Event()
        self.runner.brain.state = "closed"
        await self.wait_for(self.broadcast_entered.is_set)
        # B starts while the old closed snapshot is still broadcasting.
        self.registry.create(instance_id=B, program_session_id=SESSION)
        self.runner.brain = self.brain("discussing", SESSION, B)
        self.runner.started_at = 2
        self.state.update_meeting({"running": True, "state": "discussing",
                                   "instance_id": B, "program_session_id": SESSION})
        await self.set_title("B场名牌")
        self.grant_audio(self.clip_b, "B-lease")
        gate = self.broadcast_gate
        self.broadcast_gate = None
        gate.set()

        await self.wait_for(lambda: self.bridge.stage_audio.lease == "B-lease")
        await self.wait_primed(self.phase_calls + 3)
        self.assertEqual(self.registry.get(A)["state"], "closed")
        self.assertEqual(self.registry.get(B)["state"], "live")
        self.assertEqual(self.state.meeting_instance_id(), B)
        self.assertTrue(self.state.snapshot()["meeting"]["running"])
        self.assertEqual(self.state.snapshot()["program"]["data"]["name"], "B场名牌")
        self.assert_audio_kept(self.clip_b, "B-lease")

    async def test_normal_natural_end_clears_exactly_once(self):
        self.registry.create(instance_id=A, program_session_id=SESSION)
        brain = self.brain("discussing", SESSION, A)
        self.runner.brain = brain
        self.start_loop()
        await self.wait_primed()
        await self.publish(self.registry.get(A), running=True, state="discussing")
        await self.set_title("A场名牌")
        self.grant_audio(self.clip_a, "A-lease")

        brain.state = "closed"
        await self.wait_for(
            lambda: self.registry.get(A)["state"] == "closed"
            and self.state.snapshot()["meeting"]["state"] == "closed")
        await self.wait_primed(self.phase_calls + 4)

        self.assertEqual(self.revoke_calls, 1)
        self.assertIsNone(self.bridge.stage_audio.clip)
        self.assertIsNone(self.bridge.stage_audio.lease)
        snapshot = self.state.snapshot()
        self.assertEqual(snapshot["meeting"]["instance_id"], A)
        self.assertFalse(snapshot["meeting"]["running"])
        self.assertEqual(snapshot["program"]["scene"], "avatar_live")
        closed_updates = [u for u in self.updates
                          if u.get("instance_id") == A and u.get("state") == "closed"]
        self.assertEqual(len(closed_updates), 1)


if __name__ == "__main__":
    unittest.main()
