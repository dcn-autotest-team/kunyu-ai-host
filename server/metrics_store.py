"""后台监控历史与时序存储。

- 每分钟落一条资源/会议快照，供趋势图使用；
- 会议结束时把 utils.trace 的 turn 延迟汇总成一条 meeting_sli；
- 会议起止优先取 trace / 会议注册表的权威时刻，不再拿 60 秒采样快照的
  duration_sec / 首条结束采样时间充当真实时长（#870）；
- SQLite 标准库、短连接，失败不影响主服务。
"""
from __future__ import annotations

import json
import math
import os
import sqlite3
import threading
import time
from collections import OrderedDict
from datetime import datetime
from typing import Any, Dict, List, Optional

from utils.logger import logger

_DB_PATH: Optional[str] = None
_LOCK = threading.Lock()
_STATE_LOCK = threading.RLock()
_FINALIZE_LOCK = threading.RLock()

_RTC_NOISE: Dict[str, int] = {}
_RTC_NOISE_LOCK = threading.Lock()


def record_rtc_close_noise(kind: str) -> None:
    """#313：已关闭 RTC 会话上收敛掉的 loop 异常，按异常类型计数。"""
    key = str(kind or "unknown")[:80]
    with _RTC_NOISE_LOCK:
        _RTC_NOISE[key] = int(_RTC_NOISE.get(key) or 0) + 1


def rtc_close_noise() -> Dict[str, int]:
    with _RTC_NOISE_LOCK:
        return dict(_RTC_NOISE)

_LAST_LIVE: Dict[str, Any] = {}
_LAST_LIVE_SAMPLE: Dict[str, Any] = {}
_FINALIZED: "OrderedDict[str, Dict[str, Any]]" = OrderedDict()
_PRE_INIT_RUNS: set[str] = set()
_MAX_FINALIZED = 500
_SAMPLE_RETENTION_SEC = 30 * 24 * 3600
_MEETING_KEEP_ROWS = 500


def init_db(path: str):
    global _DB_PATH
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, exist_ok=True)
    conn = sqlite3.connect(path)
    try:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS samples (
                ts REAL PRIMARY KEY,
                cpu REAL, mem REAL, disk REAL,
                npu_max_temp REAL, npu_max_hbm REAL,
                links_up INTEGER, links_total INTEGER,
                meeting_active INTEGER, meeting_duration REAL,
                transcript_count INTEGER,
                fps REAL, video_kbps REAL, rtt_ms REAL,
                loss REAL, jitter_ms REAL,
                render_queue INTEGER, audio_queue INTEGER,
                frame_gap_p99 REAL
            );
            CREATE TABLE IF NOT EXISTS meeting_sli (
                run_id TEXT PRIMARY KEY,
                meeting_id TEXT,
                started_at REAL, ended_at REAL, duration_sec REAL,
                opening_first_audio_ms REAL,
                turn_p50_ms REAL, turn_p90_ms REAL,
                tts_first_p50_ms REAL, render_first_p50_ms REAL,
                frame_gap_p99_ms REAL, reconnect_count INTEGER,
                transcript_count INTEGER, error_count INTEGER,
                summary_json TEXT, updated_at REAL
            );
            CREATE INDEX IF NOT EXISTS idx_samples_ts ON samples(ts);
            """
        )
        conn.commit()
    except Exception:
        _DB_PATH = None
        raise
    finally:
        conn.close()
    # 新库/新测试隔离：清掉上一份内存的完成标记与已采样本，避免同 run_id 被误跳过；
    # 初始化前已存在的 trace 窗口只跳过自动补写（显式 finalize 仍可用）。
    try:
        from utils import trace
        pre_init = {str(w.get("run_id") or "") for w in trace.meeting_windows()}
    except Exception:
        pre_init = set()
    with _STATE_LOCK:
        _LAST_LIVE_SAMPLE.clear()
        _FINALIZED.clear()
        _PRE_INIT_RUNS.clear()
        _PRE_INIT_RUNS.update(rid for rid in pre_init if rid)
    _DB_PATH = path
    logger.info("[METRICS] history db initialized: %s", path)


def _connect():
    if not _DB_PATH:
        raise RuntimeError("metrics db not initialized")
    conn = sqlite3.connect(_DB_PATH, timeout=5)
    conn.row_factory = sqlite3.Row
    return conn


def _as_epoch(value: Any, *, ms: bool = False) -> Optional[float]:
    """把秒/毫秒时间戳或 ISO 时间转成 Unix epoch 秒；非法值返回 None。

    ``ms=True`` 用于会议注册表（文档约定 started_at/ended_at 为 epoch 毫秒），
    即使测试假时钟很小（如 1000.25s -> 1000250ms）也按毫秒换算。
    """
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
        if ms:
            number /= 1000.0
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            number = float(text)
            if ms:
                number /= 1000.0
        except ValueError:
            try:
                parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
            except ValueError:
                return None
            number = parsed.timestamp()
    else:
        return None
    if not math.isfinite(number) or number <= 0:
        return None
    if not ms and number > 1e11:  # 其它来源偶发 epoch 毫秒
        number /= 1000.0
    return number


def _as_duration(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number) or number < 0:
        return None
    return round(number, 3)


def _trace_window(run_id: Optional[str],
                  meeting_id: Optional[str]) -> Dict[str, Any]:
    try:
        from utils import trace
        return trace.meeting_window(run_id=run_id, meeting_id=meeting_id) or {}
    except Exception:
        logger.debug("[METRICS] trace window unavailable", exc_info=True)
        return {}


def _resolve_timing(meeting: Dict[str, Any], *,
                    explicit_started: Optional[float] = None,
                    explicit_ended: Optional[float] = None,
                    registry_record: Optional[Dict[str, Any]] = None,
                    brain: Any = None,
                    trace_window: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """解析权威起止：显式 > trace > 注册表 > brain closed_at > meeting 快照。"""
    window = trace_window if isinstance(trace_window, dict) else {}
    trace_start = _as_epoch(window.get("started_at"))
    trace_end = _as_epoch(window.get("ended_at"))

    record = registry_record if isinstance(registry_record, dict) else {}
    record_start = _as_epoch(record.get("started_at"), ms=True)
    record_end = _as_epoch(record.get("ended_at"), ms=True)

    brain_start = _as_epoch(getattr(brain, "started_at", None)) if brain is not None else None
    brain_end = _as_epoch(getattr(brain, "closed_at", None)) if brain is not None else None

    meeting_start = _as_epoch(meeting.get("started_at"))
    meeting_end = _as_epoch(meeting.get("ended_at"))
    if meeting_end is None:
        meeting_end = _as_epoch(meeting.get("closed_at"))

    explicit_start = _as_epoch(explicit_started)
    explicit_end = _as_epoch(explicit_ended)
    for candidate in (explicit_start, trace_start, record_start, brain_start, meeting_start):
        if candidate is not None:
            started = candidate
            break
    else:
        started = None
    start_source = ("explicit" if explicit_start is not None
                    else "trace" if trace_start is not None
                    else "registry" if record_start is not None
                    else "brain" if brain_start is not None
                    else "sampled" if meeting_start is not None else "unknown")

    raw_end: Optional[float] = None
    end_source = "unknown"
    ended: Optional[float] = None
    if explicit_end is not None:
        ended = explicit_end
        raw_end = explicit_end
        end_source = "explicit"
    elif trace_end is not None:
        candidates = [("trace", trace_end)]
        if record_end is not None:
            candidates.append(("registry", record_end))
        end_source, raw_end = min(candidates, key=lambda item: item[1])
        ended = raw_end
    else:
        candidates = []
        if record_end is not None:
            candidates.append(("registry", record_end))
        if brain_end is not None:
            candidates.append(("brain", brain_end))
        if meeting_end is not None:
            candidates.append(("sampled", meeting_end))
        if candidates:
            end_source, raw_end = min(candidates, key=lambda item: item[1])
            ended = raw_end

    invalid_end = None
    if ended is not None and started is not None and ended < started:
        invalid_end = ended
        ended = None
        end_source = "invalid"
    duration = (round(ended - started, 3)
                if ended is not None and started is not None else None)
    source = end_source if end_source != "unknown" else f"{start_source}_no_end"
    if end_source != "unknown" and start_source != "unknown":
        source = f"{start_source}+{end_source}"
    return {
        "started_at": started,
        "ended_at": ended,
        "duration_sec": duration,
        "source": source,
        "authoritative": bool(duration is not None),
        "raw_ended_at": raw_end,
        "invalid_end": invalid_end,
        "sampled_duration_sec": _as_duration(meeting.get("duration_sec")),
        "sampled_started_at": meeting_start,
    }


def record_sample(data: Dict[str, Any]):
    """记录一条分钟级快照。字段缺失按 NULL 处理。"""
    try:
        server = data.get("server") or {}
        cpu = server.get("cpu") or {}
        mem = server.get("memory") or {}
        disk = server.get("disk") or {}
        npu = server.get("npu") or {}
        cards = npu.get("cards") or []
        meeting = data.get("meeting") or {}
        webrtc = data.get("webrtc") or {}
        client = webrtc.get("client") or {}
        peer = (webrtc.get("peers") or [{}])[0] or {}
        pv = peer.get("video") or {}
        cv = client.get("video") or {}
        links = data.get("links") or []
        up = sum(1 for item in links if item.get("status") == "up")

        ts = float(data.get("ts") or time.time())
        with _LOCK:
            conn = _connect()
            try:
                conn.execute(
                    "INSERT OR REPLACE INTO samples "
                    "(ts,cpu,mem,disk,npu_max_temp,npu_max_hbm,links_up,links_total,"
                    "meeting_active,meeting_duration,transcript_count,fps,video_kbps,"
                    "rtt_ms,loss,jitter_ms,render_queue,audio_queue,frame_gap_p99) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        ts,
                        cpu.get("percent"), mem.get("percent"), disk.get("percent"),
                        max((c.get("temp_c") or 0) for c in cards) if cards else None,
                        max((c.get("hbm_percent") or 0) for c in cards) if cards else None,
                        up, len(links),
                        1 if meeting.get("active") else 0,
                        meeting.get("duration_sec"),
                        (meeting.get("transcript") or {}).get("count"),
                        cv.get("fps", pv.get("fps")),
                        client.get("video_kbps", pv.get("kbps")),
                        client.get("rtt_ms"),
                        cv.get("packets_lost"),
                        cv.get("jitter_ms"),
                        pv.get("queue_depth"),
                        (peer.get("audio") or {}).get("queue_depth"),
                        pv.get("gap_p99_ms"),
                    ),
                )
                conn.execute("DELETE FROM samples WHERE ts < ?",
                             (ts - _SAMPLE_RETENTION_SEC,))
                conn.commit()
            finally:
                conn.close()
    except Exception:
        logger.exception("[METRICS] record sample failed:")


def _discover_ended_meetings(exclude_run_id: Optional[str] = None):
    """补写采样间隔内开始并结束、且从未出现在 active 采样里的短会。"""
    try:
        from utils import trace
        windows = trace.meeting_windows()
    except Exception:
        return
    for window in windows:
        if not isinstance(window, dict):
            continue
        run_id = str(window.get("run_id") or "")
        if not run_id or run_id == exclude_run_id or not window.get("has_end"):
            continue
        with _STATE_LOCK:
            if run_id in _FINALIZED or run_id in _PRE_INIT_RUNS:
                continue
        try:
            _finalize(
                {
                    "run_id": run_id,
                    "meeting_id": window.get("meeting_id") or "",
                    "started_at": window.get("started_at"),
                },
                None,
                reason="trace_discovered",
            )
        except Exception:
            logger.exception("[METRICS] discover ended meeting failed:")


def observe_meeting(data: Dict[str, Any]):
    """检测会议开始/结束；结束或滚动时写一条 meeting_sli。"""
    try:
        meeting = data.get("meeting") or {}
        run_id = str(meeting.get("run_id") or "")
        active = bool(meeting.get("active")) and bool(run_id)
        if active:
            with _STATE_LOCK:
                live = dict(_LAST_LIVE) if _LAST_LIVE else None
                sample = dict(_LAST_LIVE_SAMPLE) if _LAST_LIVE_SAMPLE else None
            if live and live.get("run_id"):
                live_run = str(live.get("run_id") or "")
                if live_run != run_id:
                    if (sample
                            and str((sample.get("meeting") or {}).get("run_id") or "")
                            != live_run):
                        sample = None  # 跨会滚动：绝不复用新会议的 RTC 指标
                    _finalize(live, sample, reason="superseded")
            with _STATE_LOCK:
                _LAST_LIVE.clear()
                _LAST_LIVE.update(meeting)
                _LAST_LIVE_SAMPLE.clear()
                _LAST_LIVE_SAMPLE.update(data)
            # 进行中的会也每分钟更新一行，后台能看到当前 p50/p90。
            _finalize(dict(meeting), data, in_progress=True, reason="sample")
            _discover_ended_meetings(exclude_run_id=run_id)
        else:
            with _STATE_LOCK:
                live = dict(_LAST_LIVE) if _LAST_LIVE else None
                sample = dict(_LAST_LIVE_SAMPLE) if _LAST_LIVE_SAMPLE else None
                _LAST_LIVE.clear()
                _LAST_LIVE_SAMPLE.clear()
            if live:
                if (sample
                        and str((sample.get("meeting") or {}).get("run_id") or "")
                        not in ("", str(live.get("run_id") or ""))):
                    sample = None
                _finalize(live, sample, reason="sample_inactive")
            _discover_ended_meetings()
    except Exception:
        logger.exception("[METRICS] observe meeting failed:")


def finalize_meeting(*, run_id: Optional[str] = None,
                     meeting_id: Optional[str] = None,
                     started_at: Optional[float] = None,
                     ended_at: Optional[float] = None,
                     meeting: Optional[Dict[str, Any]] = None,
                     data: Optional[Dict[str, Any]] = None,
                     registry_record: Optional[Dict[str, Any]] = None,
                     brain: Any = None,
                     transcript_count: Optional[int] = None,
                     error: Optional[Any] = None,
                     frame_gap_p99_ms: Optional[float] = None,
                     reconnect_count: Optional[int] = None,
                     reason: str = "close") -> Optional[Dict[str, Any]]:
    """会议结束时立即落一条权威 meeting_sli，不等 60 秒采样轮询。

    ``registry_record`` 可传会议实例 JSON（含 started_at/ended_at，毫秒或秒）。
    起止优先取 trace 的 meeting_start/meeting_end；没有权威结束时刻时相关字段
    保持 NULL，并在 summary_json 记录 sampled 证据，不伪造成当前/采样时间。
    """
    try:
        if not _DB_PATH:
            return None
        base: Dict[str, Any] = dict(meeting or {})
        record = registry_record if isinstance(registry_record, dict) else None
        mid = str(meeting_id or base.get("meeting_id")
                  or (record or {}).get("instance_id") or "").strip() or None
        rid = str(run_id or base.get("run_id") or "").strip() or None

        window = _trace_window(rid, mid)
        if not rid and window.get("run_id"):
            rid = str(window.get("run_id"))
        if not mid and window.get("meeting_id"):
            mid = str(window.get("meeting_id"))
        if not rid and brain is not None:
            rid = str(getattr(brain, "run_id", None) or "").strip() or None
        if not mid and brain is not None:
            mid = str(getattr(brain, "meeting_id", None) or "").strip() or None
        if not mid and record:
            mid = str(record.get("instance_id") or "").strip() or None

        with _STATE_LOCK:
            live = dict(_LAST_LIVE) if _LAST_LIVE else None
            sample = dict(_LAST_LIVE_SAMPLE) if _LAST_LIVE_SAMPLE else None
        live_match = False
        if live:
            live_run = str(live.get("run_id") or "")
            live_mid = str(live.get("meeting_id") or "")
            if ((rid and live_run == rid)
                    or (mid and live_mid == mid)
                    or (not rid and not mid)):
                live_match = True
        if live_match and live:
            merged = dict(live)
            merged.update(base)
            base = merged
            if rid:
                base["run_id"] = rid
            if mid:
                base["meeting_id"] = mid
            if rid is None:
                rid = str(live.get("run_id") or "").strip() or None
            if data is None and sample:
                sample_run = str((sample.get("meeting") or {}).get("run_id") or "")
                if sample_run in ("", str(live.get("run_id") or "")):
                    data = sample

        if brain is not None:
            if base.get("error") is None and getattr(brain, "error", None) is not None:
                base["error"] = getattr(brain, "error", None)
            if base.get("started_at") is None and getattr(brain, "started_at", None):
                base["started_at"] = getattr(brain, "started_at", None)
            if base.get("closed_at") is None and getattr(brain, "closed_at", None):
                base["closed_at"] = getattr(brain, "closed_at", None)

        base["run_id"] = rid or base.get("run_id") or ""
        base["meeting_id"] = mid or base.get("meeting_id") or ""

        row = _finalize(
            base, data, in_progress=False,
            explicit_started=started_at, explicit_ended=ended_at,
            registry_record=record, brain=brain,
            transcript_count=transcript_count, error=error,
            frame_gap_p99_ms=frame_gap_p99_ms,
            reconnect_count=reconnect_count, reason=reason,
        )
        if row is not None:
            with _STATE_LOCK:
                if _LAST_LIVE:
                    live_run = str(_LAST_LIVE.get("run_id") or "")
                    live_mid = str(_LAST_LIVE.get("meeting_id") or "")
                    if live_run == str(row.get("run_id") or "") or (
                            live_mid and live_mid == str(row.get("meeting_id") or "")):
                        _LAST_LIVE.clear()
                        _LAST_LIVE_SAMPLE.clear()
        return row
    except Exception:
        logger.exception("[METRICS] finalize meeting failed:")
        return None


def finalize_from_record(record: Optional[Dict[str, Any]], *, brain: Any = None,
                         **kwargs) -> Optional[Dict[str, Any]]:
    """路由/注册表收盘后直接调用：record 即 meeting_host/meetings/<id>.json。"""
    if not isinstance(record, dict):
        return None
    if record.get("state") not in (None, "closed", "failed", "cancelled"):
        return None
    kwargs.setdefault("meeting_id", record.get("instance_id"))
    kwargs.setdefault("meeting", {"meeting_id": record.get("instance_id")})
    return finalize_meeting(registry_record=record, brain=brain, **kwargs)


# 兼容旧调用命名（issue #870 候选线索里的收尾入口）。
record_meeting_end = finalize_meeting
notify_meeting_closed = finalize_from_record


def _finalize(meeting: Dict[str, Any], data: Optional[Dict[str, Any]],
              in_progress: bool = False, *,
              explicit_started: Optional[float] = None,
              explicit_ended: Optional[float] = None,
              registry_record: Optional[Dict[str, Any]] = None,
              brain: Any = None,
              transcript_count: Optional[int] = None,
              error: Optional[Any] = None,
              frame_gap_p99_ms: Optional[float] = None,
              reconnect_count: Optional[int] = None,
              reason: Optional[str] = None) -> Optional[Dict[str, Any]]:
    meeting = meeting or {}
    mid = str(meeting.get("meeting_id") or
              ((registry_record or {}).get("instance_id") if isinstance(registry_record, dict)
               else "") or "").strip()
    initial_run_id = str(meeting.get("run_id") or "").strip()
    window = _trace_window(initial_run_id or None, mid or None)
    trace_run = str(window.get("run_id") or "").strip()

    timing = _resolve_timing(
        meeting, explicit_started=explicit_started, explicit_ended=explicit_ended,
        registry_record=registry_record, brain=brain, trace_window=window,
    )
    run_id = initial_run_id or trace_run
    if not run_id and mid and timing.get("started_at") is not None:
        run_id = f"{mid}:{int(timing['started_at'])}"
    if not run_id:
        return None
    if not mid:
        mid = str(window.get("meeting_id") or "") or run_id.rsplit(":", 1)[0]

    with _STATE_LOCK:
        done = _FINALIZED.get(run_id)
    if done is not None:
        if in_progress:
            return None
        if done.get("authoritative"):
            return None  # 已按权威时刻落库，重复/迟到的 close 不改写
        if not timing.get("authoritative"):
            return None
        # 之前只有 sampled/unknown，现在拿到权威端点：允许一次升级写入。

    trace_summary: Dict[str, Any] = {}
    try:
        from utils import trace
        trace_summary = trace.summary(run_id) or {}
    except Exception:
        trace_summary = {}
    if not isinstance(trace_summary, dict):
        trace_summary = {}

    webrtc = (data or {}).get("webrtc") or {}
    client = webrtc.get("client") or {}
    peer = (webrtc.get("peers") or [{}])[0] or {}
    pv = peer.get("video") or {}
    now = time.time()

    if in_progress:
        started = timing.get("started_at")
        if started is None:
            started = _as_epoch(meeting.get("started_at"))
        ended_at = None
        duration = _as_duration(meeting.get("duration_sec"))
        source = "in_progress"
        authoritative = False
    else:
        started = timing.get("started_at")
        ended_at = timing.get("ended_at")
        duration = timing.get("duration_sec")
        source = timing.get("source") or "unknown"
        authoritative = bool(timing.get("authoritative"))

    gap = frame_gap_p99_ms
    if gap is None:
        gap = pv.get("gap_p99_ms")
    if gap is None:
        gap = client.get("gap_p99_ms")
    reconnect = reconnect_count
    if reconnect is None:
        reconnect = client.get("reconnect_count")

    transcripts = transcript_count
    if transcripts is None:
        transcript = meeting.get("transcript")
        if isinstance(transcript, dict):
            transcripts = transcript.get("count")
        elif isinstance(transcript, list):
            transcripts = len(transcript)
    if transcripts is None and brain is not None:
        transcript = getattr(brain, "transcript", None)
        if transcript is not None:
            try:
                transcripts = len(transcript)
            except TypeError:
                transcripts = None

    if error is not None:
        has_error = bool(error)
    else:
        has_error = bool(meeting.get("error"))
        if not has_error and brain is not None:
            has_error = bool(getattr(brain, "error", None))
    error_count = 1 if has_error else 0

    summary = dict(trace_summary)
    sampled_evidence = {
        "duration_sec": _as_duration(meeting.get("duration_sec")),
        "ended_at": None if in_progress else now,
        "started_at": _as_epoch(meeting.get("started_at")),
        "reason": reason,
    }
    summary.update({
        "run_id": run_id,
        "meeting_id": mid,
        "started_at": started,
        "ended_at": ended_at,
        "duration_sec": duration,
        "timing_source": source,
        "authoritative": authoritative,
        "timing": {
            "source": source,
            "authoritative": authoritative,
            "started_at": started,
            "ended_at": ended_at,
            "duration_sec": duration,
            "raw_ended_at": timing.get("raw_ended_at"),
            "invalid_end": timing.get("invalid_end"),
            "sampled": sampled_evidence,
        },
        "sampled": sampled_evidence,
    })

    data_row = {
        "run_id": run_id,
        "meeting_id": mid,
        "started_at": started,
        "ended_at": ended_at,
        "duration_sec": duration,
        "opening_first_audio_ms": trace_summary.get("opening_first_audio_ms"),
        "turn_p50_ms": trace_summary.get("turn_p50_ms"),
        "turn_p90_ms": trace_summary.get("turn_p90_ms"),
        "tts_first_p50_ms": trace_summary.get("tts_first_p50_ms"),
        "render_first_p50_ms": trace_summary.get("render_first_p50_ms"),
        "frame_gap_p99_ms": gap,
        "reconnect_count": reconnect,
        "transcript_count": transcripts,
        "error_count": error_count,
        "summary_json": json.dumps(summary, ensure_ascii=False, default=str)[:20000],
        "updated_at": now,
    }

    with _FINALIZE_LOCK:
        # 进锁后复核：并发/重复 end 只有一个能落库，迟到者不覆盖。
        with _STATE_LOCK:
            done = _FINALIZED.get(run_id)
        if done is not None:
            if in_progress or done.get("authoritative") or not authoritative:
                return None
        if not _DB_PATH:
            return None
        with _LOCK:
            conn = _connect()
            try:
                existing = conn.execute(
                    "SELECT meeting_id,started_at,frame_gap_p99_ms,reconnect_count,"
                    "transcript_count,error_count FROM meeting_sli WHERE run_id=?",
                    (run_id,),
                ).fetchone()
                if existing is not None:
                    ex = dict(existing)
                    if not data_row["meeting_id"]:
                        data_row["meeting_id"] = ex.get("meeting_id") or ""
                    if data_row["started_at"] is None:
                        data_row["started_at"] = ex.get("started_at")
                    if data_row["frame_gap_p99_ms"] is None:
                        data_row["frame_gap_p99_ms"] = ex.get("frame_gap_p99_ms")
                    if data_row["reconnect_count"] is None:
                        data_row["reconnect_count"] = ex.get("reconnect_count")
                    if data_row["transcript_count"] is None:
                        data_row["transcript_count"] = ex.get("transcript_count")
                    elif ex.get("transcript_count") is not None:
                        try:
                            data_row["transcript_count"] = max(
                                int(data_row["transcript_count"]),
                                int(ex["transcript_count"]))
                        except (TypeError, ValueError):
                            pass
                    try:
                        data_row["error_count"] = max(
                            int(data_row["error_count"] or 0),
                            int(ex.get("error_count") or 0))
                    except (TypeError, ValueError):
                        pass
                if data_row["reconnect_count"] is None:
                    data_row["reconnect_count"] = 0
                if data_row["transcript_count"] is None:
                    data_row["transcript_count"] = 0
                conn.execute(
                    "INSERT OR REPLACE INTO meeting_sli "
                    "(run_id,meeting_id,started_at,ended_at,duration_sec,"
                    "opening_first_audio_ms,turn_p50_ms,turn_p90_ms,tts_first_p50_ms,"
                    "render_first_p50_ms,frame_gap_p99_ms,reconnect_count,"
                    "transcript_count,error_count,summary_json,updated_at) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        data_row["run_id"], data_row["meeting_id"],
                        data_row["started_at"], data_row["ended_at"],
                        data_row["duration_sec"], data_row["opening_first_audio_ms"],
                        data_row["turn_p50_ms"], data_row["turn_p90_ms"],
                        data_row["tts_first_p50_ms"], data_row["render_first_p50_ms"],
                        data_row["frame_gap_p99_ms"], data_row["reconnect_count"],
                        data_row["transcript_count"], data_row["error_count"],
                        data_row["summary_json"], data_row["updated_at"],
                    ),
                )
                conn.execute(
                    "DELETE FROM meeting_sli WHERE run_id IN ("
                    "SELECT run_id FROM meeting_sli ORDER BY updated_at DESC LIMIT -1 OFFSET ?)",
                    (_MEETING_KEEP_ROWS,),
                )
                conn.commit()
            finally:
                conn.close()
        if not in_progress:
            with _STATE_LOCK:
                _PRE_INIT_RUNS.discard(run_id)
                _FINALIZED[run_id] = {
                    "authoritative": bool(authoritative),
                    "ended_at": ended_at,
                    "duration_sec": duration,
                    "source": source,
                }
                while len(_FINALIZED) > _MAX_FINALIZED:
                    _FINALIZED.popitem(last=False)
    return data_row


def history(minutes: int = 120, max_points: int = 240) -> Dict[str, Any]:
    """返回趋势采样点和最近会议 SLI；数据库未初始化时返回空。"""
    if not _DB_PATH:
        return {"samples": [], "meetings": [], "available": False,
                "rtc_close_noise": rtc_close_noise()}
    minutes = max(5, min(int(minutes or 120), 24 * 60))
    max_points = max(20, min(int(max_points or 240), 1000))
    cutoff = time.time() - minutes * 60
    with _LOCK:
        conn = _connect()
        try:
            rows = conn.execute(
                "SELECT * FROM samples WHERE ts >= ? ORDER BY ts ASC", (cutoff,)
            ).fetchall()
            step = max(1, (len(rows) + max_points - 1) // max_points)
            sampled = rows[::step]
            if rows and sampled and sampled[-1] is not rows[-1]:
                sampled.append(rows[-1])
            samples = [dict(row) for row in sampled]
            meetings = [dict(row) for row in conn.execute(
                "SELECT run_id,meeting_id,started_at,ended_at,duration_sec,"
                "opening_first_audio_ms,turn_p50_ms,turn_p90_ms,tts_first_p50_ms,"
                "render_first_p50_ms,frame_gap_p99_ms,reconnect_count,"
                "transcript_count,error_count,updated_at "
                "FROM meeting_sli ORDER BY updated_at DESC LIMIT 20"
            ).fetchall()]
            return {"samples": samples, "meetings": meetings, "available": True,
                    "rtc_close_noise": rtc_close_noise()}
        finally:
            conn.close()
