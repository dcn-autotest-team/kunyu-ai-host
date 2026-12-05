"""Regression tests for the forced 18s split overlap in KuntaiASR."""
import unittest

import numpy as np

from host.kuntai_asr import (
    FRAME_BYTES,
    MAX_SPEECH_FRAMES,
    SPLIT_OVERLAP_FRAMES,
    KuntaiASR,
    _trim_overlap,
)


def _speech_frame():
    return np.full(FRAME_BYTES // 2, int(0.1 * 32767), dtype=np.int16).tobytes()


class SplitOverlapTest(unittest.TestCase):
    def test_trim_exact_duplicate_prefix(self):
        previous = "这个业主，你家养狗必须来。"
        current = "必须来我们社区进行报备。"
        self.assertEqual(_trim_overlap(previous, current), "我们社区进行报备。")

    def test_trim_keeps_unrelated_text(self):
        self.assertEqual(_trim_overlap("上一句。", "完全不同的下一句。"), "完全不同的下一句。")

    def test_force_split_carries_tail_and_marks_next(self):
        if not SPLIT_OVERLAP_FRAMES:
            self.skipTest("overlap disabled")
        asr = KuntaiASR(on_final=lambda text: None)
        asr.connected = True
        for _ in range(MAX_SPEECH_FRAMES):
            asr.send_pcm(_speech_frame())
        first = asr._queue.get_nowait()
        self.assertFalse(first[2], "first utterance is not a de-duplicated overlap")
        self.assertTrue(asr._pending_overlap)
        self.assertEqual(len(asr._pre), SPLIT_OVERLAP_FRAMES)

        # The next continuous turn hits the same forced split and must be
        # marked for overlap de-duplication.
        for _ in range(MAX_SPEECH_FRAMES):
            asr.send_pcm(_speech_frame())
        second = asr._queue.get_nowait()
        self.assertTrue(second[2])
        asr._stop.set()


if __name__ == "__main__":
    unittest.main()
