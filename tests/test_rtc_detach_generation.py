"""A late disconnect must never remove a new receiver for the same programme."""
import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from aiortc import AudioStreamTrack, VideoStreamTrack
from aiortc.contrib.media import MediaRelay
from server.rtc_manager import RTCManager
from server.session_manager import session_manager
from server.stage_media import StageViewer


class SlowClose(StageViewer):
    def __init__(self):
        super().__init__()
        self.started = asyncio.Event()
        self.proceed = asyncio.Event()

    async def close(self):
        self.started.set()
        await self.proceed.wait()
        await super().close()


class DetachFence(unittest.IsolatedAsyncioTestCase):
    def managed_patch(self, patcher):
        patcher.start()
        self.addCleanup(patcher.stop)

    async def scenario(self, expired=False):
        sid = "same-live-programme"
        manager = RTCManager(SimpleNamespace(stun=""))
        manager.detach_grace = manager.meeting_grace = .02
        # The avatar and actual Device/Sink are synthetic; peer grouping, strict
        # resume, cancellation of idle GC and detach are the production methods.
        avatar = SimpleNamespace(opt=SimpleNamespace(), msgqueues=[])
        avatar.add_msgqueue = avatar.msgqueues.append
        self.managed_patch(patch.object(session_manager,"sessions",{sid:avatar}))
        self.managed_patch(patch.object(manager,"_meeting_active_session",return_value=None))
        manager.close_session=AsyncMock()
        player=SimpleNamespace(audio=AudioStreamTrack(),video=VideoStreamTrack())
        self.managed_patch(patch.object(manager,"_ensure_program",return_value={"player":player,"relay":MediaRelay()}))
        old, last, successor = SlowClose(), StageViewer(), StageViewer()
        self.addCleanup(manager._cancel_release,sid)
        for peer, viewer in ((old,"old-primary"),(last,"last-old-viewer")):
            manager._track_peer(sid,peer,viewer,"stage")
            manager._peer_connected[peer] = not expired or peer is not old
        old_task=asyncio.create_task(manager._detach_peer(sid,old,expired=expired))
        await asyncio.wait_for(old.started.wait(),1)
        try:
            # Last old viewer retires the old group. The same programme reconnects
            # before the earlier cleanup finishes; no fresh session is created.
            await manager._detach_peer(sid,last)
            self.assertNotIn(sid,manager.pcs_by_session)
            got,_=await manager.open_stage_stream(successor,"live-primary",sid,resume_only=True)
            self.assertEqual(got,sid)
            self.assertEqual(manager.pcs_by_session[sid],{successor})
        finally:
            old.proceed.set()
            await asyncio.wait_for(old_task,1)
        try:
            await asyncio.sleep(.06)
            manager.close_session.assert_not_awaited()
            self.assertEqual(manager.pcs_by_session.get(sid),{successor})
            self.assertNotIn(sid,manager._release_timers)
            self.assertFalse(successor.closed.is_set())
        finally:
            await manager._discard_datachannel(successor,avatar)
            await successor.close()
            for track in (player.audio,player.video):
                track.stop()

    async def test_slow_old_detach_does_not_collect_reconnected_programme(self):
        await self.scenario()

    async def test_unconnected_old_timeout_does_not_close_live_successor(self):
        await self.scenario(expired=True)

