"""Fixed-line A/V cache: key scheme, atomic store, validation, LRU prune.

Adapted from ``optimization/architecture/cache_store.py`` for the shipped app.
Standalone (no LiveTalking imports) so it can be unit-tested and reused by
``fixed_cache_build.py`` / ``fixed_cache_player.py``.

Layout (runtime data, excluded from git sync):

    meeting_host/cache/
      clips/<avatar_id>/<key20>/
        meta.json      # schema, text hash, voice/avatar, durations, checksums
        audio16k.wav   # exactly the PCM sent to /render (16k mono PCM16)
        video.mp4      # production /render output (25fps, 1280x698)
      .lock            # fcntl lock for write/prune (cache_dir only)

The key covers kind + normalized text + avatar + voice + TTS engine + pipeline
version, so a voice/avatar/pipeline change can never serve a stale clip.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import shutil
import tempfile
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Optional

import numpy as np
import soundfile as sf

SCHEMA = 1
PIPELINE_VERSION = os.getenv("HOST_FIXED_CACHE_PIPELINE", "fixed-v1")
SAMPLE_RATE = 16000
_FPS_RAW = os.getenv("KUNYU_RENDER_FPS",
                    os.getenv("REMOTE_RENDER_FPS", "25"))
try:
    FPS = int(_FPS_RAW)
except (TypeError, ValueError):
    FPS = 25
if FPS not in (25, 30):
    FPS = 25
CHUNK = 320  # 20 ms @16k, same as BaseAvatar/opt.fps=50
_SENTENCE_RE = re.compile(r"[^。！？!?；;\n]+(?:[。！？!?；;]+[\"'”’」』）)\]]*)?")


def segment_min_chars() -> int:
    """Minimum normalized characters before a line is split into sentence clips."""
    try:
        return max(1, int(os.getenv("HOST_FIXED_CACHE_SEGMENT_MIN_CHARS", "60")))
    except (TypeError, ValueError):
        return 60


def split_sentences(text: str) -> list[str]:
    """Split scripted text at sentence punctuation without dropping words.

    The original full text remains the parent cache key; each returned sentence
    is only a child cache key, synthesized with the same voice and joined back
    into one playback sequence.
    """
    raw = str(text or "").strip()
    if not raw:
        return []
    parts = [m.group(0).strip() for m in _SENTENCE_RE.finditer(raw)]
    parts = [part for part in parts if part]
    return parts or [raw]


def segment_texts(text: str, *, min_chars: int | None = None) -> list[str]:
    """Return sentence children for a long line, or [] for short/unsplit text."""
    raw = str(text or "").strip()
    threshold = segment_min_chars() if min_chars is None else max(1, int(min_chars))
    if len(raw) < threshold:
        return []
    parts = split_sentences(raw)
    return parts if len(parts) >= 2 else []


def normalize_text(text: str) -> str:
    """TTS-visible text normalized for hashing only (not for synthesis)."""
    return " ".join((text or "").split()).strip()


def text_sha256(text: str) -> str:
    return hashlib.sha256(normalize_text(text).encode("utf-8")).hexdigest()


def clip_key(*, kind: str, text: str, avatar_id: str, voice: str,
             tts_engine: str = "omnitts", pipeline: str = PIPELINE_VERSION,
             audio_only: bool = False, segment: bool = False) -> str:
    payload = {
        "schema": SCHEMA,
        "pipeline": pipeline,
        "kind": kind,
        "text": normalize_text(text),
        "avatar_id": avatar_id,
        "voice": voice,
        "tts_engine": tts_engine,
        "sample_rate": SAMPLE_RATE,
        "fps": FPS,
    }
    # A/V keys stay byte-identical to existing clips; audio-only clips and
    # sentence children live beside them under their own keys.
    if audio_only:
        payload["audio_only"] = True
    if segment:
        payload["segment"] = True
    blob = json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()[:20]


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


@dataclass(frozen=True)
class ClipMeta:
    schema: int
    pipeline: str
    key: str
    kind: str
    text: str
    text_sha256: str
    avatar_id: str
    voice: str
    tts_engine: str
    sample_rate: int
    fps: int
    audio_samples: int
    audio_sec: float
    frames: int
    width: int
    height: int
    audio_sha256: str
    video_sha256: str
    built_at: float
    build_ms: dict
    source_wav: Optional[str] = None
    audio_only: bool = False
    segment: bool = False

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "ClipMeta":
        known = {f for f in cls.__dataclass_fields__}  # type: ignore[attr-defined]
        return cls(**{k: v for k, v in d.items() if k in known})

    def frames_expected(self) -> int:
        return max(1, int(self.audio_sec * self.fps))

    def duration_error_frames(self) -> float:
        """How far the MP4 frame count is from the audio duration (in frames)."""
        if self.audio_only:
            return 0.0
        return abs(self.frames - self.frames_expected())


@dataclass(frozen=True)
class CachedClip:
    meta: ClipMeta
    dir: Path

    @property
    def audio_path(self) -> Path:
        return self.dir / "audio16k.wav"

    @property
    def video_path(self) -> Path:
        return self.dir / "video.mp4"

    def read_audio(self) -> np.ndarray:
        """float32 mono 16k samples; no resampling (build guarantees 16k)."""
        data, sr = sf.read(str(self.audio_path), dtype="float32", always_2d=False)
        if data.ndim > 1:
            data = data[:, 0]
        if sr != SAMPLE_RATE:
            raise ValueError(f"cache audio sample rate {sr} != {SAMPLE_RATE}")
        return np.asarray(data, dtype=np.float32)

    def open_video(self):
        """Return an open PyAV container for the cached MP4."""
        if self.meta.audio_only:
            raise RuntimeError("audio-only cache clip has no video track")
        import av
        return av.open(str(self.video_path))


class ClipStore:
    def __init__(self, root=None, *, pipeline: str = PIPELINE_VERSION):
        self.root = Path(root or os.getenv("HOST_FIXED_CACHE_DIR", "meeting_host/cache"))
        self.pipeline = pipeline

    # ── paths ────────────────────────────────────────────────
    def path_for(self, avatar_id: str, key: str) -> Path:
        return self.root / "clips" / avatar_id / key

    def _lock(self):
        self.root.mkdir(parents=True, exist_ok=True)
        fh = open(self.root / ".lock", "a+")
        fcntl.flock(fh, fcntl.LOCK_EX)
        return fh

    # ── lookup ───────────────────────────────────────────────
    def voices(self, avatar_id: str) -> dict[str, int]:
        """音色 -> 可用 clip 数。缓存 key 含音色，换音色后旧 clip 全部 miss。"""
        counts: dict[str, int] = {}
        base = self.root / "clips" / avatar_id
        if not base.is_dir():
            return counts
        for meta_path in base.glob("*/meta.json"):
            try:
                meta = ClipMeta.from_dict(json.loads(meta_path.read_text("utf-8")))
            except Exception:
                continue
            if (meta.schema != SCHEMA or meta.pipeline != self.pipeline
                    or meta.avatar_id != avatar_id or meta.sample_rate != SAMPLE_RATE
                    or meta.fps != FPS):
                continue
            if meta.segment:
                continue
            if not (meta_path.parent / "audio16k.wav").is_file():
                continue
            if not meta.audio_only and not (meta_path.parent / "video.mp4").is_file():
                continue
            counts[meta.voice] = counts.get(meta.voice, 0) + 1
        return counts

    def lookup(self, *, kind: str, text: str, avatar_id: str, voice: str,
               tts_engine: str = "omnitts",
               check_video: bool = False,
               audio_only: bool = False,
               segment: bool = False) -> Optional[CachedClip]:
        key = clip_key(kind=kind, text=text, avatar_id=avatar_id, voice=voice,
                       tts_engine=tts_engine, pipeline=self.pipeline,
                       audio_only=audio_only, segment=segment)
        d = self.path_for(avatar_id, key)
        meta_path = d / "meta.json"
        if not meta_path.is_file():
            return None
        try:
            meta = ClipMeta.from_dict(json.loads(meta_path.read_text("utf-8")))
            clip = CachedClip(meta=meta, dir=d)
            if (meta.schema != SCHEMA or meta.pipeline != self.pipeline
                    or meta.key != key or meta.kind != kind
                    or meta.avatar_id != avatar_id or meta.voice != voice
                    or meta.tts_engine != tts_engine
                    or meta.sample_rate != SAMPLE_RATE or meta.fps != FPS
                    or bool(meta.audio_only) != bool(audio_only)
                    or bool(meta.segment) != bool(segment)
                    or meta.text_sha256 != text_sha256(text)):
                return None
            if not clip.audio_path.is_file():
                return None
            if clip.audio_path.stat().st_size == 0:
                return None
            if not audio_only:
                if not clip.video_path.is_file() or clip.video_path.stat().st_size == 0:
                    return None
                if meta.duration_error_frames() > 1.5:
                    return None
                if check_video and not self._video_ok(clip):
                    return None
            return clip
        except Exception:
            return None

    def lookup_preferred(self, *, prefer_audio_only: bool = False,
                         **kwargs) -> Optional[CachedClip]:
        """Pick the variant the current presenter can actually play."""
        if prefer_audio_only:
            clip = self.lookup(audio_only=True, **kwargs)
            if clip is not None:
                return clip
        return self.lookup(audio_only=False, **kwargs)

    @staticmethod
    def _video_ok(clip: CachedClip) -> bool:
        try:
            import av
            with av.open(str(clip.video_path)) as c:
                stream = c.streams.video[0]
                frame = next(iter(c.decode(stream)))
                return frame is not None and frame.width > 0
        except Exception:
            return False

    # ── write ────────────────────────────────────────────────
    def write(self, *, kind: str, text: str, avatar_id: str, voice: str,
              audio16k: np.ndarray, mp4_bytes: Optional[bytes] = None,
              tts_engine: str = "omnitts",
              build_ms: Optional[dict] = None, source_wav: Optional[str] = None,
              force: bool = False, verify_video: bool = True,
              audio_only: bool = False, segment: bool = False) -> CachedClip:
        key = clip_key(kind=kind, text=text, avatar_id=avatar_id, voice=voice,
                       tts_engine=tts_engine, pipeline=self.pipeline,
                       audio_only=audio_only, segment=segment)
        final_dir = self.path_for(avatar_id, key)
        if final_dir.exists() and not force:
            existing = self.lookup(kind=kind, text=text, avatar_id=avatar_id,
                                   voice=voice, tts_engine=tts_engine,
                                   check_video=verify_video, audio_only=audio_only,
                                   segment=segment)
            if existing is not None:
                return existing
        audio16k = np.asarray(audio16k, dtype=np.float32).reshape(-1)
        if audio16k.size < int(0.2 * SAMPLE_RATE):
            raise ValueError("cache clip audio < 0.2s; render API would reject it")
        if not audio_only:
            if mp4_bytes is None or len(mp4_bytes) == 0:
                raise ValueError("A/V cache clip requires render mp4 bytes")

        avatar_dir = self.path_for(avatar_id, "")
        avatar_dir.mkdir(parents=True, exist_ok=True)
        tmp_dir = Path(tempfile.mkdtemp(prefix=f".{key}.tmp-", dir=str(avatar_dir)))
        try:
            audio_path = tmp_dir / "audio16k.wav"
            sf.write(str(audio_path), audio16k, SAMPLE_RATE, subtype="PCM_16")
            video_path = tmp_dir / "video.mp4"
            if audio_only:
                frames, width, height = (0, 0, 0)
                video_sha = ""
            else:
                video_path.write_bytes(mp4_bytes)
                frames, width, height = (self._probe_video(video_path)
                                          if verify_video else (0, 0, 0))
                video_sha = _sha256_file(video_path)
            meta = ClipMeta(
                schema=SCHEMA, pipeline=self.pipeline, key=key, kind=kind,
                text=normalize_text(text), text_sha256=text_sha256(text),
                avatar_id=avatar_id, voice=voice, tts_engine=tts_engine,
                sample_rate=SAMPLE_RATE, fps=FPS, audio_samples=int(audio16k.size),
                audio_sec=round(audio16k.size / SAMPLE_RATE, 3), frames=frames,
                width=width, height=height,
                audio_sha256=_sha256_file(audio_path),
                video_sha256=video_sha,
                built_at=time.time(), build_ms=dict(build_ms or {}),
                source_wav=source_wav, audio_only=audio_only, segment=segment,
            )
            (tmp_dir / "meta.json").write_text(
                json.dumps(meta.to_dict(), ensure_ascii=False, indent=2), "utf-8")
            with self._lock():
                final_dir.parent.mkdir(parents=True, exist_ok=True)
                if final_dir.exists():
                    if not force:
                        shutil.rmtree(tmp_dir, ignore_errors=True)
                        existing = self.lookup(kind=kind, text=text,
                                               avatar_id=avatar_id, voice=voice,
                                               tts_engine=tts_engine,
                                               audio_only=audio_only,
                                               segment=segment)
                        if existing is None:
                            raise RuntimeError("cache dir appeared concurrently but is invalid")
                        return existing
                    shutil.rmtree(final_dir, ignore_errors=True)
                os.replace(tmp_dir, final_dir)
            return CachedClip(meta=meta, dir=final_dir)
        finally:
            if tmp_dir.exists():
                shutil.rmtree(tmp_dir, ignore_errors=True)

    @staticmethod
    def _probe_video(path: Path):
        import av
        frames = 0
        width = height = 0
        with av.open(str(path)) as c:
            stream = c.streams.video[0]
            width, height = stream.codec_context.width, stream.codec_context.height
            for frame in c.decode(stream):
                if frames == 0:
                    width, height = frame.width, frame.height
                frames += 1
        if frames == 0:
            raise ValueError("render returned a video with zero frames")
        return frames, width, height

    # ── maintenance ──────────────────────────────────────────
    def clips(self):
        base = self.root / "clips"
        if not base.is_dir():
            return
        for avatar_dir in base.iterdir():
            if not avatar_dir.is_dir():
                continue
            for d in avatar_dir.iterdir():
                if d.is_dir() and (d / "meta.json").is_file():
                    yield d

    def stats(self) -> dict:
        items = []
        for d in self.clips():
            size = sum(p.stat().st_size for p in d.iterdir() if p.is_file())
            items.append({"dir": str(d), "bytes": size,
                          "mtime": (d / "meta.json").stat().st_mtime})
        return {"root": str(self.root), "clips": len(items),
                "bytes": sum(i["bytes"] for i in items), "items": items}

    def prune(self, max_bytes: int = 200 << 20, max_clips: int = 256) -> dict:
        """Drop oldest clips (by meta.json mtime) until both caps hold."""
        with self._lock():
            entries = sorted(self.stats()["items"], key=lambda i: i["mtime"])
            removed, total = [], sum(e["bytes"] for e in entries)
            while entries and (total > max_bytes or len(entries) > max_clips):
                victim = entries.pop(0)
                shutil.rmtree(victim["dir"], ignore_errors=True)
                removed.append(victim["dir"])
                total -= victim["bytes"]
            return {"removed": removed, "remaining": len(entries), "bytes": total}
