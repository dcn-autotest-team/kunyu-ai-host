"""Unit tests for Qwen3 primary + failover-chain hybrid ASR."""
import threading
import unittest
from unittest.mock import MagicMock, patch

from host.hybrid_asr import HybridASR


class HybridASRTest(unittest.TestCase):
    def test_qwen3_primary_when_healthy(self):
        primary = MagicMock()
        primary.connected = True
        primary.error = None
        with patch("host.hybrid_asr.QwenASR", return_value=primary):
            asr = HybridASR(on_final=lambda text: None)
            asr.start()
        self.assertIs(asr.active, primary)
        self.assertEqual(asr.backend, "qwen3")
        self.assertTrue(asr.connected)
        primary.start.assert_called_once()

    def test_starts_failover_chain_when_qwen3_unreachable(self):
        primary = MagicMock()
        primary.connected = False
        primary.error = "connection refused"
        fallback = MagicMock()
        fallback.connected = True
        fallback.error = None
        fallback.backend = "kuntai"
        with patch("host.hybrid_asr.QwenASR", return_value=primary), \
                patch("host.hybrid_asr.FailoverASR", return_value=fallback):
            asr = HybridASR(on_final=lambda text: None)
            asr.start()
        self.assertIs(asr.active, fallback)
        self.assertEqual(asr.backend, "kuntai")
        self.assertTrue(asr.connected)
        fallback.start.assert_called_once()

    def test_two_qwen3_errors_switch_to_failover(self):
        primary = MagicMock()
        primary.connected = True
        primary.error = None
        fallback = MagicMock()
        fallback.connected = True
        fallback.error = None
        fallback.backend = "kuntai"
        with patch("host.hybrid_asr.QwenASR", return_value=primary), \
                patch("host.hybrid_asr.FailoverASR", return_value=fallback):
            asr = HybridASR(on_final=lambda text: None)
            asr.start()
            asr._primary_error("timeout-1")
            self.assertIs(asr.active, primary)
            asr._primary_error("timeout-2")
            self.assertIs(asr.active, fallback)
            self.assertEqual(asr.backend, "kuntai")
        primary.close.assert_called_once()

    def test_close_while_fallback_starting_does_not_resurrect_backend(self):
        started = threading.Event()
        release = threading.Event()
        closed = []

        class Primary:
            backend = "qwen3"
            connected = True
            error = None
            last_transcript_recovered = False
            def __init__(self, **kw):
                self.on_error = kw.get("on_error")
            def start(self): pass
            def close(self): closed.append("primary")
            def send_pcm(self, _pcm): pass
            def finish(self): pass

        class SlowFallback:
            backend = "kuntai"
            connected = True
            error = None
            def __init__(self, **kw):
                self.on_error = kw.get("on_error")
            def start(self):
                started.set()
                release.wait(3)
            def close(self): closed.append("fallback")
            def send_pcm(self, _pcm): pass
            def finish(self): pass

        asr = HybridASR(on_final=lambda text: None,
                        qwen_factory=lambda **kw: Primary(**kw),
                        failover_factory=lambda **kw: SlowFallback(**kw),
                        recover_seconds=30)
        asr.primary = asr._new_primary()
        asr.primary.start()
        asr.active = asr.primary
        thread = threading.Thread(target=lambda: (
            asr._primary_error("f1"), asr._primary_error("f2")), daemon=True)
        thread.start()
        self.assertTrue(started.wait(2))
        asr.close()
        release.set()
        thread.join(3)
        self.assertIsNone(asr.active)
        self.assertIsNone(asr.backend)
        self.assertFalse(asr._probe.running)
        self.assertIn("fallback", closed)


if __name__ == "__main__":
    unittest.main()
