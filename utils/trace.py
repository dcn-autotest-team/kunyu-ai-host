"""会议级轻量追踪。

只记录“阶段边界”事件（ASR final、主持排队/发出、TTS 首声、渲染首帧、
WebRTC 首个音频包、播报结束），不逐帧写日志，热路径开销可控。
事件保存在内存环形缓冲，可选 JSONL 落盘，供后台监控和复盘使用。
任何异常都吞掉，绝不能影响会议主链路。
"""
from __future__ import annotations

import json
import os
import queue
import re
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any, Deque, Dict, List, Optional

from utils.logger import logger

MAX_EVENTS_PER_MEETING = 2000
MAX_KEPT_MEETINGS = 8
JSONL_ENABLED = os.getenv("HOST_TRACE_JSONL", "1") != "0"
TRACE_DIR = Path(os.getenv("HOST_TRACE_DIR", "meeting_host/traces"))

_lock = threading.RLock()
_current_run: Optional[str] = None
_current_line: Optional[str] = None
_current_turn: Optional[int] = None
_meetings: Dict[str, Deque[Dict[str, Any]]] = {}
_started_at: Dict[str, float] = {}
_ended_at: Dict[str, float] = {}
_meta: Dict[str, Dict[str, Any]] = {}

_writer_queue: "queue.Queue[Optional[tuple]]" = queue.Queue(maxsize=5000)
_writer_thread: Optional[threading.Thread] = None
_writer_lock = threading.Lock()
try:
    TRACE_KEEP_FILES = max(1, int(os.getenv("HOST_TRACE_KEEP_FILES", "200")))
except ValueError:
    TRACE_KEEP_FILES = 200
try:
    TRACE_KEEP_DAYS = max(1.0, float(os.getenv("HOST_TRACE_KEEP_DAYS", "7")))
except ValueError:
    TRACE_KEEP_DAYS = 7.0


def _safe_name(value: Any) -> str:
    text = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(value or "default"))
    return text[:120] or "default"


def _ensure_writer():
    global _writer_thread
    if not JSONL_ENABLED:
        return
    if _writer_thread is not None:
        return
    with _writer_lock:
        if _writer_thread is not None:
            return
        _writer_thread = threading.Thread(
            target=_writer_loop, name="meeting-trace-writer", daemon=True
        )
        _writer_thread.start()


def _cleanup_trace_files():
    """按文件数/天数清理 JSONL，避免每场会一个文件无界增长。"""
    if not JSONL_ENABLED:
        return
    try:
        if not TRACE_DIR.exists():
            return
        files = sorted(TRACE_DIR.glob("*.jsonl"),
                       key=lambda p: p.stat().st_mtime, reverse=True)
        cutoff = time.time() - max(1.0, TRACE_KEEP_DAYS) * 24 * 3600
        for index, path in enumerate(files):
            if index >= max(1, TRACE_KEEP_FILES) or path.stat().st_mtime < cutoff:
                path.unlink(missing_ok=True)
    except Exception:
        logger.debug("[TRACE] file cleanup failed", exc_info=True)


def _prune_meetings_locked(current: str):
    """只保留最近 MAX_KEPT_MEETINGS 个 run；当前 run 不被淘汰。"""
    while len(_meetings) > MAX_KEPT_MEETINGS:
        victims = [key for key in _meetings if key != current]
        if not victims:
            break
        oldest = victims[0]
        _meetings.pop(oldest, None)
        _started_at.pop(oldest, None)
        _ended_at.pop(oldest, None)
        _meta.pop(oldest, None)


def _writer_loop():
    while True:
        item = _writer_queue.get()
        if item is None:
            _writer_queue.task_done()
            return
        path, line = item
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")
        except Exception as exc:  # pragma: no cover - 磁盘问题只记日志
            logger.warning("[TRACE] jsonl write failed: %s", exc)
        finally:
            _writer_queue.task_done()


def _write_jsonl(run_id: str, event: Dict[str, Any]):
    if not JSONL_ENABLED:
        return
    _ensure_writer()
    path = TRACE_DIR / (_safe_name(run_id) + ".jsonl")
    try:
        _writer_queue.put_nowait((path, json.dumps(event, ensure_ascii=False, default=str)))
    except queue.Full:
        pass  # 追踪不能阻塞会议


def begin_meeting(run_id: str, meeting_id: str = "", sessionid: str = "",
                  started_at: Optional[float] = None):
    """开始一场会议的追踪；同一 run_id 重复调用不会清空已有事件。"""
    global _current_run, _current_line, _current_turn
    try:
        rid = str(run_id or meeting_id or "default")
        now = float(started_at or time.time())
        with _lock:
            _current_run = rid
            _current_line = None
            _current_turn = None
            _started_at.setdefault(rid, now)
            _meta[rid] = {"meeting_id": str(meeting_id or ""),
                          "sessionid": str(sessionid or ""),
                          "started_at": now}
            if rid not in _meetings:
                _meetings[rid] = deque(maxlen=MAX_EVENTS_PER_MEETING)
            _prune_meetings_locked(rid)
        _cleanup_trace_files()
        event("meeting_start", run_id=rid, meeting_id=meeting_id,
              sessionid=sessionid, t=now)
    except Exception:
        logger.debug("[TRACE] begin failed", exc_info=True)


def end_meeting(run_id: Optional[str] = None, **fields):
    # global 必须在函数内首次引用前声明（否则 SyntaxError）。
    global _current_run, _current_line, _current_turn
    try:
        rid = run_id or _current_run
        if not rid:
            return
        raw_t = fields.get("t")
        try:
            end_t = float(raw_t) if raw_t is not None else time.time()
        except (TypeError, ValueError):
            end_t = time.time()
        event("meeting_end", run_id=rid, **fields)
        with _lock:
            # 第一次 meeting_end 才是真实散会时刻；后续 stop/重复 end 不改写。
            _ended_at.setdefault(rid, end_t)
            if _current_run == rid:
                _current_run = None
                _current_line = None
                _current_turn = None
    except Exception:
        logger.debug("[TRACE] end failed", exc_info=True)


def new_line_id(turn_id: Optional[int] = None) -> str:
    """给一条主持词生成短 trace id；没有会议时返回空串。

    用 run 内单调计数器，不能用 len(deque)：事件达到 2000 上限后 len 恒定，
    会导致长会议后半段的 trace_id 重复。
    """
    try:
        rid = _current_run or ""
        if not rid:
            return ""
        with _lock:
            meta = _meta.setdefault(rid, {})
            seq = int(meta.get("_line_seq") or 0) + 1
            meta["_line_seq"] = seq
        return f"{rid}:l{seq}" + (f":t{turn_id}" if turn_id is not None else "")
    except Exception:
        logger.debug("[TRACE] new_line_id failed", exc_info=True)
        return ""


def set_current_line(trace_id: Optional[str], turn_id: Optional[int] = None):
    """渲染/Pacer 用：记住当前句的 trace id；保留给非显式传参的调用点。"""
    global _current_line, _current_turn
    try:
        with _lock:
            if trace_id:
                _current_line = trace_id
            if turn_id is not None:
                _current_turn = turn_id
    except Exception:
        logger.debug("[TRACE] set_current_line failed", exc_info=True)


def current_line() -> Optional[str]:
    return _current_line


def current_turn() -> Optional[int]:
    return _current_turn


def event(name: str, trace_id: Optional[str] = None,
          turn_id: Optional[int] = None, t: Optional[float] = None,
          run_id: Optional[str] = None, **fields):
    """记录一个阶段事件。名字/字段都会做长度截断，避免 JSONL 膨胀。"""
    try:
        now = float(t or time.time())
        with _lock:
            rid = run_id or _current_run
            if not rid:
                return
            event_map: Dict[str, Any] = {
                "t": round(now, 4),
                "name": str(name)[:40],
                "run_id": rid,
            }
            line = trace_id
            if line:
                event_map["trace_id"] = str(line)[:160]
            turn = turn_id
            if turn is not None:
                event_map["turn_id"] = int(turn)
            for key, value in fields.items():
                if value is None:
                    continue
                if isinstance(value, str):
                    event_map[key] = value[:200]
                elif isinstance(value, (int, float, bool)):
                    event_map[key] = value
            events = _meetings.get(rid)
            if events is None:
                events = deque(maxlen=MAX_EVENTS_PER_MEETING)
                _meetings[rid] = events
                _prune_meetings_locked(rid)
            events.append(event_map)
        _write_jsonl(rid, event_map)
    except Exception:
        logger.debug("[TRACE] event failed", exc_info=True)


def snapshot(run_id: Optional[str] = None, limit: int = 200) -> List[Dict[str, Any]]:
    rid = run_id or _current_run
    if not rid:
        return []
    with _lock:
        events = list(_meetings.get(rid) or ())
    return events[-max(1, int(limit)):]


def _pct(values: List[float], p: float) -> Optional[float]:
    if not values:
        return None
    ordered = sorted(values)
    if len(ordered) == 1:
        return round(ordered[0], 1)
    pos = (len(ordered) - 1) * p
    lower = int(pos)
    upper = min(lower + 1, len(ordered) - 1)
    frac = pos - lower
    return round(ordered[lower] * (1 - frac) + ordered[upper] * frac, 1)


def _ms(later: Optional[float], earlier: Optional[float]) -> Optional[float]:
    if later is None or earlier is None:
        return None
    value = (float(later) - float(earlier)) * 1000
    return round(value, 1) if value >= 0 else None


def _window_locked(rid: str) -> Dict[str, Any]:
    events = list(_meetings.get(rid) or ())
    meta = dict(_meta.get(rid) or {})
    started = None
    ended = None
    for item in events:
        name = item.get("name")
        value = item.get("t")
        if not isinstance(value, (int, float)):
            continue
        if name == "meeting_start" and started is None:
            started = float(value)
        elif name == "meeting_end" and ended is None:
            ended = float(value)
    if started is None:
        started = _started_at.get(rid)
    if started is None:
        try:
            started = float(meta.get("started_at")) if meta.get("started_at") is not None else None
        except (TypeError, ValueError):
            started = None
    if ended is None:
        ended = _ended_at.get(rid)
    return {
        "run_id": rid,
        "meeting_id": str(meta.get("meeting_id") or ""),
        "started_at": started,
        "ended_at": ended,
        "has_end": ended is not None,
    }


def _resolve_run_id_locked(run_id: Optional[str], meeting_id: Optional[str]) -> Optional[str]:
    if run_id:
        rid = str(run_id)
        if rid in _meetings or rid in _meta or rid in _started_at:
            return rid
        return None
    if not meeting_id:
        return None
    wanted = str(meeting_id)
    candidates = []
    for rid, meta in _meta.items():
        if str((meta or {}).get("meeting_id") or "") != wanted:
            continue
        started = _started_at.get(rid)
        if started is None:
            try:
                started = float((meta or {}).get("started_at"))
            except (TypeError, ValueError):
                started = 0.0
        candidates.append((started or 0.0, rid))
    if not candidates:
        return None
    return max(candidates)[1]


def meeting_window(run_id: Optional[str] = None,
                   meeting_id: Optional[str] = None) -> Dict[str, Any]:
    """返回一场会议的权威起止时刻（trace meeting_start / 首个 meeting_end）。

    没给 run_id 时可按 meeting_id 找最近一场；两次同名 run 各自按 run_id 区分。
    没有记录时返回 ``{"run_id": None, ...}``，不拿当前时间伪造结束时刻。
    """
    try:
        with _lock:
            rid = _resolve_run_id_locked(run_id, meeting_id)
            if not rid:
                return {"run_id": None, "meeting_id": str(meeting_id or ""),
                        "started_at": None, "ended_at": None, "has_end": False}
            return _window_locked(rid)
    except Exception:
        logger.debug("[TRACE] meeting window failed", exc_info=True)
        return {"run_id": None, "meeting_id": str(meeting_id or ""),
                "started_at": None, "ended_at": None, "has_end": False}


def meeting_windows() -> List[Dict[str, Any]]:
    """返回内存中所有会议窗口（按 started_at 升序），供指标补写短会/漏采会。"""
    try:
        with _lock:
            rids = set(_meetings) | set(_meta) | set(_started_at)
            windows = [_window_locked(rid) for rid in rids]
        windows.sort(key=lambda item: (float(item.get("started_at") or 0.0),
                                       str(item.get("run_id") or "")))
        return windows
    except Exception:
        logger.debug("[TRACE] meeting windows failed", exc_info=True)
        return []


def summary(run_id: Optional[str] = None) -> Dict[str, Any]:
    """按 turn 汇总阶段延迟；给出 p50/p90 和开场首声。"""
    rid = run_id or _current_run
    if not rid:
        return {"available": False}
    with _lock:
        events = list(_meetings.get(rid) or ())
        meta = dict(_meta.get(rid) or {})
        started = _started_at.get(rid)
    if not events:
        return {"available": False, "run_id": rid}

    turns: Dict[int, Dict[str, Any]] = {}
    for item in events:
        turn = item.get("turn_id")
        if turn is None or item.get("name") == "meeting_start":
            continue
        bucket = turns.setdefault(int(turn), {})
        bucket.setdefault(item["name"], item)

    rows: List[Dict[str, Any]] = []
    final_to_audio: List[float] = []
    tts_first: List[float] = []
    render_first: List[float] = []
    for turn, bucket in sorted(turns.items()):
        final = bucket.get("asr_final")
        posted = bucket.get("tts_posted")
        first_sound = bucket.get("tts_first_sound")
        audio_start = bucket.get("webrtc_audio_start")
        render = bucket.get("render_first_video")
        # A cancelled or silent line can finish without ever producing sound.
        f2a = None
        for candidate in (audio_start, first_sound):
            f2a = _ms((candidate or {}).get("t"), (final or {}).get("t"))
            if f2a is not None:
                break
        tts_ms = _ms((first_sound or {}).get("t"), (posted or {}).get("t"))
        render_ms = _ms((render or {}).get("t"), (posted or {}).get("t"))
        if f2a is not None:
            final_to_audio.append(f2a)
        if tts_ms is not None:
            tts_first.append(tts_ms)
        if render_ms is not None:
            render_first.append(render_ms)
        rows.append({
            "turn_id": turn,
            "trace_id": (posted or final or {}).get("trace_id"),
            "kind": (posted or final or {}).get("kind"),
            "final_to_audio_ms": f2a,
            "tts_first_ms": tts_ms,
            "render_first_ms": render_ms,
            "text": (final or posted or {}).get("text"),
        })

    opening = None
    for item in events:
        if item.get("name") in ("webrtc_audio_start", "tts_first_sound",
                                "audio_pacer_start"):
            if (item.get("kind") == "opening"
                    or str(item.get("text") or "").startswith("各位好")):
                opening = item
                break
    opening_ms = None
    if opening:
        ref = started or meta.get("started_at")
        opening_ms = _ms(opening.get("t"), ref)
    window = _window_locked(rid)
    started = window.get("started_at")
    ended = window.get("ended_at")
    duration = round(ended - started, 3) if (started is not None and ended is not None
                                             and ended >= started) else None
    return {
        "available": True,
        "run_id": rid,
        "meeting_id": meta.get("meeting_id"),
        "started_at": started,
        "ended_at": ended,
        "duration_sec": duration,
        "turn_count": len(rows),
        "opening_first_audio_ms": opening_ms,
        "turn_p50_ms": _pct(final_to_audio, 0.50),
        "turn_p90_ms": _pct(final_to_audio, 0.90),
        "tts_first_p50_ms": _pct(tts_first, 0.50),
        "render_first_p50_ms": _pct(render_first, 0.50),
        "rows": rows[-30:],
    }
