import asyncio
import threading
import unittest

import numpy as np
from av import AudioFrame
from aiortc.mediastreams import MediaStreamError

from server.webrtc import PlayerStreamTrack


class Player:
    def __init__(self):
        self.events = []

    def _start(self, track):
        pass

    def _stop(self, track):
        pass

    def notify(self, event):
        self.events.append(event)


def packet(value):
    frame = AudioFrame.from_ndarray(np.full((1, 320), value, np.int16), format="s16", layout="mono")
    frame.sample_rate = 16000
    return frame


class WebRTCAudioTailTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.player = Player()
        self.track = PlayerStreamTrack(self.player, "audio")
        self.addCleanup(self.track.stop)

    async def test_end_drains_transport_then_returns_to_idle(self):
        with self.assertRaises(asyncio.TimeoutError):
            await asyncio.wait_for(self.track.recv(), .04)
        self.track.enqueue(packet(42), {"status": "end"})
        last = await self.track.recv()
        count = 0
        while count < 40:
            try:
                pad = await asyncio.wait_for(self.track.recv(), .12)
            except asyncio.TimeoutError:
                break
            self.assertFalse(np.any(pad.to_ndarray()))
            self.assertEqual((pad.samples, pad.sample_rate), (320, 16000))
            self.assertGreater(pad.pts, last.pts)
            last = pad
            count += 1
        self.assertGreaterEqual(count, 16)
        self.assertLess(count, 40)
        self.assertEqual(self.player.events, [{"status": "end"}])

    async def test_real_audio_preempts_tail_even_while_waiting_for_tick(self):
        self.track.enqueue(packet(42), {"status": "end"})
        await self.track.recv()
        entered, resume = asyncio.Event(), asyncio.Event()
        timestamp = self.track.next_timestamp
        async def tick():
            entered.set()
            await resume.wait()
            return await timestamp()
        self.track.next_timestamp = tick
        pending = asyncio.create_task(self.track.recv())
        try:
            await asyncio.wait_for(entered.wait(), .15)
            self.track.enqueue(packet(17), {"status": "start"})
            resume.set()
            frame = await asyncio.wait_for(pending, .2)
            self.assertTrue(np.all(frame.to_ndarray() == 17))
            self.assertEqual(self.player.events, [{"status": "end"}, {"status": "start"}])
            with self.assertRaises(asyncio.TimeoutError):
                await asyncio.wait_for(self.track.recv(), .05)
        finally:
            resume.set()
            pending.cancel()
            await asyncio.gather(pending, return_exceptions=True)

    async def test_interrupt_after_start_drains_without_replaying_old_events(self):
        self.track.enqueue(packet(13), {"status": "start"})
        await self.track.recv()
        self.track.enqueue(packet(29), {"status": "end"})
        self.track.flush_pending()
        silence = await asyncio.wait_for(self.track.recv(), .15)
        self.assertFalse(np.any(silence.to_ndarray()))
        self.assertEqual(self.player.events, [{"status": "start"}])
        self.track.stop()
        with self.assertRaises(MediaStreamError):
            await self.track.recv()

    async def test_notify_runs_outside_queue_lock(self):
        lock_free = []
        holder = []

        class NotifyPlayer(Player):
            def notify(self, event):
                acquired = holder[0]._queue_lock.acquire(blocking=False)
                lock_free.append(acquired)
                if acquired:
                    holder[0]._queue_lock.release()
                super().notify(event)

        track = PlayerStreamTrack(NotifyPlayer(), "audio")
        holder.append(track)
        self.addCleanup(track.stop)
        track.enqueue(packet(7), {"status": "start"})
        await asyncio.wait_for(track.recv(), 1)
        self.assertEqual(lock_free, [True])

    async def test_stop_drains_queue_under_queue_lock(self):
        track = PlayerStreamTrack(Player(), "audio")
        track.enqueue(packet(1))
        self.assertTrue(track._queue_lock.acquire())
        stopped = threading.Event()

        def run_stop():
            track.stop()
            stopped.set()

        thread = threading.Thread(target=run_stop)
        thread.start()
        try:
            await asyncio.sleep(0.05)
            self.assertFalse(stopped.is_set())
        finally:
            track._queue_lock.release()
        await asyncio.to_thread(thread.join, 2)
        self.assertTrue(stopped.is_set())
