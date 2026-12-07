"""Unit tests for Qwen3 primary + failover-chain hybrid ASR."""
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


if __name__ == "__main__":
    unittest.main()
