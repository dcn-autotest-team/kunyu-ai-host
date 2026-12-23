"""进入彩排/开始听会时，预热接下来 N 项固定台词（#615）。

``POST /api/show/prewarm-agenda``
    请求体 ``{"count": 3}``（默认 3，1–10）或 ``{"cancel": true}``。
    按当前节目单顺序解析接下来 N 项的主持固定台词（开场/环节串词/收尾），
    异步串行预热到既有固定台词缓存，立即返回 ``ready/planned/missing``。

``GET /api/show/prewarm-agenda``
    当前任务 id/进度/逐行状态；不合成、不渲染，不阻塞页面首屏。

线文本来源是**当前会议的主持 brain**（``agenda/current/event``）：
开场、串词、收尾逐字复刻 ``host/brain.py`` 的公式与
``host/closing_lines.py`` 的固定分支，因此缓存 key 与播放器一致。
种子（``deploy/cache/seed_wave_*.json``）是这些固定线的静态拷贝；
``tests/test_prewarm_agenda.py`` 用种子原文钉住本模块的推导结果。

执行复用 ``avatars.fixed_cache_prebuild.prebuild``（同一 TTS/render 客户端、
同一 ``ClipStore``），不造第二套合成/渲染；每条串行（并发 1），一条失败
跳过并记录、不中断整批。被替换的上一任务在行边界退出，新任务最多等它 30s；
超时只重叠在飞的一条（并发 ≤2）。缓存 key 的 fps 由 ``KUNYU_RENDER_FPS`` 决定，
必须在 app 进程加载 ``.env`` 后导入 ``avatars.fixed_cache_store``
（``app.py`` 已先 ``load_dotenv()``）；``render_fps`` 会随响应返回便于核对。

可取消：同一 meeting 再次 POST 会取消上一任务（行边界生效，当前这条
TTS/渲染不可中断）；``{"cancel": true}`` 只取消。未开始会议（既没有
live brain，也没有带节目单的 ``starting`` 预约）返回 **202 + 空计划**
（``ready=0, planned=0, missing=[]``，不建任务），因为页面在进入彩排时
乐观调用一次是正常行为，空计划不是错误。

本模块不写会议数据、不改节目状态；只写 ``HOST_FIXED_CACHE_DIR`` 下的
固定台词 clip（原子写入，既有格式）。
"""
from __future__ import annotations

import asyncio
import os
import threading
import time
import uuid
from typing import Any, Dict, List, Optional

from aiohttp import web

from server.fixed_cache_routes import (
    _FixedCacheBadRequest,
    _authorized,
    _fixed_cache_audio_only,
    _fixed_cache_dir,
    _fixed_cache_engine,
    _fixed_cache_runtime,
    _fixed_cache_target,
    _no_store,
    _unauthorized,
)
from utils.logger import logger

AGENDA_PREWARM = web.AppKey("agenda_prewarm", object)
COUNT_DEFAULT = 3
COUNT_MAX = 10
SUMMARY_CHARS = 48
#: Finished jobs kept for GET history (one per meeting, like fixed_cache_admin).
MAX_JOBS = 64
#: A replacement job waits this long for the cancelled predecessor to leave its
#: in-flight line before starting; beyond it the two batches overlap by at most
#: one line (the contract allows TTS concurrency 1–2).
PREV_JOB_WAIT_SEC = 30.0
MAX_FAILURES_IN_STATUS = 5


class _Cancelled(Exception):
    """Raised from the ``prebuild`` guard hook to stop at a line boundary."""


def _summary(text: str, limit: int = SUMMARY_CHARS) -> str:
    flat = " ".join(str(text or "").split())
    return flat if len(flat) <= limit else flat[: limit - 1] + "…"


def _app_opt(app: web.Application, name: str, default: Any = None) -> Any:
    opt = app.get("opt")
    return getattr(opt, name, default) if opt is not None else default


# ── 线文本推导（逐字复刻 host/brain.py） ────────────────────────────────


def _normalize_agenda(raw: Any) -> List[Dict[str, Any]]:
    if not raw:
        return []
    from host.brain import _agenda_from  # noqa: PLC0415 - 只读公式，不新增第二套
    return _agenda_from(raw, default=False)


def opening_line(agenda: List[Dict[str, Any]], event: Dict[str, Any]) -> str:
    """``MeetingHost.start()`` 的开场原文（当前仍停在第一项时）。"""
    from utils.presenter_identity import PRESENTER_NAME  # noqa: PLC0415

    opening = str(event.get("opening") or "").strip()
    if opening:
        return opening
    # host-rundown maps the first enabled cue's approved narration to script.
    if (event.get("rundown_id") and event.get("plan_sha256")
            and agenda[0].get("id")):
        script = str(agenda[0].get("script") or "").strip()
        if script:
            return script
    titles = "、".join(item["title"] for item in agenda)
    return (
        f"各位好，我是本次会议的 AI 主持{PRESENTER_NAME}。今天有{len(agenda)}项议程："
        f"{titles}。现在开始第一项：{agenda[0]['title']}，预计{agenda[0]['minutes']}分钟。"
    )


def advance_line(agenda: List[Dict[str, Any]], index: int) -> str:
    """``MeetingHost.advance()`` 进入第 ``index`` 项（0 基）的串词原文。"""
    previous = agenda[index - 1]["title"]
    item = agenda[index]
    script = str(item.get("script") or "").strip()
    if script:
        return script
    speaker = str(item.get("speaker") or "").strip()
    speaker_title = str(item.get("speaker_title") or "").strip()
    if speaker:
        who = (speaker_title + " " if speaker_title else "") + speaker
        return (f"{previous}先到这里。下面有请{who}，{item['title']}，"
                f"预计{item['minutes']}分钟。")
    return (f"{previous}先到这里。接下来进入第{index + 1}项："
            f"{item['title']}，预计{item['minutes']}分钟。")


def _closing_lines(agenda: List[Dict[str, Any]], event: Dict[str, Any],
                   index: int) -> List[Dict[str, Any]]:
    """收尾原文：自定义 ``event.closing`` 优先，否则是两条静态分支。

    ``with_conclusion``/``risks_only`` 带本场纪要条数，无法静态预热，
    不在计划里（固定缓存种子同样不覆盖）。
    """
    title = agenda[index]["title"]
    custom = str(event.get("closing") or "").strip()
    if custom:
        return [{"kind": "closing", "index": index, "title": title,
                 "variant": "event", "text": custom}]
    from host.closing_lines import STATIC_VARIANTS  # noqa: PLC0415
    return [{"kind": "closing", "index": index, "title": title,
             "variant": variant, "text": text}
            for variant, text in STATIC_VARIANTS.items()]


def plan_fixed_lines(*, agenda: Any, current: int, event: Any,
                     started: bool, count: int) -> List[Dict[str, Any]]:
    """接下来 ``count`` 项的固定台词原文（按节目单顺序）。

    ``started=False``（带节目单的 starting 预约）：从当前项开始，含开场；
    ``started=True``（live brain）：当前项的开场/串词已经播过，从下一项开始。
    最后一项进入范围时追加收尾固定分支（不算一个议程项）。
    """
    items = _normalize_agenda(agenda)
    if not items:
        return []
    event = event if isinstance(event, dict) else {}
    try:
        current = max(0, min(int(current or 0), len(items) - 1))
    except (TypeError, ValueError):
        current = 0
    first = current + 1 if started else current
    last = min(len(items) - 1, first + max(1, int(count)) - 1)
    lines: List[Dict[str, Any]] = []
    for index in range(first, last + 1):
        if index == 0:
            text = opening_line(items, event)
            kind = "opening"
        else:
            text = advance_line(items, index)
            kind = "advance"
        text = str(text or "").strip()
        if not text:
            continue
        lines.append({"kind": kind, "index": index,
                      "title": items[index]["title"], "text": text})
    if last == len(items) - 1:
        lines.extend(_closing_lines(items, event, len(items) - 1))
    return lines


# ── 当前会议上下文 ──────────────────────────────────────────────────────


def _session_target(app: web.Application, sessionid: str) -> tuple[str, str, str]:
    """live 会话的 avatar/voice/tts：与播放器 fixed cache key 完全一致。"""
    avatar = voice = engine = ""
    try:
        from server.session_manager import session_manager  # noqa: PLC0415
        session = session_manager.get_session(sessionid)
        opt = getattr(session, "opt", None)
        if opt is not None:
            avatar = str(getattr(opt, "avatar_id", "") or "").strip()
            voice = str(getattr(opt, "REF_FILE", "") or "").strip()
            engine = str(getattr(opt, "tts", "") or "").strip()
    except Exception:  # noqa: BLE001 - 会话表缺失时退回节目设置
        logger.debug("[PrewarmAgenda] session target unavailable", exc_info=True)
    avatar = avatar or str(_app_opt(app, "avatar_id", "") or "").strip()
    if not voice:
        try:
            from server import programme_state  # noqa: PLC0415
            voice = str(programme_state.programme_voice() or "").strip()
        except Exception:  # noqa: BLE001
            voice = ""
    voice = voice or str(_app_opt(app, "REF_FILE", "") or "").strip()
    engine = engine or str(_app_opt(app, "tts", "omnitts") or "omnitts")
    return avatar, voice, engine


def resolve_context(app: web.Application) -> Optional[Dict[str, Any]]:
    """当前可预热的节目单；没有 live brain / starting 预约时返回 None。"""
    brain = None
    try:
        from host.runner import runner  # noqa: PLC0415
        brain = runner.brain
    except Exception:  # noqa: BLE001 - 精简实例没有主持链路
        brain = None
    if brain is not None and getattr(brain, "state", None) == "discussing":
        avatar, voice, engine = _session_target(app, str(brain.sessionid or ""))
        return {"meeting_id": str(brain.meeting_id or ""),
                "agenda": list(getattr(brain, "agenda", []) or []),
                "current": int(getattr(brain, "current", 0) or 0),
                "event": dict(getattr(brain, "event", {}) or {}),
                "started": True, "source": "brain",
                "avatar": avatar, "voice": voice, "tts_engine": engine}
    registry = app.get("meeting_registry")
    if registry is not None:
        try:
            record = registry.active()
        except Exception:  # noqa: BLE001
            record = None
        if record is not None and record.get("state") == "starting":
            event = record.get("event") if isinstance(record.get("event"), dict) else {}
            raw = record.get("agenda")
            if not raw and isinstance(event.get("agenda"), (list, str)):
                raw = event["agenda"]
            agenda = _normalize_agenda(raw)
            if agenda:
                avatar, voice, engine = _session_target(app, "")
                return {"meeting_id": str(record.get("instance_id") or ""),
                        "agenda": agenda, "current": 0, "event": event,
                        "started": False, "source": "starting",
                        "avatar": avatar, "voice": voice, "tts_engine": engine}
    return None


def _no_meeting_data(count: int) -> Dict[str, Any]:
    return {"state": "no_meeting", "meeting_id": None, "task_id": None,
            "count": count, "ready": 0, "planned": 0, "missing": [],
            "lines": [], "message": "会议未开始：没有 live brain 或带节目单的 starting 预约，未预热"}


# ── 预热任务 ───────────────────────────────────────────────────────────


class _Job:
    def __init__(self, *, meeting_id: str, avatar_id: str, voice: str,
                 tts_engine: str, cache_dir: str, count: int,
                 lines: List[Dict[str, Any]], missing: List[Dict[str, Any]],
                 ready: int, planned: int, agenda_start: int,
                 agenda_end: int, agenda_total: int,
                 audio_only: bool = False):
        self.task_id = uuid.uuid4().hex[:12]
        self.meeting_id = meeting_id
        self.avatar_id = avatar_id
        self.voice = voice
        self.tts_engine = tts_engine
        self.audio_only = bool(audio_only)
        self.cache_dir = cache_dir
        self.count = int(count)
        self.ready = int(ready)
        self.planned = int(planned)
        self.total = len(lines)
        self.lines = lines
        self.missing = missing
        self.agenda_start = agenda_start
        self.agenda_end = agenda_end
        self.agenda_total = agenda_total
        self.state = "running"
        self.phase = "queued"
        self.done = 0
        self.built = 0
        self.skipped = 0
        self.failed = 0
        self.failures: List[Dict[str, Any]] = []
        self.error: Optional[str] = None
        self.cancel_requested = False
        self.started_at = time.time()
        self.finished_at: Optional[float] = None
        self.thread: Optional[threading.Thread] = None
        self.prev_thread: Optional[threading.Thread] = None
        self.replaced_task_id: Optional[str] = None
        self._lock = threading.Lock()

    def cancel(self) -> None:
        self.cancel_requested = True

    def note(self, event: Dict[str, Any]) -> None:
        try:
            done = int(event.get("done") or 0)
        except (TypeError, ValueError):
            done = 0
        status = str(event.get("status") or "")
        with self._lock:
            self.done = max(self.done, done)
            if status == "built":
                self.built += 1
            elif status == "skipped":
                self.skipped += 1
            elif status == "failed":
                self.failed += 1
            self.phase = "%d/%d" % (done, self.planned)

    def mark_line(self, index: int, status: str, error: Optional[str] = None) -> None:
        with self._lock:
            if 0 <= index < len(self.lines):
                self.lines[index]["status"] = status
                if error:
                    self.lines[index]["error"] = error

    def finish(self, result: Dict[str, Any]) -> None:
        failures = result.get("failed") or []
        with self._lock:
            self.built = len(result.get("built") or [])
            self.skipped = len(result.get("skipped") or [])
            self.failed = len(failures)
            self.failures = [
                {"kind": f.get("kind"), "text_summary": _summary(f.get("text")),
                 "error": str(f.get("error") or "")[:300]}
                for f in failures[:MAX_FAILURES_IN_STATUS]
            ]
            self.done = self.planned
            self.phase = "done"
            self.state = "done"
            self.finished_at = time.time()
            if failures:
                self.error = str(failures[0].get("error") or "prewarm failed")[:300]

    def cancelled(self, reason: str) -> None:
        with self._lock:
            self.state = "cancelled"
            self.phase = "cancelled"
            self.error = str(reason)[:300]
            self.finished_at = time.time()
            for line in self.lines:
                if line.get("status") == "queued":
                    line["status"] = "cancelled"

    def fail(self, error: str) -> None:
        with self._lock:
            self.state = "failed"
            self.phase = "failed"
            self.error = str(error)[:300]
            self.finished_at = time.time()
            for line in self.lines:
                if line.get("status") == "queued":
                    line["status"] = "failed"

    def snapshot(self) -> Dict[str, Any]:
        with self._lock:
            lines = []
            for line in self.lines:
                entry = {"kind": line["kind"], "index": line["index"],
                         "title": line["title"], "status": line.get("status", "queued"),
                         "text_summary": _summary(line.get("text")),
                         "chars": len(line.get("text") or "")}
                if line.get("variant"):
                    entry["variant"] = line["variant"]
                if line.get("error"):
                    entry["error"] = line["error"]
                lines.append(entry)
            return {
                "task_id": self.task_id,
                "meeting_id": self.meeting_id,
                "avatar": self.avatar_id,
                "voice": self.voice,
                "tts_engine": self.tts_engine,
                "audio_only": self.audio_only,
                "cache_dir": self.cache_dir,
                "count": self.count,
                "agenda_start": self.agenda_start,
                "agenda_end": self.agenda_end,
                "agenda_total": self.agenda_total,
                "state": self.state,
                "phase": self.phase,
                "ready": self.ready,
                "planned": self.planned,
                "total": self.total,
                "done": self.done,
                "built": self.built,
                "skipped": self.skipped,
                "failed": self.failed,
                "failures": list(self.failures),
                "error": self.error,
                "cancel_requested": self.cancel_requested,
                "missing": [dict(m) for m in self.missing],
                "replaced_task_id": self.replaced_task_id,
                "lines": lines,
                "started_at": self.started_at,
                "finished_at": self.finished_at,
            }


class AgendaPrewarmService:
    """One in-process job per meeting; a new POST replaces the previous one."""

    def __init__(self, *, prev_wait_sec: float = PREV_JOB_WAIT_SEC) -> None:
        self._lock = threading.Lock()
        self._jobs: Dict[str, _Job] = {}
        self.prev_wait_sec = max(0.0, float(prev_wait_sec))

    def get(self, meeting_id: str) -> Optional[_Job]:
        with self._lock:
            return self._jobs.get(str(meeting_id or ""))

    def latest(self) -> Optional[_Job]:
        with self._lock:
            jobs = list(self._jobs.values())
        return max(jobs, key=lambda job: job.started_at) if jobs else None

    def cancel(self, meeting_id: str) -> Optional[_Job]:
        job = self.get(meeting_id)
        if job is not None and job.state == "running":
            job.cancel()
            logger.info("[PrewarmAgenda] cancel task=%s meeting=%s",
                        job.task_id, job.meeting_id)
        return job

    def start(self, *, meeting_id: str, avatar_id: str, voice: str,
              tts_engine: str, cache_dir: str, count: int,
              lines: List[Dict[str, Any]], missing: List[Dict[str, Any]],
              ready: int, planned: int, agenda_start: int, agenda_end: int,
              agenda_total: int, synth_fn, render_fn, app_url: str,
              audio_only: bool = False) -> _Job:
        with self._lock:
            old = self._jobs.get(meeting_id)
            if old is not None and old.state == "running":
                old.cancel()
            if len(self._jobs) >= MAX_JOBS and meeting_id not in self._jobs:
                finished = [(key, job) for key, job in self._jobs.items()
                            if job.state != "running"]
                if finished:
                    oldest = min(finished, key=lambda kv: kv[1].started_at)[0]
                    self._jobs.pop(oldest, None)
            job = _Job(meeting_id=meeting_id, avatar_id=avatar_id, voice=voice,
                       tts_engine=tts_engine, cache_dir=cache_dir, count=count,
                       lines=lines, missing=missing, ready=ready, planned=planned,
                       agenda_start=agenda_start, agenda_end=agenda_end,
                       agenda_total=agenda_total, audio_only=audio_only)
            if old is not None:
                job.prev_thread = old.thread
                job.replaced_task_id = old.task_id
            self._jobs[meeting_id] = job
            job.thread = threading.Thread(
                target=self._run, name="agenda-prewarm-%s" % job.task_id,
                daemon=True, args=(job, synth_fn, render_fn, app_url))
            job.thread.start()
            return job

    def _run(self, job: _Job, synth_fn, render_fn, app_url: str) -> None:
        if job.prev_thread is not None and job.prev_thread.is_alive():
            job.prev_thread.join(timeout=self.prev_wait_sec)
        if job.cancel_requested:
            job.cancelled("superseded before start")
            return
        items = [line for line in job.lines if line.get("status") == "queued"]
        # Map prebuild's 1-based ``done`` back to the global line index.
        order = [index for index, line in enumerate(job.lines)
                 if line.get("status") == "queued"]

        # 会议正在主持，这是本接口的预期运行条件（与 fixed-cache 手动预热的
        # idle_guard 相反）：这里只做取消检查，不拒绝 live meeting。
        def guard(_app_url: str, _allow_unknown: bool) -> Dict[str, Any]:
            if job.cancel_requested:
                raise _Cancelled()
            return {"ok": True, "running": True, "state": "agenda-prewarm"}

        def progress(event: Dict[str, Any]) -> None:
            job.note(event)
            try:
                pos = int(event.get("done") or 0) - 1
            except (TypeError, ValueError):
                return
            if 0 <= pos < len(order):
                job.mark_line(order[pos], str(event.get("status") or "built"))

        from avatars.fixed_cache_prebuild import prebuild  # noqa: PLC0415
        try:
            result = prebuild(
                avatar_id=job.avatar_id, voice=job.voice, items=items,
                cache_dir=job.cache_dir, tts_engine=job.tts_engine,
                synth_fn=synth_fn, render_fn=render_fn, guard_fn=guard,
                app_url=app_url, force=False, max_failures=0, prune=True,
                progress_fn=progress, audio_only=job.audio_only)
        except _Cancelled:
            logger.info("[PrewarmAgenda] task=%s cancelled at %s/%s",
                        job.task_id, job.done, job.total)
            job.cancelled("cancelled (superseded or meeting ended)")
            return
        except Exception as exc:  # noqa: BLE001 - surface in GET, never crash the app
            logger.exception("[PrewarmAgenda] task=%s crashed", job.task_id)
            job.fail("%s: %s" % (type(exc).__name__, exc))
            return
        if result.get("failed"):
            logger.warning("[PrewarmAgenda] task=%s: %d/%d lines failed",
                           job.task_id, len(result["failed"]), job.total)
        else:
            logger.info("[PrewarmAgenda] task=%s built=%d skipped=%d voice=%s avatar=%s",
                        job.task_id, len(result.get("built") or []),
                        len(result.get("skipped") or []), job.voice, job.avatar_id)
        job.finish(result)


# ── HTTP ────────────────────────────────────────────────────────────────


def _service(request: web.Request) -> AgendaPrewarmService:
    service = request.app.get(AGENDA_PREWARM)
    if service is None:
        service = AgendaPrewarmService()
        request.app[AGENDA_PREWARM] = service
    return service


def _parse_count(body: Dict[str, Any]) -> int:
    if "count" not in body:
        return COUNT_DEFAULT
    count = body.get("count")
    if isinstance(count, bool) or not isinstance(count, int):
        raise _FixedCacheBadRequest(
            400, "invalid_count", "count 必须是 1–%d 的整数" % COUNT_MAX)
    if not 1 <= count <= COUNT_MAX:
        raise _FixedCacheBadRequest(
            400, "invalid_count", "count 必须是 1–%d 的整数" % COUNT_MAX)
    return count


def _cache_scan(*, cache_dir: str, lines: List[Dict[str, Any]], avatar_id: str,
                voice: str, tts_engine: str, cache_kinds: tuple,
                prefer_audio_only: bool = False) -> tuple:
    """Plan-time hit check: ready count + queued lines + missing entries."""
    from avatars.fixed_cache_store import ClipStore  # noqa: PLC0415
    store = ClipStore(cache_dir)
    ready = 0
    missing: List[Dict[str, Any]] = []
    for line in lines:
        hit = store.lookup_preferred(
            prefer_audio_only=prefer_audio_only,
            kind=line["kind"], text=line["text"],
            avatar_id=avatar_id, voice=voice,
            tts_engine=tts_engine, check_video=not prefer_audio_only)
        if hit is not None:
            line["status"] = "ready"
            ready += 1
            continue
        line["status"] = "queued"
        reason = "cache miss; queued for prewarm"
        if line["kind"] not in cache_kinds:
            reason = ("cache miss; queued but kind=%s is not in "
                      "HOST_FIXED_CACHE_KINDS=%s, so the player will not use it"
                      % (line["kind"], ",".join(cache_kinds)))
        entry = {"kind": line["kind"], "index": line["index"],
                 "title": line["title"],
                 "text_summary": _summary(line["text"]),
                 "reason": reason, "queued": True}
        if line.get("variant"):
            entry["variant"] = line["variant"]
        missing.append(entry)
    return ready, missing


async def prewarm_agenda_post(request: web.Request) -> web.Response:
    """POST /api/show/prewarm-agenda — 202 + 计划/任务快照。"""
    if not _authorized(request):
        return _unauthorized()
    try:
        body = await request.json()
    except web.HTTPRequestEntityTooLarge:
        raise
    except ValueError:
        return _no_store({"code": "invalid", "message": "invalid JSON"}, 400)
    if not isinstance(body, dict):
        return _no_store({"code": "invalid", "message": "expected a JSON object"}, 400)
    cancel = body.get("cancel", False)
    if not isinstance(cancel, bool):
        return _no_store({"code": "invalid", "message": "cancel must be a boolean"}, 400)
    count = COUNT_DEFAULT
    if not cancel:
        try:
            count = _parse_count(body)
        except _FixedCacheBadRequest as exc:
            return exc.response()
    context = await asyncio.to_thread(resolve_context, request.app)
    service = _service(request)
    if context is None:
        if cancel:
            return _no_store({"code": 0, "data": {
                "state": "no_meeting", "cancelled": False, "ready": 0,
                "planned": 0, "missing": []}}, 202)
        return _no_store({"code": 0, "data": _no_meeting_data(count)}, 202)
    meeting_id = context["meeting_id"]
    if cancel:
        job = service.cancel(meeting_id)
        if job is None:
            return _no_store({"code": 0, "data": {
                "state": "idle", "meeting_id": meeting_id, "task_id": None,
                "cancelled": False, "ready": 0, "planned": 0, "missing": []}}, 202)
        data = job.snapshot()
        data["cancelled"] = True
        return _no_store({"code": 0, "data": data}, 202)

    try:
        avatar_id, voice = await asyncio.to_thread(
            _fixed_cache_target, request,
            avatar=context.get("avatar"), voice=context.get("voice"))
    except _FixedCacheBadRequest as exc:
        return exc.response()

    agenda = context["agenda"]
    lines = await asyncio.to_thread(
        plan_fixed_lines, agenda=agenda, current=context["current"],
        event=context["event"], started=context["started"], count=count)
    if not lines:
        data = _no_meeting_data(count)
        data.update({"state": "no_upcoming", "meeting_id": meeting_id,
                     "message": "没有可预热的固定台词（节目单为空或已到末项）"})
        return _no_store({"code": 0, "data": data}, 202)

    cache_dir = _fixed_cache_dir()
    from avatars.fixed_cache_player import cache_kinds  # noqa: PLC0415
    kinds = cache_kinds()
    tts_engine = str(context.get("tts_engine")
                     or _fixed_cache_engine(request) or "omnitts")
    prefer_audio_only = _fixed_cache_audio_only(request)
    ready, missing = await asyncio.to_thread(
        _cache_scan, cache_dir=cache_dir, lines=lines, avatar_id=avatar_id,
        voice=voice, tts_engine=tts_engine, cache_kinds=kinds,
        prefer_audio_only=prefer_audio_only)
    planned = len(missing)
    from avatars.fixed_cache_store import FPS  # noqa: PLC0415
    base = {"meeting_id": meeting_id, "count": count, "ready": ready,
            "planned": planned, "total": len(lines), "missing": missing,
            "render_fps": int(FPS), "cache_kinds": list(kinds),
            "audio_only": prefer_audio_only}
    if planned == 0:
        base.update({"state": "ready", "task_id": None,
                     "lines": [{"kind": line["kind"], "index": line["index"],
                                "title": line["title"],
                                "text_summary": _summary(line["text"]),
                                "status": "ready"} for line in lines]})
        return _no_store({"code": 0, "data": base}, 202)

    runtime = _fixed_cache_runtime(request, voice)
    agenda_start = min((line["index"] for line in lines), default=0)
    agenda_end = max((line["index"] for line in lines), default=0)
    job = service.start(
        meeting_id=meeting_id, avatar_id=avatar_id, voice=voice,
        tts_engine=tts_engine, cache_dir=runtime["cache_dir"], count=count,
        lines=lines, missing=missing, ready=ready, planned=planned,
        agenda_start=agenda_start, agenda_end=agenda_end,
        agenda_total=len(agenda), synth_fn=runtime["synth_fn"],
        render_fn=runtime["render_fn"],
        audio_only=prefer_audio_only,
        app_url=os.getenv("HOST_SERVER_URL", "https://127.0.0.1:8010"))
    data = job.snapshot()
    data.update({"render_fps": base["render_fps"],
                 "cache_kinds": base["cache_kinds"]})
    return _no_store({"code": 0, "data": data}, 202)


async def prewarm_agenda_get(request: web.Request) -> web.Response:
    """GET /api/show/prewarm-agenda — 只读任务进度；无任务时 state=idle。"""
    if not _authorized(request):
        return _unauthorized()
    context = await asyncio.to_thread(resolve_context, request.app)
    meeting_id = context["meeting_id"] if context else None
    service = _service(request)
    job = service.get(meeting_id) if meeting_id else None
    if job is None:
        job = service.latest()
    if job is None:
        data = {"state": "idle", "meeting_id": meeting_id, "task_id": None,
                "ready": 0, "planned": 0, "total": 0, "done": 0,
                "missing": [], "lines": []}
        return _no_store({"code": 0, "data": data})
    data = job.snapshot()
    data["meeting_current"] = bool(meeting_id and job.meeting_id == meeting_id)
    from avatars.fixed_cache_player import cache_kinds  # noqa: PLC0415
    data["cache_kinds"] = list(cache_kinds())
    from avatars.fixed_cache_store import FPS  # noqa: PLC0415
    data["render_fps"] = int(FPS)
    return _no_store({"code": 0, "data": data})


def setup_prewarm_agenda_routes(app: web.Application) -> None:
    app[AGENDA_PREWARM] = AgendaPrewarmService()
    app.router.add_post("/api/show/prewarm-agenda", prewarm_agenda_post)
    app.router.add_get("/api/show/prewarm-agenda", prewarm_agenda_get)
