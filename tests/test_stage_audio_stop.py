"""Cancellation is scoped to one pending announcement, not the whole show."""
import asyncio
import unittest
from unittest.mock import patch

from server import programme_routes
from tests import test_stage_audio_reminders as reminders


class StageStopTest(unittest.IsolatedAsyncioTestCase):
    # Same real aiohttp routes, lease and primary WebSocket as the original suite.
    asyncSetUp = reminders.StageAudioTest.asyncSetUp
    headers = reminders.StageAudioTest.headers
    receive = reminders.StageAudioTest.receive
    ack = reminders.StageAudioTest.ack
    send_file = reminders.StageAudioTest.send_file

    def paired(self):
        h = self.headers()
        h["X-Show-Command-Id"] = "notice:" + h["X-Show-Command-Id"]
        return h

    async def stop(self, h, ack=True):
        task = asyncio.create_task(self.client.post("/api/show/stage-audio/stop", headers=h))
        cmd = await self.receive("stage_audio_stop")
        await self.ack(cmd, {"stopped": ack})
        return await task

    async def test_stop_arrives_before_buffered_wav(self):
        h = self.paired()
        self.assertEqual((await self.stop(h)).status, 200)
        # A proxy may deliver a small cancellation before the large upload.
        pending = asyncio.create_task(self.send_file(headers=h))
        try:
            result = await asyncio.wait_for(pending, 1)
            self.assertEqual(result.status, 409)
            self.assertEqual((await result.json())["code"], "cancelled")
        finally:
            self.assertIsNone(self.bridge.stage_audio.clip)

    async def test_stop_aborts_synthesis_and_releases_lane(self):
        entered, cancelled, resume = asyncio.Event(), asyncio.Event(), asyncio.Event()

        async def synth(*args, **kwargs):
            entered.set()
            try:
                await resume.wait()
            except asyncio.CancelledError:
                cancelled.set()
                raise
            return reminders.wav(), "v", "audio/wav"

        h = self.paired()
        with patch.object(programme_routes, "_synth_wav", synth):
            play = asyncio.create_task(self.client.post("/api/show/stage-audio", headers=h, json={"text": "提醒"}))
            try:
                await asyncio.wait_for(entered.wait(), 1)
                self.assertEqual((await self.stop(h)).status, 200)
                await asyncio.wait_for(cancelled.wait(), 1)
            finally:
                resume.set()
                self.assertEqual((await play).status, 409)
            self.assertFalse(self.bridge.stage_audio.busy)
            self.assertIsNone(self.bridge.stage_audio.clip)

    async def test_late_start_ack_cannot_revive_cancelled_or_unblock_other_play(self):
        before = self.state.snapshot()
        h = self.paired()
        first = asyncio.create_task(self.send_file(headers=h))
        old = await self.receive("stage_audio_play")
        self.assertEqual((await self.stop(h)).status, 200)
        second = asyncio.create_task(self.send_file(headers=self.paired()))
        try:
            current = await asyncio.wait_for(self.receive("stage_audio_play"), 1)
        finally:
            await self.ack(old, {"started": True})
            self.assertEqual((await first).status, 409)
        self.assertGreater(current["args"]["generation"], old["args"]["generation"])
        await self.ack(current, {"started": True})
        self.assertEqual((await second).status, 200)
        self.assertEqual(self.bridge.stage_audio.clip[0], current["args"]["clip_id"])
        self.assertEqual((await self.stop(self.headers())).status, 200)
        after = self.state.snapshot()
        for key in ("program", "graphic", "revision", "audio"):
            self.assertEqual(before[key], after[key])

    async def test_cancel_of_pending_upload_does_not_stop_another_clip(self):
        first = asyncio.create_task(self.send_file(reminders.wav(5), self.paired()))
        cmd = await self.receive("stage_audio_play")
        await self.ack(cmd, {"started": True})
        self.assertEqual((await first).status, 200)
        h = self.paired()
        stop = await self.client.post("/api/show/stage-audio/stop", headers=h)
        self.assertEqual(stop.status, 409)
        self.assertEqual((await stop.json())["code"], "busy")
        self.assertEqual(self.bridge.stage_audio.clip[0], cmd["args"]["clip_id"])
        self.assertEqual((await self.stop(self.headers())).status, 200)
        late = await self.send_file(headers=h)
        self.assertEqual((await late.json())["code"], "cancelled")

    async def test_invalid_or_duplicate_stop_is_fenced_before_any_effect(self):
        h = self.paired()
        for header, value, status in (("X-Control-Token", "", 401), ("X-Show-Lease", "other", 403),
                                      ("X-Show-Revision", "-1", 409)):
            bad = dict(h)
            bad[header] = value
            self.assertEqual((await self.client.post("/api/show/stage-audio/stop", headers=bad)).status, status)
        first = asyncio.create_task(self.send_file(headers=h))
        cmd = await self.receive("stage_audio_play")
        await self.ack(cmd, {"started": True})
        self.assertEqual((await first).status, 200)
        failed = await self.stop(h, ack=False)
        self.assertEqual((await failed.json())["code"], "not_confirmed")
        duplicate = await self.client.post("/api/show/stage-audio/stop", headers=h)
        self.assertEqual((await duplicate.json())["code"], "duplicate")
