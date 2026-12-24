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
        ClipStore, SAMPLE_RATE, clip_key, normalize_text,
    )
except ImportError:  # direct script/test import from the avatars directory
    from fixed_cache_store import (  # type: ignore[no-redef]
        ClipStore, SAMPLE_RATE, clip_key, normalize_text,
    )


class BuildCancelled(RuntimeError):
    """A newer interactive request (or client abort) superseded this build."""


_BUILD_LOCKS_GUARD = threading.Lock()
_BUILD_LOCKS: dict = {}
_BUILD_INFLIGHT: dict = {}
_BUILD_ACTIVE: dict | None = None
_SUPERSEDE_WAIT_SEC = 0.5


class _BuildCancelToken:
    """Shared cancellation view for one in-flight build.

    Callers join an identical build with their own cancel events.  The build
    stops only when every active waiter has cancelled (the last waiter) or when
    the token is explicitly superseded / cancelled by a live TTS utterance.
    """

    def __init__(self, owner_event):
        self._event = threading.Event()
        self._supersede = threading.Event()
        self._lock = threading.Lock()
        self._waiters = [owner_event] if owner_event is not None else []

    def set(self) -> None:
        self._event.set()

    def set_supersede(self) -> None:
        self._supersede.set()

    def clear_supersede(self) -> None:
        self._supersede.clear()

    def superseded(self) -> bool:
        return self._event.is_set() or self._supersede.is_set()

    def add_waiter(self, event) -> None:
        if event is None:
            return
        with self._lock:
            if event not in self._waiters:
                self._waiters.append(event)

    def remove_waiter(self, event) -> None:
        if event is None:
            return
        with self._lock:
            try:
                self._waiters.remove(event)
            except ValueError:
                pass

    def is_set(self) -> bool:
        if self._event.is_set() or self._supersede.is_set():
            return True
        with self._lock:
            waiters = list(self._waiters)
        return bool(waiters) and all(ev.is_set() for ev in waiters)

    def wait(self, timeout: float | None = None) -> bool:
        deadline = None if timeout is None else time.monotonic() + max(0.0, float(timeout))
        while not self.is_set():
            if deadline is not None and time.monotonic() >= deadline:
                return self.is_set()
            step = 0.05
            if deadline is not None:
                step = min(step, max(0.0, deadline - time.monotonic()))
            self._event.wait(step)
        return True


@contextlib.contextmanager
def clip_build_lock(store, *, kind: str, text: str, avatar_id: str, voice: str,
                    tts_engine: str = "omnitts", audio_only: bool = False):
    """Serialize one cache key across interactive and batch builders."""
    key = (str(store.root), clip_key(
        kind=kind, text=text, avatar_id=avatar_id, voice=voice,
        tts_engine=tts_engine, pipeline=store.pipeline, audio_only=audio_only))
    with _BUILD_LOCKS_GUARD:
        lock = _BUILD_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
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
               read_timeout: float = 120.0,
               cancel_event: "threading.Event | None" = None) -> tuple[bytes, float]:
    import requests
    if cancel_event is not None and cancel_event.is_set():
        raise BuildCancelled("superseded")
    t0 = time.perf_counter()
    r = requests.post(f"{render_url.rstrip('/')}/render",
                      data=pcm16_wav_bytes(audio16k),
                      headers={"Content-Type": "application/octet-stream"},
                      timeout=(connect_timeout, read_timeout))
    elapsed = time.perf_counter() - t0
    if cancel_event is not None and cancel_event.is_set():
        raise BuildCancelled("superseded")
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


def _stream_render_enabled() -> bool:
    """流式 TTS ∥ 分片渲染（avatars/fixed_cache_pipeline.py）。

    默认开启；``KUNYU_FIXED_CACHE_STREAM_RENDER=0`` 关闭；没有 ffmpeg 时自动退回串行。
    """
    import shutil
    raw = os.getenv("KUNYU_FIXED_CACHE_STREAM_RENDER", "1").strip().lower()
    if raw in ("0", "false", "off", "no"):
        return False
    return bool(shutil.which("ffmpeg"))


def _split_workers() -> int:
    try:
        return max(0, int(os.getenv("KUNYU_FIXED_CACHE_SPLIT_WORKERS", "0") or 0))
    except (TypeError, ValueError):
        return 0


def _strategy_for(text: str, *, audio_only: bool = False,
                  no_pipeline: bool = False) -> str:
    from tts import line_policy
    stream_render = (not no_pipeline) and _stream_render_enabled()
    return line_policy.select_build_strategy(
        text, audio_only=audio_only, stream_render=stream_render,
        split_workers=_split_workers())


def _wait_live_tts(cancel_event=None) -> None:
    """Background pre-generation yields to the live TTS utterance."""
    from tts import activity
    if not activity.wait_for_live_idle(cancel_event=cancel_event):
        raise BuildCancelled("superseded")


def _split_audio(text, *, tts_server, voice, language, task_type,
                 initial_frames, cancel_event=None):
    try:
        from avatars.fixed_cache_pipeline import (
            PipelineCancelled, synthesize_audio_split)
    except ImportError:  # 直接脚本方式导入
        from fixed_cache_pipeline import (  # type: ignore[no-redef]
            PipelineCancelled, synthesize_audio_split)
    try:
        res = synthesize_audio_split(
            text, tts_server=tts_server, voice=voice, language=language,
            task_type=task_type, initial_frames=initial_frames,
            workers=_split_workers(), cancel_event=cancel_event)
    except PipelineCancelled as exc:
        raise BuildCancelled("superseded") from exc
    return res["audio16k"], res["stats"]


def _tts_and_render_pipelined(text, *, tts_server, voice, language, task_type,
                              initial_frames, render_url, cancel_event=None):
    """预生成流水线（整段成片后才返回，不边播边生成）；返回 (audio16k, mp4, stats)。"""
    try:
        from avatars.fixed_cache_pipeline import (
            PipelineCancelled, synth_and_render, synth_and_render_split)
    except ImportError:  # 直接脚本方式导入
        from fixed_cache_pipeline import (  # type: ignore[no-redef]
            PipelineCancelled, synth_and_render, synth_and_render_split)
    split_workers = _split_workers()
    try:
        if split_workers > 1:            # 分句并行（方案 C/D），默认关：需先做接缝试听
            res = synth_and_render_split(
                text, tts_server=tts_server, voice=voice, language=language,
                task_type=task_type, initial_frames=initial_frames,
                render_url=render_url, workers=split_workers,
                cancel_event=cancel_event)
        else:
            res = synth_and_render(
                text, tts_server=tts_server, voice=voice, language=language,
                task_type=task_type, initial_frames=initial_frames,
                render_url=render_url, cancel_event=cancel_event)
    except PipelineCancelled as exc:
        raise BuildCancelled("superseded") from exc
    return res["audio16k"], res["mp4"], res["stats"]


def _render_endpoint_count() -> int:
    raw = os.getenv("KUNYU_FIXED_CACHE_RENDER_URLS", "")
    urls = [u.strip() for u in raw.split(",") if u.strip()]
    return max(1, len(urls))


def inflight_build_started(store, *, kind: str, text: str, avatar_id: str,
                           voice: str, tts_engine: str = "omnitts",
                           audio_only: bool = False):
    """Epoch seconds when an identical build is running, else None."""
    key_scope = (str(store.root), kind, normalize_text(text), avatar_id, voice,
                 tts_engine, str(getattr(store, "pipeline", "")), bool(audio_only))
    with _BUILD_LOCKS_GUARD:
        slot = _BUILD_INFLIGHT.get(key_scope)
    if not slot:
        return None
    started = slot.get("started_at")
    try:
        return float(started) if started else None
    except (TypeError, ValueError):
        return None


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
    ap.add_argument("--no-pipeline", action="store_true",
                    help="关闭「流式 TTS ∥ 分片渲染」，回归旧的整段串行构建")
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
    prebuilt_mp4 = None
    if args.wav:
        t = time.perf_counter()
        audio = load_audio_16k(args.wav)
        build_ms["audio_load_ms"] = round((time.perf_counter() - t) * 1000, 1)
    elif args.tts:
        t = time.perf_counter()
        strategy = _strategy_for(text, audio_only=args.audio_only,
                                 no_pipeline=args.no_pipeline)
        build_ms["strategy"] = strategy
        _wait_live_tts()
        if args.audio_only and strategy == "split_audio":
            audio, pstats = _split_audio(
                text, tts_server=args.tts_server, voice=args.voice,
                language=args.language, task_type=args.task_type,
                initial_frames=args.initial_frames)
            build_ms["tts_split_ms"] = round((time.perf_counter() - t) * 1000, 1)
            build_ms["pipeline"] = pstats
        elif not args.audio_only and strategy in ("split_parallel", "pipeline"):
            audio, prebuilt_mp4, pstats = _tts_and_render_pipelined(
                text, tts_server=args.tts_server, voice=args.voice,
                language=args.language, task_type=args.task_type,
                initial_frames=args.initial_frames, render_url=args.render_url)
            build_ms["tts_render_ms"] = round((time.perf_counter() - t) * 1000, 1)
            build_ms["pipeline"] = pstats
        else:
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
        if prebuilt_mp4 is not None:
            mp4 = prebuilt_mp4
        else:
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
    global _BUILD_ACTIVE
    log = logging.getLogger("fixed-cache")
    if max_bytes is None:
        max_bytes = _env_max_bytes()
    if max_clips is None:
        max_clips = _env_max_clips()
    pipeline = str(getattr(store, "pipeline", ""))
    key_scope = (
        str(store.root), kind, normalize_text(text), avatar_id, voice,
        tts_engine, pipeline, bool(audio_only),
    )
    scope = (str(store.root), kind, avatar_id, voice, tts_engine,
             pipeline, bool(audio_only))
    if cancel_event is None:
        cancel_event = threading.Event()
    if cancel_event.is_set():
        return {"status": "skipped", "reason": "superseded"}
    attempts = 0
    deadline = None
    waiting_for = None
    waiting_slot = None
    while True:
        wait_busy = False
        won = False
        joined_slot = None
        with _BUILD_LOCKS_GUARD:
            existing_job = _BUILD_INFLIGHT.get(key_scope)
            if existing_job is None:
                active = _BUILD_ACTIVE
                if active is None:
                    token = _BuildCancelToken(cancel_event)
                    slot = {"event": threading.Event(), "result": None,
                            "started_at": time.time(), "cancel": token,
                            "key": key_scope, "scope": scope}
                    _BUILD_INFLIGHT[key_scope] = slot
                    _BUILD_ACTIVE = slot
                    won = True
                else:
                    if interactive and active.get("scope") == scope:
                        if (active["cancel"].superseded()
                                and active["cancel"] is not waiting_for):
                            # Another newer edit already cancelled this slot;
                            # do not churn or queue extra work behind it.
                            return {"status": "skipped", "reason": "busy"}
                        if not active["cancel"].superseded():
                            # A newer edit replaces the old text. Cancel the
                            # old build and give its physical worker a brief
                            # chance to exit; never overlap two builds.
                            active["cancel"].set_supersede()
                            active["superseded_for_newer"] = True
                            waiting_slot = active
                            waiting_for = active["cancel"]
                        if deadline is None:
                            deadline = time.monotonic() + _SUPERSEDE_WAIT_SEC
                        if time.monotonic() < deadline:
                            wait_busy = True
                        else:
                            if active["cancel"] is waiting_for:
                                if waiting_slot is not None:
                                    waiting_slot["superseded_for_newer"] = False
                                active["cancel"].clear_supersede()
                                waiting_for = None
                                waiting_slot = None
                            return {"status": "skipped", "reason": "busy"}
                    else:
                        return {"status": "skipped", "reason": "busy"}
            else:
                joined_slot = existing_job
        if won:
            break
        if wait_busy:
            if cancel_event.is_set():
                if waiting_for is not None:
                    if waiting_slot is not None:
                        waiting_slot["superseded_for_newer"] = False
                    waiting_for.clear_supersede()
                    waiting_for = None
                    waiting_slot = None
                return {"status": "skipped", "reason": "superseded"}
            time.sleep(0.02)
            continue
        token = joined_slot.get("cancel")
        if token is not None:
            token.add_waiter(cancel_event)
        try:
            while not joined_slot["event"].wait(0.05):
                if cancel_event.is_set():
                    return {"status": "skipped", "reason": "superseded"}
            joined = dict(joined_slot["result"] or {
                "status": "skipped", "reason": "build failed"})
        finally:
            if token is not None:
                token.remove_waiter(cancel_event)
        if (joined.get("status") == "skipped"
                and joined.get("reason") == "superseded"
                and not cancel_event.is_set()
                and not joined_slot.get("superseded_for_newer")
                and attempts < 5):
            attempts += 1
            continue
        return joined
    # Only the winning caller reaches here; all joined callers returned above.
    token = slot["cancel"]
    activity = None
    try:
        from tts import activity as _activity
        activity = _activity
        activity.register_background_cancel(token)
    except Exception:  # noqa: BLE001 - standalone imports keep working
        activity = None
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
                strategy = _strategy_for(text, audio_only=audio_only)
                result = {"status": "hit", "dir": str(existing.dir),
                          "key": existing.meta.key,
                          "audio_only": bool(existing.meta.audio_only),
                          "strategy": strategy,
                          "streaming_playback": False,
                          "playback": "whole_clip"}
                return result
            if token.is_set():
                raise BuildCancelled("superseded")
            if not allow_live:
                idle_guard(app_url, allow_unknown=False)
            t0 = time.perf_counter()
            build_ms = {}
            prebuilt_mp4 = None
            stream_render = _stream_render_enabled()
            from tts import line_policy
            strategy = line_policy.select_build_strategy(
                text, audio_only=audio_only, stream_render=stream_render,
                split_workers=_split_workers())
            build_ms["strategy"] = strategy
            if wav_path:
                t_audio = time.perf_counter()
                audio = load_audio_16k(wav_path)
                build_ms["audio_load_ms"] = round(
                    (time.perf_counter() - t_audio) * 1000, 1)
            elif audio_only and strategy == "split_audio":
                _wait_live_tts(token)
                t_audio = time.perf_counter()
                audio, pstats = _split_audio(
                    text, tts_server=tts_server, voice=voice, language=language,
                    task_type=task_type, initial_frames=initial_frames,
                    cancel_event=token)
                build_ms["tts_split_ms"] = round(
                    (time.perf_counter() - t_audio) * 1000, 1)
                build_ms["pipeline"] = pstats
            elif not audio_only and strategy in ("split_parallel", "pipeline"):
                _wait_live_tts(token)
                t_audio = time.perf_counter()
                audio, prebuilt_mp4, pstats = _tts_and_render_pipelined(
                    text, tts_server=tts_server, voice=voice, language=language,
                    task_type=task_type, initial_frames=initial_frames,
                    render_url=render_url, cancel_event=token)
                build_ms["tts_render_ms"] = round(
                    (time.perf_counter() - t_audio) * 1000, 1)
                build_ms["pipeline"] = pstats
            else:
                _wait_live_tts(token)
                t_audio = time.perf_counter()
                audio = _audio_from_tts(
                    text, tts_server, voice, language, task_type,
                    initial_frames, str(store.root), cancel_event=token)
                build_ms["tts_ms"] = round(
                    (time.perf_counter() - t_audio) * 1000, 1)
            if token.is_set():
                raise BuildCancelled("superseded")
            mp4 = None
            render_s = 0.0
            if not audio_only:
                if prebuilt_mp4 is not None:
                    mp4 = prebuilt_mp4
                else:
                    mp4, render_s = render_mp4(audio, render_url,
                                               cancel_event=token)
                    build_ms["render_ms"] = round(render_s * 1000, 1)
            if token.is_set():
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
                      "strategy": strategy,
                      "tier": line_policy.text_tier(text),
                      "chars": line_policy.text_chars(text),
                      "estimated_ready_s": line_policy.estimate_generation_seconds(
                          text, audio_only=audio_only, stream_render=stream_render,
                          split_workers=_split_workers(),
                          render_endpoints=_render_endpoint_count()),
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
        if activity is not None:
            try:
                activity.unregister_background_cancel(token)
            except Exception:  # noqa: BLE001
                pass
        with _BUILD_LOCKS_GUARD:
            if _BUILD_INFLIGHT.get(key_scope) is slot:
                _BUILD_INFLIGHT.pop(key_scope, None)
            if _BUILD_ACTIVE is slot:
                _BUILD_ACTIVE = None
            slot["result"] = result
            slot["event"].set()


if __name__ == "__main__":
    raise SystemExit(main())
