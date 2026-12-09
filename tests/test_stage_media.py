"""The public stage must receive decodable programme media without a UDP path."""
import io
import unittest
from fractions import Fraction

import av
import numpy as np

from server.stage_media import StageMux


class StageMuxTest(unittest.TestCase):
    def test_real_video_starts_with_sparse_audio_and_clock_keeps_running(self):
        mux = StageMux()
        chunks = []
        original = av.VideoFrame.from_ndarray(np.zeros((90, 160, 3), np.uint8), format="rgb24")
        original.pts = 1234
        original.time_base = Fraction(1, 90000)
        for i in range(60):
            samples = []
            if 15 <= i < 45:
                for j in range(round((i + 1) * 5 / 3) - round(i * 5 / 3)):
                    pcm = (np.sin(np.arange(320) * .2) * 9000).astype("int16")[None, :]
                    frame = av.AudioFrame.from_ndarray(pcm, format="s16", layout="mono")
                    frame.sample_rate = 16000
                    samples.append(frame)
            chunks.append(mux.push(original, samples, i / 30))
        chunks.append(mux.close())
        self.assertEqual(original.pts, 1234, "must not rewrite the shared WebRTC frame")
        self.assertIn(b"moof", b"".join(chunks[:15]), "idle audio must not block first picture")
        media = b"".join(chunks)
        with av.open(io.BytesIO(media)) as demux:
            frames = list(demux.decode(video=0))
        self.assertEqual(len(frames), 60)
        self.assertEqual((frames[0].width, frames[0].height), (160, 90))
        with av.open(io.BytesIO(media)) as demux:
            audio = list(demux.decode(audio=0))
        self.assertGreater(max(np.abs(f.to_ndarray()).max() for f in audio), .05)
        self.assertLess(abs(float(frames[-1].time) - float(audio[-1].time)), .15)
