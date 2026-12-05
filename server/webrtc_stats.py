"""浏览器侧 WebRTC 链路统计的短期缓存。

host.html 每 5 秒 POST 一次 getStats() 摘要；后台监控页读取最近一份。
只保留最近 5 分钟内的少量会话数据，页面关掉后自然过期。
"""
from __future__ import annotations

import threading
import time
from typing import Any, Dict, Optional

_STORE: Dict[str, Dict[str, Any]] = {}
_LOCK = threading.Lock()
_MAX_AGE = 300.0


def _number(value: Any) -> Optional[float]:
    if isinstance(value, bool):
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    if num != num or num in (float("inf"), float("-inf")):
        return None
    return num


def _media(raw: Any) -> Dict[str, Any]:
    if not isinstance(raw, dict):
        return {}
    out: Dict[str, Any] = {}
    for src, dst in (
        ("bytes_received", "bytes_received"),
        ("packets_received", "packets_received"),
        ("packets_lost", "packets_lost"),
        ("jitter_ms", "jitter_ms"),
        ("fps", "fps"),
        ("width", "width"),
        ("height", "height"),
        ("frames_decoded", "frames_decoded"),
    ):
        num = _number(raw.get(src))
        if num is not None:
            out[dst] = num
    return out


def _rate(prev: Optional[Dict[str, Any]], prev_at: Optional[float],
          prev_media: Dict[str, Any], cur_media: Dict[str, Any],
          key: str, scale: float, now: float) -> Optional[float]:
    if not prev or not prev_at or now <= prev_at:
        return None
    if key not in prev_media or key not in cur_media:
        return None
    delta = cur_media[key] - prev_media[key]
    if delta < 0:
        return None
    return round(delta * scale / (now - prev_at), 1)


def record(sessionid: str, payload: Dict[str, Any]) -> None:
    if not sessionid or not isinstance(payload, dict):
        return
    now = time.time()
    video = _media(payload.get("video"))
    audio = _media(payload.get("audio"))
    prev = _STORE.get(sessionid) or {}
    prev_at = prev.get("received_at")
    prev_video = prev.get("video") or {}
    prev_audio = prev.get("audio") or {}
    data: Dict[str, Any] = {
        "received_at": now,
        "connection_state": str(payload.get("connection_state") or "")[:32],
        "video": video,
        "audio": audio,
        "video_kbps": _rate(prev, prev_at, prev_video, video,
                            "bytes_received", 8 / 1000, now),
        "audio_kbps": _rate(prev, prev_at, prev_audio, audio,
                            "bytes_received", 8 / 1000, now),
    }
    if not video.get("fps") and video.get("frames_decoded") is not None:
        data["video"]["fps"] = _rate(prev, prev_at, prev_video, video,
                                     "frames_decoded", 1.0, now)
    rtt = _number(payload.get("rtt_ms"))
    data["rtt_ms"] = round(rtt, 1) if rtt is not None else None
    reconnects = _number(payload.get("reconnect_count"))
    data["reconnect_count"] = int(reconnects) if reconnects is not None else 0
    with _LOCK:
        _STORE[sessionid] = data
        cutoff = now - _MAX_AGE
        for sid in [s for s, item in _STORE.items()
                    if (item.get("received_at") or 0) < cutoff]:
            _STORE.pop(sid, None)


def snapshot(sessionid: str) -> Optional[Dict[str, Any]]:
    if not sessionid:
        return None
    with _LOCK:
        now = time.time()
        cutoff = now - _MAX_AGE
        for sid, entry in list(_STORE.items()):
            if (entry.get("received_at") or 0) < cutoff:
                _STORE.pop(sid, None)
        item = _STORE.get(sessionid)
        if item is None:
            return None
        data = {
            "received_at": item.get("received_at"),
            "age_sec": round(now - (item.get("received_at") or now), 1),
            "connection_state": item.get("connection_state"),
            "video": dict(item.get("video") or {}),
            "audio": dict(item.get("audio") or {}),
            "video_kbps": item.get("video_kbps"),
            "audio_kbps": item.get("audio_kbps"),
            "rtt_ms": item.get("rtt_ms"),
            "reconnect_count": item.get("reconnect_count") or 0,
        }
    return data
