"""TTS 侧防护的纯函数测试：服务端限长 + 自适应预缓冲。"""
from __future__ import annotations

import unittest
from unittest.mock import patch

from tts import omnitts


class ServerTokenCapTest(unittest.TestCase):
    def test_cap_follows_text_length(self):
        short = omnitts.server_token_cap("好。")
        mid = omnitts.server_token_cap("量子纠缠是真实的，两个粒子无论相隔多远。")
        long = omnitts.server_token_cap("很长的一段话。" * 40)
        self.assertGreaterEqual(short, 24)
        self.assertLessEqual(short, mid)
        self.assertLessEqual(mid, long)

    def test_cap_is_bounded_for_runaway_prone_lines(self):
        # 24 字左右：正常 5-8s，限长应远小于旧的 321s（3853 token）。
        cap = omnitts.server_token_cap("后来他出蜀时写“山随平野尽，江入大荒流”，")
        self.assertLess(cap, 3853)
        self.assertGreaterEqual(cap, 100)

    def test_hard_cap_at_120s(self):
        cap = omnitts.server_token_cap("字" * 4000)
        self.assertEqual(cap, int(omnitts.CAP_SEC_MAX * omnitts.TOKENS_PER_AUDIO_SEC))

    def test_override_and_disable(self):
        with patch.object(omnitts, "TOKEN_CAP_OVERRIDE", 321):
            self.assertEqual(omnitts.server_token_cap("随便"), 321)
        with patch.object(omnitts, "TOKEN_CAP_OVERRIDE", -1):
            self.assertEqual(omnitts.server_token_cap("随便"), 0)


class AdaptivePrebufferTest(unittest.TestCase):
    def test_fast_supply_keeps_configured_base(self):
        self.assertEqual(
            omnitts.adaptive_prebuffer_target(1.92, 1.2, 2.0, 10.0), 1.92)
        self.assertEqual(
            omnitts.adaptive_prebuffer_target(1.92, 1.0, 2.0, 10.0), 1.92)

    def test_slow_supply_raises_target_to_cover_remaining(self):
        # 剩余 8s。慢供给按“实测率 - ADAPTIVE_RATE_SAFETY”保守估算缺口
        # （实测 0.5x 常继续掉到 ~0.35x），即 8s × (1-0.35) + 0.35s 余量。
        target = omnitts.adaptive_prebuffer_target(1.92, 0.5, 2.0, 10.0)
        effective = 0.5 - omnitts.ADAPTIVE_RATE_SAFETY
        self.assertAlmostEqual(
            target, 8.0 * (1.0 - effective) + omnitts.ADAPTIVE_MARGIN_SEC)
        self.assertGreater(target, 8.0 * 0.5 + omnitts.ADAPTIVE_MARGIN_SEC)
        self.assertGreater(target, 1.92)

    def test_slow_supply_is_capped(self):
        target = omnitts.adaptive_prebuffer_target(1.92, 0.3, 0.5, 60.0, max_sec=6.0)
        self.assertAlmostEqual(target, 6.0)

    def test_unknown_rate_or_disabled_base_is_noop(self):
        self.assertEqual(omnitts.adaptive_prebuffer_target(1.92, None, 1.0, 10.0), 1.92)
        self.assertEqual(omnitts.adaptive_prebuffer_target(0.0, 0.5, 1.0, 10.0), 0.0)


if __name__ == "__main__":
    unittest.main()
