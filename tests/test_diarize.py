"""Unit tests for host.diarize.SpeakerTracker.

These tests inject deterministic embeddings so clustering logic is checked
without loading CAM++ or touching the network.  The CAM++ path itself is
exercised by scripts/diarize_probe.py against tests/fixtures/meeting_main.wav.
"""
import sys
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest import mock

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
        status = tracker.status()
        self.assertEqual(ids, [0, 1, None, 0, 1])
        self.assertEqual([s["segments"] for s in status["speakers"]], [2, 2])
        self.assertEqual(status["assignments"], 4)
        self.assertEqual(status["unknown_assignments"], 1)
        self.assertEqual(status["embeddings_seen"], 4)

    def test_at_capacity_only_a_match_at_or_above_threshold_is_known(self):
        for similarity, expected in ((0.599, None), (0.600, 0), (0.601, 0)):
            with self.subTest(similarity=similarity):
                tracker = SpeakerTracker(
                    embedder=lambda _: None, threshold=0.6, max_speakers=1,
                )
                self.assertEqual(tracker.assign([1.0, 0.0]), 0)
                candidate = [similarity, np.sqrt(1.0 - similarity ** 2)]
                self.assertEqual(tracker.assign(candidate), expected)

    def test_full_tracker_does_not_let_reclustering_absorb_outlier(self):
        tracker = SpeakerTracker(embedder=lambda _: None, max_speakers=2)
        a, b, c = (_block_vector(i) for i in range(3))
        for _ in range(10):
            self.assertEqual(tracker.assign(a), 0)
            self.assertEqual(tracker.assign(b), 1)
        backend = mock.Mock()
        backend.return_value.return_value = np.array([0, 1] * 10 + [0])
        with mock.patch.dict(sys.modules, {
            "funasr.models.campplus.cluster_backend": SimpleNamespace(ClusterBackend=backend),
        }):
            self.assertIsNone(tracker.assign(c))
            self.assertEqual(tracker.assign(a), 0)
            self.assertEqual(tracker.assign(b), 1)
        status = tracker.status()
        self.assertEqual([s["segments"] for s in status["speakers"]], [11, 11])
        self.assertEqual(status["embeddings_seen"], 22)
        self.assertEqual(status["unknown_assignments"], 1)

    def test_recluster_inconsistent_labels_do_not_change_ids_or_create_speakers(self):
        a, b, c = [_block_vector(i) for i in range(3)]
        for labels in (
            [0, 1] * 10 + [-1],            # the current turn marked as noise
            [0, 1] * 10 + [1],             # an A turn wrongly grouped with Bs
            [0, 1] * 9,                    # malformed length
            [0, 1] * 9 + [2, 1, 0],        # suggested split of a past A
            [0, 1] * 10 + [0.5],           # malformed fractional label
        ):
            with self.subTest(last=labels[-1], length=len(labels)):
                tracker = SpeakerTracker(embedder=lambda _: None, max_speakers=3)
                for _ in range(10):
                    self.assertEqual(tracker.assign(a), 0)
                    self.assertEqual(tracker.assign(b), 1)

                backend = mock.Mock()
                backend.return_value.return_value = np.array(labels)
                with mock.patch.dict(sys.modules, {
                    "funasr.models.campplus.cluster_backend": SimpleNamespace(ClusterBackend=backend),
                }):
                    self.assertEqual(tracker.assign(a), 0)
                    self.assertEqual(tracker.assign(c), 2)
                backend.assert_called_once()
                self.assertEqual(tracker.assign(b), 1)
                status = tracker.status()
                self.assertEqual([s["segments"] for s in status["speakers"]], [11, 11, 1])
                self.assertEqual(status["unknown_assignments"], 0)

    def test_mixed_batch_cannot_drag_a_centroid_toward_an_unknown_speaker(self):
        tracker = SpeakerTracker(
            embedder=lambda _: None, max_speakers=3, max_history_chunks=20,
        )
        a, b, c = np.eye(4, dtype=np.float32)[:3]
        unknown = [0.55, 0.55, 0.0, np.sqrt(1.0 - 2 * 0.55 ** 2)]
        backend = mock.Mock()
        backend.return_value.side_effect = lambda samples, **_: np.zeros(len(samples), dtype=int)
        with mock.patch.dict(sys.modules, {
            "funasr.models.campplus.cluster_backend": SimpleNamespace(ClusterBackend=backend),
        }):
            for _ in range(40):
                self.assertEqual(tracker.assign(a), 0)
                self.assertEqual(tracker.assign(b), 1)
            self.assertEqual(tracker.assign(c), 2)
            self.assertIsNone(tracker.assign(unknown))
        self.assertEqual(backend.return_value.call_count, 60)
        self.assertTrue(all(args[0].shape == (21, 4) for args, _ in backend.return_value.call_args_list))
        self.assertEqual(tracker.status()["embeddings_seen"], 20)
        self.assertEqual(tracker.status()["unknown_assignments"], 1)
        self.assertEqual([tracker.assign(x) for x in (a, b, c)], [0, 1, 2])

    def test_unmixed_batch_can_still_refine_a_confirmed_centroid(self):
        tracker = SpeakerTracker(embedder=lambda _: None, max_speakers=3)
        a, b = [1.0, 0.0, 0.0], [0.0, 0.0, 1.0]
        a_variant = [0.8, 0.6, 0.0]
        for _ in range(10):
            self.assertEqual(tracker.assign(a), 0)
            self.assertEqual(tracker.assign(b), 1)
        backend = mock.Mock()
        backend.return_value.return_value = np.array([0, 1] * 10 + [0])
        with mock.patch.dict(sys.modules, {
            "funasr.models.campplus.cluster_backend": SimpleNamespace(ClusterBackend=backend),
        }), mock.patch.object(tracker, "_update_center_locked",
                              wraps=tracker._update_center_locked) as update:
            self.assertEqual(tracker.assign(a_variant), 0)
        update.assert_called_once()
        speaker_id, actual = update.call_args.args
        expected = np.array(a) * 10 + np.array(a_variant)
        self.assertEqual(speaker_id, 0)
        np.testing.assert_allclose(actual, expected / np.linalg.norm(expected), atol=1e-6)

    def test_dimension_change_clears_paired_history(self):
        tracker = SpeakerTracker(embedder=lambda _: None)
        for vector in ([1.0, 0.0], [0.0, 1.0], [1.0, 0.0]):
            self.assertIsNotNone(tracker.assign(vector))
        self.assertEqual(tracker.assign([0.0, 0.0, 1.0]), 0)
        status = tracker.status()
        self.assertEqual(status["embeddings_seen"], 1)
        self.assertEqual([row["segments"] for row in status["speakers"]], [1])

    def test_close_clears_session_and_ignores_late_embedding(self):
        started, finishing, closing = threading.Event(), threading.Event(), threading.Event()

        def embedder(_):
            started.set()
            if not finishing.wait(5):
                raise TimeoutError("test never released fixture")
            return _block_vector(0)

        tracker = SpeakerTracker(embedder=embedder)
        tracker.assign(_block_vector(0))
        tracker.rename(0, "测试标签")
        tracker.assign(None)

        def close():
            closing.set()
            tracker.close()

        pcm = np.zeros(16000, dtype=np.float32)
        with ThreadPoolExecutor(max_workers=2) as pool:
            worker = pool.submit(tracker.embed, pcm)
            try:
                self.assertTrue(started.wait(5))
                cleanup = pool.submit(close)
                self.assertTrue(closing.wait(5))
            finally:
                finishing.set()
            late = worker.result(timeout=5)
            cleanup.result(timeout=5)
        tracker.close()
        self.assertIsNotNone(late)
        self.assertIsNone(tracker.assign(late))
        self.assertIsNone(tracker.embed(pcm))
        self.assertIsNone(tracker.assign(None))
        with self.assertRaises(KeyError):
            tracker.rename(0, "不该复活")
        status = tracker.status()
        self.assertEqual(status["speakers"], [])
        self.assertFalse(status["available"])
        self.assertEqual(status["embeddings_seen"], 0)
        self.assertEqual(status["assignments"], 0)
        self.assertEqual(status["unknown_assignments"], 0)
        self.assertIsNone(status["last_assign_ms"])
        self.assertIsNone(status["last_embed_ms"])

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
