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
_write_lock = threading.Lock()
_cache: Dict[str, Any] = {"key": None, "data": None}
# #250：毫秒时间戳从 1973 年起就远大于此；更小的旧值按「秒」归一化。
_LEGACY_SECONDS_MAX = 10 ** 11


def _path() -> Path:
    return Path(os.environ.get("KUNYU_PROGRAMME_PATH") or DEFAULT_PATH)


def _defaults() -> Dict[str, Any]:
    # 未写过的节目设置从 0 起；每次成功 save 自增，对外返回真实版本（#250）。
    return {"version": 0, "voice": "", "updated_at": 0, "updated_by": ""}


def _clean(raw: Any) -> Dict[str, Any]:
    data = _defaults()
    if not isinstance(raw, dict):
        return data
    data["voice"] = str(raw.get("voice") or "").strip()[:MAX_VOICE_LEN]
    try:
        data["version"] = max(0, int(raw.get("version") or 0))
    except (TypeError, ValueError):
        data["version"] = 0
    try:
        updated_at = max(0, int(raw.get("updated_at") or 0))
    except (TypeError, ValueError):
        updated_at = 0
    if 0 < updated_at < _LEGACY_SECONDS_MAX:
        updated_at *= 1000
    data["updated_at"] = updated_at
    data["updated_by"] = str(raw.get("updated_by") or "").strip()[:MAX_ACTOR_LEN]
    return data


def _read_file(path: Path) -> Dict[str, Any]:
    """直接读盘（不走 mtime 缓存）：save 的版本检查必须以落盘内容为准。"""
    try:
        with path.open("r", encoding="utf-8") as handle:
            raw = json.load(handle)
    except FileNotFoundError:
        return _defaults()
    except Exception as exc:  # noqa: BLE001 - 损坏设置不能阻塞建会话
        logger.warning("[PROGRAMME] read failed (%s): %s", path, exc)
        return _defaults()
    return _clean(raw)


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
    data = _read_file(path)
    with _lock:
        _cache["key"] = key
        _cache["data"] = data
    return dict(data)


class ProgrammeConflict(RuntimeError):
    """expected_version 与落盘版本不一致：路由回 409，调用方刷新后再重试。"""

    def __init__(self, current: Dict[str, Any]):
        super().__init__("programme settings changed by another writer")
        self.current = current


def save(voice: str, actor: str = "", expected_version: int | None = None) -> Dict[str, Any]:
    """写入节目音色（空字符串表示回到 config.yaml 的 REF_FILE）。

    version 每次成功写入 +1；expected_version 非 None 时做乐观并发检查，
    不一致抛 ProgrammeConflict，绝不静默覆盖别人刚写的设置（#250）。
    """
    actor = str(actor or "").strip()[:MAX_ACTOR_LEN]
    if not actor:
        # 节目音色是“无主变更”的高发点：控制面必须给出真实操作者
        # （请求体、X-Show-Actor 或来源地址），不再静默落空串。
        raise ValueError("actor is required")
    with _write_lock:
        path = _path()
        current = _read_file(path)
        if expected_version is not None and current["version"] != expected_version:
            raise ProgrammeConflict(dict(current))
        data = dict(current)
        data["version"] = int(current["version"]) + 1
        data["voice"] = str(voice or "").strip()[:MAX_VOICE_LEN]
        data["updated_at"] = int(time.time() * 1000)
        data["updated_by"] = actor

        # 恢复默认只移除覆盖项，不把空音色或当下的 REF_FILE 固化到文件。
        # _clean 会为新旧文件补齐相同的 API 返回结构。
        stored = dict(data)
        if not data["voice"]:
            del stored["voice"]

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
    logger.info("[PROGRAMME] v%d voice=%s by=%s",
                data["version"], data["voice"] or "(default)", data["updated_by"] or "-")
    return dict(data)


def programme_voice() -> str:
    """``/offer`` 缺省音色。"""
    return str(load().get("voice") or "")
