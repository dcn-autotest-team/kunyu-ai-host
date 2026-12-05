"""无麦克风降级为“仅系统回放”的回归测试。"""
import sys
import unittest
from unittest.mock import patch

from capture_app import capture_app as mod


class LoopbackOnlyTest(unittest.TestCase):
    def test_no_mic_flag_parsed(self):
        cfg = mod.config_from_args(mod.build_arg_parser().parse_args(["--no-mic"]))
        self.assertTrue(cfg.no_mic)

    def test_resolve_falls_back_when_mic_missing(self):
        fake_loop = object()
        with patch.object(sys, "platform", "win32"), \
             patch.object(mod, "_soundcard_module", return_value=object()), \
             patch.object(mod, "_resolve_mic", side_effect=RuntimeError("no mic")), \
             patch.object(mod, "_resolve_loopback", return_value=fake_loop):
            devices = mod.resolve_devices(mod.CaptureConfig())
        self.assertIsNone(devices.mic)
        self.assertEqual(devices.loopback, fake_loop)
        self.assertIn("仅系统回放", devices.mic_name)
        self.assertIn("打断不可用", devices.note)

    def test_resolve_no_mic_uses_loopback_directly(self):
        fake_loop = object()
        with patch.object(sys, "platform", "win32"), \
             patch.object(mod, "_soundcard_module", return_value=object()), \
             patch.object(mod, "_resolve_loopback", return_value=fake_loop), \
             patch.object(mod, "_resolve_mic") as resolve_mic:
            devices = mod.resolve_devices(mod.CaptureConfig(no_mic=True))
        self.assertIsNone(devices.mic)
        self.assertEqual(devices.loopback, fake_loop)
        resolve_mic.assert_not_called()

    def test_pair_reads_loopback_as_output_without_mic(self):
        class Rec:
            def __init__(self, val): self.val = val
            def record(self, numframes): return [self.val] * numframes
        pair = mod._SoundcardPair(None, object(), 16000, 320)
        pair.mic_rec = None
        pair.ref_rec = Rec(0.25)
        self.__class__  # noqa
        mic, ref = pair.read(320)
        self.assertIsNone(ref)
        self.assertEqual(mic.shape, (320,))
        self.assertAlmostEqual(float(mic[0]), 0.25, places=5)


if __name__ == "__main__":
    unittest.main()
