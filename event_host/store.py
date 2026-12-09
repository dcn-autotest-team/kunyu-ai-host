"""事件包文件存储。

- 目录：环境变量 EVENT_PACK_DIR，默认 <仓库>/meeting_host/events
  （meeting_host 在 150 同步时被排除，适合现场长期编辑）。
- 文件名固定 <id>.json；写入前校验，临时文件 + os.replace 原子落盘。
- 首次 list 且目录为空时，尝试复制 event_host/packs/sample_conference.json；
  该样例不存在或不可用时落一个内联的最小默认包。
"""
from __future__ import annotations

import copy
import json
import os
import tempfile
import threading
from datetime import datetime
from pathlib import Path

from event_host.schema import (
    SCHEMA_ID,
    PackValidationError,
    validate_name,
    validate_pack,
)
from utils.logger import logger

# 样例包路径（另一个 Agent 会补全真正的样例；不存在时用内联默认包兜底）
SAMPLE_PACK_PATH = Path(__file__).resolve().parent / "packs" / "sample_conference.json"

DEFAULT_PACK_ID = "sample-conference"

_WRITE_LOCK = threading.Lock()


class PackNotFound(ValueError):
    """事件包不存在。"""


class PackConflict(ValueError):
    """事件包已存在（duplicate 目标重名）。"""


def pack_dir():
    """当前事件包目录（每次读取环境变量，便于测试/运维切换）。"""
    env = os.getenv("EVENT_PACK_DIR", "").strip()
    if env:
        return Path(env).expanduser()
    return Path(__file__).resolve().parents[1] / "meeting_host" / "events"


def _ensure_dir():
    directory = pack_dir()
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def pack_path(name):
    """把事件包 id 映射为安全文件路径；路径穿越直接拒绝。"""
    validate_name(name)
    directory = _ensure_dir()
    path = directory / f"{name}.json"
    # 双保险：即使目录被软链或 id 校验被绕过，也不允许落到目录外
    if path.resolve().parent != directory.resolve():
        raise PackValidationError("invalid pack path")
    return path


def default_pack():
    """内联的最小默认事件包（样例文件缺失时使用）。"""
    return {
        "schema": SCHEMA_ID,
        "id": DEFAULT_PACK_ID,
        "title": "示例大会",
        "subtitle": "AI 联合主持 · 大会议程",
        "date": "2026-12-05",
        "venue": "北京·国家会议中心",
        "meeting_id": DEFAULT_PACK_ID,
        "start_at_index": 0,
        "stage": {
            "show_event_title": True,
            "show_next": True,
            "show_countdown": True,
            "show_speaker": True,
            "captions": "host_only",
        },
        "operator": {
            "wake_word_required": True,
            "allow_voice_advance": False,
            "confirm_close": True,
            "allow_voice_close": True,
        },
        "qa": {"mode": "strict", "faq": [], "sensitive_topics": []},
        "agenda": [
            {
                "id": "01",
                "title": "开场与大会致辞",
                "minutes": 10,
                "start_at": "09:00",
                "type": "speech",
                "speaker": "张伟",
                "speaker_title": "神州鲲泰 总经理",
                "status": "pending",
                "script": "各位来宾，上午好，欢迎参加本次大会。",
            },
            {
                "id": "02",
                "title": "主题分享",
                "minutes": 30,
                "start_at": "09:10",
                "type": "speech",
                "speaker": "李娜",
                "speaker_title": "产品负责人",
                "status": "pending",
                "script": "接下来进入主题分享环节。",
            },
        ],
    }


def _read_json(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise PackNotFound(f"event pack not found: {path.stem}")
    except (OSError, UnicodeDecodeError) as exc:
        raise PackValidationError(f"读取事件包失败：{exc}") from exc
    except json.JSONDecodeError as exc:
        raise PackValidationError(f"事件包不是合法 JSON：{exc}") from exc
    if not isinstance(data, dict):
        raise PackValidationError("event pack 必须是 JSON 对象")
    return data


def load_pack(name):
    """读取并校验事件包；文件名必须与 pack.id 一致。"""
    path = pack_path(name)
    if not path.is_file():
        raise PackNotFound(f"event pack not found: {name}")
    pack = validate_pack(_read_json(path))
    if pack["id"] != name:
        raise PackValidationError(
            f"pack.id={pack['id']} 与文件名 {name}.json 不一致"
        )
    return pack


def _json_text(pack):
    # 保留字段顺序；中文不转义，方便人在 150 上直接编辑
    return json.dumps(pack, ensure_ascii=False, indent=2, sort_keys=False) + "\n"


def save_pack(pack, overwrite=True):
    """校验并原子写入 <pack.id>.json，返回列表用的元信息。"""
    normalized = validate_pack(pack)
    name = normalized["id"]
    path = pack_path(name)
    payload = _json_text(normalized)

    with _WRITE_LOCK:
        if not overwrite and path.exists():
            raise PackConflict(f"event pack already exists: {name}")
        tmp_path = None
        try:
            fd, tmp_name = tempfile.mkstemp(
                prefix=f".{name}.", suffix=".tmp", dir=str(path.parent)
            )
            tmp_path = Path(tmp_name)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            try:
                os.chmod(tmp_path, 0o644)
            except OSError:
                pass
            os.replace(tmp_path, path)
            tmp_path = None
        finally:
            if tmp_path is not None:
                try:
                    tmp_path.unlink()
                except OSError:
                    pass

    return _meta(name, normalized, path)


def _meta(name, pack, path):
    stat = path.stat()
    updated_at = datetime.fromtimestamp(stat.st_mtime).isoformat(timespec="seconds")
    date = pack.get("date")
    return {
        "id": name,
        "title": str(pack.get("title") or ""),
        "date": date if isinstance(date, str) else "",
        "updated_at": updated_at,
        "size": stat.st_size,
    }


def _seed(directory):
    """空目录首次 list：复制样例包，样例不可用则写内联默认包。"""
    sample = Path(SAMPLE_PACK_PATH)
    if sample.is_file():
        try:
            data = _read_json(sample)
            validate_pack(data)
            return save_pack(data)
        except Exception as exc:
            logger.warning("[EVENT] sample pack unusable (%s), fallback to default", exc)
    return save_pack(default_pack())


def list_packs(*, seed=True):
    """列出事件包；只读调用可禁止在空目录创建样例。"""
    directory = _ensure_dir() if seed else pack_dir()
    if seed and not any(directory.glob("*.json")):
        _seed(directory)

    items = []
    for path in sorted(directory.glob("*.json")):
        try:
            pack = validate_pack(_read_json(path))
        except Exception as exc:
            logger.warning("[EVENT] skip unreadable pack %s: %s", path.name, exc)
            continue
        if pack["id"] != path.stem:
            logger.warning(
                "[EVENT] skip pack with mismatched id: %s (id=%s)",
                path.name, pack["id"],
            )
            continue
        # updated_at 只到秒；同秒内用文件 mtime 的浮点值决定先后
        meta = _meta(pack["id"], pack, path)
        items.append((path.stat().st_mtime, pack["id"], meta))

    items.sort(key=lambda row: (row[0], row[1]), reverse=True)
    return [row[2] for row in items]


def duplicate_pack(source, target):
    """复制事件包为新的 id；目标已存在时报冲突，不覆盖。"""
    validate_name(source)
    validate_name(target)
    pack = copy.deepcopy(load_pack(source))
    pack["id"] = target
    return save_pack(pack, overwrite=False)


def delete_pack(name):
    """删除事件包；不存在返回 False。"""
    path = pack_path(name)
    with _WRITE_LOCK:
        if not path.is_file():
            return False
        path.unlink()
    return True
