#!/usr/bin/env python3
"""Batch rebuild fixed-line A/V cache clips for one avatar + voice.

The runtime cache key includes ``voice`` (correct: a clip must never be played
in another voice). Changing the host voice therefore invalidates every fixed
line until the clips are rebuilt for that voice. This tool reads the *texts*
from an existing source (cache metadata, a seed JSON, or an E2E baseline) so
nobody has to retype them, synthesizes each line with the production TTS and
renders the video with the production /render service, then writes the clips
into the target cache.

Safety
------
* It is an explicit CLI, never called by app startup or the host loop.
* ``--dry-run`` plans without synthesizing/rendering/writing.
* Idempotent: an existing valid clip for (kind, text, avatar, voice) is skipped;
  ``--force`` rebuilds it.
* Refuses to run while a meeting is live (reuses ``fixed_cache_build.idle_guard``);
  the guard is re-checked before every TTS/render request so a meeting starting
  mid-run stops the batch.
* Cache writes are atomic (``ClipStore.write``); a failed line never leaves a
  half clip.

Examples
--------
# 9 baseline E2E lines for the recommended fast male voice (plan first)
venv/bin/python -m avatars.fixed_cache_prebuild --from seed \
    --seed-file /tmp/perf-cache/yanwh_seed.json \
    --avatar wave_stage_man --voice zh_meet_m02 --dry-run

# same, write the clips (idle only)
venv/bin/python -m avatars.fixed_cache_prebuild --from seed \
    --seed-file /tmp/perf-cache/yanwh_seed.json \
    --avatar wave_stage_man --voice zh_meet_m02

# rebuild every fixed line found in the current cache, for a new voice
venv/bin/python -m avatars.fixed_cache_prebuild --from cache \
    --avatar a36 --voice zh_meet_m02 --source-voice zh_meet_f03

# from an E2E baseline's host_actions (yield/interrupt skipped automatically)
venv/bin/python -m avatars.fixed_cache_prebuild --from baseline \
    --avatar wave_stage_man --voice zh_meet_m02
"""
from __future__ import annotations

import argparse
import json
import os
import time
from pathlib import Path

try:  # imported as ``avatars.fixed_cache_prebuild`` in the app
    from avatars.fixed_cache_build import (
        DEFAULT_MAX_BYTES,
        DEFAULT_MAX_CLIPS,
        _env_max_bytes,
        _env_max_clips,
        load_env,
        _audio_from_tts,
        build_segment_clips,
        clip_build_lock,
        idle_guard,
        render_mp4,
    )
    from avatars.fixed_cache_store import (
        ClipStore, normalize_text, segment_texts,
    )
except ImportError:  # direct script/test import from the avatars directory
    from fixed_cache_build import (  # type: ignore[no-redef]
        DEFAULT_MAX_BYTES,
        DEFAULT_MAX_CLIPS,
        _env_max_bytes,
        _env_max_clips,
        load_env,
        _audio_from_tts,
        build_segment_clips,
        clip_build_lock,
        idle_guard,
        render_mp4,
    )
    from fixed_cache_store import (  # type: ignore[no-redef]
        ClipStore, normalize_text, segment_texts,
    )

DEFAULT_BASELINE = "tests/baseline/20261205_qwen4_f03/e2e.json"
# host_actions kinds that are real spoken lines; yield/interrupt are bookkeeping.
NON_SPEECH_KINDS = ("yield", "interrupt", "")
DEFAULT_MAX_FAILURES = 3


def _dedupe(items: list[dict]) -> list[dict]:
    seen = set()
    out = []
    for it in items:
        kind = str(it.get("kind") or "").strip()
        text = str(it.get("text") or "").strip()
        if not kind or not text:
            continue
        key = (kind, normalize_text(text))
        if key in seen:
            continue
        seen.add(key)
        out.append({"kind": kind, "text": text})
    return out


def load_sources(*, source: str = "cache", avatar_id: str | None = None,
                 kinds: tuple[str, ...] | None = None,
                 source_dir: str | None = None, source_voice: str | None = None,
                 seed_file: str | None = None, baseline_file: str | None = None,
                 ) -> list[dict]:
    """Return [{'kind': ..., 'text': ...}] from the requested source."""
    items: list[dict] = []
    if source == "cache":
        store = ClipStore(source_dir)
        for d in store.clips():
            try:
                meta = json.loads((d / "meta.json").read_text("utf-8"))
            except Exception:
                continue
            if meta.get("segment"):
                continue
            if avatar_id and str(meta.get("avatar_id") or "") != avatar_id:
                continue
            if source_voice and str(meta.get("voice") or "") != source_voice:
                continue
            items.append({"kind": meta.get("kind"), "text": meta.get("text")})
    elif source == "seed":
        if not seed_file:
            raise SystemExit("--from seed needs --seed-file")
        raw = json.loads(Path(seed_file).read_text("utf-8"))
        if isinstance(raw, dict):
            raw = raw.get("lines") or raw.get("items") or []
        if not isinstance(raw, list):
            raise SystemExit("seed file must be a JSON list of {kind,text}")
        items = raw
    elif source == "baseline":
        path = Path(baseline_file or DEFAULT_BASELINE)
        data = json.loads(path.read_text("utf-8"))
        for act in data.get("host_actions") or []:
            kind = str(act.get("kind") or "")
            if kind in NON_SPEECH_KINDS:
                continue
            items.append({"kind": kind, "text": act.get("text")})
    else:
        raise SystemExit(f"unknown --from {source!r}")

    if kinds:
        allowed = {k.strip() for k in kinds if k.strip()}
        items = [it for it in items if str(it.get("kind") or "") in allowed]
    return _dedupe(items)


def prebuild(*, avatar_id: str, voice: str, items: list[dict], cache_dir: str | None,
             tts_engine: str = "omnitts",
             synth_fn, render_fn,
             guard_fn=idle_guard, app_url: str = "https://127.0.0.1:8010",
             allow_unknown: bool = False, no_idle_guard: bool = False,
             dry_run: bool = False, force: bool = False,
             max_bytes: int | None = None,
             max_clips: int | None = None,
             max_failures: int = DEFAULT_MAX_FAILURES,
             prune: bool = True, progress_fn=None,
             audio_only: bool = False) -> dict:
    """Build/skip each item. ``synth_fn(text)->float32 16k``; ``render_fn(audio)->(mp4, sec)``.

    上限默认在**调用时**读环境（`HOST_FIXED_CACHE_MAX_*`，CLI 会先 load_env()），
    不再从 import 期常量继承——否则直接跑 CLI 时 `.env` 的 128 条上限读不到，
    prune 会把共享缓存砍到 32 条。``progress_fn``（可选）每条处理完调用一次，
    调用方异常不影响批处理（服务端用它显示「合成中 3/13」）。
    ``audio_only=True`` skips render_fn entirely for the procedural presenter.
    """
    if max_bytes is None:
        max_bytes = _env_max_bytes()
    if max_clips is None:
        max_clips = _env_max_clips()
    store = ClipStore(cache_dir)
    result = {"avatar": avatar_id, "voice": voice, "cache_dir": str(store.root),
              "dry_run": bool(dry_run), "force": bool(force),
              "audio_only": bool(audio_only),
              "planned": [], "skipped": [], "built": [], "failed": [],
              "guard": {"skipped": True}}
    if not no_idle_guard:
        result["guard"] = guard_fn(app_url, allow_unknown)

    consecutive_failures = 0
    for index, item in enumerate(items, 1):
        kind, text = item["kind"], item["text"]
        with clip_build_lock(store, kind=kind, text=text, avatar_id=avatar_id,
                             voice=voice, tts_engine=tts_engine,
                             audio_only=audio_only):
            existing = store.lookup(kind=kind, text=text, avatar_id=avatar_id,
                                    voice=voice, tts_engine=tts_engine,
                                    check_video=not audio_only,
                                    audio_only=audio_only)
            if existing is None and audio_only and not force:
                existing = store.lookup(kind=kind, text=text,
                                        avatar_id=avatar_id, voice=voice,
                                        tts_engine=tts_engine,
                                        check_video=False, audio_only=False)
            if existing is not None and not force:
                result["skipped"].append({"kind": kind, "text": text,
                                          "dir": str(existing.dir)})
                _progress(progress_fn, index, len(items), kind, "skipped")
                continue
            if dry_run:
                result["planned"].append({"kind": kind, "text": text,
                                          "reason": "exists (would rebuild)" if existing else "missing"})
                _progress(progress_fn, index, len(items), kind, "planned")
                continue
            # A meeting may start while the batch is running: re-check right before
            # spending one TTS + one render request.
            if not no_idle_guard:
                guard_fn(app_url, allow_unknown)
            t0 = time.perf_counter()
            try:
                segments = segment_texts(text) if audio_only else []
                if audio_only and segments:
                    clip, _, _, _ = build_segment_clips(
                        store, text, kind=kind, avatar_id=avatar_id,
                        voice=voice, tts_engine=tts_engine, audio_only=True,
                        synth_fn=synth_fn, replace=force)
                else:
                    audio = synth_fn(text)
                    if audio_only:
                        clip = store.write(
                            kind=kind, text=text, avatar_id=avatar_id,
                            voice=voice, tts_engine=tts_engine, audio16k=audio,
                            mp4_bytes=None, audio_only=True,
                            build_ms={"total_ms": round(
                                (time.perf_counter() - t0) * 1000, 1)},
                            force=force)
                    else:
                        mp4, render_s = render_fn(audio)
                        clip = store.write(
                            kind=kind, text=text, avatar_id=avatar_id,
                            voice=voice, tts_engine=tts_engine, audio16k=audio,
                            mp4_bytes=mp4,
                            build_ms={"total_ms": round(
                                (time.perf_counter() - t0) * 1000, 1),
                                "render_ms": round(render_s * 1000, 1)},
                            force=force)
            except Exception as exc:  # noqa: BLE001 - report and continue
                result["failed"].append({"kind": kind, "text": text,
                                         "error": f"{type(exc).__name__}: {exc}"[:300]})
                _progress(progress_fn, index, len(items), kind, "failed")
                consecutive_failures += 1
                if max_failures > 0 and consecutive_failures >= max_failures:
                    result["aborted"] = (f"{consecutive_failures} consecutive failures; "
                                         "services likely unhealthy")
                    break
                continue
            consecutive_failures = 0
            result["built"].append({"kind": kind, "text": text,
                                    "dir": str(clip.dir),
                                    "audio_sec": clip.meta.audio_sec,
                                    "frames": clip.meta.frames,
                                    "audio_only": bool(clip.meta.audio_only)})
            _progress(progress_fn, index, len(items), kind, "built")
    if prune and not dry_run and result["built"]:
        result["prune"] = store.prune(max_bytes=max_bytes, max_clips=max_clips)
    return result


def _progress(progress_fn, done: int, total: int, kind: str, status: str) -> None:
    if progress_fn is None:
        return
    try:
        progress_fn({"done": done, "total": total, "kind": kind, "status": status})
    except Exception:  # noqa: BLE001 - progress reporting must never fail the batch
        pass


def main(argv=None) -> int:
    load_env()  # 直接跑 CLI 时也要读 .env（模块 import 不再有副作用）
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--from", dest="source", choices=("cache", "seed", "baseline"),
                    default="cache", help="where the line texts come from")
    ap.add_argument("--seed-file", help="JSON list of {kind,text} for --from seed")
    ap.add_argument("--baseline-file", default=DEFAULT_BASELINE,
                    help="E2E baseline JSON for --from baseline")
    ap.add_argument("--source-dir", default=None,
                    help="source cache dir for --from cache (default HOST_FIXED_CACHE_DIR)")
    ap.add_argument("--source-voice", default=None,
                    help="only read cache clips built with this voice")
    ap.add_argument("--kinds", default=None,
                    help="comma-separated kinds to include (default all)")
    ap.add_argument("--avatar", required=True)
    ap.add_argument("--voice", required=True, help="target voice to synthesize")
    ap.add_argument("--tts-engine", default=os.getenv("TTS_ENGINE", "omnitts"))
    ap.add_argument("--tts-server", default=os.getenv("TTS_SERVER", "http://127.0.0.1:8002"))
    ap.add_argument("--render-url", default=os.getenv("HOST_RENDER_URL", "http://127.0.0.1:18830"))
    ap.add_argument("--app-url", default=os.getenv("HOST_SERVER_URL", "https://127.0.0.1:8010"))
    ap.add_argument("--cache-dir", default=None,
                    help="target cache dir (default HOST_FIXED_CACHE_DIR or meeting_host/cache)")
    ap.add_argument("--language", default="Chinese")
    ap.add_argument("--task-type", default="Base")
    ap.add_argument("--initial-frames", type=int, default=8)
    ap.add_argument("--max-bytes", type=int, default=_env_max_bytes())
    ap.add_argument("--max-clips", type=int, default=_env_max_clips())
    ap.add_argument("--max-failures", type=int, default=DEFAULT_MAX_FAILURES)
    ap.add_argument("--limit", type=int, default=0, help="build at most N lines")
    ap.add_argument("--dry-run", action="store_true", help="plan; no TTS/render/write")
    ap.add_argument("--force", action="store_true", help="rebuild clips that already exist")
    ap.add_argument("--audio-only", action="store_true",
                    help="procedural presenter: store audio only, skip /render")
    ap.add_argument("--no-prune", action="store_true")
    ap.add_argument("--allow-unknown", action="store_true",
                    help="allow when /api/host/status cannot be reached")
    ap.add_argument("--no-idle-guard", action="store_true")
    args = ap.parse_args(argv)

    kinds = tuple(k for k in (args.kinds or "").split(",") if k.strip()) or None
    items = load_sources(source=args.source, avatar_id=args.avatar, kinds=kinds,
                         source_dir=args.source_dir, source_voice=args.source_voice,
                         seed_file=args.seed_file, baseline_file=args.baseline_file)
    if args.limit > 0:
        items = items[:args.limit]
    if not items:
        print(json.dumps({"error": "no source lines found"}, ensure_ascii=False))
        return 2

    def _synth(text: str):
        return _audio_from_tts(text, args.tts_server, args.voice, args.language,
                               args.task_type, args.initial_frames, args.cache_dir)

    def _render(audio):
        return render_mp4(audio, args.render_url)

    result = prebuild(
        avatar_id=args.avatar, voice=args.voice, items=items,
        cache_dir=args.cache_dir, tts_engine=args.tts_engine,
        synth_fn=_synth, render_fn=_render, app_url=args.app_url,
        allow_unknown=args.allow_unknown, no_idle_guard=args.no_idle_guard,
        dry_run=args.dry_run, force=args.force, max_bytes=args.max_bytes,
        max_clips=args.max_clips, max_failures=args.max_failures,
        prune=not args.no_prune, audio_only=args.audio_only)
    result["source"] = args.source
    result["source_lines"] = len(items)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if result["failed"] or result.get("aborted"):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
