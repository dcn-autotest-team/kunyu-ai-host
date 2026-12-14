"""节目级设置（下一次打开/重连画面生效）。

音色是 ``/offer`` 的会话参数，不属于演出控制面（ShowState），所以单独存一份：
舞台页不再把选择藏在「高级设置」里，形象/音色统一由编导台写入这里，
``build_avatar_session`` 在请求没带 ``refaudio`` 时读取。

文件默认 ``meeting_host/show/programme.json``，``KUNYU_PROGRAMME_PATH`` 覆盖；
写盘用同目录临时文件 + fsync + os.replace，避免半截 JSON。
读盘按 mtime/size 缓存，``/offer`` 每次建会话不会反复解析。
"""
from __future__ import annotations

import json
import os
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Dict

from utils.logger import logger

DEFAULT_PATH = "meeting_host/show/programme.json"
MAX_VOICE_LEN = 200
MAX_ACTOR_LEN = 32

_lock = threading.Lock()
_cache: Dict[str, Any] = {"key": None, "data": None}


def _path() -> Path:
    return Path(os.environ.get("KUNYU_PROGRAMME_PATH") or DEFAULT_PATH)


def _defaults() -> Dict[str, Any]:
    return {"version": 1, "voice": "", "updated_at": 0, "updated_by": ""}


def _clean(raw: Any) -> Dict[str, Any]:
    data = _defaults()
    if not isinstance(raw, dict):
        return data
    data["voice"] = str(raw.get("voice") or "").strip()[:MAX_VOICE_LEN]
    try:
        data["updated_at"] = max(0, int(raw.get("updated_at") or 0))
    except (TypeError, ValueError):
        data["updated_at"] = 0
    data["updated_by"] = str(raw.get("updated_by") or "").strip()[:MAX_ACTOR_LEN]
    return data


def load() -> Dict[str, Any]:
    """读取当前节目设置；文件缺失/损坏时返回默认值，不抛异常。"""
    path = _path()
    try:
        stat = path.stat()
        key = (str(path), stat.st_mtime_ns, stat.st_size)
    except OSError:
        return _defaults()
    with _lock:
        if _cache["key"] == key and _cache["data"] is not None:
            return dict(_cache["data"])
    try:
        with path.open("r", encoding="utf-8") as handle:
            raw = json.load(handle)
    except Exception as exc:  # noqa: BLE001 - 损坏设置不能阻塞建会话
        logger.warning("[PROGRAMME] read failed (%s): %s", path, exc)
        return _defaults()
    data = _clean(raw)
    with _lock:
        _cache["key"] = key
        _cache["data"] = data
    return dict(data)


def save(voice: str, actor: str = "") -> Dict[str, Any]:
    """写入节目音色（空字符串表示回到 config.yaml 的 REF_FILE）。"""
    data = _defaults()
    data["voice"] = str(voice or "").strip()[:MAX_VOICE_LEN]
    data["updated_at"] = int(time.time())
    data["updated_by"] = str(actor or "").strip()[:MAX_ACTOR_LEN]

    # 恢复默认只移除覆盖项，不把空音色或当下的 REF_FILE 固化到文件。
    # _clean 会为新旧文件补齐相同的 API 返回结构。
    stored = dict(data)
    if not data["voice"]:
        del stored["voice"]

    path = _path()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(stored, handle, ensure_ascii=False, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    finally:
        if os.path.exists(tmp_name):
            try:
                os.unlink(tmp_name)
            except OSError:
                pass

    with _lock:
        _cache["key"] = None
        _cache["data"] = None
    logger.info("[PROGRAMME] voice=%s by=%s",
                data["voice"] or "(default)", data["updated_by"] or "-")
    return dict(data)


def programme_voice() -> str:
    """``/offer`` 缺省音色。"""
    return str(load().get("voice") or "")
