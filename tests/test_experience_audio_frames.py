"""Unit checks for raw receiver PCM observations using synthetic AV frames."""
from fractions import Fraction
import unittest

from av import AudioFrame
import numpy as np

from tests.tools.run_host_scenario import Recorder, pcm_frame_observation


class AudioFrameEvidenceTest(unittest.TestCase):
    def test_packed_stereo_reports_sample_index_per_channel(self):
        pcm = np.array([[0, 0, 0, 100, 0, -800, 900, 0]], dtype=np.int16)
        frame = AudioFrame.from_ndarray(pcm, format="s16", layout="stereo")
        frame.sample_rate = 48000
        frame.pts = 960
        frame.time_base = Fraction(1, 48000)

        result = pcm_frame_observation(frame, pcm, received_ns=123456789)

        self.assertEqual(result["received_ns"], 123456789)
        self.assertEqual(result["first_above_threshold_sample"], 2)
        self.assertEqual(result["channels"], 2)
        self.assertEqual(result["samples"], 4)
        self.assertEqual(result["pts"], 960)
        self.assertEqual(result["time_base"], "1/48000")

    def test_planar_stereo_preserves_opposite_sign_audio(self):
        pcm = np.array([[0.0, 0.15, 0.0], [0.0, -0.15, 0.0]], dtype=np.float32)
        frame = AudioFrame.from_ndarray(pcm, format="fltp", layout="stereo")
        frame.sample_rate = 48000

        result = pcm_frame_observation(frame, pcm, received_ns=7)

        self.assertEqual(result["first_above_threshold_sample"], 1)
        self.assertGreater(result["rms"], 0)

    def test_unsigned_silence_has_no_onset(self):
        pcm = np.full((1, 12), 128, dtype=np.uint8)
        frame = AudioFrame.from_ndarray(pcm, format="u8", layout="mono")
        frame.sample_rate = 16000

        result = pcm_frame_observation(frame, pcm, received_ns=11)

        self.assertIsNone(result["first_above_threshold_sample"])
        self.assertEqual(result["rms"], 0)

    def test_recorder_retains_frames_and_pcm_observation_is_optional(self):
        pcm = np.array([[0, 512]], dtype=np.int16)
        frame = AudioFrame.from_ndarray(pcm, format="s16", layout="mono")
        frame.sample_rate = 16000
        legacy = Recorder()
        observed = Recorder(capture_pcm_timing=True)

        legacy.add(frame)
        observed.add(frame)

        self.assertIsNone(legacy.pcm_timing)
        self.assertEqual(len(legacy.frames), len(observed.frames))
        self.assertEqual(observed.pcm_timing[0]["first_above_threshold_sample"], 1)
        self.assertGreater(observed.pcm_timing[0]["received_ns"], 0)


if __name__ == "__main__":
    unittest.main()
