"""渲染前瞻自适应（2026-12-24）的外部行为测试。

背景：tts/omnitts.RENDER_LEAD_SEC（150 现场 .env = 0.8s）在基础预缓冲之上
再加一段渲染前瞻，代价是每一句首声都白等 ~0.8s；而远端 /render 实测
≈ 0.36s + 0.47×音频秒（1.2s 片 0.92s、2.4s 片 1.48s），也就是大部分时间
渲染并不吃紧。这里只验收“按实测供给比缩放前瞻”这一外部行为：

- 没有分片样本（ratio=None）→ 完整 lead，等价旧行为；
- 渲染明显快于实时（ratio <= FREE）→ 不加 lead，首声回到基础预缓冲；
- 渲染接近实时（ratio >= FULL）→ 完整 lead；
- 介于两者之间 → 线性；
- OMNI_TTS_RENDER_LEAD_ADAPTIVE=0 → 关掉自适应，恒定 lead；
- avatar 侧 EMA：首个样本直接生效，之后平滑，忽略非正输入并夹紧上限。
"""
import unittest
from unittest.mock import patch

import numpy as np

from tts import omnitts
from tests.test_omnitts_buffer import (SRC_BLOCK_24K, FakeParent, TimedResponse,
                                       _make, _pcm, _ramp)


def _avatar_cls():
    from avatars import remote_m150_avatar as mod
    return mod.RemoteMuseAvatar


class EffectiveRenderLeadTest(unittest.TestCase):
    def test_no_sample_keeps_full_lead(self):
        self.assertAlmostEqual(omnitts.effective_render_lead(0.8, None), 0.8)
        self.assertAlmostEqual(omnitts.effective_render_lead(0.8, 0.0), 0.8)

    def test_fast_render_drops_lead(self):
        free = omnitts.RENDER_LEAD_FREE_RATIO
        self.assertEqual(omnitts.effective_render_lead(0.8, 0.4), 0.0)
        self.assertEqual(omnitts.effective_render_lead(0.8, free), 0.0)

    def test_slow_render_keeps_full_lead(self):
        full = omnitts.RENDER_LEAD_FULL_RATIO
        self.assertAlmostEqual(omnitts.effective_render_lead(0.8, full), 0.8)
        self.assertAlmostEqual(omnitts.effective_render_lead(0.8, 1.5), 0.8)

    def test_between_is_linear(self):
        free = omnitts.RENDER_LEAD_FREE_RATIO
        full = omnitts.RENDER_LEAD_FULL_RATIO
        mid = (free + full) / 2.0
        self.assertAlmostEqual(omnitts.effective_render_lead(0.8, mid), 0.4, places=6)
        self.assertAlmostEqual(
            omnitts.effective_render_lead(1.0, free + (full - free) * 0.25), 0.25, places=6)

    def test_zero_lead_stays_zero(self):
        self.assertEqual(omnitts.effective_render_lead(0.0, 0.9), 0.0)


class AvatarSupplyRatioTest(unittest.TestCase):
    def _avatar(self):
        obj = object.__new__(_avatar_cls())
        obj._render_supply_ratio = None
        return obj

    def test_first_sample_sets_ratio_and_then_smooths(self):
        av = self._avatar()
        self.assertIsNone(av.render_supply_ratio())
        av._note_render_supply(1.2, 0.92)          # 0.767 一片
        self.assertAlmostEqual(av.render_supply_ratio(), 0.92 / 1.2, places=6)
        av._note_render_supply(2.4, 1.48)          # 0.617
        alpha = 0.4
        expect = (0.92 / 1.2) * (1 - alpha) + (1.48 / 2.4) * alpha
        self.assertAlmostEqual(av.render_supply_ratio(), expect, places=6)

    def test_bad_inputs_ignored_and_ratio_clamped(self):
        av = self._avatar()
        av._note_render_supply(0.0, 0.9)
        av._note_render_supply(1.0, 0.0)
        self.assertIsNone(av.render_supply_ratio())
        av._note_render_supply(0.2, 5.0)           # 极端小片 → 夹到上限
        self.assertAlmostEqual(av.render_supply_ratio(), 2.0, places=6)


class _RatioParent(FakeParent):
    """带实测供给比的 avatar 替身。"""

    def __init__(self, ratio):
        super().__init__()
        self._ratio = ratio

    def render_supply_ratio(self):
        return self._ratio


def _first_frame_block(tts, parent, blocks=26, split_blocks=2):
    """送一段固定长度音频，返回“从第几块网络数据开始出声”。"""
    samples = _ramp(SRC_BLOCK_24K * blocks)
    payload = _pcm(samples)
    step = SRC_BLOCK_24K * split_blocks
    chunks = [payload[i:i + step] for i in range(0, len(payload), step)]
    observed = {}

    def on_chunk(idx):
        observed[idx] = len(parent.frames)

    res = TimedResponse(chunks, delay=0.0, on_chunk=on_chunk)
    with patch("tts.omnitts.requests.post", return_value=res):
        tts.txt_to_audio(("一句话。", {}))
    first = next((idx for idx in sorted(observed) if observed[idx] > 0), None)
    return first, res


class AdaptiveLeadInStreamTest(unittest.TestCase):
    def _run(self, ratio, lead=0.8, adaptive=True, prebuffer=1.5):
        parent = _RatioParent(ratio) if ratio is not None else FakeParent()
        with patch("tts.omnitts.requests.get", return_value=type(
                "R", (), {"status_code": 200, "json": lambda self=None: {"voices": ["ref1"]}})()):
            tts = omnitts.OmniTTS(
                __import__("tests.test_omnitts_buffer", fromlist=["_opt"])._opt(
                    24000, prebuffer), parent)
        from tts.base_tts import State
        tts.state = State.RUNNING
        tts.fallback = None
        with patch.object(omnitts, "RENDER_LEAD_SEC", lead), \
                patch.object(omnitts, "RENDER_LEAD_ADAPTIVE", adaptive):
            first, res = _first_frame_block(tts, parent)
        return first, res

    def test_fast_render_starts_as_early_as_no_lead(self):
        with_lead_off, _ = self._run(0.4, lead=0.0)
        adaptive_fast, _ = self._run(0.4, lead=0.8)
        self.assertIsNotNone(adaptive_fast)
        self.assertEqual(adaptive_fast, with_lead_off)

    def test_unknown_ratio_matches_static_lead(self):
        unknown, _ = self._run(None, lead=0.8)
        static, _ = self._run(None, lead=0.8, adaptive=False)
        self.assertEqual(unknown, static)

    def test_slow_render_keeps_the_later_start(self):
        fast, _ = self._run(0.4, lead=0.8)
        slow, _ = self._run(0.9, lead=0.8)
        self.assertIsNotNone(fast)
        self.assertIsNotNone(slow)
        self.assertLess(fast, slow)


if __name__ == "__main__":
    unittest.main()
