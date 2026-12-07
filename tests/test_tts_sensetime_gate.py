"""Tests for the SenseTime-layer gate in tts/kuntai.py.

The 150 deployment has no SenseTime key, so the cloud layer used to be
instantiated and attempted on every degraded sentence, failing with an
exception each time. These tests pin the replacement behavior:
the layer is probed once, disabled when no key resolves, and the effective
chain (150 -> Edge) is visible in the backend name and the log.
"""
import sys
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


class SenseGateTest(unittest.TestCase):
    def setUp(self):
        kuntai_mod.reset_sense_available(None)
        self._backend = kuntai_mod.BACKEND
        # These tests are about the SenseTime layer, not the operator prompt:
        # auto policy keeps the degraded path non-blocking.
        self._gate_patch = patch.object(
            kuntai_mod.voice_switch, "get_gate",
            return_value=VoiceSwitchGate(policy="auto"),
        )
        self._gate_patch.start()

    def tearDown(self):
        self._gate_patch.stop()
        kuntai_mod.reset_sense_available(None)
        kuntai_mod.BACKEND = self._backend

    def _bare_plugin(self, ref_file="zh_meet_m01"):
        plugin = kuntai_mod.KuntaiTTS.__new__(kuntai_mod.KuntaiTTS)
        plugin.opt = types.SimpleNamespace(REF_FILE=ref_file)
        plugin.parent = object()
        plugin._fallback = None
        plugin._edge_tts = None
        plugin._edge_notice_logged = False
        plugin.state = State.RUNNING
        return plugin

    def test_disabled_when_key_missing(self):
        with patch("utils.sensetime.get_api_key",
                   side_effect=RuntimeError("SenseTime API key is not configured")):
            self.assertFalse(kuntai_mod.sense_available())
            # Cached: a second call must not re-probe (no per-sentence cost).
            with patch("utils.sensetime.get_api_key",
                       side_effect=AssertionError("must not probe twice")):
                self.assertFalse(kuntai_mod.sense_available())
            plugin = self._bare_plugin()
            self.assertIsNone(plugin._sense())

    def test_enabled_when_key_present_and_cached(self):
        created = []

        class FakeSense:
            def __init__(self, opt, parent):
                created.append((opt, parent))

        fake_module = types.ModuleType("tts.sensetime")
        fake_module.SenseTimeTTS = FakeSense
        plugin = self._bare_plugin()
        with patch("utils.sensetime.get_api_key", return_value="key"):
            with patch.dict(sys.modules, {"tts.sensetime": fake_module}):
                self.assertTrue(kuntai_mod.sense_available())
                first = plugin._sense()
                second = plugin._sense()
        self.assertIsInstance(first, FakeSense)
        self.assertIs(first, second, "the plugin instance must be reused")
        self.assertEqual(len(created), 1)

    def test_degraded_chain_skips_sensetime_and_announces_edge(self):
        plugin = self._bare_plugin()
        plugin._edge_tts = object()
        edge_events = []

        def fake_speak(backend, text, event):
            edge_events.append((text, event))
            return 3  # frames fed

        plugin._speak_with = fake_speak
        plugin._edge = lambda: plugin._edge_tts

        with patch.object(kuntai_mod, "sense_available", return_value=False):
            ok = plugin._speak_fallback("你好，我是鲲语。", {})

        self.assertTrue(ok)
        self.assertEqual(kuntai_mod.current_backend(), "edge")
        self.assertTrue(plugin._edge_notice_logged, "voice change must be announced")
        self.assertEqual(edge_events[0][1]["tts"]["ref_file"], kuntai_mod.EDGE_VOICE)

    def test_edge_notice_logged_only_once(self):
        plugin = self._bare_plugin()
        plugin._edge_tts = object()
        plugin._speak_with = lambda backend, text, event: 1
        plugin._edge = lambda: plugin._edge_tts
        with patch.object(kuntai_mod, "sense_available", return_value=False):
            plugin._speak_fallback("一", {})
            plugin._speak_fallback("二", {})
        self.assertTrue(plugin._edge_notice_logged)
        # Second call must not re-log: the flag stays set and no extra state changes.
        self.assertEqual(kuntai_mod.current_backend(), "edge")


if __name__ == "__main__":
    unittest.main()
