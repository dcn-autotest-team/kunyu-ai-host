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
import json
import os
import tempfile
import time
from pathlib import Path

try:  # imported as ``avatars.fixed_cache_build`` in the app
    from avatars.fixed_cache_store import ClipStore, SAMPLE_RATE
except ImportError:  # direct script/test import from the avatars directory
    from fixed_cache_store import ClipStore, SAMPLE_RATE  # type: ignore[no-redef]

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
              initial_frames: int, timeout: float = 180.0) -> bytes:
    """One non-streamed collection of the production TTS stream (WAV bytes)."""
    import requests
    body = {
        "input": text, "voice": voice, "response_format": "wav", "speed": 1.0,
        "language": language, "task_type": task_type, "stream": True,
        "stream_format": "audio",
    }
    if initial_frames > 0:
        body["initial_codec_chunk_frames"] = initial_frames
    chunks = []
    with requests.post(f"{server.rstrip('/')}/v1/audio/speech", json=body,
                       stream=True, timeout=(5, timeout)) as r:
        r.raise_for_status()
        for chunk in r.iter_content(chunk_size=None):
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
                    task_type: str, initial_frames: int, cache_dir: str | None):
    wav = synth_tts(text, tts_server, voice, language, task_type, initial_frames)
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
                            check_video=True)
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
    mp4, render_s = render_mp4(audio, args.render_url)
    build_ms["render_ms"] = round(render_s * 1000, 1)

    if args.dry_run:
        import av
        import io
        frames = 0
        with av.open(io.BytesIO(mp4)) as c:
            for _ in c.decode(c.streams.video[0]):
                frames += 1
        print(json.dumps({"dry_run": True, "audio_sec": round(audio_sec, 3),
                          "mp4_bytes": len(mp4), "video_frames": frames,
                          "render_s": round(render_s, 3), "build_ms": build_ms,
                          "guard": guard}, ensure_ascii=False, indent=2))
        return 0

    clip = store.write(kind=args.kind, text=text, avatar_id=args.avatar,
                       voice=args.voice, tts_engine=args.tts_engine,
                       audio16k=audio, mp4_bytes=mp4,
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


# ── library entry used by the optional prewarm hook ─────────────────────────
def build_async(store, text: str, kind: str, avatar_id: str, voice: str,
                tts_engine: str = "omnitts", *,
                tts_server: str = "http://127.0.0.1:8002",
                render_url: str = "http://127.0.0.1:18830",
                app_url: str = "https://127.0.0.1:8010",
                wav_path: str | None = None,
                language: str = "Chinese", task_type: str = "Base",
                initial_frames: int = 8, replace: bool = False,
                max_bytes: int = DEFAULT_MAX_BYTES,
                max_clips: int = DEFAULT_MAX_CLIPS,
                allow_live: bool = False) -> dict:
    """Best-effort warm: never raises, never blocks the live line.

    Called in a daemon thread by the production hook; the idle guard is
    re-checked here, right before the one TTS and one /render request.
    """
    import logging
    log = logging.getLogger("fixed-cache")
    try:
        existing = store.lookup(kind=kind, text=text, avatar_id=avatar_id,
                                voice=voice, tts_engine=tts_engine, check_video=True)
        if existing is not None and not replace:
            return {"status": "hit", "dir": str(existing.dir)}
        if not allow_live:
            idle_guard(app_url, allow_unknown=False)
        t0 = time.perf_counter()
        if wav_path:
            audio = load_audio_16k(wav_path)
        else:
            audio = _audio_from_tts(text, tts_server, voice, language,
                                    task_type, initial_frames, str(store.root))
        mp4, render_s = render_mp4(audio, render_url)
        clip = store.write(kind=kind, text=text, avatar_id=avatar_id, voice=voice,
                           tts_engine=tts_engine, audio16k=audio, mp4_bytes=mp4,
                           build_ms={"render_ms": round(render_s * 1000, 1),
                                     "total_ms": round((time.perf_counter() - t0) * 1000, 1)},
                           source_wav=wav_path, force=replace)
        store.prune(max_bytes=max_bytes, max_clips=max_clips)
        log.info("fixed cache built kind=%s key=%s dir=%s", kind, clip.meta.key, clip.dir)
        return {"status": "built", "dir": str(clip.dir), "key": clip.meta.key,
                "audio_sec": clip.meta.audio_sec, "frames": clip.meta.frames}
    except Exception as exc:
        log.warning("fixed cache warm skipped (%s): %s", kind, exc)
        return {"status": "skipped", "reason": str(exc)[:200]}


if __name__ == "__main__":
    raise SystemExit(main())
