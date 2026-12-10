"""Exercise the production HTTPS pump and real H.264/AAC with a controlled arrival clock."""
import asyncio
import io
import unittest
from fractions import Fraction
from types import SimpleNamespace
from unittest.mock import patch

import av
import numpy as np

from server import stage_media


class _Track:
    def __init__(self):
        self.frames = asyncio.Queue()
        self.requested = asyncio.Queue()

    async def recv(self):
        self.requested.put_nowait(None)
        return await self.frames.get()

    async def push(self, frame):
        self.frames.put_nowait(frame)
        # The pump requested another frame: the last one has been processed.
        await self.requested.get()


class _AsyncioClock:
    """Override only the pump's observation clock, not asyncio deadlines or task scheduling."""
    def __init__(self, loop):
        self.epoch = 40.0
        self.loop = SimpleNamespace(time=lambda: self.epoch, run_in_executor=loop.run_in_executor)

    def get_running_loop(self):
        return self.loop

    def __getattr__(self, key):
        return getattr(asyncio, key)


async def _markers(first_video_tick):
    audio, video, closed = _Track(), _Track(), asyncio.Event()
    peer = SimpleNamespace(tracks={"video": video, "audio": audio}, closed=closed,
                           channel=SimpleNamespace(queue=asyncio.Queue()))
    chunks = []

    async def send(data):
        chunks.append(data)

    socket = SimpleNamespace(send_bytes=send, receive=asyncio.Event().wait)
    clock = _AsyncioClock(asyncio.get_running_loop())
    with patch.object(stage_media, "asyncio", clock):
        task = asyncio.create_task(stage_media._pump(socket, peer))
        async def drive():
            await asyncio.gather(audio.requested.get(), video.requested.get())
            for tick in range(140):
                clock.epoch = 40.0 + tick / 50
                # The early tone precedes the late picture. Do not discard it to hide the skew.
                audible = (10 <= tick < 20 or 60 <= tick < 74)
                values = (np.sin((np.arange(320) + tick * 320) * 2 * np.pi * 550 / 16000)
                          * (10000 if audible else 0)).astype("int16")[None, :]
                frame = av.AudioFrame.from_ndarray(values, format="s16", layout="mono")
                frame.sample_rate, frame.pts, frame.time_base = 16000, tick * 320, Fraction(1, 16000)
                await audio.push(frame)
                if tick >= first_video_tick and tick % 2 == 0:
                    rgb = np.zeros((72, 96, 3), np.uint8)
                    if 60 <= tick < 74:  # Same source instant as the second tone.
                        rgb[:, :, 1] = 236
                    await video.push(av.VideoFrame.from_ndarray(rgb, format="rgb24"))
        try:
            await asyncio.wait_for(drive(), timeout=8)
        finally:
            closed.set()
            await task

    media = b"".join(chunks)
    with av.open(io.BytesIO(media)) as source:
        green = next(frame.time for frame in source.decode(video=0)
                     if frame.to_ndarray(format="rgb24")[:, :, 1].mean() > 125)
    heard = []
    with av.open(io.BytesIO(media)) as source:
        for frame in source.decode(audio=0):
            indices = np.flatnonzero(np.abs(frame.to_ndarray().reshape(-1)) > 0.12)
            if len(indices):
                heard.append(frame.time + indices[0] / frame.sample_rate)
    starts = [t for i, t in enumerate(heard) if i == 0 or t - heard[i - 1] > 0.25]
    return green, starts


class StageMediaStartupEpoch(unittest.IsolatedAsyncioTestCase):
    async def check_markers(self, delay):
        green, tones = await _markers(delay)
        self.assertEqual(len(tones), 2, "both tones, including the early one, must survive")
        self.assertAlmostEqual(tones[1] - tones[0], 1.0, delta=.065)
        # Allow an AAC frame plus video quantisation; this is not a venue SLA.
        self.assertAlmostEqual(green, tones[1], delta=.11,
                               msg=f"video={green:.3f}s audio={tones[1]:.3f}s delay={delay/50:.3f}s")

    async def test_simultaneous_tracks(self):
        await self.check_markers(0)

    async def test_first_video_400ms_after_audio(self):
        await self.check_markers(20)

    async def test_first_video_800ms_after_audio(self):
        await self.check_markers(40)


if __name__ == "__main__":
    unittest.main()
