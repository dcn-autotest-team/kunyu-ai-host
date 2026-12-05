"""收音设备打不开时要立刻报错，不能启动一个听不见的主持人。"""
import unittest
from unittest.mock import patch

from host import audio_capture


class CaptureStartupTest(unittest.TestCase):
    @unittest.skipIf(audio_capture.sc is None, "soundcard not available in this environment")
    def test_missing_microphone_fails_fast_with_actionable_hint(self):
        capture = audio_capture.MicrophoneCapture(lambda pcm: None)
        with patch.object(
            audio_capture.sc,
            "default_microphone",
            side_effect=RuntimeError("Error 0x80070490"),
        ):
            with self.assertRaisesRegex(RuntimeError, "电脑声音"):
                capture.start()

    @unittest.skipIf(audio_capture.sc is None, "soundcard not available in this environment")
    def test_missing_speaker_fails_fast(self):
        capture = audio_capture.LoopbackCapture(lambda pcm: None)
        with patch.object(audio_capture.sc, "default_speaker", return_value=None):
            with self.assertRaisesRegex(RuntimeError, "扬声器"):
                capture.start()

    def test_missing_wav_fails_fast(self):
        feeder = audio_capture.WavFeeder("no-such-file.wav", lambda pcm: None)
        with self.assertRaisesRegex(RuntimeError, "不存在"):
            feeder.start()


if __name__ == "__main__":
    unittest.main()
