"""Unit tests for host.diarize.SpeakerTracker.

These tests inject deterministic embeddings so clustering logic is checked
without loading CAM++ or touching the network.  The CAM++ path itself is
exercised by scripts/diarize_probe.py against tests/fixtures/meeting_main.wav.
"""
import unittest

import numpy as np

from host.diarize import SpeakerTracker


def _block_vector(block: int, noise: float = 0.0, seed: int = 0) -> np.ndarray:
    """Three near-orthogonal 192-d directions, one per synthetic speaker."""
    rng = np.random.default_rng(seed)
    vector = np.zeros(192, dtype=np.float32)
    vector[block * 64:(block + 1) * 64] = 1.0
    if noise:
        vector = vector + noise * rng.standard_normal(192).astype(np.float32)
    return vector / np.linalg.norm(vector)


def _speaker_vectors(speaker: int, count: int, seed: int = 0) -> list[np.ndarray]:
    return [
        _block_vector(speaker, noise=0.03, seed=seed + i)
        for i in range(count)
    ]


class SpeakerTrackerLogicTest(unittest.TestCase):
    def test_three_speakers_stay_separate(self):
        tracker = SpeakerTracker(embedder=lambda _: None)
        expected = [0, 1, 2, 0, 1, 2, 0]
        assigned = []
        for i, speaker in enumerate(expected):
            emb = _block_vector(speaker, noise=0.03, seed=100 + i)
            assigned.append(tracker.assign(emb))
        self.assertEqual(len(set(assigned)), 3)
        for sid, speaker in zip(assigned, expected):
            self.assertEqual(sid, assigned[expected.index(speaker)])
        self.assertEqual(
            [s["segments"] for s in tracker.status()["speakers"]], [3, 2, 2]
        )

    def test_same_speaker_keeps_one_id(self):
        tracker = SpeakerTracker(embedder=lambda _: None)
        ids = [
            tracker.assign(_block_vector(0, noise=0.04, seed=i))
            for i in range(10)
        ]
        self.assertEqual(set(ids), {0})
        status = tracker.status()
        self.assertEqual(len(status["speakers"]), 1)
        self.assertEqual(status["speakers"][0]["segments"], 10)

    def test_max_speakers_caps_new_ids(self):
        tracker = SpeakerTracker(embedder=lambda _: None, max_speakers=2)
        ids = [
            tracker.assign(_block_vector(speaker, noise=0.03, seed=i))
            for i, speaker in enumerate([0, 1, 2, 0, 1])
        ]
        self.assertEqual(len(tracker.status()["speakers"]), 2)
        # Third direction is closer to one of the first two; it must not create
        # an unbounded identity once the cap is reached.
        self.assertIn(ids[2], {0, 1})

    def test_rename_is_explicit_and_validated(self):
        tracker = SpeakerTracker(embedder=lambda _: None)
        tracker.assign(_block_vector(0))
        tracker.assign(_block_vector(1))
        self.assertTrue(tracker.rename(0, " 张伟 "))
        status = tracker.status()
        self.assertEqual(status["speakers"][0]["name"], "张伟")
        self.assertEqual(status["speakers"][1]["name"], "speaker_1")
        with self.assertRaises(KeyError):
            tracker.rename(99, "李娜")
        with self.assertRaises(ValueError):
            tracker.rename(0, "   ")

    def test_assign_rejects_none_and_non_finite(self):
        tracker = SpeakerTracker(embedder=lambda _: None)
        self.assertIsNone(tracker.assign(None))
        bad = np.full(192, np.nan, dtype=np.float32)
        self.assertIsNone(tracker.assign(bad))
        self.assertEqual(tracker.status()["unknown_assignments"], 2)

    def test_recluster_path_runs_after_twenty_embeddings(self):
        tracker = SpeakerTracker(embedder=lambda _: None)
        truths = []
        ids = []
        for i in range(24):
            speaker = (0, 1, 2)[i % 3]
            truths.append(speaker)
            ids.append(tracker.assign(_block_vector(speaker, noise=0.02, seed=i)))
        self.assertLessEqual(len(set(ids)), 3)
        for speaker in (0, 1, 2):
            group = {sid for sid, truth in zip(ids, truths) if truth == speaker}
            self.assertEqual(len(group), 1, f"speaker {speaker} split into {group}")

    def test_status_is_neutral_before_any_audio(self):
        tracker = SpeakerTracker(embedder=lambda _: None)
        status = tracker.status()
        self.assertFalse(status["available"])
        self.assertEqual(status["speakers"], [])
        self.assertFalse(status["production_usable"])


class SpeakerTrackerFallbackTest(unittest.TestCase):
    def test_injected_embedder_receives_float32_samples(self):
        seen = {}

        def fake(samples):
            seen["dtype"] = samples.dtype
            seen["shape"] = samples.shape
            return _block_vector(0)

        tracker = SpeakerTracker(embedder=fake)
        pcm = (b"\x00\x10" * 8000)  # 0.5 s int16
        emb = tracker.embed(pcm)
        self.assertIsNotNone(emb)
        self.assertEqual(emb.shape, (192,))
        self.assertEqual(seen["dtype"], np.float32)
        self.assertEqual(seen["shape"], (8000,))
        self.assertAlmostEqual(float(np.linalg.norm(emb)), 1.0, places=5)

    def test_embedder_exception_returns_none_and_is_reported(self):
        def broken(_):
            raise RuntimeError("boom")

        tracker = SpeakerTracker(embedder=broken)
        self.assertIsNone(tracker.embed(np.zeros(16000, dtype=np.float32)))
        status = tracker.status()
        self.assertIn("boom", status["last_error"])

    def test_short_audio_is_rejected(self):
        tracker = SpeakerTracker(embedder=lambda _: _block_vector(0))
        self.assertIsNone(tracker.embed(np.zeros(1000, dtype=np.float32)))

    def test_missing_campplus_returns_none_without_fallback(self):
        tracker = SpeakerTracker(
            model="unit-test/definitely-not-a-model",
            auto_download=False,
            fallback="off",
        )
        self.assertIsNone(tracker.embed(np.zeros(16000, dtype=np.float32)))
        status = tracker.status()
        self.assertFalse(status["available"])
        self.assertFalse(status["production_usable"])
        self.assertIsNotNone(status["model_error"])

    def test_mfcc_fallback_is_marked_non_production(self):
        tracker = SpeakerTracker(
            model="unit-test/definitely-not-a-model",
            auto_download=False,
            fallback="mfcc",
        )
        samples = np.sin(
            2 * np.pi * 220 * np.arange(16000, dtype=np.float32) / 16000
        ).astype(np.float32)
        emb = tracker.embed(samples)
        self.assertIsNotNone(emb)
        self.assertEqual(emb.shape, (40,))
        status = tracker.status()
        self.assertEqual(status["backend"], "mfcc_fallback")
        self.assertFalse(status["production_usable"])


if __name__ == "__main__":
    unittest.main()
