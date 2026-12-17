"""The omnitts -> kuntai hand-off must ask the operator before changing voice.

Live config is `tts: omnitts`; the first voice-changing step is OmniTTS giving up
and delegating to the KuntaiTTS chain. That boundary is what these tests pin.
"""
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tts import omnitts as omni_mod  # noqa: E402
from tts import status as tts_status  # noqa: E402
from tts.base_tts import State  # noqa: E402
from tts.voice_switch import VoiceSwitchGate  # noqa: E402


class FakeFallback:
    def __init__(self):
        self.calls = []
        self.state = None

    def txt_to_audio(self, msg):
        self.calls.append(msg)


class OmniGateTest(unittest.TestCase):
    def setUp(self):
        tts_status.mark_ok()
        self.plugin = omni_mod.OmniTTS.__new__(omni_mod.OmniTTS)
        self.plugin.state = State.RUNNING
        self.plugin.parent = object()
        self.plugin.opt = types.SimpleNamespace(REF_FILE="zh_meet_m01")
        self.plugin.fallback = FakeFallback()

    def tearDown(self):
        tts_status.mark_ok()

    def test_guarded_opening_never_substitutes_a_different_voice(self):
        with patch.object(omni_mod.voice_switch, "get_gate", side_effect=AssertionError("no switch")):
            self.plugin._use_fallback(("欢迎各位", {"tts": {"hold_opening_voice": True}}))
        self.assertEqual(self.plugin.fallback.calls, [])
        self.assertIn("未播", tts_status.last_error())

    def test_never_policy_blocks_the_voice_change(self):
        gate = VoiceSwitchGate(policy="never")
        with patch.object(omni_mod, "voice_switch", types.SimpleNamespace(get_gate=lambda: gate),
                          create=True):
            self.plugin._use_fallback(("浣犲ソ", {}))
        self.assertEqual(self.plugin.fallback.calls, [], "fallback must not speak")
        self.assertIsNotNone(tts_status.last_error(), "the page must show why nothing played")

    def test_ask_times_out_and_speaks_by_default(self):
        gate = VoiceSwitchGate(policy="ask", wait_seconds=0.05, on_timeout="speak")
        with patch.object(omni_mod, "voice_switch", types.SimpleNamespace(get_gate=lambda: gate),
                          create=True):
            self.plugin._use_fallback(("浣犲ソ", {}))
        self.assertEqual(len(self.plugin.fallback.calls), 1)
        self.assertEqual(self.plugin.fallback.state, State.RUNNING)

    def test_approved_switch_delegates(self):
        gate = VoiceSwitchGate(policy="ask", wait_seconds=0.05, on_timeout="skip")
        gate._approved = True
        with patch.object(omni_mod, "voice_switch", types.SimpleNamespace(get_gate=lambda: gate),
                          create=True):
            self.plugin._use_fallback(("浣犲ソ", {}))
        self.assertEqual(len(self.plugin.fallback.calls), 1)

    def test_declined_switch_keeps_voice(self):
        gate = VoiceSwitchGate(policy="ask", wait_seconds=0.05, on_timeout="skip")
        with patch.object(omni_mod, "voice_switch", types.SimpleNamespace(get_gate=lambda: gate),
                          create=True):
            self.plugin._use_fallback(("浣犲ソ", {}))
        self.assertEqual(self.plugin.fallback.calls, [])


if __name__ == "__main__":
    unittest.main()
