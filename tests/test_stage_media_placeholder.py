import asyncio
import io
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import av

from server import stage_media
from server.stage_media import _pump


class StagePlaceholder(unittest.IsolatedAsyncioTestCase):
    async def test_placeholder_does_not_lock_the_mux_to_two_pixels(self):
        begin = asyncio.get_running_loop().time()
        v = a = 0
        parts = []

        async def video():
            nonlocal v
            await asyncio.sleep(max(0, begin + v / 25 - asyncio.get_running_loop().time()))
            width, height = (2, 2) if v < 6 else (160, 90)
            v += 1
            frame = av.VideoFrame(width, height, "yuv420p")
            for i, plane in enumerate(frame.planes):
                plane.update(bytes([155 if i == 0 else 128]) * plane.buffer_size)
            return frame

        async def audio():
            nonlocal a
            await asyncio.sleep(max(0, begin + a / 50 - asyncio.get_running_loop().time()))
            a += 1
            frame = av.AudioFrame(format="s16", layout="mono", samples=320)
            frame.sample_rate = 16000
            frame.planes[0].update(bytes(frame.planes[0].buffer_size))
            return frame

        done = asyncio.Event()

        async def send_bytes(chunk):
            parts.append(chunk)
            if asyncio.get_running_loop().time() - begin > .90 and len(parts) >= 3:
                done.set()

        ws = SimpleNamespace(send_bytes=send_bytes, receive=done.wait)
        peer = SimpleNamespace(closed=asyncio.Event(), channel=SimpleNamespace(queue=asyncio.Queue()),
                               tracks={kind: SimpleNamespace(recv=recv) for kind, recv in
                                       (("video", video), ("audio", audio))})
        await asyncio.wait_for(_pump(ws, peer), 4)
        with av.open(io.BytesIO(b"".join(parts))) as result:
            frames = list(result.decode(video=0))
        self.assertGreater(len(frames), 5)
        self.assertEqual({(frame.width, frame.height) for frame in frames}, {(160, 90)})


    async def test_placeholders_do_not_keep_a_stalled_picture_alive(self):
        async def placeholder():
            await asyncio.sleep(.01)
            return av.VideoFrame(2, 2, "yuv420p")

        not_done = asyncio.Event()
        peer = SimpleNamespace(closed=not_done, channel=SimpleNamespace(queue=asyncio.Queue()),
                               tracks={"video": SimpleNamespace(recv=placeholder),
                                       "audio": SimpleNamespace(recv=not_done.wait)})
        ws = SimpleNamespace(receive=not_done.wait, send_bytes=AsyncMock())
        real_timed_io = stage_media._timed_io

        async def scaled_timeout(operation, seconds, label):
            return await real_timed_io(operation, .08 if label == "stage video wait expired" else seconds, label)

        with patch.object(stage_media, "_timed_io", side_effect=scaled_timeout):
            with self.assertRaisesRegex(asyncio.TimeoutError, "stage video wait expired"):
                await asyncio.wait_for(_pump(ws, peer), .45)
        ws.send_bytes.assert_not_awaited()

if __name__ == "__main__":
    unittest.main()

