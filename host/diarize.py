"""Online speaker diarization for one-utterance-at-a-time host audio.

The production path is a lazily loaded CAM++ speaker-verification model
(``iic/speech_campplus_sv_zh-cn_16k-common``, 192-d embeddings) followed by an
online centroid tracker.  The tracker mirrors the stable-ID logic of FunASR
1.4.29 ``HybridSpeakerTracker`` (``funasr/bin/realtime_ws.py``):

* cosine similarity to known speaker centroids, match ``threshold=0.6``;
* at most ``max_speakers=15`` identities;
* a bounded history of ``max_history_chunks=128`` embeddings;
* EMA centroid update with weight ``1/min(count + 1, 20)``.

Utterance embeddings are the mean of CAM++ chunk embeddings (1.5 s window,
0.75 s shift via ``funasr.models.campplus.utils.sv_chunk``), L2-normalised.

The module never guesses a person's name.  ``rename()`` is an explicit operator
action; ``status()`` uses neutral ``speaker_N`` labels until then.  Whenever the
model is missing or inference fails, ``embed()`` returns ``None`` and
``assign()`` returns ``None`` so the caller can leave the speaker field empty.

The optional MFCC fallback exists only to exercise the interface without the
CAM++ model.  It is marked ``production_usable=False`` in ``status()`` and must
not be used to label real meeting participants.
"""
from __future__ import annotations

import os
import threading
import time
from collections import deque

import numpy as np

from utils.logger import logger

SAMPLE_RATE = 16000
EMBED_DIM = 192
MIN_EMBED_SAMPLES = int(0.25 * SAMPLE_RATE)

DEFAULT_MODEL = os.getenv(
    "HOST_DIARIZE_MODEL", "iic/speech_campplus_sv_zh-cn_16k-common"
)
DEFAULT_DEVICE = os.getenv("HOST_DIARIZE_DEVICE", "cpu")
DEFAULT_THRESHOLD = float(os.getenv("HOST_DIARIZE_MATCH_THRESHOLD", "0.6"))
DEFAULT_MERGE_THR = float(os.getenv("HOST_DIARIZE_MERGE_THRESHOLD", "0.78"))
DEFAULT_MAX_SPEAKERS = int(os.getenv("HOST_DIARIZE_MAX_SPEAKERS", "15"))
DEFAULT_MAX_HISTORY = int(os.getenv("HOST_DIARIZE_MAX_HISTORY", "128"))
EMA_COUNT_CAP = 20


def _l2_normalize(vector) -> np.ndarray | None:
    arr = np.asarray(vector, dtype=np.float32).reshape(-1)
    if arr.size == 0 or not np.all(np.isfinite(arr)):
        return None
    norm = float(np.linalg.norm(arr))
    if norm <= 1e-8:
        return None
    return arr / norm


def _pcm_to_float32(pcm) -> np.ndarray | None:
    """Accept int16 bytes/bytearray/memoryview or a 1-D numpy array."""
    if isinstance(pcm, (bytes, bytearray, memoryview)):
        raw = np.frombuffer(pcm, dtype=np.int16)
        if raw.size == 0:
            return None
        samples = raw.astype(np.float32) / 32768.0
    elif isinstance(pcm, np.ndarray):
        arr = np.asarray(pcm)
        if arr.ndim > 1:
            if arr.shape[1] == 1:
                arr = arr[:, 0]
            else:
                return None  # refuse to downmix silently; caller must pass mono
        if arr.dtype == np.int16:
            samples = arr.astype(np.float32) / 32768.0
        elif np.issubdtype(arr.dtype, np.integer):
            samples = arr.astype(np.float32) / 32768.0
        else:
            samples = arr.astype(np.float32)
        samples = np.asarray(samples).reshape(-1)
    else:
        return None
    if samples.size == 0 or not np.all(np.isfinite(samples)):
        return None
    return np.ascontiguousarray(samples)


class SpeakerTracker:
    """Incremental speaker tracker with lazy CAM++ embedding.

    ``embed(pcm)`` turns one utterance into a 192-d L2-normalised vector or
    returns ``None``.  ``assign(embedding)`` maps it to a stable integer
    speaker id (or ``None`` when the input is unusable).  The tracker is safe
    to call from one ASR worker thread; embedding and state use separate locks.
    """

    def __init__(
        self,
        *,
        model: str | None = None,
        model_path: str | None = None,
        device: str | None = None,
        threshold: float | None = None,
        merge_thr: float | None = None,
        max_speakers: int | None = None,
        max_history_chunks: int | None = None,
        auto_download: bool | None = None,
        fallback: str | None = None,
        embedder=None,
    ):
        self.model = model or DEFAULT_MODEL
        self.model_path = model_path or os.getenv("HOST_DIARIZE_MODEL_PATH")
        self.device = device or DEFAULT_DEVICE
        self.threshold = DEFAULT_THRESHOLD if threshold is None else float(threshold)
        self.merge_thr = DEFAULT_MERGE_THR if merge_thr is None else float(merge_thr)
        self.max_speakers = (
            DEFAULT_MAX_SPEAKERS if max_speakers is None else int(max_speakers)
        )
        self.max_history_chunks = (
            DEFAULT_MAX_HISTORY
            if max_history_chunks is None
            else int(max_history_chunks)
        )
        if self.max_speakers <= 0:
            raise ValueError("max_speakers must be positive")
        if self.max_history_chunks <= 0:
            raise ValueError("max_history_chunks must be positive")

        env_download = os.getenv("HOST_DIARIZE_AUTO_DOWNLOAD", "0")
        self.auto_download = (
            env_download.strip().lower() in ("1", "true", "yes", "on")
            if auto_download is None
            else bool(auto_download)
        )
        self.fallback = (
            os.getenv("HOST_DIARIZE_FALLBACK", "").strip().lower()
            if fallback is None
            else fallback.strip().lower()
        )

        self._embedder = embedder
        self._backend = "injected" if embedder else "campplus"
        self._model = None
        self._resolved_model_path = None
        self._backend_ready = False
        self._backend_error = None
        self._warned_backend_error = False
        self._embed_lock = threading.Lock()

        self._lock = threading.Lock()
        self._history = deque(maxlen=self.max_history_chunks)
        self._centers: list[np.ndarray] = []
        self._center_counts: list[int] = []
        self._names: dict[int, str] = {}
        self._counts: dict[int, int] = {}
        self._first_seen: dict[int, float] = {}
        self._last_seen: dict[int, float] = {}
        self._assignments = 0
        self._unknown_assignments = 0
        self._last_embed_ms = None
        self._last_assign_ms = None
        self._last_error = None

    # ------------------------------------------------------------------ model
    def _resolve_model_path(self) -> str:
        target = self.model_path or self.model
        if os.path.isdir(target):
            return target
        # Resolve the cached snapshot without hitting the network.  The newer
        # modelscope_hub helper does this offline; snapshot_download() may still
        # contact the hub even with local_files_only=True.
        try:
            from modelscope_hub import resolve_cached_snapshot

            return str(resolve_cached_snapshot(self.model))
        except Exception as local_error:
            if self.auto_download:
                try:
                    from modelscope import snapshot_download

                    return snapshot_download(self.model)
                except Exception as download_error:
                    raise RuntimeError(
                        f"CAM++ model '{self.model}' is not available locally "
                        f"({local_error}) and ModelScope download failed: "
                        f"{download_error}"
                    ) from download_error
            raise RuntimeError(
                f"CAM++ model '{self.model}' is not in the local ModelScope cache "
                f"({local_error}); set HOST_DIARIZE_MODEL_PATH or "
                "HOST_DIARIZE_AUTO_DOWNLOAD=1"
            ) from local_error

    def _ensure_backend_locked(self) -> bool:
        """Load the embedding backend once; caller holds ``_embed_lock``."""
        if self._backend_ready:
            return True
        if self._backend_error is not None:
            return False
        if self._embedder is not None:
            self._backend_ready = True
            return True
        try:
            path = self._resolve_model_path()
            self._resolved_model_path = path
            from funasr import AutoModel

            logger.info(
                "[diarize] loading CAM++ model=%s device=%s path=%s",
                self.model, self.device, path,
            )
            self._model = AutoModel(
                model=path,
                device=self.device,
                disable_update=True,
                disable_pbar=True,
            )
            self._backend_ready = True
            self._backend = "campplus"
            return True
        except Exception as e:
            self._backend_error = str(e)
            if self.fallback in ("", "none", "off"):
                logger.warning("[diarize] CAM++ unavailable: %s", e)
                return False
            self._backend = "mfcc_fallback"
            self._backend_ready = True
            logger.warning(
                "[diarize] CAM++ unavailable (%s); using MFCC fallback for "
                "interface validation only -- NOT production speaker labels", e,
            )
            return True

    # --------------------------------------------------------------- embedding
    def embed(self, pcm) -> np.ndarray | None:
        """Return a normalised speaker embedding for one mono 16 kHz utterance."""
        samples = _pcm_to_float32(pcm)
        if samples is None or samples.size < MIN_EMBED_SAMPLES:
            return None
        t0 = time.perf_counter()
        with self._embed_lock:
            if not self._ensure_backend_locked():
                self._last_error = self._backend_error or "embedding backend unavailable"
                self._record_embed_ms(t0)
                return None
            try:
                if self._embedder is not None:
                    embedding = self._embedder(samples)
                elif self._backend == "mfcc_fallback":
                    embedding = self._mfcc_embedding(samples)
                else:
                    embedding = self._campplus_embedding(samples)
            except Exception as e:
                self._last_error = str(e)
                logger.warning("[diarize] embedding failed: %s", e)
                self._record_embed_ms(t0)
                return None
        normalized = _l2_normalize(embedding)
        if normalized is None:
            self._last_error = "empty or non-finite embedding"
            self._record_embed_ms(t0)
            return None
        self._last_error = None
        self._record_embed_ms(t0)
        return normalized

    def _record_embed_ms(self, t0: float):
        self._last_embed_ms = (time.perf_counter() - t0) * 1000.0

    def _campplus_embedding(self, samples: np.ndarray) -> np.ndarray:
        from funasr.models.campplus.utils import sv_chunk

        duration = samples.size / SAMPLE_RATE
        chunks = sv_chunk([[0.0, duration, samples]])
        if not chunks:
            raise ValueError("no CAM++ chunks produced")
        result = self._model.generate(
            input=[chunk[2] for chunk in chunks], cache={}, is_final=True
        )
        import torch

        embeddings = torch.cat([r["spk_embedding"] for r in result], dim=0)
        # Mean over overlapping 1.5 s windows; one utterance -> one vector.
        return embeddings.mean(dim=0).detach().cpu().numpy()

    def _mfcc_embedding(self, samples: np.ndarray) -> np.ndarray:
        """Interface-validation fallback only; not a speaker model."""
        import torch
        import torchaudio
        from torchaudio.compliance import kaldi

        waveform = torch.from_numpy(samples).unsqueeze(0)
        features = kaldi.mfcc(
            waveform,
            num_mel_bins=40,
            num_ceps=40,
            sample_frequency=SAMPLE_RATE,
            dither=0.0,
        )
        return features.mean(dim=0).numpy()

    # --------------------------------------------------------------- clustering
    def assign(self, embedding) -> int | None:
        """Map one embedding to a stable speaker id; ``None`` means unknown."""
        vector = _l2_normalize(embedding) if embedding is not None else None
        if vector is None:
            with self._lock:
                self._unknown_assignments += 1
            return None
        t0 = time.perf_counter()
        with self._lock:
            if self._history and self._history[0].shape[0] != vector.shape[0]:
                logger.warning(
                    "[diarize] embedding dim changed %d -> %d; resetting tracker",
                    self._history[0].shape[0], vector.shape[0],
                )
                self._reset_clusters_locked()
            sid = self._assign_locked(vector)
            self._history.append(vector)
            self._assignments += 1
        self._last_assign_ms = (time.perf_counter() - t0) * 1000.0
        return sid

    def _assign_locked(self, vector: np.ndarray) -> int:
        if len(self._history) >= 20:
            sid = self._assign_with_recluster_locked(vector)
            if sid is not None:
                return sid
        if not self._centers:
            sid = self._create_speaker_locked(vector)
            self._bump_locked(sid)
            return sid
        similarities = np.asarray([float(np.dot(c, vector)) for c in self._centers])
        best = int(np.argmax(similarities))
        if float(similarities[best]) >= self.threshold:
            self._update_center_locked(best, vector)
            self._bump_locked(best)
            return best
        if len(self._centers) < self.max_speakers:
            sid = self._create_speaker_locked(vector)
            self._bump_locked(sid)
            return sid
        # Identity cap reached: keep the nearest existing speaker, as FunASR
        # HybridSpeakerTracker does, instead of growing unbounded identities.
        self._update_center_locked(best, vector)
        self._bump_locked(best)
        return best

    def _assign_with_recluster_locked(self, vector: np.ndarray) -> int | None:
        """Batch re-clustering once history is large enough for ClusterBackend.

        FunASR's ClusterBackend returns all-zero labels below 20 embeddings, so
        this path is only used above that threshold.  Failure falls back to the
        online centroid path.
        """
        try:
            from funasr.models.campplus.cluster_backend import ClusterBackend

            history = np.stack(list(self._history) + [vector], axis=0)
            backend = ClusterBackend(merge_thr=self.merge_thr)
            labels = np.asarray(backend(history, oracle_num=None))
            labels = self._canonical_labels(labels)
            centers = []
            for label in range(int(labels.max()) + 1):
                members = history[labels == label]
                if members.size == 0:
                    continue
                center = _l2_normalize(members.mean(axis=0))
                if center is not None:
                    centers.append(center)
            stable = self._map_centers_locked(centers)
            current_label = int(labels[-1])
            if current_label < 0 or current_label >= len(stable):
                return None
            sid = stable[current_label]
            if sid is None:
                return None
            self._bump_locked(sid)
            return int(sid)
        except Exception as e:
            self._last_error = f"recluster failed: {e}"
            return None

    @staticmethod
    def _canonical_labels(labels) -> np.ndarray:
        """Relabel clusters in chronological first-appearance order."""
        labels = np.asarray(labels).reshape(-1)
        mapping: dict[int, int] = {}
        for label in labels:
            label = int(label)
            if label not in mapping:
                mapping[label] = len(mapping)
        return np.asarray([mapping[int(v)] for v in labels], dtype=np.int32)

    def _map_centers_locked(self, centers: list[np.ndarray]) -> list[int | None]:
        stable: list[int | None] = []
        used_ids: set[int] = set()
        for center in centers:
            best_id = None
            best_similarity = float("-inf")
            if self._centers:
                sims = np.asarray([float(np.dot(center, c)) for c in self._centers])
                for candidate in np.argsort(sims)[::-1].tolist():
                    if candidate not in used_ids:
                        best_id = int(candidate)
                        best_similarity = float(sims[candidate])
                        break
            matched = best_id is not None and best_similarity >= self.threshold
            created = False
            if matched:
                pass
            elif len(self._centers) < self.max_speakers:
                best_id = self._create_speaker_locked(center)
                created = True
            elif best_id is None:
                if self._centers:
                    sims = np.asarray([float(np.dot(center, c)) for c in self._centers])
                    best_id = int(np.argmax(sims))
                else:
                    best_id = self._create_speaker_locked(center)
                    created = True
            if not created:
                self._update_center_locked(int(best_id), center)
            stable.append(int(best_id))
            used_ids.add(int(best_id))
        return stable

    def _create_speaker_locked(self, vector: np.ndarray) -> int:
        sid = len(self._centers)
        self._centers.append(vector.copy())
        self._center_counts.append(1)
        self._names.setdefault(sid, f"speaker_{sid}")
        self._counts.setdefault(sid, 0)
        return sid

    def _update_center_locked(self, sid: int, vector: np.ndarray):
        count = self._center_counts[sid]
        weight = 1.0 / min(count + 1, EMA_COUNT_CAP)
        updated = (1.0 - weight) * self._centers[sid] + weight * vector
        normalized = _l2_normalize(updated)
        if normalized is not None:
            self._centers[sid] = normalized
        self._center_counts[sid] = count + 1

    def _bump_locked(self, sid: int):
        now = time.time()
        self._counts[sid] = self._counts.get(sid, 0) + 1
        self._first_seen.setdefault(sid, now)
        self._last_seen[sid] = now
        self._names.setdefault(sid, f"speaker_{sid}")

    def _reset_clusters_locked(self):
        self._history.clear()
        self._centers = []
        self._center_counts = []
        self._names = {}
        self._counts = {}
        self._first_seen = {}
        self._last_seen = {}

    # -------------------------------------------------------------------- admin
    def rename(self, speaker_id: int, name: str) -> bool:
        """Attach an operator-supplied display name; never inferred by the model."""
        try:
            sid = int(speaker_id)
        except (TypeError, ValueError) as e:
            raise ValueError(f"invalid speaker id: {speaker_id!r}") from e
        cleaned = (name or "").strip()
        if not cleaned:
            raise ValueError("speaker name must not be empty")
        with self._lock:
            if sid < 0 or sid >= len(self._centers):
                raise KeyError(f"unknown speaker id: {sid}")
            self._names[sid] = cleaned
        return True

    def status(self) -> dict:
        """Snapshot for the host UI; IDs are integers and names may be renamed."""
        with self._lock:
            speakers = []
            for sid in range(len(self._centers)):
                speakers.append(
                    {
                        "id": sid,
                        "name": self._names.get(sid, f"speaker_{sid}"),
                        "segments": int(self._counts.get(sid, 0)),
                        "first_seen": self._first_seen.get(sid),
                        "last_seen": self._last_seen.get(sid),
                    }
                )
            return {
                "backend": self._backend,
                "model": self.model,
                "model_path": self._resolved_model_path,
                "device": self.device,
                "model_loaded": bool(self._backend_ready),
                "production_usable": self._backend == "campplus" and self._backend_ready,
                "available": self._backend_ready,
                "model_error": self._backend_error,
                "threshold": self.threshold,
                "merge_threshold": self.merge_thr,
                "max_speakers": self.max_speakers,
                "max_history_chunks": self.max_history_chunks,
                "embeddings_seen": len(self._history),
                "assignments": self._assignments,
                "unknown_assignments": self._unknown_assignments,
                "speakers": speakers,
                "last_embed_ms": self._last_embed_ms,
                "last_assign_ms": self._last_assign_ms,
                "last_error": self._last_error,
            }

    def close(self):
        """Drop the model reference so the process can exit promptly."""
        with self._embed_lock:
            self._model = None
            self._backend_ready = False
