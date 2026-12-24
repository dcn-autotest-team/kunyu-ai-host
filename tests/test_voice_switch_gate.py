"""Tests for the operator-gated voice switch (tts/voice_switch.py).

The switch is the difference between "the host changed voice without telling
anyone" and "the operator was asked and chose". These tests pin every branch:
auto, never, approve, decline, timeout-with-speak, timeout-with-skip, and the
integration point in tts/kuntai.py.
"""
import sys
import threading
import time
import types
import unittest
from pathlib import Path
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tts import kuntai as kuntai_mod  # noqa: E402
from tts.base_tts import State  # noqa: E402
from tts.voice_switch import VoiceSwitchGate  # noqa: E402


class GatePolicyTest(unittest.TestCase):
    def test_auto_switches_without_asking(self):
        gate = VoiceSwitchGate(policy="auto", wait_seconds=0.05)
        self.assertTrue(gate.allow("8002 down"))
        self.assertFalse(gate.snapshot()["pending"])
        self.assertEqual(gate.snapshot()["policy"], "auto")

    def test_never_keeps_the_voice(self):
        gate = VoiceSwitchGate(policy="never", wait_seconds=0.05)
        self.assertFalse(gate.allow("8002 down"))
        self.assertEqual(gate.snapshot()["requests"], 0)

    def test_unknown_policy_falls_back_to_ask(self):
        gate = VoiceSwitchGate(policy="whatever", wait_seconds=0.05)
        self.assertEqual(gate.policy, "ask")


class GateAskTest(unittest.TestCase):
    def test_approve_unblocks_the_caller(self):
        gate = VoiceSwitchGate(policy="ask", wait_seconds=2.0)
        result = {}

        def caller():
            result["allow"] = gate.allow("8002 down")

        thread = threading.Thread(target=caller)
        thread.start()
        deadline = time.time() + 2.0
        while time.time() < deadline and not gate.snapshot()["pending"]:
            time.sleep(0.01)
        self.assertTrue(gate.snapshot()["pending"], "a request must be pending")
        self.assertTrue(gate.resolve(True))
        thread.join(timeout=3.0)
        self.assertTrue(result.get("allow"))
        self.assertTrue(gate.approved)
        self.assertEqual(gate.snapshot()["approvals"], 1)
        self.assertFalse(gate.snapshot()["pending"])

    def test_decline_keeps_voice_and_cools_down(self):
        gate = VoiceSwitchGate(policy="ask", wait_seconds=2.0, deny_cooldown=60.0)
        result = {}

        def caller():
            result["allow"] = gate.allow("8002 down")

        thread = threading.Thread(target=caller)
        thread.start()
        deadline = time.time() + 2.0
        while time.time() < deadline and not gate.snapshot()["pending"]:
            time.sleep(0.01)
        self.assertTrue(gate.resolve(False))
        thread.join(timeout=3.0)
        self.assertFalse(result.get("allow"))
        snapshot = gate.snapshot()
        self.assertFalse(snapshot["approved"])
        self.assertGreater(snapshot["deny_cooldown_s"], 0)
        # During the cooldown the caller must not raise a new request.
        self.assertFalse(gate.allow("8002 down"))
        self.assertEqual(gate.snapshot()["requests"], 1)

    def test_timeout_defaults_to_speaking(self):
        gate = VoiceSwitchGate(policy="ask", wait_seconds=0.05, on_timeout="speak")
        self.assertTrue(gate.allow("8002 down"))
        snapshot = gate.snapshot()
        self.assertEqual(snapshot["timeouts"], 1)
        self.assertTrue(snapshot["approved"])

    def test_timeout_can_be_configured_to_skip(self):
        gate = VoiceSwitchGate(policy="ask", wait_seconds=0.05, on_timeout="skip")
        self.assertFalse(gate.allow("8002 down"))
        self.assertEqual(gate.snapshot()["timeouts"], 1)
        self.assertFalse(gate.approved)

    def test_resolve_without_pending_is_rejected(self):
        gate = VoiceSwitchGate(policy="ask", wait_seconds=0.05)
        self.assertFalse(gate.resolve(True))

    def test_abort_pending_cancels_without_cooldown(self):
        # #923：显式重试时取消等待中的换音色询问，不冷却兜底、不阻塞 TTS 线程。
        gate = VoiceSwitchGate(policy="ask", wait_seconds=5.0, deny_cooldown=60.0)
        result = {}

        def caller():
            result["allow"] = gate.allow("8002 down")

        thread = threading.Thread(target=caller)
        thread.start()
        deadline = time.time() + 2.0
        while time.time() < deadline and not gate.snapshot()["pending"]:
            time.sleep(0.01)
        self.assertTrue(gate.snapshot()["pending"])
        self.assertTrue(gate.abort_pending())
        thread.join(timeout=1.5)
        self.assertFalse(thread.is_alive(), "abort must wake the waiting TTS thread")
        self.assertFalse(result.get("allow"))
        snapshot = gate.snapshot()
        self.assertFalse(snapshot["pending"])
        self.assertFalse(snapshot["approved"])
        self.assertEqual(snapshot["deny_cooldown_s"], 0.0)
        self.assertEqual(snapshot["timeouts"], 0)
        self.assertFalse(gate.abort_pending())

    def test_reset_clears_approval(self):
        gate = VoiceSwitchGate(policy="ask", wait_seconds=0.05)
        gate.allow("8002 down")  # times out -> approved
        self.assertTrue(gate.approved)
        gate.reset()
        self.assertFalse(gate.approved)


class KuntaiIntegrationTest(unittest.TestCase):
    def _plugin(self):
        plugin = kuntai_mod.KuntaiTTS.__new__(kuntai_mod.KuntaiTTS)
        plugin.opt = types.SimpleNamespace(REF_FILE="zh_meet_m01")
        plugin.parent = object()
        plugin._fallback = None
        plugin._edge_tts = object()
        plugin._edge_notice_logged = False
        plugin._last_primary_error = "8002 down"
        plugin.state = State.RUNNING
        plugin._speak_with = lambda backend, text, event: 1
        plugin._edge = lambda: plugin._edge_tts
        return plugin

    def test_never_policy_drops_the_sentence_without_touching_edge(self):
        plugin = self._plugin()
        gate = VoiceSwitchGate(policy="never")
        with patch.object(kuntai_mod.voice_switch, "get_gate", return_value=gate):
            self.assertFalse(plugin._speak_fallback("你好", {}))
        self.assertFalse(plugin._edge_notice_logged)

    def test_approved_switch_speaks_with_edge(self):
        plugin = self._plugin()
        gate = VoiceSwitchGate(policy="ask", wait_seconds=0.05, on_timeout="speak")
        with patch.object(kuntai_mod.voice_switch, "get_gate", return_value=gate):
            self.assertTrue(plugin._speak_fallback("你好", {}))
        self.assertEqual(kuntai_mod.current_backend(), "edge")
        self.assertTrue(plugin._edge_notice_logged)

    def test_sense_gate_still_off_when_no_key(self):
        plugin = self._plugin()
        with patch("utils.sensetime.get_api_key", side_effect=RuntimeError("no key")):
            kuntai_mod.reset_sense_available(None)
            self.assertIsNone(plugin._sense())
        kuntai_mod.reset_sense_available(None)


if __name__ == "__main__":
    unittest.main()
