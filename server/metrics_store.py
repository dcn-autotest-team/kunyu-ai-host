"""后台监控历史与时序存储。

- 每分钟落一条资源/会议快照，供趋势图使用；
- 会议结束时把 utils.trace 的 turn 延迟汇总成一条 meeting_sli；
- SQLite 标准库、短连接，失败不影响主服务。
"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from typing import Any, Dict, List, Optional

from utils.logger import logger

_DB_PATH: Optional[str] = None
_LOCK = threading.Lock()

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
    _DB_PATH = path
    logger.info("[METRICS] history db initialized: %s", path)


def _connect():
    if not _DB_PATH:
        raise RuntimeError("metrics db not initialized")
    conn = sqlite3.connect(_DB_PATH, timeout=5)
    conn.row_factory = sqlite3.Row
    return conn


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


def observe_meeting(data: Dict[str, Any]):
    """检测会议开始/结束；结束或滚动时写一条 meeting_sli。"""
    try:
        meeting = data.get("meeting") or {}
        run_id = str(meeting.get("run_id") or "")
        active = bool(meeting.get("active")) and bool(run_id)
        if active:
            live = _LAST_LIVE.get("run_id")
            if live and live != run_id:
                _finalize(_LAST_LIVE, data)
            _LAST_LIVE.clear()
            _LAST_LIVE.update(meeting)
            # 进行中的会也每分钟更新一行，后台能看到当前 p50/p90。
            _finalize(meeting, data, in_progress=True)
        elif _LAST_LIVE:
            _finalize(_LAST_LIVE, data)
            _LAST_LIVE.clear()
    except Exception:
        logger.exception("[METRICS] observe meeting failed:")


def _finalize(meeting: Dict[str, Any], data: Dict[str, Any],
              in_progress: bool = False):
    run_id = str(meeting.get("run_id") or "")
    if not run_id:
        return
    trace_summary = {}
    try:
        from utils import trace
        trace_summary = trace.summary(run_id)
    except Exception:
        trace_summary = {}
    webrtc = data.get("webrtc") or {}
    client = webrtc.get("client") or {}
    peer = (webrtc.get("peers") or [{}])[0] or {}
    pv = peer.get("video") or {}
    now = time.time()
    started = meeting.get("started_at")
    duration = meeting.get("duration_sec")
    data_row = {
        "run_id": run_id,
        "meeting_id": meeting.get("meeting_id") or "",
        "started_at": started,
        "ended_at": None if in_progress else now,
        "duration_sec": duration,
        "opening_first_audio_ms": trace_summary.get("opening_first_audio_ms"),
        "turn_p50_ms": trace_summary.get("turn_p50_ms"),
        "turn_p90_ms": trace_summary.get("turn_p90_ms"),
        "tts_first_p50_ms": trace_summary.get("tts_first_p50_ms"),
        "render_first_p50_ms": trace_summary.get("render_first_p50_ms"),
        "frame_gap_p99_ms": pv.get("gap_p99_ms") or client.get("gap_p99_ms"),
        "reconnect_count": client.get("reconnect_count") or 0,
        "transcript_count": (meeting.get("transcript") or {}).get("count"),
        "error_count": 1 if meeting.get("error") else 0,
        "summary_json": json.dumps(trace_summary, ensure_ascii=False, default=str)[:20000],
        "updated_at": now,
    }
    with _LOCK:
        conn = _connect()
        try:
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
