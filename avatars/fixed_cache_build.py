#!/usr/bin/env python3
"""Build one fixed-line A/V cache clip (TTS WAV + MuseTalk MP4).

Adapted from ``optimization/architecture/cache_build.py`` for the shipped app.
It is READ-ONLY with respect to the running services: one optional TTS request
and one /render request, never a restart/config change, and it refuses to run
while a meeting is live.

Examples
--------
# from an existing production TTS WAV (recommended for validation; no TTS call)
venv/bin/python -m avatars.fixed_cache_build --kind opening \
    --text-file /tmp/opening.txt --wav meeting_host/baseline/.../tts/opening.wav

# synthesize with the production TTS first (idle only)
venv/bin/python -m avatars.fixed_cache_build --kind closing \
    --text "今天的会议到这里，我是鲲语，已经把结论和待办整理到纪要里。散会。" --tts

# check without writing
venv/bin/python -m avatars.fixed_cache_build ... --dry-run
"""
from __future__ import annotations

import argparse
import contextlib
import json
import os
import tempfile
import threading
import time
from pathlib import Path

try:  # imported as ``avatars.fixed_cache_build`` in the app
    from avatars.fixed_cache_store import (
        ClipStore, SAMPLE_RATE, clip_key, normalize_text, segment_texts,
    )
except ImportError:  # direct script/test import from the avatars directory
    from fixed_cache_store import (  # type: ignore[no-redef]
        ClipStore, SAMPLE_RATE, clip_key, normalize_text, segment_texts,
    )


class BuildCancelled(RuntimeError):
    """A newer interactive request (or client abort) superseded this build."""


_BUILD_LOCKS_GUARD = threading.Lock()
_BUILD_LOCKS: dict = {}
_BUILD_INFLIGHT: dict = {}
_BUILD_SCOPES: dict = {}


@contextlib.contextmanager
def clip_build_lock(store, *, kind: str, text: str, avatar_id: str, voice: str,
                    tts_engine: str = "omnitts", audio_only: bool = False,
                    segment: bool = False):
    """Serialize one cache key across interactive and batch builders."""
    key = (str(store.root), clip_key(
        kind=kind, text=text, avatar_id=avatar_id, voice=voice,
        tts_engine=tts_engine, pipeline=store.pipeline, audio_only=audio_only,
        segment=segment))
    with _BUILD_LOCKS_GUARD:
        lock = _BUILD_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _BUILD_LOCKS[key] = lock
    lock.acquire()
    try:
        yield
    finally:
        lock.release()
_ENV_FILE = Path(__file__).resolve().parents[1] / ".env"


def load_env() -> None:
    """Load the app's ``.env`` for CLI entry points — never on import.

    app.py already calls ``load_dotenv()`` before importing anything local, so
    the service path does not need this.  ``python -m avatars.fixed_cache_build``
    and other CLIs do.  Loading it at import time would write the 150
    production ``.env`` into ``os.environ`` for every module imported afterwards
    in the same process (test-order pollution: e.g. tests/test_remote_m150
    would then take the production A/V path).
    """
    try:
        from dotenv import load_dotenv
    except Exception:  # python-dotenv is optional for library/test use
        return
    load_dotenv(_ENV_FILE)


def _env_max_bytes() -> int:
    return int(os.getenv("HOST_FIXED_CACHE_MAX_BYTES", str(200 << 20)))


def _env_max_clips() -> int:
    return int(os.getenv("HOST_FIXED_CACHE_MAX_CLIPS", "256"))


# Import-time values only see the ambient environment (no .env); main() re-reads
# them after ``load_env()`` so CLI defaults still match the service caps
# (otherwise the 256-clip default prunes production clips across avatars).
DEFAULT_MAX_BYTES = _env_max_bytes()
DEFAULT_MAX_CLIPS = _env_max_clips()


def idle_guard(app_url: str, allow_unknown: bool) -> dict:
    """Refuse to warm the cache while a meeting is running."""
    import requests
    import urllib3
    urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
    try:
        r = requests.get(f"{app_url.rstrip('/')}/api/host/status", timeout=5,
                         verify=not app_url.startswith("https"))
        data = (r.json() or {}).get("data") or {}
        brain = data.get("brain") or {}
        state = brain.get("state") if isinstance(brain, dict) else None
        busy = bool(data.get("running")) or state in ("discussing", "closing")
        if busy:
            raise SystemExit(f"refuse: meeting live (running={data.get('running')} state={state})")
        return {"ok": True, "running": data.get("running"), "state": state}
    except SystemExit:
        raise
    except Exception as exc:
        if allow_unknown:
            return {"ok": False, "error": str(exc), "allowed": True}
        raise SystemExit(f"refuse: cannot verify idle ({exc}); pass --allow-unknown to override")


def load_audio_16k(path: str) -> "object":
    import numpy as np
    import resampy
    import soundfile as sf
    data, sr = sf.read(path, dtype="float32", always_2d=False)
    if data.ndim > 1:
        data = data[:, 0]
    data = np.asarray(data, dtype=np.float32)
    if sr != SAMPLE_RATE:
        data = resampy.resample(data, sr_orig=sr, sr_new=SAMPLE_RATE).astype(np.float32)
    return data


def pcm16_wav_bytes(audio: "object") -> bytes:
    import io
    import wave
    import numpy as np
    pcm = (np.clip(audio, -1.0, 1.0) * 32767.0).astype(np.int16)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SAMPLE_RATE)
        w.writeframes(pcm.tobytes())
    return buf.getvalue()


def synth_tts(text: str, server: str, voice: str, language: str, task_type: str,
              initial_frames: int, timeout: float = 180.0,
              cancel_event: "threading.Event | None" = None) -> bytes:
    """Collect one production TTS stream (WAV bytes) with the live safety cap."""
    import requests
    from tts.voice_guard import require_voice
    voice = require_voice(voice, source="fixed_cache")
    body = {
        "input": text, "voice": voice, "response_format": "wav", "speed": 1.0,
        "language": language, "task_type": task_type, "stream": True,
        "stream_format": "audio",
    }
    if initial_frames > 0:
        body["initial_codec_chunk_frames"] = initial_frames
    try:
        from tts.omnitts import server_token_cap
        cap = server_token_cap(text)
    except Exception:
        cap = 0
    if cap > 0:
        body["max_new_tokens"] = cap
    if cancel_event is not None and cancel_event.is_set():
        raise BuildCancelled("superseded")
    chunks = []
    with requests.post(f"{server.rstrip('/')}/v1/audio/speech", json=body,
                       stream=True, timeout=(5, timeout)) as r:
        r.raise_for_status()
        for chunk in r.iter_content(chunk_size=None):
            if cancel_event is not None and cancel_event.is_set():
                raise BuildCancelled("superseded")
            if chunk:
                chunks.append(chunk)
    return b"".join(chunks)


def render_mp4(audio16k, render_url: str, connect_timeout: float = 5.0,
               read_timeout: float = 120.0) -> tuple[bytes, float]:
    import requests
    t0 = time.perf_counter()
    r = requests.post(f"{render_url.rstrip('/')}/render",
                      data=pcm16_wav_bytes(audio16k),
                      headers={"Content-Type": "application/octet-stream"},
                      timeout=(connect_timeout, read_timeout))
    elapsed = time.perf_counter() - t0
    if r.status_code != 200 or not r.content:
        raise RuntimeError(f"render HTTP {r.status_code}: {r.text[:200]}")
    return r.content, elapsed


def _audio_from_tts(text: str, tts_server: str, voice: str, language: str,
                    task_type: str, initial_frames: int, cache_dir: str | None,
                    cancel_event: "threading.Event | None" = None):
    wav = synth_tts(text, tts_server, voice, language, task_type,
                    initial_frames, cancel_event=cancel_event)
    if cache_dir:
        Path(cache_dir).mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(suffix=".wav", delete=True, dir=cache_dir or None) as f:
        f.write(wav)
        f.flush()
        return load_audio_16k(f.name)


def main(argv=None) -> int:
    load_env()  # CLI only: .env caps/URLs for this process (no import-time leak)
    ap = argparse.ArgumentParser()
    ap.add_argument("--kind", required=True)
    ap.add_argument("--text")
    ap.add_argument("--text-file")
    ap.add_argument("--wav", help="existing TTS wav (24k/16k); skips TTS call")
    ap.add_argument("--tts", action="store_true", help="synthesize via production TTS")
    ap.add_argument("--audio-only", action="store_true",
                    help="procedural presenter: store audio only, skip /render")
    ap.add_argument("--avatar", default=os.getenv("HOST_FIXED_CACHE_AVATAR", "a36"))
    ap.add_argument("--voice", default=os.getenv("REF_FILE", "zh_female_ref1"))
    ap.add_argument("--tts-engine", default=os.getenv("TTS_ENGINE", "omnitts"))
    ap.add_argument("--tts-server", default=os.getenv("TTS_SERVER", "http://127.0.0.1:8002"))
    ap.add_argument("--render-url", default=os.getenv("HOST_RENDER_URL", "http://127.0.0.1:18830"))
    ap.add_argument("--app-url", default=os.getenv("HOST_SERVER_URL", "https://127.0.0.1:8010"))
    ap.add_argument("--cache-dir", default=None,
                    help="default HOST_FIXED_CACHE_DIR or meeting_host/cache")
    ap.add_argument("--language", default="Chinese")
    ap.add_argument("--task-type", default="Base")
    ap.add_argument("--initial-frames", type=int, default=8)
    ap.add_argument("--max-bytes", type=int, default=_env_max_bytes())
    ap.add_argument("--max-clips", type=int, default=_env_max_clips())
    ap.add_argument("--no-prune", action="store_true")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--allow-unknown", action="store_true")
    ap.add_argument("--no-idle-guard", action="store_true")
    args = ap.parse_args(argv)

    text = args.text or (Path(args.text_file).read_text("utf-8") if args.text_file else None)
    if not text:
        raise SystemExit("need --text or --text-file")
    text = text.strip()

    guard = {"skipped": True}
    if not args.no_idle_guard:
        guard = idle_guard(args.app_url, args.allow_unknown)

    store = ClipStore(args.cache_dir)
    existing = store.lookup(kind=args.kind, text=text, avatar_id=args.avatar,
                            voice=args.voice, tts_engine=args.tts_engine,
                            check_video=not args.audio_only,
                            audio_only=args.audio_only)
    if existing is not None and not args.force:
        print(json.dumps({"hit": True, "dir": str(existing.dir),
                          "meta": existing.meta.to_dict()},
                         ensure_ascii=False, indent=2))
        return 0

    t0 = time.perf_counter()
    build_ms = {}
    if args.wav:
        t = time.perf_counter()
        audio = load_audio_16k(args.wav)
        build_ms["audio_load_ms"] = round((time.perf_counter() - t) * 1000, 1)
    elif args.tts:
        t = time.perf_counter()
        audio = _audio_from_tts(text, args.tts_server, args.voice, args.language,
                                args.task_type, args.initial_frames, str(store.root))
        build_ms["tts_ms"] = round((time.perf_counter() - t) * 1000, 1)
    else:
        raise SystemExit("need --wav or --tts")

    audio_sec = len(audio) / SAMPLE_RATE
    if audio_sec < 0.2:
        raise SystemExit(f"audio too short: {audio_sec:.2f}s")
    mp4 = None
    render_s = 0.0
    if not args.audio_only:
        mp4, render_s = render_mp4(audio, args.render_url)
        build_ms["render_ms"] = round(render_s * 1000, 1)

    if args.dry_run:
        frames = 0
        if mp4 is not None:
            import av
            import io
            with av.open(io.BytesIO(mp4)) as c:
                for _ in c.decode(c.streams.video[0]):
                    frames += 1
        print(json.dumps({"dry_run": True, "audio_sec": round(audio_sec, 3),
                          "audio_only": bool(args.audio_only),
                          "mp4_bytes": len(mp4) if mp4 is not None else 0,
                          "video_frames": frames,
                          "render_s": round(render_s, 3), "build_ms": build_ms,
                          "guard": guard}, ensure_ascii=False, indent=2))
        return 0

    clip = store.write(kind=args.kind, text=text, avatar_id=args.avatar,
                       voice=args.voice, tts_engine=args.tts_engine,
                       audio16k=audio, mp4_bytes=mp4, audio_only=args.audio_only,
                       build_ms={**build_ms,
                                 "total_ms": round((time.perf_counter() - t0) * 1000, 1)},
                       source_wav=args.wav, force=args.force)
    pruned = None
    if not args.no_prune:
        pruned = store.prune(max_bytes=args.max_bytes, max_clips=args.max_clips)
    print(json.dumps({"hit": False, "dir": str(clip.dir),
                      "meta": clip.meta.to_dict(), "guard": guard,
                      "prune": pruned}, ensure_ascii=False, indent=2))
    return 0


# ── sentence-level sub-cache for long scripted lines ─────────────────────────
_SEGMENT_JOBS_GUARD = threading.Lock()
_SEGMENT_JOBS: dict = {}


class _CancelLink:
    """Treat several cancellation events as one for synth_tts checks."""

    def __init__(self, *events):
        self.events = [event for event in events if event is not None]

    def is_set(self) -> bool:
        return any(event.is_set() for event in self.events)


def _segment_job_key(store, text: str, kind: str, avatar_id: str, voice: str,
                     tts_engine: str, audio_only: bool) -> tuple:
    return (str(store.root), kind, normalize_text(text), avatar_id, voice,
            tts_engine, bool(audio_only))


def _segment_scope(store, kind: str, avatar_id: str, voice: str,
                   tts_engine: str, audio_only: bool) -> tuple:
    return (str(store.root), kind, avatar_id, voice, tts_engine, bool(audio_only))


def _segment_lookup(store, seg_text: str, *, kind: str, avatar_id: str,
                    voice: str, tts_engine: str, audio_only: bool):
    return store.lookup(kind=kind, text=seg_text, avatar_id=avatar_id,
                        voice=voice, tts_engine=tts_engine,
                        check_video=False, audio_only=audio_only,
                        segment=True)


def _ensure_segment_clip(store, seg_text: str, *, kind: str, avatar_id: str,
                         voice: str, tts_engine: str, audio_only: bool,
                         synth_fn, replace: bool = False):
    """Return (clip, built, build_ms) for one sentence child."""
    with clip_build_lock(store, kind=kind, text=seg_text,
                         avatar_id=avatar_id, voice=voice,
                         tts_engine=tts_engine, audio_only=audio_only,
                         segment=True):
        existing = _segment_lookup(
            store, seg_text, kind=kind, avatar_id=avatar_id, voice=voice,
            tts_engine=tts_engine, audio_only=audio_only)
        if existing is not None and not replace:
            return existing, False, {}
        t0 = time.perf_counter()
        audio = synth_fn(seg_text)
        ms = {"tts_ms": round((time.perf_counter() - t0) * 1000, 1)}
        clip = store.write(
            kind=kind, text=seg_text, avatar_id=avatar_id, voice=voice,
            tts_engine=tts_engine, audio16k=audio, mp4_bytes=None,
            audio_only=audio_only, build_ms=ms, force=replace, segment=True)
        return clip, True, ms


def _assemble_full_clip(store, segments: list[str], *, text: str, kind: str,
                        avatar_id: str, voice: str, tts_engine: str,
                        audio_only: bool, replace: bool = False,
                        build_ms: dict | None = None):
    """Concatenate sentence children into the normal parent clip."""
    with clip_build_lock(store, kind=kind, text=text, avatar_id=avatar_id,
                         voice=voice, tts_engine=tts_engine,
                         audio_only=audio_only):
        existing = store.lookup(
            kind=kind, text=text, avatar_id=avatar_id, voice=voice,
            tts_engine=tts_engine, check_video=False, audio_only=audio_only)
        if existing is not None and not replace:
            return existing, False
        clips = []
        for seg_text in segments:
            clip = _segment_lookup(
                store, seg_text, kind=kind, avatar_id=avatar_id, voice=voice,
                tts_engine=tts_engine, audio_only=audio_only)
            if clip is None:
                raise RuntimeError("sentence cache incomplete")
            clips.append(clip)
        import numpy as np
        audio = np.concatenate([clip.read_audio() for clip in clips]).astype(
            np.float32)
        clip = store.write(
            kind=kind, text=text, avatar_id=avatar_id, voice=voice,
            tts_engine=tts_engine, audio16k=audio, mp4_bytes=None,
            audio_only=audio_only, build_ms=dict(build_ms or {}),
            force=replace)
        return clip, True


def build_segment_clips(store, text: str, *, kind: str, avatar_id: str,
                        voice: str, tts_engine: str = "omnitts",
                        audio_only: bool = True, synth_fn, replace: bool = False):
    """Build any missing sentence children, then concatenate the parent clip.

    Each child is written as soon as its TTS finishes, so a player can start
    the first sentence while later sentences are still being synthesized.
    """
    segments = segment_texts(text)
    if not segments:
        raise ValueError("text is too short or has no sentence boundary")
    t0 = time.perf_counter()
    built_count = 0
    tts_ms = 0.0
    for seg_text in segments:
        _, built, ms = _ensure_segment_clip(
            store, seg_text, kind=kind, avatar_id=avatar_id, voice=voice,
            tts_engine=tts_engine, audio_only=audio_only,
            synth_fn=synth_fn, replace=replace)
        if built:
            built_count += 1
            tts_ms += float(ms.get("tts_ms") or 0.0)
    build_ms = {"total_ms": round((time.perf_counter() - t0) * 1000, 1),
                "tts_ms": round(tts_ms, 1),
                "segments": len(segments), "segments_built": built_count}
    clip, assembled = _assemble_full_clip(
        store, segments, text=text, kind=kind, avatar_id=avatar_id,
        voice=voice, tts_engine=tts_engine, audio_only=audio_only,
        replace=replace, build_ms=build_ms)
    return clip, segments, built_count, assembled


def _cleanup_segment_job(job: dict) -> None:
    job["first_event"].set()
    with _SEGMENT_JOBS_GUARD:
        if _SEGMENT_JOBS.get(job["key"]) is job:
            _SEGMENT_JOBS.pop(job["key"], None)
        current = _BUILD_SCOPES.get(job["scope"])
        if current is not None and current[0] == job["key"] and current[1] is job["cancel"]:
            _BUILD_SCOPES.pop(job["scope"], None)


def _segment_background(job: dict, store, text: str, kind: str,
                        avatar_id: str, voice: str, tts_engine: str, *,
                        tts_server: str, language: str, task_type: str,
                        initial_frames: int, allow_live: bool, app_url: str,
                        max_bytes: int, max_clips: int) -> None:
    import logging
    log = logging.getLogger("fixed-cache")
    cancel = job["cancel"]
    segments = job["segments"]
    try:
        def synth(seg_text: str):
            return _audio_from_tts(
                seg_text, tts_server, voice, language, task_type,
                initial_frames, str(store.root), cancel_event=cancel)

        for seg_text in segments:
            if cancel.is_set():
                raise BuildCancelled("superseded")
            if not allow_live:
                idle_guard(app_url, allow_unknown=False)
            _ensure_segment_clip(
                store, seg_text, kind=kind, avatar_id=avatar_id, voice=voice,
                tts_engine=tts_engine, audio_only=True,
                synth_fn=synth, replace=False)
            ready = sum(1 for seg in segments if _segment_lookup(
                store, seg, kind=kind, avatar_id=avatar_id, voice=voice,
                tts_engine=tts_engine, audio_only=True) is not None)
            job["ready"] = ready
        if cancel.is_set():
            raise BuildCancelled("superseded")
        full, _ = _assemble_full_clip(
            store, segments, text=text, kind=kind, avatar_id=avatar_id,
            voice=voice, tts_engine=tts_engine, audio_only=True,
            build_ms={"total_ms": round(
                (time.perf_counter() - job["started"]) * 1000, 1),
                "segments": len(segments)})
        pruned = store.prune(max_bytes=max_bytes, max_clips=max_clips)
        job["full"] = str(full.dir)
        job["prune"] = pruned
        job["state"] = "done"
        log.info("fixed cache segmented kind=%s key=%s segments=%d dir=%s",
                 kind, full.meta.key, len(segments), full.dir)
    except BuildCancelled:
        job["state"] = "cancelled"
    except SystemExit as exc:
        job["state"] = "failed"
        job["error"] = str(exc)[:300]
    except Exception as exc:
        job["state"] = "failed"
        job["error"] = f"{type(exc).__name__}: {exc}"[:300]
        log.warning("fixed cache segmented warm skipped (%s): %s", kind, exc)
    finally:
        _cleanup_segment_job(job)


def _segment_snapshot(job: dict) -> dict:
    return {
        "status": "partial" if job["state"] == "building" else job["state"],
        "audio_only": True,
        "first_ready": bool(job["first_ready"]),
        "segments_total": len(job["segments"]),
        "segments_ready": int(job["ready"]),
        "dir": job.get("first_dir"),
        "full_dir": job.get("full"),
    }


def _build_segmented_async(store, text: str, kind: str, avatar_id: str,
                           voice: str, tts_engine: str, *, segments: list[str],
                           tts_server: str, render_url: str, app_url: str,
                           language: str, task_type: str,
                           initial_frames: int, replace: bool,
                           max_bytes: int, max_clips: int, allow_live: bool,
                           interactive: bool,
                           cancel_event: "threading.Event | None") -> dict:
    """First sentence first, remaining sentences in a background thread."""
    import logging
    log = logging.getLogger("fixed-cache")
    # Full parent hit (including an existing A/V clip playable behind Xiaotai).
    existing = store.lookup(
        kind=kind, text=text, avatar_id=avatar_id, voice=voice,
        tts_engine=tts_engine, check_video=False, audio_only=True)
    if existing is None and not replace:
        existing = store.lookup(
            kind=kind, text=text, avatar_id=avatar_id, voice=voice,
            tts_engine=tts_engine, check_video=False, audio_only=False)
    if existing is not None and not replace:
        return {"status": "hit", "dir": str(existing.dir),
                "key": existing.meta.key,
                "audio_only": bool(existing.meta.audio_only)}
    if cancel_event is not None and cancel_event.is_set():
        return {"status": "skipped", "reason": "superseded"}
    if interactive and cancel_event is None:
        cancel_event = threading.Event()
    key = _segment_job_key(store, text, kind, avatar_id, voice, tts_engine, True)
    scope = _segment_scope(store, kind, avatar_id, voice, tts_engine, True)
    with _SEGMENT_JOBS_GUARD:
        if interactive:
            previous = _BUILD_SCOPES.get(scope)
            if previous is not None and previous[0] != key:
                previous[1].set()
        job = _SEGMENT_JOBS.get(key)
        owner = False
        if job is None:
            job = {
                "key": key, "scope": scope, "segments": list(segments),
                "cancel": threading.Event(), "first_event": threading.Event(),
                "state": "building", "ready": 0, "first_ready": False,
                "first_dir": None, "full": None, "error": None,
                "started": time.perf_counter(),
            }
            _SEGMENT_JOBS[key] = job
            _BUILD_SCOPES[scope] = (key, job["cancel"])
            owner = True
    if not owner:
        if not job["first_event"].is_set():
            job["first_event"].wait()
        if job["state"] == "done":
            full = store.lookup(kind=kind, text=text, avatar_id=avatar_id,
                                voice=voice, tts_engine=tts_engine,
                                check_video=False, audio_only=True)
            if full is not None:
                return {"status": "hit", "dir": str(full.dir),
                        "key": full.meta.key, "audio_only": True}
        return _segment_snapshot(job)
    try:
        # First sentence is built before returning so the player can start now.
        first = _segment_lookup(
            store, segments[0], kind=kind, avatar_id=avatar_id, voice=voice,
            tts_engine=tts_engine, audio_only=True)
        first_ms = {}
        if first is None or replace:
            if cancel_event is not None and cancel_event.is_set():
                raise BuildCancelled("superseded")
            if not allow_live:
                idle_guard(app_url, allow_unknown=False)

            def first_synth(seg_text: str):
                return _audio_from_tts(
                    seg_text, tts_server, voice, language, task_type,
                    initial_frames, str(store.root),
                    cancel_event=_CancelLink(job["cancel"], cancel_event))

            first, built, first_ms = _ensure_segment_clip(
                store, segments[0], kind=kind, avatar_id=avatar_id,
                voice=voice, tts_engine=tts_engine, audio_only=True,
                synth_fn=first_synth, replace=replace)
            log.info("fixed cache segment first kind=%s key=%s dir=%s built=%s",
                     kind, first.meta.key, first.dir, built)
        job["first_ready"] = True
        job["first_dir"] = str(first.dir)
        job["ready"] = sum(1 for seg in segments if _segment_lookup(
            store, seg, kind=kind, avatar_id=avatar_id, voice=voice,
            tts_engine=tts_engine, audio_only=True) is not None)
        job["first_event"].set()
        if job["ready"] >= len(segments):
            full, assembled = _assemble_full_clip(
                store, segments, text=text, kind=kind, avatar_id=avatar_id,
                voice=voice, tts_engine=tts_engine, audio_only=True,
                replace=replace,
                build_ms={"total_ms": round(
                    (time.perf_counter() - job["started"]) * 1000, 1),
                    "segments": len(segments)})
            pruned = store.prune(max_bytes=max_bytes, max_clips=max_clips)
            job["full"] = str(full.dir)
            job["state"] = "done"
            _cleanup_segment_job(job)
            return {"status": "built" if assembled else "hit",
                    "dir": str(full.dir), "key": full.meta.key,
                    "audio_only": True, "segments_total": len(segments),
                    "segments_ready": len(segments),
                    "first_ready": True, "build_ms": first_ms,
                    "prune": pruned}
        threading.Thread(
            target=_segment_background, name="fixed-cache-segments", daemon=True,
            args=(job, store, text, kind, avatar_id, voice, tts_engine),
            kwargs={"tts_server": tts_server, "language": language,
                    "task_type": task_type, "initial_frames": initial_frames,
                    "allow_live": allow_live, "app_url": app_url,
                    "max_bytes": max_bytes, "max_clips": max_clips},
        ).start()
        snap = _segment_snapshot(job)
        snap["build_ms"] = first_ms
        return snap
    except BuildCancelled:
        job["state"] = "cancelled"
        _cleanup_segment_job(job)
        return {"status": "skipped", "reason": "superseded"}
    except Exception as exc:
        job["state"] = "failed"
        job["error"] = f"{type(exc).__name__}: {exc}"[:300]
        _cleanup_segment_job(job)
        log.warning("fixed cache segmented first segment skipped: %s", exc)
        return {"status": "skipped", "reason": job["error"]}


# ── library entry used by the optional prewarm hook ─────────────────────────
def build_async(store, text: str, kind: str, avatar_id: str, voice: str,
                tts_engine: str = "omnitts", *,
                tts_server: str = "http://127.0.0.1:8002",
                render_url: str = "http://127.0.0.1:18830",
                app_url: str = "https://127.0.0.1:8010",
                wav_path: str | None = None,
                language: str = "Chinese", task_type: str = "Base",
                initial_frames: int = 8, replace: bool = False,
                max_bytes: int | None = None,
                max_clips: int | None = None,
                allow_live: bool = False,
                audio_only: bool = False,
                interactive: bool = False,
                cancel_event: "threading.Event | None" = None) -> dict:
    """Best-effort warm: never raises, never blocks the live line.

    Called in a daemon thread by the production hook; the idle guard is
    re-checked here, right before the one TTS and one /render request.
    ``audio_only`` skips /render for the procedural presenter. Interactive
    requests join an identical in-flight build and supersede an older text for
    the same kind/avatar/voice so rapid edits do not queue competing TTS calls.
    """
    import logging
    log = logging.getLogger("fixed-cache")
    if max_bytes is None:
        max_bytes = _env_max_bytes()
    if max_clips is None:
        max_clips = _env_max_clips()
    segments = segment_texts(text) if (audio_only and not wav_path) else []
    if segments:
        return _build_segmented_async(
            store, text, kind, avatar_id, voice, tts_engine,
            segments=segments, tts_server=tts_server, render_url=render_url,
            app_url=app_url, language=language, task_type=task_type,
            initial_frames=initial_frames, replace=replace,
            max_bytes=max_bytes, max_clips=max_clips, allow_live=allow_live,
            interactive=interactive, cancel_event=cancel_event)
    key_scope = (
        str(store.root), kind, normalize_text(text), avatar_id, voice,
        tts_engine, bool(audio_only),
    )
    scope = (str(store.root), kind, avatar_id, voice, tts_engine, bool(audio_only))
    if interactive and cancel_event is None:
        cancel_event = threading.Event()
    attempts = 0
    while True:
        with _BUILD_LOCKS_GUARD:
            existing_job = _BUILD_INFLIGHT.get(key_scope)
            slot = None
            if existing_job is None:
                if interactive:
                    previous = _BUILD_SCOPES.get(scope)
                    if previous is not None and previous[0] != key_scope:
                        previous[1].set()
                    _BUILD_SCOPES[scope] = (key_scope, cancel_event)
                slot = {"event": threading.Event(), "result": None}
                _BUILD_INFLIGHT[key_scope] = slot
        if slot is not None:
            break
        existing_job["event"].wait()
        joined = dict(existing_job["result"] or {
            "status": "skipped", "reason": "build failed"})
        if (joined.get("status") == "skipped"
                and joined.get("reason") == "superseded"
                and (cancel_event is None or not cancel_event.is_set())):
            with _BUILD_LOCKS_GUARD:
                current = _BUILD_SCOPES.get(scope)
                newer_active = current is not None and current[0] != key_scope
            if not newer_active and attempts < 5:
                attempts += 1
                continue
        return joined
    result = {"status": "skipped", "reason": "build failed"}
    try:
        with clip_build_lock(store, kind=kind, text=text, avatar_id=avatar_id,
                             voice=voice, tts_engine=tts_engine,
                             audio_only=audio_only):
            existing = store.lookup(kind=kind, text=text, avatar_id=avatar_id,
                                    voice=voice, tts_engine=tts_engine,
                                    check_video=not audio_only,
                                    audio_only=audio_only)
            if existing is None and audio_only and not replace:
                # Existing A/V clips are already playable behind the
                # procedural stage; never spend another TTS pass just to
                # drop a video track the audience never sees.
                existing = store.lookup(kind=kind, text=text,
                                        avatar_id=avatar_id, voice=voice,
                                        tts_engine=tts_engine,
                                        check_video=False, audio_only=False)
            if existing is not None and not replace:
                result = {"status": "hit", "dir": str(existing.dir),
                          "key": existing.meta.key,
                          "audio_only": bool(existing.meta.audio_only)}
                return result
            if cancel_event is not None and cancel_event.is_set():
                raise BuildCancelled("superseded")
            if not allow_live:
                idle_guard(app_url, allow_unknown=False)
            t0 = time.perf_counter()
            build_ms = {}
            if wav_path:
                t_audio = time.perf_counter()
                audio = load_audio_16k(wav_path)
                build_ms["audio_load_ms"] = round(
                    (time.perf_counter() - t_audio) * 1000, 1)
            else:
                t_audio = time.perf_counter()
                audio = _audio_from_tts(
                    text, tts_server, voice, language, task_type,
                    initial_frames, str(store.root), cancel_event=cancel_event)
                build_ms["tts_ms"] = round(
                    (time.perf_counter() - t_audio) * 1000, 1)
            if cancel_event is not None and cancel_event.is_set():
                raise BuildCancelled("superseded")
            mp4 = None
            render_s = 0.0
            if not audio_only:
                mp4, render_s = render_mp4(audio, render_url)
                build_ms["render_ms"] = round(render_s * 1000, 1)
            if cancel_event is not None and cancel_event.is_set():
                raise BuildCancelled("superseded")
            clip = store.write(
                kind=kind, text=text, avatar_id=avatar_id, voice=voice,
                tts_engine=tts_engine, audio16k=audio, mp4_bytes=mp4,
                audio_only=audio_only,
                build_ms={**build_ms, "total_ms": round(
                    (time.perf_counter() - t0) * 1000, 1)},
                source_wav=wav_path, force=replace)
            pruned = store.prune(max_bytes=max_bytes, max_clips=max_clips)
            log.info("fixed cache built kind=%s key=%s dir=%s audio_only=%s",
                     kind, clip.meta.key, clip.dir, audio_only)
            result = {"status": "built", "dir": str(clip.dir),
                      "key": clip.meta.key, "audio_sec": clip.meta.audio_sec,
                      "frames": clip.meta.frames,
                      "audio_only": bool(clip.meta.audio_only),
                      "build_ms": dict(clip.meta.build_ms), "prune": pruned}
            return result
    except BuildCancelled:
        result = {"status": "skipped", "reason": "superseded"}
        return result
    except Exception as exc:
        log.warning("fixed cache warm skipped (%s): %s", kind, exc)
        result = {"status": "skipped", "reason": str(exc)[:200]}
        return result
    finally:
        with _BUILD_LOCKS_GUARD:
            if _BUILD_INFLIGHT.get(key_scope) is slot:
                _BUILD_INFLIGHT.pop(key_scope, None)
            if interactive:
                current = _BUILD_SCOPES.get(scope)
                if current is not None and current[1] is cancel_event:
                    _BUILD_SCOPES.pop(scope, None)
            slot["result"] = result
            slot["event"].set()


if __name__ == "__main__":
    raise SystemExit(main())
