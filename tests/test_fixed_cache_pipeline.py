"""固定缓存「流式 TTS ∥ 分片渲染」流水线的纯函数回归（2026-12-23）。

钉住三条契约：
  * 分片边界不能产生 <0.6s 的尾片（渲染服务要求 ≥0.2s，太碎的尾片只会多一次请求）；
  * 分片头与实时链路一致：X-Render-Start-Frame = 16k 采样点 × 25fps / 16000；
    有前置上下文时给 X-Render-Audio-Offset-Ms；
  * pcm16 WAV 头 44 字节 + s16le 单声道（服务端按此解）。
"""
import importlib.util
import pathlib
import unittest
from unittest import mock

_PATH = pathlib.Path(__file__).resolve().parents[1] / "avatars" / "fixed_cache_pipeline.py"
_spec = importlib.util.spec_from_file_location("fixed_cache_pipeline", _PATH)
fp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fp)

try:  # numpy 只在 150/venv 与本地开发机有；GitHub 静态层不装
    import numpy  # noqa: F401
    HAVE_NUMPY = True
except Exception:  # noqa: BLE001
    HAVE_NUMPY = False


class PlanChunksTest(unittest.TestCase):
    def test_splits_into_4s_chunks(self):
        spans = fp.plan_chunks(24 * fp.SAMPLE_RATE)
        self.assertEqual(len(spans), 6)
        self.assertEqual(spans[0], (0, 4 * fp.SAMPLE_RATE))
        self.assertEqual(spans[-1][1], 24 * fp.SAMPLE_RATE)

    def test_short_tail_merges_into_previous(self):
        spans = fp.plan_chunks(int(8.3 * fp.SAMPLE_RATE))     # 4 + 4 + 0.3
        self.assertEqual(len(spans), 2)
        self.assertAlmostEqual(spans[-1][1] / fp.SAMPLE_RATE, 8.3, places=3)

    def test_single_short_utterance_is_one_chunk(self):
        spans = fp.plan_chunks(fp.SAMPLE_RATE)                # 1s
        self.assertEqual(spans, [(0, fp.SAMPLE_RATE)])

    def test_chunk_headers_match_live_path(self):
        h = fp.chunk_headers(4 * fp.SAMPLE_RATE, int(0.2 * fp.SAMPLE_RATE))
        self.assertEqual(h["X-Render-Start-Frame"], "100")     # 4s × 25fps
        self.assertEqual(h["X-Render-Audio-Offset-Ms"], "200")
        first = fp.chunk_headers(0, 0)
        self.assertEqual(first["X-Render-Start-Frame"], "0")
        self.assertNotIn("X-Render-Audio-Offset-Ms", first)


class SplitSentencesTest(unittest.TestCase):
    def test_splits_on_chinese_punctuation(self):
        parts = fp.split_sentences("各位好。今天开会！请发言？")
        # <8 字的碎片并进**前**一句，避免 3-4 字的碎请求
        self.assertEqual(parts, ["各位好。今天开会！", "请发言？"])

    def test_short_fragment_merges(self):
        parts = fp.split_sentences("好的。接下来进入第一项议程，请各位准备发言。")
        self.assertEqual(len(parts), 1)

    def test_empty_text_returns_self(self):
        self.assertEqual(fp.split_sentences("没有标点的一句"), ["没有标点的一句"])


@unittest.skipUnless(HAVE_NUMPY, "numpy missing")
class WavTest(unittest.TestCase):
    def test_pcm16_wav_header_and_length(self):
        import numpy as np
        audio = np.zeros(16000, dtype=np.float32)
        raw = fp.pcm16_wav(audio)
        self.assertEqual(len(raw), 44 + 16000 * 2)
        self.assertEqual(raw[:4], b"RIFF")
        self.assertEqual(raw[8:12], b"WAVE")


@unittest.skipUnless(HAVE_NUMPY, "numpy missing")
class StreamHeaderTest(unittest.TestCase):
    def test_multi_chunk_stream_keeps_all_pcm_samples(self):
        import numpy as np
        pcm = (np.sin(np.arange(2400) * 0.1) * 12000).astype("<i2").tobytes()
        wav = b"RIFF" + b"\x00" * 40 + pcm

        class Resp:
            def __init__(self, chunks):
                self.chunks = chunks
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def raise_for_status(self): pass
            def iter_content(self, chunk_size=None):
                yield from self.chunks

        with mock.patch.object(fp, "_wait_for_live_idle", return_value=True):
            with mock.patch("requests.post", lambda *a, **k: Resp([wav])):
                single = fp.stream_tts_16k(
                    "测试", "http://x", "v", "Chinese", "Base", 12, 10.0)
            with mock.patch("requests.post",
                            lambda *a, **k: Resp([wav[:2500], wav[2500:4000], wav[4000:]])):
                multi = fp.stream_tts_16k(
                    "测试", "http://x", "v", "Chinese", "Base", 12, 10.0)
        expected = round((len(pcm) // 2) * 16000 / 24000)
        self.assertEqual(single.size, expected)
        self.assertEqual(multi.size, expected)
        self.assertTrue(np.array_equal(single, multi))


if __name__ == "__main__":
    unittest.main()
