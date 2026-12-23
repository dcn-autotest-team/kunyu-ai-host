"""Fixed-line cache visibility + manual prewarming for one avatar+voice (#346).

Reads the existing :class:`~avatars.fixed_cache_store.ClipStore` layout; it
introduces **no new cache format and no state file**. The job registry lives in
process memory: after a restart the prepared counts still come from disk, and
only the running/failure history of an *in-flight* batch is lost.

Two responsibilities:

* ``PrewarmService.status`` — how many fixed lines of the current
  ``avatar + voice`` are already cached, which are missing, whether a manual
  prewarm is running, and why the last one failed. The first miss for a
  ``(avatar, voice)`` pair logs one warning; later calls stay quiet
  (``warn_nocache_once`` is shared with the playback/session paths).
* ``PrewarmService.start`` — asynchronous prewarm using the shipped
  ``avatars.fixed_cache_prebuild.prebuild`` runner (same TTS/render clients the
  CLI uses). Returns immediately, is idempotent while running, and never
  touches the 8002 engine beyond the existing TTS client calls.
"""
from __future__ import annotations

import threading
import time
import uuid
from typing import Any, Dict, Optional

from avatars.fixed_cache_build import idle_guard
from avatars.fixed_cache_prebuild import load_sources, prebuild
from avatars.fixed_cache_store import ClipStore
from utils.logger import logger

#: Status payload keeps the missing list readable; UI only needs the count.
MAX_LINES_IN_STATUS = 50
#: Bound the process-wide warn-once set; old pairs are unlikely to matter.
MAX_WARN_KEYS = 4096
#: Finished jobs kept for status history (one per avatar+voice).
MAX_JOBS = 64
#: Failed item details echoed in status (the rest stay in the job's error text).
MAX_FAILURES_IN_STATUS = 5

_warn_lock = threading.Lock()
_warned: set = set()


def warn_nocache_once(avatar_id: str, voice: str) -> bool:
    """True only the first time this ``(avatar, voice)`` pair reports a miss.

    Shared by the status endpoint, the clip player and the remote-avatar
    construction path so the same missing voice produces exactly one line.
    """
    key = (str(avatar_id or ""), str(voice or ""))
    if not key[1]:
        return False
    with _warn_lock:
        if key in _warned:
            return False
        if len(_warned) >= MAX_WARN_KEYS:
            _warned.clear()
        _warned.add(key)
    return True


def reset_warnonce() -> None:
    """Clear the warn-once set (tests only; no runtime caller)."""
    with _warn_lock:
        _warned.clear()


def _default_cache_dir() -> str:
    import os
    return os.getenv("HOST_FIXED_CACHE_DIR", "meeting_host/cache")


class _Job:
    """One prewarm batch. Fields survive until a newer job replaces the key."""

    def __init__(self, *, avatar_id: str, voice: str, kinds: tuple, cache_dir: str,
                 total: int, force: bool, audio_only: bool = False):
        self.task_id = uuid.uuid4().hex[:12]
        self.avatar_id = avatar_id
        self.voice = voice
        self.kinds = tuple(kinds)
        self.cache_dir = cache_dir
        self.total = total
        self.force = bool(force)
        self.audio_only = bool(audio_only)
        self.state = "running"
        self.phase = "synthesizing"
        self.built = 0
        self.skipped = 0
        self.failed = 0
        self.error: Optional[str] = None
        self.aborted: Optional[str] = None
        self.failures: list = []
        self.started_at = time.time()
        self.finished_at: Optional[float] = None
        self._lock = threading.Lock()

    def progress(self, event: Dict[str, Any]) -> None:
        with self._lock:
            status = str(event.get("status") or "")
            if status == "built":
                self.built += 1
            elif status == "skipped":
                self.skipped += 1
            elif status == "failed":
                self.failed += 1
            self.phase = "synthesizing %d/%d" % (
                int(event.get("done") or 0), int(event.get("total") or self.total))

    def finish(self, result: Dict[str, Any]) -> None:
        with self._lock:
            self.built = len(result.get("built") or [])
            self.skipped = len(result.get("skipped") or [])
            self.failed = len(result.get("failed") or [])
            self.failures = [dict(f) for f in (result.get("failed") or [])][
                :MAX_FAILURES_IN_STATUS]
            self.finished_at = time.time()
            if result.get("failed") or result.get("aborted"):
                self.state = "failed"
                self.phase = "failed"
                aborted = str(result.get("aborted") or "") or None
                self.aborted = aborted
                if self.failures:
                    self.error = str(self.failures[0].get("error") or "prewarm failed")
                    if aborted:
                        self.error = "%s (%s)" % (self.error, aborted)
                else:  # pragma: no cover - defensive
                    self.error = aborted or "prewarm failed"
            else:
                self.state = "done"
                self.phase = "done"

    def fail(self, error: str) -> None:
        with self._lock:
            self.state = "failed"
            self.phase = "failed"
            self.error = str(error)[:400]
            self.finished_at = time.time()

    def snapshot(self, *, already_running: bool = False) -> Dict[str, Any]:
        with self._lock:
            return {
                "task_id": self.task_id,
                "avatar": self.avatar_id,
                "voice": self.voice,
                "kinds": list(self.kinds),
                "state": self.state,
                "phase": self.phase,
                "total": self.total,
                "built": self.built,
                "skipped": self.skipped,
                "failed": self.failed,
                "error": self.error,
                "aborted": self.aborted,
                "failures": list(self.failures),
                "force": self.force,
                "cache_dir": self.cache_dir,
                "started_at": self.started_at,
                "finished_at": self.finished_at,
                "already_running": bool(already_running),
                "audio_only": self.audio_only,
            }


class PrewarmService:
    """In-process registry of prewarm jobs, keyed by ``(avatar, voice)``."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._jobs: Dict[tuple, _Job] = {}

    def _job_for(self, avatar_id: str, voice: str,
                 audio_only: bool = False) -> Optional[_Job]:
        with self._lock:
            return self._jobs.get((avatar_id, voice, bool(audio_only)))

    def status(self, *, avatar_id: str, voice: str, kinds: tuple,
               cache_dir: Optional[str] = None,
               tts_engine: str = "omnitts",
               prefer_audio_only: bool = False) -> Dict[str, Any]:
        """Read-only summary for the current avatar+voice combination."""
        cache_dir = cache_dir or _default_cache_dir()
        kinds = tuple(kinds)
        store = ClipStore(cache_dir)
        sources = load_sources(source="cache", avatar_id=avatar_id, kinds=kinds,
                               source_dir=cache_dir)
        prepared = 0
        missing = []
        for item in sources:
            clip = store.lookup_preferred(
                prefer_audio_only=prefer_audio_only,
                kind=item["kind"], text=item["text"],
                avatar_id=avatar_id, voice=voice,
                tts_engine=tts_engine, check_video=False)
            if clip is None:
                missing.append({"kind": item["kind"], "text": item["text"]})
            else:
                prepared += 1
        expected = len(sources)
        if not expected:
            state = "no_source"
        elif prepared == expected:
            state = "ready"
        elif prepared == 0:
            state = "empty"
        else:
            state = "partial"
        job = self._job_for(avatar_id, voice, bool(prefer_audio_only))
        job_info = job.snapshot() if job is not None else None
        running = bool(job is not None and job.state == "running")
        result = {
            "avatar": avatar_id,
            "voice": voice,
            "kinds": list(kinds),
            "cache_dir": cache_dir,
            "expected": expected,
            "prepared": prepared,
            "missing": len(missing),
            "missing_lines": missing[:MAX_LINES_IN_STATUS],
            "missing_truncated": len(missing) > MAX_LINES_IN_STATUS,
            "state": state,
            "first_sound_slow": prepared < expected,
            "voices": store.voices(avatar_id),
            "running": running,
            "job": job_info,
            "last_error": (job_info or {}).get("error") if job_info else None,
            "updated_at": time.time(),
        }
        if expected and prepared < expected:
            self._warn_once(result)
        return result

    @staticmethod
    def _warn_once(status: Dict[str, Any]) -> None:
        if not warn_nocache_once(status["avatar"], status["voice"]):
            return
        from utils.logger import logger  # 延迟导入，测试 patch 的同一对象可见
        logger.warning(
            "[FixedCache] fixed lines not fully cached for voice=%r "
            "(prepared=%d/%d, avatar=%s); fixed lines synthesize live "
            "(+1-3s first sound). Prewarm: POST /api/show/fixed-cache/prewarm",
            status["voice"], status["prepared"], status["expected"],
            status["avatar"])

    def start(self, *, avatar_id: str, voice: str, items: list, kinds: tuple,
              cache_dir: Optional[str] = None, tts_engine: str = "omnitts",
              synth_fn, render_fn, guard_fn=idle_guard,
              app_url: str = "https://127.0.0.1:8010",
              allow_unknown: bool = False, force: bool = False,
              max_bytes: Optional[int] = None, max_clips: Optional[int] = None,
              max_failures: int = 3,
              audio_only: bool = False) -> Dict[str, Any]:
        """Start (or reuse) one asynchronous prewarm batch.

        ``items`` are the source lines resolved by the caller from the existing
        cache (``avatars.fixed_cache_prebuild.load_sources``). Returns the job
        snapshot immediately; ``already_running`` is True for a second trigger.
        """
        cache_dir = cache_dir or _default_cache_dir()
        key = (avatar_id, voice, bool(audio_only))
        with self._lock:
            job = self._jobs.get(key)
            if job is not None and job.state == "running":
                return job.snapshot(already_running=True)
            if len(self._jobs) >= MAX_JOBS:
                finished = [(k, j) for k, j in self._jobs.items()
                            if j.state != "running"]
                if finished:
                    oldest = min(finished, key=lambda kv: kv[1].started_at)[0]
                    self._jobs.pop(oldest, None)
            job = _Job(avatar_id=avatar_id, voice=voice, kinds=kinds,
                       cache_dir=cache_dir, total=len(items), force=force,
                       audio_only=audio_only)
            self._jobs[key] = job
        thread = threading.Thread(
            target=self._run, name="fixed-cache-prewarm-%s" % job.task_id,
            daemon=True,
            args=(job, items, tts_engine, synth_fn, render_fn, guard_fn,
                  app_url, allow_unknown, max_bytes, max_clips, max_failures,
                  force, audio_only))
        thread.start()
        return job.snapshot()

    @staticmethod
    def _run(job: _Job, items: list, tts_engine: str, synth_fn, render_fn,
             guard_fn, app_url: str, allow_unknown: bool,
             max_bytes: Optional[int], max_clips: Optional[int],
             max_failures: int, force: bool, audio_only: bool = False) -> None:
        try:
            result = prebuild(
                avatar_id=job.avatar_id, voice=job.voice, items=items,
                cache_dir=job.cache_dir, tts_engine=tts_engine,
                synth_fn=synth_fn, render_fn=render_fn,
                guard_fn=guard_fn, app_url=app_url,
                allow_unknown=allow_unknown, force=force,
                max_bytes=max_bytes, max_clips=max_clips,
                max_failures=max_failures, prune=True,
                progress_fn=job.progress, audio_only=audio_only)
        except SystemExit as exc:  # idle guard refuses while a meeting is live
            job.fail("refused: %s" % exc)
            return
        except Exception as exc:  # noqa: BLE001 - surface it in status
            logger.exception("[FixedCache] prewarm task %s crashed", job.task_id)
            job.fail("%s: %s" % (type(exc).__name__, exc))
            return
        # prebuild never raises for per-line failures; it reports them.
        if result.get("failed"):
            logger.warning("[FixedCache] prewarm task %s: %d/%d lines failed",
                           job.task_id, len(result["failed"]), len(items))
        else:
            logger.info("[FixedCache] prewarm task %s: built=%d skipped=%d "
                        "voice=%s avatar=%s", job.task_id,
                        len(result.get("built") or []),
                        len(result.get("skipped") or []), job.voice, job.avatar_id)
        job.finish(result)


#: App-wide default; ``setup_show_routes`` installs one per application.
service = PrewarmService()
