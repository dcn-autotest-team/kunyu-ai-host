"""演出控制面（Show Control Plane v1）的权威状态机。

单一真源：revision + program/preview + 租约 + 幂等命令 + 审计。

本模块刻意不依赖 aiohttp / 网络：舞台下发与 ack 由注入的 deliver 完成
（生产环境是 ``server/show_routes.py`` 的 StageBridge，单元测试可直接驱动
状态机）。所有控制面变更都在事件循环内同步提交，不会出现半更新状态。

持久化（2026-12-06 集成要求）：
- 默认 ``meeting_host/show/state.json``，环境变量 ``SHOW_STATE_PATH`` 覆盖；
  传 ``state_path=""`` 可关闭（供快速单元测试）。
- 每次成功改变控制面的命令后原子写入（同目录临时文件 + fsync + os.replace）；
  重启恢复 revision/program/prev 栈/preview/audio/captions 显示模式/display/avatar.desired；
  live 最近字幕（captions.recent）属于具体会议场次，不跨进程恢复。
- 租约**不**持久化：进程重启后必须重新 lease_acquire。
- 幂等结果目前只在内存中保留（最多 MAX_RESULTS 条）。重启后同一
  command_id 会被当作新命令执行一次，这是已知边界，不影响 revision/节目恢复。

审计：默认 ``meeting_host/show/audit.jsonl``，``SHOW_AUDIT_PATH`` 覆盖；
JSONL 追加，进程内另保留最近 MAX_AUDIT_MEM 条；启动时从文件尾部回填这
500 条，查询再按需从文件反向流式补齐更早记录（重启后审计不再归零）。
"""
from __future__ import annotations

import asyncio
import base64
import binascii
import copy
import hashlib
import json
import os
import re
import sys
import threading
import time
import uuid
from collections import OrderedDict, deque
from pathlib import Path
from typing import Any, Callable, Deque, Dict, List, Optional

from utils.logger import logger
from utils.presenter_identity import caption_speaker
from server import cue_voice
from server.render_health import normalize_render_health
from server.speech_health import normalize_speech_health

# ─── 常量 ────────────────────────────────────────────────────────────────
STAGE_STALE_SEC = 12.0
# 预检 avatar/frame 判据矛盾时的诊断日志节流（同一 ShowState 实例）。
PREFLIGHT_MISMATCH_LOG_SEC = 60.0
DEFAULT_LEASE_TTL_SEC = 15.0
MAX_LEASE_TTL_SEC = 300.0
MAX_PREV = 20
MAX_CAPTIONS = 80
MAX_RECENT_CAPTIONS = 40
# 跨场屏障后仍用于拒绝上一场迟到译文/重发的有限墓碑。
MAX_RETIRED_CAPTIONS = 160
MAX_RESULTS = 512
MAX_AUDIT_MEM = 500
MAX_FRAME_BYTES = 512 * 1024
MAX_TEXT = 6000
MAX_COMMAND_ID = 64
MAX_GRAPHIC_TEXT = 6000
MAX_GRAPHIC_CITATIONS = 6
MAX_GRAPHIC_PAGES = 50
# 资料分页参数在「送入预览」时冻结；舞台与编导台共用同一份，不随视口变化丢行。
GRAPHIC_DEFAULT_PAGE_ROWS = 3
GRAPHIC_MAX_PAGE_ROWS = 12
GRAPHIC_PAGE_BLOCKS = 4
GRAPHIC_PAGE_MAX_BLOCKS = 24
GRAPHIC_PAGE_MAX_ROWS = 80
GRAPHIC_PAGE_MAX_LIST_ITEMS = 80
GRAPHIC_LAYOUTS = frozenset({"side", "over_shoulder", "full"})
GRAPHIC_KINDS = frozenset({"table", "diagram", "code", "material", "deck"})

DEFAULT_STATE_PATH = "meeting_host/show/state.json"
HOST_VOICE_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{1,63}")
DEFAULT_AUDIT_PATH = "meeting_host/show/audit.jsonl"

SCENES = (
    "avatar_live",
    "holding",
    "emergency_line",
    "blackout",
    "qa_card",
    "lower_third",
)
DECK_SCENES = ("avatar_live", "lower_third")
SCENE_DATA_FIELDS: Dict[str, tuple] = {
    "avatar_live": (),
    "holding": ("title", "text", "cover_id"),
    "emergency_line": ("title", "text"),
    "blackout": ("note", "ftb"),
    "qa_card": ("question", "asker"),
    "lower_third": ("name", "title", "note"),
}
# program_set 直接切到这些场景不需要 confirm=true；带观众内容的卡片需要二次确认。
SAFE_PROGRAM_SCENES = frozenset({"avatar_live", "holding", "emergency_line", "blackout"})
# 只属于某一场会议、不能跨场留存的节目场景：名牌和现场问答卡。
MEETING_CONTENT_SCENES = frozenset({"lower_third", "qa_card"})
CAPTION_MODES = frozenset({"all", "host_only", "off"})


def _safety_program_state(scene: Any, data: Any = None) -> bool:
    """安全控制画面不能成为普通回切目标（带封面的 holding 是正常待机画面）。"""
    if scene in ("blackout", "emergency_line"):
        return True
    if scene == "holding":
        return not (isinstance(data, dict) and data.get("cover_id"))
    return False


def onair_output_signature(snapshot: Any) -> str:
    """Identity of what the stage was asked to put on air.

    Private preview/graphic-preview edits advance the global revision without
    changing this signature, so an in-flight output receipt for the same live
    cue remains confirmable (and rollback remains possible).
    """
    if not isinstance(snapshot, dict):
        return ""
    display = snapshot.get("display") if isinstance(snapshot.get("display"), dict) else {}
    try:
        return json.dumps([
            snapshot.get("program"),
            (snapshot.get("graphic") or {}).get("program")
            if isinstance(snapshot.get("graphic"), dict) else None,
            snapshot.get("audio"),
            {k: display.get(k) for k in ("presenter", "avatar_id", "voice", "voice_theme", "bigscreen")},
        ], sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    except (TypeError, ValueError):
        return ""


# 由舞台页执行、需要 command + ack 的本地动作。
STAGE_ACTIONS = frozenset({
    "avatar_start",
    "avatar_stop",
    "avatar_reconnect",
    "record_start",
    "record_stop",
    "captions_clear",
    "display_set",
    "audio_set",
})
# 服务端自己执行的动作（向舞台声明的会话发文本/打断/上传音频）。
EFFECT_ACTIONS = frozenset({"say_text", "interrupt"})
INTERNAL_ACTIONS = frozenset({"audio_upload", "rundown_take"})
LEASE_ACTIONS = frozenset({"lease_acquire", "lease_takeover", "lease_renew", "lease_release"})
PUBLIC_ACTIONS = LEASE_ACTIONS | frozenset({
    "preview_set",
    "take",
    "program_set",
    "rollback",
    "panic",
    "recover",
    "captions_set",
    "audio_set",
    "display_set",
    "presenter_set",
    "avatar_start",
    "avatar_stop",
    "avatar_reconnect",
    "record_start",
    "record_stop",
    "captions_clear",
    "graphic_preview",
    "graphic_take",
    "deck_back",
    "graphic_clear",
    "graphic_page",
    "say_text",
    "interrupt",
})
MUTATING_ACTIONS = PUBLIC_ACTIONS - LEASE_ACTIONS - EFFECT_ACTIONS
ALLOWED_ACTIONS = PUBLIC_ACTIONS | INTERNAL_ACTIONS
# 已提交但回执未返回的播控指令：允许同租约、同场次的直接后继急停覆盖。
PENDING_CUT_ACTIONS = frozenset({"take", "graphic_take", "graphic_clear", "avatar_start"})

_SESSION_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_RUNDOWN_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
_CUE_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,47}")
_RESERVED_RESULT_KEYS = {"revision", "state", "duplicate", "degraded", "ack"}


class ShowCommandError(Exception):
    """控制面业务错误：路由层翻译成 HTTP 状态 + code + 当前 state。"""

    def __init__(self, message: str, status: int = 400, code: str = "invalid",
                 data: Optional[Dict[str, Any]] = None):
        super().__init__(str(message))
        self.message = str(message)
        self.status = int(status)
        self.code = str(code)
        self.data = data


# ─── 小工具 ──────────────────────────────────────────────────────────────
def _rundown_binding(raw: Dict[str, Any]) -> Dict[str, str]:
    """仅标识画面对应的节目单环节；不授予控制权，也不触发播放。"""
    rundown = raw.get("rundown_id")
    cue = raw.get("cue_id")
    if (isinstance(rundown, str) and _RUNDOWN_ID_RE.fullmatch(rundown)
            and isinstance(cue, str) and _CUE_ID_RE.fullmatch(cue)):
        return {"rundown_id": rundown, "cue_id": cue}
    return {}


# ─── 屏幕资料分页（与 web/assets/js/stage-sidebar.js 的 paginateBlocks 对齐）──
_GRAPHIC_FENCE_RE = re.compile(r"^\s{0,3}(`{3,}|~{3,})")
_GRAPHIC_HEADING_RE = re.compile(r"^\s{0,3}(#{1,6})(?:\s+|$)")
_GRAPHIC_HR_RE = re.compile(r"^\s{0,3}([-*_])(?:\s*\1){2,}\s*$")
_GRAPHIC_LIST_RE = re.compile(r"^([ \t]*)([-*+]|\d+[.)])[ \t]+")
_GRAPHIC_QUOTE_RE = re.compile(r"^\s{0,3}>\s?")
_GRAPHIC_SEP_CELL_RE = re.compile(r"^:?-+:?$")
_GRAPHIC_BOX_RE = re.compile(r"[\u2500-\u257F\u2580-\u259F\u25A0-\u25FF\u2800-\u28FF]")
_GRAPHIC_ARROW_RE = re.compile(r"[→←↑↓↔↕▲▼◀▶]")
_GRAPHIC_ART_RE = re.compile(r"[+\-=|/\\<>^]")


def _graphic_viewport_page_rows(height: Any) -> int:
    """与 index.html / console.js 相同的行数阈值；未知视口按最保守的 3 行。"""
    h = _as_int(height)
    if not h or h <= 0:
        return GRAPHIC_DEFAULT_PAGE_ROWS
    if h >= 1000:
        return 6
    if h >= 850:
        return 5
    if h >= 780:
        return 4
    return 3


def _graphic_source_lines(text: str) -> List[str]:
    src = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    src = src.replace("\u200b", "")[:MAX_GRAPHIC_TEXT]
    lines = src.split("\n")
    fence: Optional[str] = None
    for index, line in enumerate(lines):
        trimmed = line.strip()
        marker = re.match(r"^(`{3,}|~{3,})", trimmed)
        if fence:
            if marker and marker.group(1)[0] == fence[0] and len(marker.group(1)) >= len(fence):
                fence = None
            continue
        if marker:
            fence = marker.group(1)
            continue
        out = line
        if out.count("｜") >= 2:
            out = out.replace("｜", "|")
        out = re.sub(r"^([ \t]*)[•·][ \t]+", r"\1- ", out)
        out = re.sub(r"^([ \t]*)(\d{1,3})、[ \t]*", r"\1\2. ", out)
        out = re.sub(r"^([ \t]{0,3}#{1,6})(?=[\u3400-\u4dbf\u4e00-\u9fff])", r"\1 ", out)
        lines[index] = out
    return lines


def _graphic_ascii_pipes(line: str) -> str:
    return line.replace("｜", "|")


def _graphic_pipe_count(line: str) -> int:
    return _graphic_ascii_pipes(line).count("|")


def _graphic_is_row(line: str) -> bool:
    text = _graphic_ascii_pipes(line).strip()
    if not text:
        return False
    if text.startswith("|") or text.endswith("|"):
        return True
    return "|" in text


def _graphic_split_row(line: str) -> List[str]:
    text = _graphic_ascii_pipes(line).strip()
    cells: List[str] = []
    buf = ""
    i = 0
    while i < len(text):
        ch = text[i]
        if ch == "\\" and i + 1 < len(text) and text[i + 1] == "|":
            buf += "|"
            i += 2
            continue
        if ch == "|":
            cells.append(buf)
            buf = ""
            i += 1
            continue
        buf += ch
        i += 1
    cells.append(buf)
    if text.startswith("|") and cells:
        cells.pop(0)
    if (cells and text.endswith("|") and len(text) > 1 and text[-2] != "\\"
            and not cells[-1].strip()):
        cells.pop()
    return [cell.strip() for cell in cells]


def _graphic_is_separator(line: str) -> bool:
    cells = [re.sub(r"\s+", "", cell) for cell in _graphic_split_row(line)]
    return bool(cells) and all(_GRAPHIC_SEP_CELL_RE.fullmatch(cell) for cell in cells)


def _graphic_is_diagram(line: str) -> bool:
    if not line or not line.strip():
        return False
    if _GRAPHIC_BOX_RE.search(line):
        return True
    if len(_GRAPHIC_ARROW_RE.findall(line)) >= 2:
        return True
    return len(_GRAPHIC_ART_RE.findall(line)) >= 6 and len(line.strip()) >= 8


def _graphic_is_column_line(line: str) -> bool:
    raw = line or ""
    if not raw.strip():
        return False
    if len(raw.split("\t")) >= 3:
        return True
    return len(re.findall(r"[^\s]\s{2,}[^\s]", raw)) >= 2


def _graphic_legacy_table_start(lines: List[str], index: int) -> bool:
    if index + 1 >= len(lines):
        return False
    return (_graphic_is_row(lines[index]) and _graphic_is_row(lines[index + 1])
            and _graphic_pipe_count(lines[index]) >= 2
            and _graphic_pipe_count(lines[index + 1]) >= 2)


def _graphic_paragraph_blocks(lines: List[str]) -> List[Dict[str, Any]]:
    has_legacy = any(
        _graphic_legacy_table_start(lines, idx) or _graphic_is_diagram(line)
        or (_graphic_is_column_line(line) and idx + 1 < len(lines)
            and _graphic_is_column_line(lines[idx + 1]))
        for idx, line in enumerate(lines)
    )
    if not has_legacy:
        return [{"type": "p"}]
    blocks: List[Dict[str, Any]] = []
    prose: List[str] = []

    def flush_prose() -> None:
        if any(part.strip() for part in prose):
            blocks.append({"type": "p"})
        prose.clear()

    i = 0
    while i < len(lines):
        line = lines[i]
        if not line.strip():
            flush_prose()
            i += 1
            continue
        if _graphic_legacy_table_start(lines, i):
            flush_prose()
            table_lines: List[str] = []
            while (i < len(lines) and _graphic_is_row(lines[i])
                   and _graphic_pipe_count(lines[i]) >= 2):
                table_lines.append(lines[i])
                i += 1
            if len(table_lines) >= 2:
                sep_index = next((idx for idx, item in enumerate(table_lines)
                                  if _graphic_is_separator(item)), -1)
                data_rows = [item for idx, item in enumerate(table_lines) if idx != sep_index]
                rows = max(0, len(data_rows) - 1)  # first row is the header
                blocks.append({"type": "table", "rows": min(rows, GRAPHIC_PAGE_MAX_ROWS)})
            continue
        if _graphic_is_diagram(line):
            flush_prose()
            while i < len(lines) and _graphic_is_diagram(lines[i]):
                i += 1
            blocks.append({"type": "pre"})
            continue
        if (i + 1 < len(lines) and _graphic_is_column_line(line)
                and _graphic_is_column_line(lines[i + 1])):
            flush_prose()
            while i < len(lines) and _graphic_is_column_line(lines[i]):
                i += 1
            blocks.append({"type": "pre"})
            continue
        prose.append(line)
        i += 1
    flush_prose()
    return blocks


def _graphic_blocks(lines: List[str]) -> List[Dict[str, Any]]:
    blocks: List[Dict[str, Any]] = []
    i = 0
    while i < len(lines) and len(blocks) < GRAPHIC_PAGE_MAX_BLOCKS:
        line = lines[i]
        if not line.strip():
            i += 1
            continue
        fence = _GRAPHIC_FENCE_RE.match(line)
        if fence:
            marker = fence.group(1)
            i += 1
            while i < len(lines):
                close = _GRAPHIC_FENCE_RE.match(lines[i])
                if (close and close.group(1)[0] == marker[0]
                        and len(close.group(1)) >= len(marker)):
                    i += 1
                    break
                i += 1
            blocks.append({"type": "pre"})
            continue
        if _GRAPHIC_HEADING_RE.match(line):
            blocks.append({"type": "h"})
            i += 1
            continue
        if _GRAPHIC_HR_RE.match(line):
            blocks.append({"type": "hr"})
            i += 1
            continue
        if (_graphic_is_row(line) and i + 1 < len(lines)
                and _graphic_is_separator(lines[i + 1])
                and _graphic_pipe_count(line) > 0):
            i += 2
            rows = 0
            while (i < len(lines) and lines[i].strip()
                   and _graphic_is_row(lines[i]) and _graphic_pipe_count(lines[i]) > 0):
                rows += 1
                i += 1
            blocks.append({"type": "table", "rows": min(rows, GRAPHIC_PAGE_MAX_ROWS)})
            continue
        if _GRAPHIC_LIST_RE.match(line):
            items = 0
            while i < len(lines):
                current = lines[i]
                if not current.strip():
                    look = i + 1
                    while look < len(lines) and not lines[look].strip():
                        look += 1
                    if look < len(lines) and (
                            _GRAPHIC_LIST_RE.match(lines[look])
                            or lines[look].startswith(("  ", "\t"))):
                        i = look
                        continue
                    break
                if _GRAPHIC_LIST_RE.match(current):
                    items += 1
                    i += 1
                    continue
                if current.startswith(("  ", "\t")):
                    i += 1
                    continue
                break
            blocks.append({"type": "list", "items": min(items, GRAPHIC_PAGE_MAX_LIST_ITEMS)})
            continue
        if _GRAPHIC_QUOTE_RE.match(line):
            inner: List[str] = []
            while i < len(lines) and _GRAPHIC_QUOTE_RE.match(lines[i]):
                inner.append(_GRAPHIC_QUOTE_RE.sub("", lines[i], count=1))
                i += 1
            blocks.append({"type": "quote", "blocks": _graphic_blocks(inner)})
            continue
        para: List[str] = []
        while i < len(lines) and lines[i].strip():
            current = lines[i]
            if para and (_GRAPHIC_FENCE_RE.match(current)
                         or _GRAPHIC_HEADING_RE.match(current)
                         or _GRAPHIC_HR_RE.match(current)
                         or _GRAPHIC_LIST_RE.match(current)
                         or _GRAPHIC_QUOTE_RE.match(current)):
                break
            if (para and _graphic_is_row(current) and i + 1 < len(lines)
                    and _graphic_is_separator(lines[i + 1])):
                break
            para.append(current)
            i += 1
        for block in _graphic_paragraph_blocks(para):
            if len(blocks) < GRAPHIC_PAGE_MAX_BLOCKS:
                blocks.append(block)
    return blocks[:GRAPHIC_PAGE_MAX_BLOCKS]


def _graphic_paginate_pages(blocks: List[Dict[str, Any]], page_rows: int) -> int:
    max_rows = max(1, min(GRAPHIC_MAX_PAGE_ROWS, int(page_rows or GRAPHIC_DEFAULT_PAGE_ROWS)))
    max_blocks = GRAPHIC_PAGE_BLOCKS
    max_list_items = max_rows
    pages = 0
    current = 0
    rows = 0
    count = 0

    def flush() -> None:
        nonlocal pages, current, rows, count
        if current:
            pages += 1
            current = 0
            rows = 0
            count = 0

    def push_block(block_rows: int) -> None:
        nonlocal current, rows, count
        block_rows = max(1, int(block_rows or 1))
        if current and (count >= max_blocks or rows + block_rows > max_rows):
            flush()
        current += 1
        rows += block_rows
        count += 1
        if rows >= max_rows or count >= max_blocks:
            flush()

    for block in blocks:
        kind = block.get("type")
        if kind == "table":
            total = max(0, int(block.get("rows") or 0))
            if not total:
                push_block(1)
                continue
            start = 0
            while start < total:
                if current and (count >= max_blocks or rows >= max_rows):
                    flush()
                remaining = (max_rows - rows) if current else max_rows
                if remaining <= 0:
                    flush()
                    continue
                take = min(remaining, total - start)
                current += 1
                rows += take
                count += 1
                start += take
                if rows >= max_rows or count >= max_blocks:
                    flush()
            continue
        if kind == "list":
            total = max(0, int(block.get("items") or 0))
            if not total:
                push_block(1)
                continue
            start = 0
            while start < total:
                if current and (count >= max_blocks or rows >= max_rows):
                    flush()
                room = (max_rows - rows) if current else max_rows
                if room <= 0:
                    flush()
                    continue
                take = min(max_list_items, total - start, room)
                if take <= 0:
                    take = min(max_list_items, total - start)
                current += 1
                rows += take
                count += 1
                start += take
                if rows >= max_rows or count >= max_blocks:
                    flush()
            continue
        if kind == "quote" and block.get("blocks"):
            nested = _graphic_paginate_pages(block["blocks"], page_rows)
            for _ in range(max(1, nested)):
                push_block(1)
            continue
        push_block(1)
    flush()
    return max(1, pages)


def _graphic_page_count(text: str, page_rows: int) -> int:
    """服务端兜底页数：与舞台侧 paginateBlocks 共用同一套块/行规则。"""
    return _graphic_paginate_pages(_graphic_blocks(_graphic_source_lines(text)), page_rows)


def _now_ms() -> int:
    return int(time.time() * 1000)


def _clean(value: Any, depth: int = 0) -> Any:
    """把外部上报的任意 JSON 收敛成有界、可序列化的值。"""
    if isinstance(value, bool) or isinstance(value, int):
        return value
    if isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")):
            return None
        return round(value, 4)
    if isinstance(value, str):
        return value[:400]
    if depth >= 2:
        return None
    if isinstance(value, list):
        return [_clean(item, depth + 1) for item in value[:20]]
    if isinstance(value, dict):
        out: Dict[str, Any] = {}
        for key, item in list(value.items())[:30]:
            if not isinstance(key, str):
                continue
            out[key[:80]] = _clean(item, depth + 1)
        return out
    return None


def _text(value: Any, limit: int = 2000) -> str:
    if value is None:
        return ""
    if isinstance(value, (dict, list)):
        return ""
    return str(value).strip()[:limit]


_SHARE_URL_RE = re.compile(r"^(?:https?://|/(?![/\\]))", re.IGNORECASE)


def _safe_share_url(value: Any) -> Optional[str]:
    text = _text(value, 1000)
    if not text:
        return None
    return text if _SHARE_URL_RE.match(text) else None


def _as_bool(value: Any) -> Optional[bool]:
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    return None


def _as_int(value: Any) -> Optional[int]:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value == value:
        return int(value)
    if isinstance(value, str):
        try:
            return int(value.strip())
        except ValueError:
            return None
    return None


def _as_float(value: Any) -> Optional[float]:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)) and value == value:
        return float(value)
    if isinstance(value, str):
        try:
            return float(value.strip())
        except ValueError:
            return None
    return None


def _clean_sessionid(value: Any) -> Optional[str]:
    text = str(value or "").strip()
    return text if _SESSION_RE.fullmatch(text) else None


def _atomic_write_json(path: Path, payload: Dict[str, Any]) -> None:
    """同目录临时文件 + fsync + os.replace，避免半截 state.json。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp.%d.%s" % (os.getpid(), uuid.uuid4().hex[:8]))
    try:
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, separators=(",", ":"))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
        try:  # 目录 fsync 在部分文件系统不可用，失败不影响原子性
            dir_fd = os.open(str(path.parent), os.O_RDONLY)
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
        except Exception:
            pass
    finally:
        try:
            if tmp.exists():
                tmp.unlink()
        except Exception:
            pass


def _resolve_path(explicit: Optional[str], env_name: str, default: str) -> Optional[Path]:
    """显式参数优先；None 表示读环境变量/默认值；空字符串表示关闭。"""
    if explicit is not None:
        value = str(explicit).strip()
        return Path(value) if value else None
    raw = os.environ.get(env_name)
    if raw is not None:
        raw = raw.strip()
        return Path(raw) if raw else None
    return Path(default)


AUDIT_TAIL_CHUNK = 64 * 1024
# Reverse queries stop after this many bytes so ?limit=500&before=1 cannot
# walk an arbitrarily large audit file on every request.
MAX_AUDIT_SCAN_BYTES = 8 * 1024 * 1024


def _audit_key(item: Dict[str, Any]) -> str:
    """内存与文件回填去重用的整条记录指纹。"""
    return json.dumps(item, ensure_ascii=False, sort_keys=True, default=str)


def _iter_jsonl_reverse(path: Path, limit: int,
                        before_ts: Optional[int] = None,
                        stats: Optional[Dict[str, int]] = None,
                        max_bytes: Optional[int] = None):
    """反向流式读取 append-only JSONL，按写入倒序产出合法记录。

    只从文件尾部按 ``AUDIT_TAIL_CHUNK`` 块读取，读够 ``limit`` 条即停，不会把
    整个审计文件一次性载入；总扫描字节数超过 ``max_bytes`` 时停止并标记
    ``stats["truncated"]``。坏行（崩在半行、非 JSON、非对象、``ts`` 非整数）
    跳过并计入 ``stats["skipped"]``；文件本身从不改写。
    """
    if limit <= 0:
        return
    scan_limit = MAX_AUDIT_SCAN_BYTES if max_bytes is None else max_bytes
    scanned = 0
    with open(path, "rb") as handle:
        remaining = handle.seek(0, os.SEEK_END)
        buffer = b""
        emitted = 0
        while remaining > 0:
            if scan_limit is not None:
                budget = scan_limit - scanned
                if budget <= 0:
                    if stats is not None:
                        stats["truncated"] = True
                    return
                step = min(AUDIT_TAIL_CHUNK, remaining, budget)
            else:
                step = min(AUDIT_TAIL_CHUNK, remaining)
            remaining -= step
            scanned += step
            handle.seek(remaining)
            buffer = handle.read(step) + buffer
            lines = buffer.split(b"\n")
            if remaining > 0:
                buffer, lines = lines[0], lines[1:]  # 块首可能是被切断的半行
            else:
                buffer = b""
            for raw in reversed(lines):
                if not raw.strip():
                    continue
                try:
                    record = json.loads(raw)
                except (TypeError, ValueError, UnicodeDecodeError):
                    record = None
                if (not isinstance(record, dict)
                        or not isinstance(record.get("ts"), int)):
                    if stats is not None:
                        stats["skipped"] = stats.get("skipped", 0) + 1
                    continue
                if before_ts is not None and record["ts"] >= before_ts:
                    continue
                yield record
                emitted += 1
                if emitted >= limit:
                    return


class ShowState:
    """演出控制面权威状态机。"""

    def __init__(self, state_path: Optional[str] = None,
                 audit_path: Optional[str] = None,
                 clock: Optional[Callable[[], int]] = None):
        self._clock = clock or _now_ms
        # Local cancellation fence for speech effects which do not bump the show revision.
        self._cue_epoch = 0
        self._lock = threading.RLock()
        self._persist_lock = threading.Lock()
        self._state_path = _resolve_path(state_path, "SHOW_STATE_PATH", DEFAULT_STATE_PATH)
        self._audit_path = _resolve_path(audit_path, "SHOW_AUDIT_PATH", DEFAULT_AUDIT_PATH)
        self._persist_warned = False
        self._audit_warned = False
        self._audit_missing_warned = False
        # 可选注入：返回 webrtc|lowband|none 的舞台传输判据。生产由
        # show_routes 注入；裸状态机/单元测试不注入时按 none 处理。
        self.stage_mode_provider: Optional[Callable[[Dict[str, Any]], str]] = None
        # 可选注入：渲染服务健康快照（#924）。生产由 show_routes 结合
        # ProgramSupervisor 探活与当前会话 render_status 注入；未注入时按正常处理。
        self.render_health_provider: Optional[Callable[[], Dict[str, Any]]] = None
        # 可选注入：语音合成健康快照（#923）。生产由 show_routes 读取
        # tts.status + 主持 brain 状态；未注入时按正常处理。
        self.speech_health_provider: Optional[Callable[[], Dict[str, Any]]] = None

        self._results: "OrderedDict[str, Dict[str, Any]]" = OrderedDict()
        self._result_fingerprints: Dict[str, tuple] = {}
        self._inflight: Dict[str, asyncio.Future] = {}
        self._inflight_fingerprints: Dict[str, tuple] = {}
        self._audit_mem: Deque[Dict[str, Any]] = deque(maxlen=MAX_AUDIT_MEM)

        self._init_defaults()
        self._load_persisted()
        self._restore_audit()

    # ─── 初始化 / 持久化 ────────────────────────────────────────────
    def _init_defaults(self) -> None:
        now = int(self._clock())
        self._revision = 0
        self._last_non_page_revision = 0
        self._control_run = uuid.uuid4().hex  # validation label, not a credential
        self._control_live_run = None
        self._control_boundary_seen = False
        self._avatar_intent_revision = 0
        self._stage_presented_intent = None  # runtime proof; never restored from disk
        self._updated_at = now
        self._mode = "live"
        self._program: Dict[str, Any] = {
            "scene": "avatar_live", "data": {}, "since": now, "prev": [],
        }
        self._preview: Dict[str, Any] = {"scene": "avatar_live", "data": {}}
        self._captions: Dict[str, Any] = {"visible": True, "mode": "all"}
        self._recent_captions: List[Dict[str, Any]] = []
        # 舞台当前实际显示的字幕（含静音/展示生命周期）；只读预览与多屏共用，
        # 与 recent（播完才上报的历史）分开，跨场清空、不落盘。
        self._caption_current: Optional[Dict[str, Any]] = None
        self._caption_live_seq = 0
        # live 字幕归属的场次作用域（instance:…/program:…）；仅内存。
        self._caption_scope: Optional[str] = None
        self._retired_captions: Deque[Dict[str, Any]] = deque(maxlen=MAX_RETIRED_CAPTIONS)
        self._audio: Dict[str, Any] = {"muted": False}
        # Confirmed projection is process/session scoped. Proposals are private to one primary.
        self._presenter_attempt = 0
        self._pending_host_cut = None  # Only during an atomic TAKE's primary-output wait.
        self._pending_output_cuts: Dict[str, Dict[str, Any]] = {}
        self._presenter_owner = None
        self._presenter_boundary_dirty = False
        self._display: Dict[str, Any] = {"bigscreen": False}
        # 广播图形层（DSK）：preview 只给编导看，take 后才上 Program。
        # 和 scene 分开，资料可以独立于“数字人/待机/黑场”上下屏。
        self._graphic: Dict[str, Any] = {"preview": None, "program": None}
        self._avatar: Dict[str, Any] = {
            # 默认必须是 disconnected：舞台页连上控制面后不能自动拉起 WebRTC。
            "desired": "disconnected",
            "sessionid": None,
            "conn": "idle",
            "speaking": False,
            "recording": False,
            "stalled": False,
            "video": {
                "width": 0, "height": 0, "frames": 0, "presented": False,
                "dropped": 0, "last_frame_age_ms": 0,
            },
        }
        self._meeting: Dict[str, Any] = {
            "running": False, "state": None, "phase": None,
            "item_title": None, "remaining_sec": None,
            # 服务端权威的每场会议实例；event_id 只是业务大会标识（可跨场）。
            "instance_id": None, "event_id": None,
            "program_session_id": None,
            "started_at": None, "starts_at": None, "ended_at": None,
            "title": None, "share_url": None,
        }
        self._stage_connected = False
        self._stage_last_seen_ms: Optional[int] = None
        self._stage_page: Optional[str] = None
        self._stage_output_local_muted: Optional[bool] = None
        self._stage_viewport: Optional[Dict[str, Any]] = None
        self._stage_bigscreen: Optional[bool] = None
        self._stage_applied_revision: Optional[int] = None

        # 预检矛盾诊断（E2E-23，只读观测）：最近一次 presented=true 的时间，
        # 与 60s 日志节流戳。只在内存，不进 snapshot/持久化（不改契约）。
        self._presented_ts_ms: Optional[int] = None
        self._preflight_mismatch_log_ms: Optional[int] = None

        self._frame_bytes: Optional[bytes] = None
        self._frame_ts_ms: Optional[int] = None
        # Server clock when the frame was accepted. Device clocks (stage Date.now)
        # can be skewed or jump; freshness must only trust this arrival time.
        self._frame_received_at_ms: Optional[int] = None
        self._frame_size = (0, 0)
        self._frame_seq = 0
        self._served_frame_identity = None
        self._served_frame_ts: Optional[int] = None

        self._lease: Optional[Dict[str, Any]] = None
        self._monitor_active = False
        # 监听开关的独立序号：它不属于节目 revision。舞台页据此在
        # 同 revision 的 state 推送中仍能应用首/末监听者的开关。
        self._monitor_seq = 0

    def _restore_program(self, raw: Any, now: int) -> Dict[str, Any]:
        if not isinstance(raw, dict):
            return {"scene": "avatar_live", "data": {}, "since": now, "prev": []}
        scene = str(raw.get("scene") or "avatar_live")
        if scene not in SCENES:
            scene = "avatar_live"
        data = self._safe_scene_data(scene, raw.get("data"))
        since = _as_int(raw.get("since")) or now
        prev = []
        entries = raw.get("prev")
        if isinstance(entries, list):
            for entry in entries[-MAX_PREV:]:
                if not isinstance(entry, dict):
                    continue
                scene2 = str(entry.get("scene") or "")
                if scene2 not in SCENES:
                    continue
                data2 = self._safe_scene_data(scene2, entry.get("data"))
                if _safety_program_state(scene2, data2):
                    continue
                prev.append({
                    "scene": scene2,
                    "data": data2,
                    "since": _as_int(entry.get("since")) or now,
                })
        return {"scene": scene, "data": data, "since": since, "prev": prev}

    def _restore_preview(self, raw: Any) -> Dict[str, Any]:
        if not isinstance(raw, dict):
            return {"scene": "avatar_live", "data": {}}
        scene = str(raw.get("scene") or "avatar_live")
        if scene not in SCENES:
            scene = "avatar_live"
        return {"scene": scene, "data": self._safe_scene_data(scene, raw.get("data"))}

    def _load_persisted(self) -> None:
        path = self._state_path
        if path is None:
            return
        try:
            with open(path, "r", encoding="utf-8") as handle:
                raw = json.load(handle)
        except FileNotFoundError:
            return
        except Exception as exc:  # 损坏/不可读：保留默认值，不阻塞服务启动
            logger.warning("[SHOW] state restore failed (%s): %s", path, exc)
            return
        if not isinstance(raw, dict):
            logger.warning("[SHOW] state restore ignored: not a JSON object")
            return
        try:
            now = int(self._clock())
            revision = _as_int(raw.get("revision"))
            self._revision = max(0, revision or 0)
            self._updated_at = _as_int(raw.get("updated_at")) or now
            self._mode = str(raw.get("mode") or "live")[:40]
            self._program = self._restore_program(raw.get("program"), now)
            self._preview = self._restore_preview(raw.get("preview"))

            caps = raw.get("captions")
            if isinstance(caps, dict):
                visible = _as_bool(caps.get("visible"))
                if visible is not None:
                    self._captions["visible"] = visible
                mode = str(caps.get("mode") or "")
                if mode in CAPTION_MODES:
                    self._captions["mode"] = mode
                # 字幕 recent 只属于产生它的那一场 live 会话；进程重启后
                # 没有可信场次凭据，不能把 state.json 里的上一场字幕重新
                # 当成当前快照发给舞台/新观众。历史发言以纪要/归档为准。
                self._recent_captions = []

            audio = raw.get("audio")
            if isinstance(audio, dict):
                muted = _as_bool(audio.get("muted"))
                if muted is not None:
                    self._audio["muted"] = muted
            display = raw.get("display")
            if isinstance(display, dict):
                bigscreen = _as_bool(display.get("bigscreen"))
                if bigscreen is not None:
                    self._display["bigscreen"] = bigscreen
                voice = display.get("voice")
                if isinstance(voice, str) and HOST_VOICE_RE.fullmatch(voice.strip()):
                    self._display["voice"] = voice.strip()
                    theme = display.get("voice_theme")
                    self._display["voice_theme"] = (
                        theme if theme in ("male", "female") else cue_voice.voice_theme(voice))
            graphic = raw.get("graphic")
            if isinstance(graphic, dict):
                self._graphic = {
                    "preview": self._restore_graphic(graphic.get("preview"), now),
                    "program": self._restore_graphic(graphic.get("program"), now),
                    "previous_deck": self._restore_graphic(graphic.get("previous_deck"), now),
                }
            logger.info("[SHOW] restored revision=%s program=%s prev=%d",
                        self._revision, self._program.get("scene"),
                        len(self._program.get("prev") or []))
        except Exception as exc:  # noqa: BLE001
            logger.warning("[SHOW] state restore aborted: %s", exc)
            self._init_defaults()

    def _persist_payload(self) -> Dict[str, Any]:
        now = int(self._clock())
        return {
            "version": 1,
            "saved_at": now,
            "revision": self._revision,
            "updated_at": self._updated_at,
            "mode": self._mode,
            "program": copy.deepcopy(self._program),
            "preview": copy.deepcopy(self._preview),
            "captions": {
                "visible": bool(self._captions["visible"]),
                "mode": self._captions["mode"],
                "recent": copy.deepcopy(self._recent_captions[-MAX_CAPTIONS:]),
            },
            "audio": {"muted": bool(self._audio["muted"])},
            "display": {
                "bigscreen": bool(self._display["bigscreen"]),
                **{k: self._display[k] for k in ("voice", "voice_theme") if k in self._display},
            },
            "graphic": copy.deepcopy(self._graphic),
            # 租约刻意不持久化：重启后必须重新 lease_acquire。
            # avatar.desired 也不持久化：重启后必须回到 disconnected，
            # 避免舞台页重连时自动拉起新的 WebRTC 会话。
        }

    def set_host_voice(self, voice, theme=None, *, bump=False):
        """Record the current cue's host voice/theme for snapshots and the stage."""
        voice = str(voice or "").strip()
        with self._lock:
            if voice and HOST_VOICE_RE.fullmatch(voice):
                self._display["voice"] = voice
                self._display["voice_theme"] = (
                    theme if theme in ("male", "female") else cue_voice.voice_theme(voice))
            else:
                self._display.pop("voice", None)
                self._display.pop("voice_theme", None)
            if bump:
                self._bump(self._now())
        self.save_state()

    def save_state(self) -> bool:
        """原子写 state.json；失败只记日志，不影响控制面继续工作。"""
        path = self._state_path
        if path is None:
            return False
        try:
            with self._lock:
                payload = self._persist_payload()
            with self._persist_lock:
                _atomic_write_json(path, payload)
            return True
        except Exception as exc:  # noqa: BLE001
            if not self._persist_warned:
                self._persist_warned = True
                logger.warning("[SHOW] persist state failed (%s): %s", path, exc)
            else:
                logger.debug("[SHOW] persist state failed: %s", exc)
            return False

    # ─── 审计 ────────────────────────────────────────────────────────
    def _audit(self, record: Dict[str, Any]) -> None:
        with self._lock:
            item = {
                "ts": int(self._clock()),
                "revision": self._revision,
                **record,
            }
            self._audit_mem.append(item)
        path = self._audit_path
        if path is None:
            return
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with self._persist_lock:
                with open(path, "a", encoding="utf-8") as handle:
                    handle.write(json.dumps(item, ensure_ascii=False, default=str) + "\n")
        except Exception as exc:  # noqa: BLE001
            if not self._audit_warned:
                self._audit_warned = True
                logger.warning("[SHOW] audit write failed (%s): %s", path, exc)
            else:
                logger.debug("[SHOW] audit write failed: %s", exc)

    def _warn_audit_missing(self, path: Path) -> None:
        """审计文件不存在只警告一次：目录配错时不能变成静默空表。

        文件首次出现前（新部署）每次轮询都会走到这里，按实例节流，避免
        页面轮询把日志刷满；``degraded`` 仍不置位（没有历史可丢，不是读取失败）。
        """
        if self._audit_missing_warned:
            return
        self._audit_missing_warned = True
        logger.warning(
            "[SHOW] audit file missing (%s): 文件不存在，按尚未产生审计处理（不置 degraded）",
            path)

    def _restore_audit(self) -> None:
        """启动时把 audit.jsonl 最近的记录装回内存 deque（只读文件）。

        重启后 ``/api/show/audit`` 仍要能回答“重启前谁做了什么”：只反向读
        尾部最近 MAX_AUDIT_MEM 条，不整文件载入，也不改写任何一行。
        """
        path = self._audit_path
        if path is None:
            return
        started = time.perf_counter()
        stats: Dict[str, int] = {"skipped": 0}
        try:
            records = list(_iter_jsonl_reverse(path, MAX_AUDIT_MEM, stats=stats))
        except FileNotFoundError:
            self._warn_audit_missing(path)
            return
        except Exception as exc:  # noqa: BLE001 - 读不了历史不能阻塞启动
            logger.warning("[SHOW] audit restore failed (%s): %s", path, exc)
            return
        for record in reversed(records):  # deque 追加顺序 = 从旧到新
            self._audit_mem.append(record)
        if stats["skipped"]:
            logger.warning("[SHOW] audit restore skipped %d malformed line(s) (%s)",
                           stats["skipped"], path)
        if records:
            logger.info("[SHOW] audit restored %d record(s) in %.1f ms (%s)",
                        len(records), (time.perf_counter() - started) * 1000, path)

    def record_runtime_event(self, action: str, *, message: str,
                             status: str = "degraded", degraded: bool = True,
                             args: Optional[Dict[str, Any]] = None,
                             actor: str = "system") -> None:
        """记录非命令类运行时事件（TTS 降级/切兜底等）到同一审计流。"""
        self._audit({
            "command_id": "rt-" + uuid.uuid4().hex[:12],
            "actor": str(actor or "system"),
            "action": str(action or "runtime_event"),
            "args": dict(args or {}),
            "lease_id": None,
            "status": str(status or "degraded"),
            "duplicate": False,
            "degraded": bool(degraded),
            "message": str(message or ""),
            "ack": {},
        })

    def audit_page(self, limit: int = 100,
                   before: Optional[int] = None) -> Dict[str, Any]:
        """审计分页：内存优先，不足时从 JSONL 尾部流式回填更早记录。

        记录字段与旧实现完全一致，顺序仍是最新在前；``before`` 是审计 ``ts``
        （毫秒），只返回严格早于它的记录。``degraded`` 为真时 ``items`` 只是
        内存里已有的条目（``source="memory"``），调用方不能把这种空表当成
        “没有任何操作”。
        """
        try:
            limit = int(limit)
        except (TypeError, ValueError):
            limit = 100
        limit = max(0, min(limit, MAX_AUDIT_MEM))
        with self._lock:
            memory = list(self._audit_mem)
        items = list(reversed(memory))
        if before is not None:
            items = [item for item in items if int(item.get("ts") or 0) < before]
        reason = None
        if len(items) < limit:
            items, reason = self._fill_audit_from_file(items, limit, before)
        page: Dict[str, Any] = {
            "items": [copy.deepcopy(item) for item in items[:limit]],
        }
        if reason:
            page["degraded"] = True
            page["degraded_reason"] = reason
            page["source"] = "memory"
        return page

    def _fill_audit_from_file(self, items: List[Dict[str, Any]], limit: int,
                              before: Optional[int]):
        """从 JSONL 尾部补齐更早的审计；返回 ``(items, 降级原因|None)``。"""
        path = self._audit_path
        if path is None or len(items) >= limit:
            return items, None
        stats: Dict[str, int] = {"skipped": 0}
        seen = {_audit_key(item) for item in items}
        try:
            for record in _iter_jsonl_reverse(path, limit + len(seen), before,
                                              stats=stats):
                key = _audit_key(record)
                if key in seen:
                    continue
                seen.add(key)
                items.append(record)
                if len(items) >= limit:
                    break
        except FileNotFoundError:
            self._warn_audit_missing(path)
            return items, None
        except Exception as exc:  # noqa: BLE001 - 读不了历史要显式降级
            logger.warning("[SHOW] audit read failed (%s): %s", path, exc)
            return items, "audit_read_failed"
        if stats["skipped"]:
            return items, "malformed_lines:%d" % stats["skipped"]
        if stats.get("truncated"):
            return items, "audit_scan_limit"
        return items, None

    def audit_items(self, limit: int = 100,
                    before: Optional[int] = None) -> List[Dict[str, Any]]:
        try:
            limit = max(1, min(int(limit), MAX_AUDIT_MEM))
        except (TypeError, ValueError):
            limit = 100
        return list(self.audit_page(limit, before)["items"])

    def record_event(self, action: str, *, actor: Optional[str] = None,
                     code: str = "ok", **detail: Any) -> None:
        """追加一条业务审计（会议改期/取消等）；只写审计，不参与 revision 状态机。"""
        self._audit({"action": str(action), "actor": actor or "anonymous",
                     "code": str(code), **detail})

    # ─── 快照 / 预检 ──────────────────────────────────────────────────
    def stage_online(self, now_ms: Optional[int] = None) -> bool:
        with self._lock:
            if not self._stage_connected or self._stage_last_seen_ms is None:
                return False
            now = int(now_ms if now_ms is not None else self._clock())
            return (now - self._stage_last_seen_ms) <= int(STAGE_STALE_SEC * 1000)

    def stage_heartbeat(self) -> tuple[bool, Optional[float]]:
        """供兼容读接口轻量取样：按预检的毫秒判据判断，展示秒数才四舍五入。"""
        with self._lock:
            now = int(self._clock())
            seen = self._stage_last_seen_ms
            if (not self._stage_connected or self._stage_page not in ("index", "index.html")
                    or seen is None or now < seen):
                return False, None
            return self.stage_online(now), round((now - seen) / 1000.0, 2)

    def stage_heartbeat_stale(self, now_ms: Optional[int] = None) -> bool:
        """现役舞台页是否已停止心跳（页面冻结/机器掉线但 WS 还没断）。

        编导台用它区分“在线但画面暂停”；`StageBridge.attach` 用它决定
        是否允许新页面接管：心跳停超过 STAGE_STALE_SEC 的僵尸舞台页不能
        永久占着唯一舞台位（2026-12-10 大屏机器掉线后所有页面只能待命）。
        """
        with self._lock:
            if not self._stage_connected:
                return False
            if self._stage_last_seen_ms is None:
                return True
            now = int(now_ms if now_ms is not None else self._clock())
            return (now - self._stage_last_seen_ms) > int(STAGE_STALE_SEC * 1000)

    def stage_viewport_zero(self) -> bool:
        """现役舞台页上报的视口宽度是否为 0（没有真实窗口的页面）。

        无头浏览器/零尺寸容器里的 index.html 心跳、帧回传都正常，却永远
        不会出现在任何屏幕上；它占住唯一舞台位时，真正的大屏页只能待命
        （2026-12-10 生产实测：incumbent viewport=0×0，104k 条 4008 拒绝）。
        只认显式 width<=0，缺字段的老客户端不受影响。
        """
        with self._lock:
            viewport = self._stage_viewport
            if not isinstance(viewport, dict) or "width" not in viewport:
                return False
            try:
                return int(viewport.get("width")) <= 0
            except (TypeError, ValueError):
                return False

    def stage_viewport_hidden(self) -> bool:
        """现役舞台页是否明确上报自己在后台/最小化（viewport.visible=false）。

        切到别的标签页或最小化后，页面不再出现在任何屏幕上，却仍然持有
        唯一的舞台位；此时新打开的大屏页会被 4008 永久挡在待命
        （2026-12-10 实测：incumbent visible=false，四个新页反复重试）。
        只认显式 false，缺字段的老客户端不受影响。
        """
        with self._lock:
            viewport = self._stage_viewport
            if not isinstance(viewport, dict):
                return False
            return viewport.get("visible") is False

    def stage_background_ack_ready(self) -> bool:
        """A live background-receipt target: connected, unmuted.

        ``rundown_applied`` is emitted only by the stage's hidden-tab path, so
        the receipt itself proves the page is in the background. Do not also
        gate on the last reported viewport or heartbeat age: a real minimized
        browser throttles timers and its visibility report can race an
        immediately following HTTP advance by one WebSocket message. Deliberate
        server mute or a locally muted stage still refuses.
        """
        with self._lock:
            return (bool(self._stage_connected)
                    and self._stage_output_local_muted is False
                    and not self._audio["muted"])

    def active_lease(self, now_ms: Optional[int] = None) -> Optional[Dict[str, Any]]:
        with self._lock:
            now = int(now_ms if now_ms is not None else self._clock())
            lease = self._lease
            if not lease:
                return None
            if int(lease.get("expires_at") or 0) <= now:
                return None
            return copy.deepcopy(lease)

    @property
    def avatar_intent_revision(self) -> int:
        """Revision of the last explicit media command, never a heartbeat or scene cut."""
        with self._lock:
            return self._avatar_intent_revision

    def held_stage_intent(self, sid: str) -> Optional[int]:
        """An exact prior presentation, not a credential or a way to start media."""
        with self._lock:
            if (self._avatar["desired"] == "connected" and sid and
                    self._stage_presented_intent == (self._avatar_intent_revision, sid) and
                    self.stage_session_id() in (None, sid)):
                return self._avatar_intent_revision
            return None

    def restore_avatar_intent(self, *, actor: str = "system", reason: str = "") -> bool:
        """Write back explicit connected intent before a transport-level media recovery.

        ProgramSupervisor 在 8010 重启后为仍在线的舞台页补发 avatar_reconnect；
        重启后 desired 默认是 disconnected，若不写回意图，舞台媒体虽然连上，但
        WebRTC 判据/预检仍判未连接，stage.mode 停在 lowband，大屏也被待机层遮住。
        只恢复“有连接意图”，不改其它节目状态；已是 connected 时返回 False。
        """
        now = self._now()
        with self._lock:
            if self._avatar["desired"] == "connected":
                return False
            self._avatar["desired"] = "connected"
            self._avatar_intent_revision = self._bump(now)
            revision = self._revision
        self.save_state()
        self._audit({
            "command_id": "system-media-recover-%s" % revision,
            "actor": actor,
            "action": "avatar_start",
            "args": {"recover": reason} if reason else {},
            "lease_id": None,
            "status": "ok",
            "duplicate": False,
            "degraded": False,
            "ack": {},
        })
        return True

    def presented_stage_sid(self) -> Optional[str]:
        """Prior real picture from this primary and the still-current media intent."""
        with self._lock:
            proof = self._stage_presented_intent
            return proof[1] if proof and self.held_stage_intent(proof[1]) else None

    def stage_session_id(self) -> Optional[str]:
        with self._lock:
            return _clean_sessionid(self._avatar.get("sessionid"))

    def set_monitor_active(self, active: bool, now_ms: Optional[int] = None) -> bool:
        with self._lock:
            changed = bool(active) != bool(self._monitor_active)
            self._monitor_active = bool(active)
            if changed:
                self._monitor_seq += 1
                self._updated_at = int(now_ms if now_ms is not None else self._clock())
            return changed

    def _frame_info(self, now: int) -> Dict[str, Any]:
        if self._frame_bytes is None:
            return {"available": False, "ts": None, "age_sec": None, "width": 0, "height": 0}
        age = None
        if self._frame_received_at_ms is not None:
            age = round(max(0.0, (now - self._frame_received_at_ms) / 1000.0), 2)
        return {
            "available": True,
            "ts": self._frame_ts_ms,
            "age_sec": age,
            "width": self._frame_size[0],
            "height": self._frame_size[1],
        }

    def _maybe_log_preflight_mismatch(self, now: int, *, avatar_ok: bool,
                                      frame_ok: bool, presented: bool,
                                      media_connected: bool, online: bool,
                                      frame_age_sec: Optional[float]) -> None:
        """E2E-23：媒体重绑窗口内 avatar/frame 判据矛盾时留一条结构化日志。

        只读诊断：不改 status/checks/detail/判定，也不进 snapshot；同一实例
        60s 内最多一条，避免 3s 轮询把日志刷满。presented_age_ms=-1 表示本
        实例从未见过 presented=true；frame_age_ms=-1 表示还没有舞台缩略图。
        """
        if not (avatar_ok != frame_ok or (not presented and frame_ok)):
            return
        last = self._preflight_mismatch_log_ms
        if last is not None and 0 <= now - last < int(PREFLIGHT_MISMATCH_LOG_SEC * 1000):
            return
        self._preflight_mismatch_log_ms = now
        presented_age_ms = -1
        if self._presented_ts_ms is not None:
            presented_age_ms = max(0, now - self._presented_ts_ms)
        frame_age_ms = -1
        if frame_age_sec is not None:
            frame_age_ms = max(0, int(round(frame_age_sec * 1000)))
        logger.info(
            "[PREFLIGHT] mismatch avatar_ok=%s frame_ok=%s presented_age_ms=%s "
            "frame_age_ms=%s media_connected=%s stage_online=%s revision=%s",
            avatar_ok, frame_ok, presented_age_ms, frame_age_ms,
            media_connected, online, self._revision,
        )

    def _render_health(self) -> Dict[str, Any]:
        provider = self.render_health_provider
        if not callable(provider):
            return normalize_render_health(None)
        try:
            raw = provider()
        except Exception:  # noqa: BLE001 - 只读诊断，不能打断控制面
            logger.warning("[SHOW] render health provider failed", exc_info=True)
            raw = None
        return normalize_render_health(raw if isinstance(raw, dict) else None)

    def _speech_health(self) -> Dict[str, Any]:
        provider = self.speech_health_provider
        if not callable(provider):
            return normalize_speech_health(None)
        try:
            raw = provider()
        except Exception:  # noqa: BLE001 - 只读诊断，不能打断控制面
            logger.warning("[SHOW] speech health provider failed", exc_info=True)
            raw = None
        return normalize_speech_health(raw if isinstance(raw, dict) else None)

    def _preflight_data(self, now: int, render: Optional[Dict[str, Any]] = None,
                        speech: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        online = self.stage_online(now)
        connected = bool(self._stage_connected)
        lease = self.active_lease(now)
        frame = self._frame_info(now)
        media_connected = self._avatar["conn"] == "connected"
        presented = bool(self._avatar["video"]["presented"])
        render = render if isinstance(render, dict) else self._render_health()
        speech = speech if isinstance(speech, dict) else self._speech_health()
        # 单一“舞台仍在出帧”真值：frame 检查与 avatar 兜底共用同一判据。
        frame_ok = bool(frame["available"] and frame["age_sec"] is not None
                        and frame["age_sec"] <= 5.0)
        # 媒体重绑窗口内 presented 会短暂回落，但舞台仍按会话持续出帧；此时用
        # 新鲜舞台帧兜底判画面正常，避免 avatar(等待首帧) 与 frame(刚有帧) 互相打脸。
        # 渲染服务不可达/audio-only 时，待机/held 帧仍在推流，但不能算“数字人画面”。
        avatar_ok = (online and media_connected and not self._avatar["stalled"]
                     and (presented or frame_ok) and not render["degraded"])
        # 只在判据矛盾时留诊断日志，落定“矛盾是真实窗口还是轮询/重绑假象”。
        self._maybe_log_preflight_mismatch(
            now, avatar_ok=avatar_ok, frame_ok=frame_ok, presented=presented,
            media_connected=media_connected, online=online,
            frame_age_sec=frame["age_sec"])
        render_error = str(render.get("error") or "").strip()
        if len(render_error) > 160:
            render_error = render_error[:157] + "..."
        if render["degraded"]:
            avatar_detail = ("仅语音兜底，人物画面不可用" if render["audio_only"]
                             else "渲染服务不可达，人物画面不可用")
            if render_error:
                avatar_detail += "（%s）" % render_error
        else:
            avatar_detail = None
        speech_error = str(speech.get("error") or "").strip()
        if len(speech_error) > 160:
            speech_error = speech_error[:157] + "..."
        muted = bool(self._audio["muted"])
        if speech["degraded"]:
            audio_detail = ("语音只输出了静音：" if speech["silent"] else "语音合成失败：") + (
                speech_error or "本句未播出音频")
            if muted:
                audio_detail += "；大屏已静音"
        else:
            audio_detail = "已静音" if muted else "声音输出正常"
        checks = [
            {
                "id": "stage", "label": "舞台页在线", "ok": online, "critical": True,
                "detail": ("舞台 WS 已注册" if online
                           else "舞台心跳暂停（页面在后台或被冻结）" if connected
                           else "舞台页未连接控制面"),
            },
            {
                "id": "avatar", "label": "数字人画面", "ok": avatar_ok, "critical": True,
                "detail": (avatar_detail if avatar_detail is not None
                           else "节目画面已呈现" if avatar_ok and presented
                           else "画面持续输出（按舞台帧判定）" if avatar_ok
                           else "画面停滞" if media_connected and self._avatar["stalled"]
                           else "媒体已接通，等待舞台首帧" if media_connected else "媒体连接 %s" % self._avatar["conn"]),
            },
            {
                "id": "frame", "label": "舞台缩略图", "ok": frame_ok, "critical": False,
                "detail": ("最近一帧 %.2fs 前" % frame["age_sec"]) if frame["available"]
                else "尚未收到舞台缩略图",
            },
            {
                "id": "lease", "label": "编导租约", "ok": lease is not None, "critical": False,
                "detail": ("%s 持有租约" % lease["actor"]) if lease else "当前无人持有租约",
            },
            {
                "id": "audio", "label": "现场声音",
                "ok": not muted and not speech["degraded"], "critical": False,
                "detail": audio_detail,
            },
            {
                "id": "captions", "label": "字幕显示", "ok": bool(self._captions["visible"]),
                "critical": False,
                "detail": "字幕可见" if self._captions["visible"] else "字幕已隐藏",
            },
            {
                "id": "meeting", "label": "会议状态", "ok": bool(self._meeting.get("running")),
                "critical": False,
                "detail": ("会议运行中" if self._meeting.get("running") else "会议未启动"),
            },
        ]
        status = "GO" if all(item["ok"] for item in checks if item["critical"]) else "NO-GO"
        return {"status": status, "checks": checks, "render": copy.deepcopy(render),
                "speech": copy.deepcopy(speech)}

    def preflight(self, now_ms: Optional[int] = None) -> Dict[str, Any]:
        now = int(now_ms if now_ms is not None else self._clock())
        with self._lock:
            return self._preflight_data(now)

    def blackout_boundary(self, sent: Optional[Dict[str, Any]] = None):
        """同一黑场版本内影响首页显示的控制面边界，不含时间、倒计时等易变值。"""
        with self._lock:
            if sent is None:
                if self._program["scene"] != "blackout":
                    return None
                revision, leased, meeting = self._revision, self.active_lease() is not None, self._meeting
            else:
                if (sent.get("program") or {}).get("scene") != "blackout":
                    return None
                # 快照保留过期租约，仅预检值表示发送时租约是否有效。
                checks = (sent.get("preflight") or {}).get("checks") or []
                leased = next((c.get("ok") for c in checks if c.get("id") == "lease"), None)
                revision, meeting = sent.get("revision"), sent.get("meeting")
                if not isinstance(leased, bool) or not isinstance(meeting, dict):
                    return None
            return (revision, leased, meeting.get("running"), meeting.get("state"), meeting.get("phase"),
                    meeting.get("starts_at") is not None, meeting.get("program_session_id") is not None)

    def meeting_instance_id(self):
        """Control-plane hint only. Resolve its authority in MeetingRegistry."""
        with self._lock:
            return self._meeting.get("instance_id")

    def _control_run_stamp(self):
        # No host module is loaded on a standalone rehearsal installation. A
        # newly started host can belong to the current pre-show, but an ended
        # or replaced active host cannot inherit that show's operator consent.
        with self._lock:
            runner = getattr(sys.modules.get("host.runner"), "runner", None)
            brain = getattr(runner, "brain", None)
            live = (id(brain), getattr(runner, "started_at", None)) if getattr(
                brain, "state", None) in ("discussing", "closing") else None
            if self._control_live_run is not None and live != self._control_live_run:
                self._control_run = uuid.uuid4().hex
                self._control_boundary_seen = True
                if self._display.pop("presenter", None) is not None:
                    self._display.pop("voice", None)
                    self._display.pop("voice_theme", None)
                    self._presenter_boundary_dirty = True  # official meeting watcher must also fan out this revision
                    self._presenter_owner = None
                    self._bump(int(self._clock()))
            self._control_live_run = live
            return self._control_run

    def snapshot(self, now_ms: Optional[int] = None, *, mirror: bool = False) -> Dict[str, Any]:
        now = int(now_ms if now_ms is not None else self._clock())
        with self._lock:
            # 展示/下发用“连接态”：页面被浏览器遮挡/冻结时 JS 心跳会停，但
            # WebSocket 仍由浏览器网络线程保活，不能据此判离线。心跳新鲜度单独
            # 用 stale/last_seen_age_sec 表达，编导台显示“画面暂停”而不是“离线”。
            connected = bool(self._stage_connected)
            online = connected
            age = None
            if self._stage_last_seen_ms is not None:
                age = round(max(0.0, (now - self._stage_last_seen_ms) / 1000.0), 2)
            stale = bool(connected and age is not None
                         and age > STAGE_STALE_SEC)
            run_stamp = self._control_run_stamp()
            voice = str(self._display.get("voice") or "")
            theme = self._display.get("voice_theme") or cue_voice.voice_theme(voice)
            render = self._render_health()
            speech = self._speech_health()
            if mirror:
                # 与 director-mirror.js 的 projectionSig 对齐。字幕、心跳和上屏回执
                # 可以在同一 revision 内变化，不能按 revision 跳过采样。
                return {
                    "revision": self._revision,
                    # 每次心跳都会写 updated_at，镜像只关心 stale 等实际显示状态。
                    "program": {k: copy.deepcopy(self._program.get(k))
                                for k in ("scene", "data", "since")},
                    "graphic": {"program": copy.deepcopy(self._graphic.get("program"))},
                    "captions": {"visible": bool(self._captions["visible"]),
                                 "mode": self._captions["mode"],
                                 "current": copy.deepcopy(self._caption_current)},
                    "voice": voice,
                    "voice_theme": theme,
                    "display": {"presenter": "a924-glide-b", **copy.deepcopy(self._display)},
                    "avatar": {k: self._avatar.get(k) for k in ("speaking", "conn", "desired")},
                    "meeting": {k: self._meeting.get(k) for k in ("running", "title", "instance_id")},
                    "stage": {
                        "online": online, "stale": stale,
                        "bigscreen": self._stage_bigscreen if online and not stale else None,
                        "applied_revision": self._stage_applied_revision,
                        "viewport": {"visible": (self._stage_viewport or {}).get("visible")},
                    },
                    "render": {"degraded": render.get("degraded")},
                    "speech": {"degraded": speech.get("degraded")},
                }
            # 编导台根据最近一次租约显示过期提示，写操作仍由 active_lease 判定。
            lease_view = copy.deepcopy(self._lease) if self._lease else None
            if lease_view is not None:
                lease_view["control_run"] = run_stamp
            snapshot = {
                "revision": self._revision,
                "updated_at": self._updated_at,
                "mode": self._mode,
                "program": copy.deepcopy(self._program),
                "preview": copy.deepcopy(self._preview),
                "captions": {
                    "visible": bool(self._captions["visible"]),
                    "mode": self._captions["mode"],
                    # current 是舞台此刻真实显示的字幕（show/clear 生命周期），
                    # recent 是已结束的历史；两者都不跨场。
                    "current": copy.deepcopy(self._caption_current),
                    "recent": copy.deepcopy(self._recent_captions[-MAX_RECENT_CAPTIONS:]),
                },
                "audio": copy.deepcopy(self._audio),
                "voice": voice,
                "voice_theme": theme,
                "display": {"presenter": "a924-glide-b", **copy.deepcopy(self._display)},
                "graphic": copy.deepcopy(self._graphic),
                "avatar": copy.deepcopy(self._avatar),
                "meeting": copy.deepcopy(self._meeting),
                "stage": {
                    "online": online,
                    "connected": connected,
                    "stale": stale,
                    "page": self._stage_page,
                    "last_seen_age_sec": age,
                    "frame": self._frame_info(now),
                    "monitor_active": bool(self._monitor_active),
                    "monitor_seq": self._monitor_seq,
                    "applied_revision": self._stage_applied_revision,
                    "viewport": copy.deepcopy(self._stage_viewport),
                    "output_local_muted": self._stage_output_local_muted if online and not stale else None,
                    "bigscreen": self._stage_bigscreen if online and not stale else None,
                    "mode": "none",
                },
                "lease": lease_view,
                "render": copy.deepcopy(render),
                "speech": copy.deepcopy(speech),
                "preflight": self._preflight_data(now, render, speech),
            }
        snapshot["stage"]["mode"] = self._stage_mode(snapshot)
        return snapshot

    def _stage_mode(self, snapshot: Dict[str, Any]) -> str:
        """舞台传输判据由外部注入；诊断字段失败不能打断状态快照。"""
        provider = self.stage_mode_provider
        if provider is None:
            return "none"
        try:
            mode = provider(snapshot)
        except Exception:  # noqa: BLE001 - 只读诊断，不能打断控制面
            logger.warning("[SHOW] stage mode provider failed", exc_info=True)
            return "none"
        return mode if mode in ("webrtc", "lowband") else "none"

    # ─── 舞台上报（不改变 revision） ─────────────────────────────────
    def set_stage_online(self, online: bool, page: Optional[str] = None,
                         now_ms: Optional[int] = None) -> None:
        now = int(now_ms if now_ms is not None else self._clock())
        with self._lock:
            self._stage_connected = bool(online)
            self._stage_output_local_muted = None
            # 控制面在线/离线都不再相信上一段呈现证据：hold 必须由当前这次
            # 舞台上报重新证明（hold marker 本身也要求 bridge online）。
            self._stage_presented_intent = None
            if self._program["scene"] == "blackout":
                self._stage_applied_revision = None
            self._avatar["video"]["presented"] = False
            if online:
                self._stage_last_seen_ms = now
                # 新连接未声明页面时不能沿用上一屏身份；断开本身仍保留最后的上报。
                self._stage_page = _text(page, 80) if page else None
            # 注意：控制面断开（热回滚）不等于媒体已停。conn/sessionid/viewport
            # 原样保留，媒体可能还在跑；页面重连后会重新 hello 声明，届时再以
            # 新 hello 为准覆盖。舞台页真正离线由 bridge.online() 拦住 hold。
            self._updated_at = now

    def update_stage_hello(self, data: Any, page: Optional[str] = None,
                           now_ms: Optional[int] = None) -> None:
        if not isinstance(data, dict):
            return
        now = int(now_ms if now_ms is not None else self._clock())
        with self._lock:
            self._stage_connected = True
            if page:
                self._stage_page = _text(page, 80)
            if data.get("page"):
                self._stage_page = _text(data.get("page"), 80)
            # 新舞台页尚未上报大屏状态前不沿用上一页的布局选择。
            self._stage_bigscreen = None
            if "sessionid" in data:
                self._avatar["sessionid"] = _clean_sessionid(data.get("sessionid"))
            conn = _text(data.get("conn"), 40)
            if conn:
                self._avatar["conn"] = conn
            # hello 是“我是哪个舞台会话”的完整声明：不带 viewport 就按未知处理，
            # 不能沿用上一个页面的视口（否则新页面会被误判成无头/后台页）。
            self._stage_output_local_muted = None
            self._stage_viewport = None
            viewport = data.get("viewport")
            if isinstance(viewport, dict):
                self._stage_viewport = _clean(viewport)
            self._stage_last_seen_ms = now
            self._updated_at = now

    def update_stage_status(self, data: Any, now_ms: Optional[int] = None) -> bool:
        """Apply stage heartbeat; return True when preview-relevant fields changed.

        Callers may fan the authoritative snapshot out to read-only viewers on a
        same-revision change (bigscreen layout, visibility, applied revision,
        speaking). High-frequency counters are intentionally excluded.
        """
        if not isinstance(data, dict):
            return False
        now = int(now_ms if now_ms is not None else self._clock())
        with self._lock:
            def _projection():
                viewport = self._stage_viewport if isinstance(self._stage_viewport, dict) else {}
                video = self._avatar.get("video") if isinstance(self._avatar.get("video"), dict) else {}
                return (
                    self._stage_connected, self._stage_bigscreen,
                    self._stage_applied_revision, self._stage_output_local_muted,
                    viewport.get("visible"), viewport.get("width"), viewport.get("height"),
                    self._avatar.get("speaking"), self._avatar.get("conn"),
                    self._avatar.get("stalled"), video.get("presented"),
                )
            before = _projection()
            self._stage_connected = True
            if data.get("page"):
                self._stage_page = _text(data.get("page"), 80)
            if "sessionid" in data:
                self._avatar["sessionid"] = _clean_sessionid(data.get("sessionid"))
            conn = _text(data.get("conn"), 40)
            if conn:
                self._avatar["conn"] = conn
            # 每 2s 的 status 也带 viewport；只在 hello 里更新会让“舞台页切到后台”
            # 这条状态一直停在最后一次 hello（编导台看到黑帧却不出暂停提示）。
            viewport = data.get("viewport")
            if isinstance(viewport, dict):
                self._stage_viewport = _clean(viewport)
            local_muted = data.get("output_local_muted")
            self._stage_output_local_muted = local_muted if isinstance(local_muted, bool) else None
            bigscreen = data.get("bigscreen")
            if isinstance(bigscreen, bool):
                self._stage_bigscreen = bigscreen
            for key in ("speaking", "recording"):
                val = _as_bool(data.get(key))
                if val is not None:
                    self._avatar[key] = val
            video = data.get("video")
            target = self._avatar["video"]
            target["presented"] = (isinstance(video, dict) and video.get("presented") is True
                                   and conn == "connected")
            if target["presented"]:
                # presented_age_ms 表示“最近一次 presented=true 距今”：舞台每 2s
                # status 都会重报 ACK，所以每次 true 都刷新；回落时保留最后一次
                # true 的时间（仅内存，不进 snapshot）。
                self._presented_ts_ms = now
            if isinstance(video, dict):
                width = _as_int(video.get("width"))
                height = _as_int(video.get("height"))
                if (target["presented"] and (width or 0) > 2 and (height or 0) > 2 and
                        self._avatar_intent_revision and self._avatar["desired"] == "connected" and
                        _clean_sessionid(data.get("sessionid"))):
                    self._stage_presented_intent = (self._avatar_intent_revision, self.stage_session_id())
                frames = _as_int(video.get("frames", video.get("decoded_frames")))
                dropped = _as_int(video.get("dropped", video.get("dropped_frames")))
                frame_age = _as_int(video.get("last_frame_age_ms"))
                if width is not None:
                    target["width"] = max(0, min(width, 8192))
                if height is not None:
                    target["height"] = max(0, min(height, 8192))
                if frames is not None:
                    target["frames"] = max(0, frames)
                if dropped is not None:
                    target["dropped"] = max(0, dropped)
                if frame_age is not None:
                    target["last_frame_age_ms"] = max(0, min(frame_age, 600000))
                stalled = _as_bool(video.get("stalled"))
                if stalled is not None:
                    self._avatar["stalled"] = stalled
            applied = _as_int(data.get("applied_revision"))
            if applied is not None:
                self._stage_applied_revision = max(0, applied)
            elif self._program["scene"] == "blackout" and "applied_revision" in data and data["applied_revision"] is None:
                # 普通首页退出大屏时，黑场版本没变，但前一份上屏证据已失效。
                self._stage_applied_revision = None
            meeting = data.get("meeting")
            if isinstance(meeting, dict):
                self.update_meeting(meeting, now_ms=now)
            self._stage_last_seen_ms = now
            self._updated_at = now
            return before != _projection()

    # 一场会议已结束/被取消的终态：live 字幕随该边界退役。
    _MEETING_CLOSED_STATES = frozenset({"closed", "ended", "failed", "cancelled"})
    _MEETING_LIVE_STATES = frozenset({"starting", "live", "discussing", "closing"})

    @staticmethod
    def _caption_scope_for(instance_id: Any, program_session_id: Any) -> Optional[str]:
        instance = _text(instance_id, 300)
        if instance:
            return "instance:" + instance
        program = _text(program_session_id, 300)
        if program:
            return "program:" + program
        return None

    def _clear_live_captions_locked(self) -> bool:
        """只收 ShowState 的 live 最近字幕与当前字幕；不动审计、纪要或归档。

        清掉的条目只留有限内存墓碑，用来拒绝上一场迟到的译文/同时间戳
        重发；墓碑不进入 snapshot，也不落盘。调用方需持有 self._lock。
        """
        had = bool(self._recent_captions) or self._caption_current is not None
        if not had:
            return False
        for item in self._recent_captions[-MAX_RECENT_CAPTIONS:]:
            self._retired_captions.append(copy.deepcopy(item))
        self._recent_captions.clear()
        self._caption_current = None
        return True

    def _live_caption_scope_ok_locked(self, data: Dict[str, Any]) -> bool:
        """与 add_caption 相同的场次归属校验；旧场迟到的 live 字幕不得上屏。"""
        explicit_instance = (_text(data.get("meeting_instance"), 300)
                             or _text(data.get("instance_id"), 300))
        explicit_program = _text(data.get("program_session_id"), 300)
        if not (explicit_instance or explicit_program):
            return True
        current_instance = _text(self._meeting.get("instance_id"), 300)
        current_program = _text(self._meeting.get("program_session_id"), 300)
        scope_instance = ""
        if self._caption_scope and self._caption_scope.startswith("instance:"):
            scope_instance = self._caption_scope.split(":", 1)[1]
        if explicit_instance and not (
                (current_instance and explicit_instance == current_instance)
                or (not current_instance and explicit_instance == scope_instance)):
            return False
        if explicit_program and not (
                (current_program and explicit_program == current_program)
                or (not current_program and explicit_program == scope_instance)):
            return False
        return True

    def set_caption_live(self, data: Any, now_ms: Optional[int] = None) -> bool:
        """舞台上报“当前正在显示的字幕”开始/清除（不改 revision，不落盘）。

        真舞台本来就在本地按 DataChannel/播放时钟渲染字幕；这里只把同一份
        起止状态抄送给只读预览/多屏，避免再拿 recent 历史去猜时间窗。
        """
        if not isinstance(data, dict):
            return False
        now = int(now_ms if now_ms is not None else self._clock())
        active_raw = data.get("active")
        active = _as_bool(active_raw)
        text = _text(data.get("text"), 2000)
        if active is None:
            active = bool(text)
        with self._lock:
            if not active or not text:
                # A delayed clear from an older meeting instance must not wipe
                # the caption the current stage is actually showing.
                if not self._live_caption_scope_ok_locked(data):
                    return False
                changed = self._caption_current is not None
                self._caption_current = None
                return changed
            if not self._live_caption_scope_ok_locked(data):
                return False
            speaker = caption_speaker(_text(data.get("speaker"), 40))
            from_user = bool(_as_bool(data.get("from_user")))
            current = self._caption_current
            if (current is not None and current.get("text") == text
                    and current.get("speaker") == speaker
                    and bool(current.get("from_user")) == from_user):
                return False
            self._caption_live_seq += 1
            self._caption_current = {
                "text": text,
                "speaker": speaker,
                "from_user": from_user,
                "t": now,
                "seq": self._caption_live_seq,
            }
            return True

    def update_meeting(self, data: Any, now_ms: Optional[int] = None) -> None:
        if not isinstance(data, dict):
            return
        now = int(now_ms if now_ms is not None else self._clock())
        captions_changed = False
        with self._lock:
            incoming_instance = (_text(data.get("instance_id"), 300)
                                 if "instance_id" in data else "")
            incoming_state = (_text(data.get("state"), 300)
                              if "state" in data else "")
            incoming_running = _as_bool(data.get("running")) if "running" in data else None
            current_instance = _text(self._meeting.get("instance_id"), 300)
            current_state = _text(self._meeting.get("state"), 300)
            current_live = (self._meeting.get("running") is True
                            or current_state in self._MEETING_LIVE_STATES)
            terminal_in = (incoming_state in self._MEETING_CLOSED_STATES
                           or (incoming_running is False and "state" not in data
                               and self._meeting.get("running") is True))
            incoming_started = (_as_int(data.get("started_at"))
                                if "started_at" in data else None)
            current_started = _as_int(self._meeting.get("started_at"))
            older_started = bool(incoming_started is not None and current_started is not None
                                 and incoming_started < current_started)
            # 迟到的旧会议收盘/心跳不能覆盖当前已开始的会议，更不能清掉它的字幕。
            if (incoming_instance and current_instance
                    and incoming_instance != current_instance
                    and current_live and (terminal_in or older_started)):
                return
            for key in ("running", "state", "phase", "item_title", "remaining_sec",
                        "instance_id", "event_id", "program_session_id",
                        "started_at", "starts_at", "ended_at", "title", "share_url"):
                if key not in data:
                    continue
                if key == "running":
                    val = _as_bool(data.get(key))
                    if val is not None:
                        self._meeting["running"] = val
                elif key in ("remaining_sec", "started_at", "starts_at", "ended_at"):
                    self._meeting[key] = _as_int(data.get(key))
                elif key == "share_url":
                    self._meeting[key] = _safe_share_url(data.get(key))
                else:
                    self._meeting[key] = _text(data.get(key), 300) or None
            old_scope = self._caption_scope
            new_scope = self._caption_scope_for(self._meeting.get("instance_id"),
                                                self._meeting.get("program_session_id"))
            state_now = _text(self._meeting.get("state"), 300)
            if state_now in self._MEETING_CLOSED_STATES:
                if self._clear_live_captions_locked():
                    captions_changed = True
                self._caption_scope = None
            elif new_scope and new_scope != old_scope:
                # 新的会议实例/节目场次：上一场 live recent 不跨场。
                if self._clear_live_captions_locked():
                    captions_changed = True
                self._caption_scope = new_scope
            self._updated_at = now
        if captions_changed:
            self.save_state()

    def reset_after_meeting(self, now_ms: Optional[int] = None, *,
                            meeting_instance: Optional[str] = None) -> bool:
        """会议收尾后把节目与图形层退回待机，上一场内容不跨场留存。

        名牌（lower_third）/现场问答卡、屏幕资料和 live 最近字幕都是本场会议
        的内容（字幕只清 ShowState 快照，不动审计/纪要/归档）。留在
        ShowState 里的话，舞台页刷新、换场或新观众加入都会从同一份 state
        恢复它们：2026-12-10 现场在会议收尾后刷新大屏，仍看到上一场的
        “联调验收…”资料和“正式开场”名牌。安全画面（holding/emergency_line/
        blackout）是操作者显式选择的状态，这里不动；屏幕资料预览
        （graphic.preview）也是上一场的工作稿：若跨场留给新 session，资料面板
        会自动回填旧文本并允许一键把上一场资料播到新会议（#936），所以随会议
        收尾一起清掉。同场刷新/重启保留 preview，直到这场会议收尾为止。
        """
        now = int(now_ms if now_ms is not None else self._clock())
        expected_instance = _text(meeting_instance, 300) if meeting_instance is not None else ""
        with self._lock:
            # 旧场 watcher 的迟到清场不能作用到已开始的下一场。
            current_instance = _text(self._meeting.get("instance_id"), 300)
            if expected_instance and current_instance and expected_instance != current_instance:
                return False
            initial_revision = self._revision
            self._control_run_stamp()
            pending_fanout = self._presenter_boundary_dirty
            self._presenter_boundary_dirty = False
            changed = False
            if self._clear_live_captions_locked():
                changed = True
                self._caption_scope = None
            if not self._control_boundary_seen:
                self._control_run = uuid.uuid4().hex
                changed = (self._display.pop("presenter", None) is not None) or changed
                self._presenter_owner = None
            # If a prior status/read observed the transition, the old choice is already gone.
            # A confirmed choice made inside the new meeting must survive the delayed old watcher.
            self._control_boundary_seen = False
            # Voice is per-show content too: never let the last meeting's cue
            # voice leak into the next meeting or survive a restart reset.
            if self._display.pop("voice", None) is not None:
                changed = True
            if self._display.pop("voice_theme", None) is not None:
                changed = True
            graphic = self._graphic
            if graphic.get("preview") is not None:
                graphic["preview"] = None
                changed = True
            if graphic.get("program") is not None:
                graphic["program"] = None
                changed = True
            if graphic.pop("previous_deck", None) is not None:
                changed = True
            scene = str(self._program.get("scene") or "avatar_live")
            # 数字人画面可跨场保留，但上次会议的“正在播出”环节不能。
            if scene in MEETING_CONTENT_SCENES or (
                    scene == "avatar_live" and "rundown_id" in self._program["data"]):
                self._set_program("avatar_live", {}, now)
                changed = True
            # 场间回滚没有意义，留着还会把上一场的名牌带回来。
            if self._program.get("prev"):
                self._program["prev"] = []
                changed = True
            if not changed and not pending_fanout:
                return False
            if changed and initial_revision == self._revision:
                self._bump(now)
        self.save_state()
        self._audit({"action": "meeting_end_reset", "actor": "system",
                     "code": "ok", "args": {}})
        return True

    def add_caption(self, data: Any, now_ms: Optional[int] = None) -> bool:
        if not isinstance(data, dict):
            return False
        text = _text(data.get("text"), 1200)
        if not text:
            return False
        raw_stamp = _as_int(data.get("t"))
        stamp = raw_stamp if raw_stamp is not None else int(
            now_ms if now_ms is not None else self._clock())
        speaker = caption_speaker(_text(data.get("speaker"), 40))
        item = {
            "t": stamp,
            "speaker": speaker,
            "text": text,
            "final": bool(data.get("final", True)),
        }
        # #328 双语字幕：页面翻译后回传的字段原样进状态快照，旧消息无这些键。
        extra = {}
        translation = _text(data.get("translation"), 1200)
        if translation:
            extra["translation"] = translation
        lang = _text(data.get("lang"), 20)
        if lang:
            extra["lang"] = lang
        if "translation_unavailable" in data:
            extra["translation_unavailable"] = bool(data.get("translation_unavailable"))
        terms = data.get("terms")
        if isinstance(terms, list):
            extra["terms"] = [
                {"source": _text(row.get("source"), 64) or "",
                 "term": _text(row.get("term"), 64) or "",
                 "translation": _text(row.get("translation"), 64) or ""}
                for row in terms[:16] if isinstance(row, dict)
            ]
        explicit_instance = (_text(data.get("meeting_instance"), 300)
                             or _text(data.get("instance_id"), 300))
        explicit_program = _text(data.get("program_session_id"), 300)
        is_translation_patch = bool(
            "translation" in extra or "lang" in extra
            or "translation_unavailable" in data)
        with self._lock:
            # 明确携带旧场实例/场次归属的迟到字幕直接拒绝；不带归属的旧 JS
            # 仍按当前场接收（无凭据时无法反推归属，是已知上游边界）。
            if explicit_instance or explicit_program:
                current_instance = _text(self._meeting.get("instance_id"), 300)
                current_program = _text(self._meeting.get("program_session_id"), 300)
                scope_instance = ""
                if self._caption_scope and self._caption_scope.startswith("instance:"):
                    scope_instance = self._caption_scope.split(":", 1)[1]
                if explicit_instance and not (
                        (current_instance and explicit_instance == current_instance)
                        or (not current_instance and explicit_instance == scope_instance)):
                    return False
                if explicit_program and not (
                        (current_program and explicit_program == current_program)
                        or (not current_program and explicit_program == scope_instance)):
                    return False
            # 先找当前场已有基础句（译文/降级补丁可能与它合并，而不是追加）。
            match = None
            for prior in reversed(self._recent_captions):
                if (prior.get("text") == item["text"]
                        and prior.get("speaker") == item["speaker"]
                        and abs(int(prior.get("t") or 0) - stamp) < 5000):
                    match = prior
                    break
            if match is None:
                # 场上刚清掉的字幕只留墓碑：拒绝上一场同一时间戳的重发和
                # 迟到译文，避免它们借当前场重新进入 recent。
                for retired in reversed(self._retired_captions):
                    if (retired.get("text") == item["text"]
                            and retired.get("speaker") == item["speaker"]
                            and (is_translation_patch
                                 or (raw_stamp is not None
                                     and abs(int(retired.get("t") or 0) - stamp) < 1000))):
                        return False
                item.update(extra)
                self._recent_captions.append(item)
                if len(self._recent_captions) > MAX_CAPTIONS:
                    del self._recent_captions[:len(self._recent_captions) - MAX_CAPTIONS]
                return True
            match["t"] = stamp
            match["final"] = item["final"]
            match.update(extra)
            return True

    def recent_captions(self, limit: int = 40) -> List[Dict[str, Any]]:
        limit = max(1, min(int(limit), MAX_CAPTIONS))
        with self._lock:
            return copy.deepcopy(self._recent_captions[-limit:])

    def set_frame(self, data: Any, now_ms: Optional[int] = None) -> bool:
        if not isinstance(data, dict):
            return False
        raw = data.get("jpeg")
        if not isinstance(raw, str) or not raw:
            return False
        if len(raw) > MAX_FRAME_BYTES * 2:
            return False
        try:
            blob = base64.b64decode(raw, validate=True)
        except (binascii.Error, ValueError):
            return False
        if not blob or len(blob) > MAX_FRAME_BYTES or not blob.startswith(b"\xff\xd8"):
            return False
        width = _as_int(data.get("w")) or 0
        height = _as_int(data.get("h")) or 0
        if width < 0 or height < 0 or width > 4096 or height > 4096:
            width = height = 0
        now = int(now_ms if now_ms is not None else self._clock())
        ts = _as_int(data.get("ts"))
        if ts is None:
            ts = now
        elif ts < 10 ** 12:  # 秒级时间戳统一成毫秒
            ts = int(ts * 1000)
        with self._lock:
            # A client millisecond clock can map two different frames to the same
            # externally visible ts. Keep ts as the frame identity clients compare
            # (since_ts), so a changed frame advances it by one millisecond.
            if (self._frame_ts_ms is not None and ts == self._frame_ts_ms
                    and (blob != self._frame_bytes
                         or (width, height) != self._frame_size)):
                ts = self._frame_ts_ms + 1
            self._frame_bytes = blob
            self._frame_ts_ms = ts
            self._frame_received_at_ms = now
            self._frame_size = (width, height)
            self._frame_seq += 1
        return True

    def frame_is_fresh(self, max_age_ms: int, now_ms: Optional[int] = None) -> bool:
        now = int(now_ms if now_ms is not None else self._clock())
        with self._lock:
            return bool(self._frame_bytes is not None
                        and self._frame_received_at_ms is not None
                        and now - self._frame_received_at_ms <= max_age_ms)

    def clear_live_caption_current(self) -> bool:
        """Drop the page-owned current caption without touching recent history."""
        with self._lock:
            if self._caption_current is None:
                return False
            self._caption_current = None
            return True

    def frame(self) -> tuple:
        with self._lock:
            return self._frame_bytes, self._frame_ts_ms, self._frame_size

    def frame_ts_for_identity(self, identity: Any, ts: int) -> int:
        """Return a stable ts that uniquely identifies this frame across sources."""
        value = int(ts or 0)
        with self._lock:
            if self._served_frame_identity == identity and self._served_frame_ts is not None:
                return self._served_frame_ts
            if self._served_frame_ts is not None and value <= self._served_frame_ts:
                value = self._served_frame_ts + 1
            self._served_frame_identity = identity
            self._served_frame_ts = value
            return value

    # ─── 状态变更辅助 ────────────────────────────────────────────────
    @property
    def last_non_page_revision(self) -> int:
        """Local admission fence: never serialize or treat timestamps as identity."""
        with self._lock:
            return self._last_non_page_revision

    def _bump(self, now: int, *, bound_page: bool = False) -> int:
        with self._lock:
            self._revision += 1
            if not bound_page:
                self._last_non_page_revision = self._revision
            self._updated_at = now
            return self._revision

    def _push_prev(self) -> None:
        with self._lock:
            scene = self._program.get("scene") or "avatar_live"
            data = self._program.get("data") or {}
            if _safety_program_state(scene, data):
                # 安全控制历史（panic holding / blackout / emergency_line）不进普通回切栈；
                # 否则恢复直播后的“回切画面”会把直播暂停页重新推上屏。
                return
            prev = self._program.get("prev")
            if not isinstance(prev, list):
                prev = []
                self._program["prev"] = prev
            prev.append({
                "scene": scene,
                "data": copy.deepcopy(data),
                "since": int(self._program.get("since") or self._now()),
            })
            if len(prev) > MAX_PREV:
                del prev[:len(prev) - MAX_PREV]

    def _set_program(self, scene: str, data: Dict[str, Any], now: int) -> None:
        with self._lock:
            self._program["scene"] = scene
            self._program["data"] = data
            self._program["since"] = now

    def _capture_rundown_state(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "revision": self._revision,
                "program": copy.deepcopy(self._program),
                "graphic": copy.deepcopy(self._graphic),
                "display": {key: copy.deepcopy(self._display[key])
                            for key in ("voice", "voice_theme") if key in self._display},
            }

    def _revert_failed_rundown(self, saved: Dict[str, Any], expected_revision: int,
                               now: Optional[int] = None,
                               committed: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
        """Undo a committed rundown_take that never reached the stage.

        The caller only advances the host after the stage confirms. Leaving the
        new cue in ShowState while returning 409 made the big screen show the
        next cue during a paused/offline failure and desynchronised it from the
        host. Restore the exact previous programme/graphic/voice and publish a
        fresh revision so the stage (which may already have applied the failed
        cue) rolls back with the server. Returns None if another command
        changed the live programme while the receipt was pending.
        """
        with self._lock:
            if not saved:
                return None
            if self._revision != expected_revision:
                # Private preview edits can bump the global revision without
                # touching live output; allow rollback only for that case and
                # keep the newer private preview intact.
                if (not committed or self._revision < expected_revision
                        or onair_output_signature(self.snapshot(now)) != onair_output_signature(committed)):
                    return None
            current_preview = copy.deepcopy(self._graphic.get("preview"))
            self._program = copy.deepcopy(saved["program"])
            graphic = copy.deepcopy(saved["graphic"])
            graphic["preview"] = current_preview
            self._graphic = graphic
            for key in ("voice", "voice_theme"):
                if key in saved["display"]:
                    self._display[key] = copy.deepcopy(saved["display"][key])
                else:
                    self._display.pop(key, None)
            self._updated_at = int(now if now is not None else self._clock())
            self._revision += 1
            return self.snapshot(now)

    def _safe_scene_data(self, scene: str, data: Any) -> Dict[str, Any]:
        if data is None:
            return {}
        if not isinstance(data, dict):
            return {}
        fields = SCENE_DATA_FIELDS.get(scene, ())
        out: Dict[str, Any] = (
            _rundown_binding(data) if scene in ("avatar_live", "lower_third") else {})
        for key in fields:
            if key not in data:
                continue
            value = data.get(key)
            if key == "cover_id":
                if isinstance(value, str) and re.fullmatch(r"builtin-[1-3]|[0-9a-f]{32}\.webp", value):
                    out[key] = value
                continue
            if value is None:
                out[key] = ""
                continue
            if isinstance(value, (dict, list)):
                continue
            limit = 2000 if key in ("text", "question") else 400
            out[key] = str(value).strip()[:limit]
        if (scene == "lower_third" and out.get("note") == "kunyu:title-card"
                and data.get("titleStyle") in ("spotlight", "summit")):
            out["titleStyle"] = data["titleStyle"]
        return out

    def _graphic_payload(self, raw: Any, now: int, *,
                         lenient: bool = False) -> Optional[Dict[str, Any]]:
        """把外部提交的资料层收敛成可下发/可持久化的图形对象。

        lenient=True 用于 state.json 恢复：坏字段丢弃而不是让服务启动失败。
        """
        if not isinstance(raw, dict):
            if lenient:
                return None
            raise ShowCommandError("graphic 必须是对象", 400, "invalid")
        text_raw = raw.get("text")
        if not isinstance(text_raw, str):
            if lenient:
                return None
            raise ShowCommandError("graphic.text 必须是字符串", 400, "invalid")
        text = text_raw.replace("\u200b", "")
        if len(text) > MAX_GRAPHIC_TEXT:
            if not lenient:
                raise ShowCommandError(
                    "graphic.text 超过 %d 字符" % MAX_GRAPHIC_TEXT, 400, "invalid")
            text = text[:MAX_GRAPHIC_TEXT]
        if not text.strip():
            if lenient:
                return None
            raise ShowCommandError("graphic.text 不能为空", 400, "invalid")

        title = _text(raw.get("title"), 400)
        kind = _text(raw.get("kind"), 20).lower() or "material"
        if kind not in GRAPHIC_KINDS:
            kind = "material"
        layout = _text(raw.get("layout"), 20).lower() or "side"
        if layout not in GRAPHIC_LAYOUTS:
            layout = "side"
        source = _text(raw.get("source"), 40) or "console"

        citations: List[Dict[str, Any]] = []
        raw_cites = raw.get("citations")
        if isinstance(raw_cites, list):
            for index, item in enumerate(raw_cites[:MAX_GRAPHIC_CITATIONS]):
                if not isinstance(item, dict):
                    continue
                citations.append({
                    "n": _as_int(item.get("n")) or index + 1,
                    "title": _text(item.get("title"), 200),
                    "section": _text(item.get("section"), 200),
                    "page": _text(item.get("page"), 20),
                })

        raw_page_rows = raw.get("page_rows")
        if raw_page_rows is None:
            raw_page_rows = raw.get("rows_per_page")
        page_rows = _as_int(raw_page_rows)
        if page_rows is not None:
            page_rows = max(1, min(GRAPHIC_MAX_PAGE_ROWS, page_rows))
        pages_hint = _as_int(raw.get("pages"))
        if kind == "deck":
            pages = max(1, min(MAX_GRAPHIC_PAGES, pages_hint or 1))
            page_rows = None
        elif pages_hint is not None:
            pages = max(1, min(MAX_GRAPHIC_PAGES, pages_hint))
        else:
            if page_rows is None:
                page_rows = _graphic_viewport_page_rows(
                    (self._stage_viewport or {}).get("height"))
            pages = max(1, min(MAX_GRAPHIC_PAGES,
                               _graphic_page_count(text, page_rows)))
        page = _as_int(raw.get("page")) or 1
        page = max(1, min(pages, page))
        graphic_id = _text(raw.get("id"), 64) or (
            "g-" + uuid.uuid4().hex[:12])
        graphic = {
            "id": graphic_id,
            "title": title,
            "kind": kind,
            "layout": layout,
            "text": text,
            "citations": citations,
            "page": page,
            "pages": pages,
            "source": source,
            "since": int(_as_int(raw.get("since")) or now),
        }
        if page_rows is not None:
            # 分页行数随资料冻结；舞台不再按自己的视口重新切页，避免丢行。
            graphic["page_rows"] = page_rows
        if kind == "deck" and layout == "full":
            binding = _rundown_binding(raw)
            if binding:
                graphic.update(binding)
                # A deck without its own cue may be inserted temporarily under the
                # currently confirmed on-air cue. Record that fact so graphic_take
                # can re-check the same cue instead of letting it drift across cues.
                if raw.get("temporary_cue") is True:
                    graphic["temporary_cue"] = True
        return graphic

    def _graphic_meeting(self) -> Dict[str, Any]:
        with self._lock:
            return {key: self._meeting.get(key)
                    for key in ("instance_id", "event_id", "started_at", "running")}

    def _confirmed_program_binding(self) -> Dict[str, str]:
        with self._lock:
            scene = self._program.get("scene")
            graphic = self._graphic.get("program")
            if (isinstance(graphic, dict) and graphic.get("kind") == "deck"
                    and scene in DECK_SCENES):
                return _rundown_binding(graphic)
            if scene in ("avatar_live", "lower_third"):
                data = self._program.get("data")
                return _rundown_binding(data) if isinstance(data, dict) else {}
            return {}

    def _validate_graphic_guard(self, args: Dict[str, Any], action: str,
                                graphic: Optional[Dict[str, Any]] = None) -> None:
        """Reject a deck preview/take captured before the meeting or on-air cue changed.

        Meeting reports can change without bumping revision, and a cue can advance
        while a preview is queued. Both must be pinned to the operator's snapshot.
        """
        if "expected_meeting" in args:
            expected = args.get("expected_meeting")
            if not isinstance(expected, dict):
                raise ShowCommandError("expected_meeting 必须是对象", 400, "invalid")
            if expected != self._graphic_meeting():
                raise ShowCommandError("会议已变化，请重新预览文稿", 409, "conflict")
        if "expected_program_binding" in args:
            expected = args.get("expected_program_binding")
            if not isinstance(expected, dict):
                raise ShowCommandError("expected_program_binding 必须是对象",
                                       400, "invalid")
            normalized = _rundown_binding(expected)
            if ((expected and not normalized)
                    or normalized != self._confirmed_program_binding()):
                raise ShowCommandError("播出环节已变化，请重新预览文稿", 409, "conflict")
        if action == "graphic_preview" and args.get("temporary_cue") is True:
            binding = _rundown_binding(graphic if isinstance(graphic, dict) else args)
            if not binding or binding != self._confirmed_program_binding():
                raise ShowCommandError("当前没有已确认的播出环节，请先选择归属环节",
                                       409, "conflict")

    def _restore_graphic(self, raw: Any, now: int) -> Optional[Dict[str, Any]]:
        graphic = self._graphic_payload(raw, now, lenient=True)
        if graphic is None:
            return None
        taken_at = _as_int(raw.get("taken_at")) if isinstance(raw, dict) else None
        if taken_at:
            graphic["taken_at"] = taken_at
        return graphic

    def _graphic_args(self, args: Dict[str, Any], now: int) -> Dict[str, Any]:
        raw = args.get("graphic")
        if raw is None:
            raw = args
        graphic = self._graphic_payload(raw, now)
        if graphic is None:
            raise ShowCommandError("graphic 无效", 400, "invalid")
        return graphic

    def _scene_args(self, args: Dict[str, Any]) -> tuple:
        scene = _text(args.get("scene"), 40)
        if scene not in SCENES:
            raise ShowCommandError("未知场景：%s" % (scene or "(空)"), 400, "invalid")
        data = args.get("data")
        if data is not None and not isinstance(data, dict):
            raise ShowCommandError("data 必须是对象", 400, "invalid")
        return scene, self._safe_scene_data(scene, data)

    def _safety_holding_locked(self) -> bool:
        """无封面 holding 属于安全暂停画面（带 cover_id 的是普通品牌待机）。"""
        data = self._program.get("data")
        return (self._program.get("scene") == "holding"
                and not (data.get("cover_id") if isinstance(data, dict) else None))

    def safety_hold_active(self) -> bool:
        with self._lock:
            return self._safety_holding_locked()

    def _now(self) -> int:
        return int(self._clock())

    # ─── 命令执行 ────────────────────────────────────────────────────
    def _remember(self, command_id: str, result: Dict[str, Any],
                  fingerprint: tuple) -> None:
        with self._lock:
            self._results[command_id] = copy.deepcopy(result)
            self._result_fingerprints[command_id] = fingerprint
            while len(self._results) > MAX_RESULTS:
                evicted, _ = self._results.popitem(last=False)
                self._result_fingerprints.pop(evicted, None)

    def _duplicate_result(self, command_id: str) -> Dict[str, Any]:
        with self._lock:
            stored = copy.deepcopy(self._results[command_id])
            stored["duplicate"] = True
            return stored

    @staticmethod
    def _command_fingerprint(payload: Dict[str, Any], action: str, actor: str,
                             lease_id: str, internal: bool) -> tuple:
        """Bind command_id to the full request semantics, not just its action."""
        args = payload.get("args")
        if args is None:
            args = {}
        canonical = {
            "actor": actor,
            "lease_id": lease_id,
            "expected_revision": payload.get("expected_revision"),
            "args": args,
            "confirm": payload.get("confirm"),
            "safety_after": payload.get("safety_after"),
            "request_digest": _text(payload.get("request_digest"), 128),
        }
        try:
            encoded = json.dumps(canonical, sort_keys=True, ensure_ascii=False,
                                 separators=(",", ":"), default=str)
        except (TypeError, ValueError):
            encoded = repr(canonical)
        digest = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
        return (action, actor, lease_id, bool(internal), digest)

    def _replay_error(self, action: str, lease_id: str, result: Dict[str, Any],
                      now: int) -> Optional[ShowCommandError]:
        """Reject a cached/in-flight replay whose authority or state is stale.

        A real retry (same fingerprint, lease still active, cached result still
        the current revision) remains duplicate. Replaying an old command after
        its lease expired/was taken over, or after a later command changed the
        programme, must not report the old success as current.
        """
        with self._lock:
            revision = self._revision
            lease = self.active_lease(now)
            snapshot = self.snapshot(now)
        lease_required = ShowCommandError(
            "需要有效的编导租约：请先 lease_acquire", 403, "lease_required",
            data={"revision": revision, "state": snapshot})
        if action in ("lease_acquire", "lease_takeover"):
            cached_lease = result.get("lease_id")
            if not lease or not cached_lease or lease.get("id") != cached_lease:
                return ShowCommandError(
                    "租约状态已变化，旧命令不能重放", 409, "conflict",
                    data={"revision": revision, "state": snapshot})
        elif action == "lease_release":
            if lease is not None:
                if lease.get("id") != lease_id:
                    return lease_required
                return ShowCommandError(
                    "租约状态已变化，旧命令不能重放", 409, "conflict",
                    data={"revision": revision, "state": snapshot})
        elif not lease or not lease_id or lease.get("id") != lease_id:
            return lease_required
        if action == "presenter_set":
            # Its replay path refreshes state/revision and marks a stale result
            # degraded (never an old take); keep that truthful contract.
            return None
        if result.get("revision") != revision:
            return ShowCommandError(
                "revision 已变化（当前 %d）" % revision, 409, "conflict",
                data={"revision": revision, "state": snapshot})
        return None

    def command_known(self, command_id: str) -> bool:
        """Whether command_id already has a cached/in-flight result (for upload preflight)."""
        with self._lock:
            return command_id in self._results or command_id in self._inflight

    async def execute(self, payload: Dict[str, Any], *,
                      deliver: Any = None,
                      executor: Optional[Callable[[str, Dict[str, Any]], Any]] = None,
                      now_ms: Optional[int] = None,
                      internal: bool = False,
                      prepare: Optional[Callable[[Dict[str, Any], str], Any]] = None) -> Dict[str, Any]:
        """执行一条控制面命令；返回契约中的 data 对象。

        - duplicate / 并发同 command_id：仅同请求指纹且租约/结果版本仍有效时
          返回首次结果（duplicate=true）；过期或被接管的旧重放按错误拒绝；
        - 业务错误抛 ShowCommandError（HTTP 由 show_routes 翻译）；
        - deliver 提供 online()/push_state()/send_command()，可为 None（纯状态机测试）。
        """
        now = int(now_ms if now_ms is not None else self._clock())
        if not isinstance(payload, dict):
            raise ShowCommandError("expected a JSON object", 400, "invalid")
        command_id = payload.get("command_id")
        if not isinstance(command_id, str) or not command_id.strip():
            raise ShowCommandError("command_id is required", 400, "invalid")
        command_id = command_id.strip()
        if len(command_id) > MAX_COMMAND_ID:
            raise ShowCommandError("command_id exceeds %d chars" % MAX_COMMAND_ID,
                                   400, "invalid")
        action = _text(payload.get("action"), 40)
        actor = _text(payload.get("actor"), 80) or "anonymous"
        lease_id = _text(payload.get("lease_id"), 128)
        fingerprint = self._command_fingerprint(payload, action, actor, lease_id, internal)

        if action in INTERNAL_ACTIONS and not internal:
            error = ShowCommandError("不支持的动作：%s" % action, 400, "invalid")
            self._audit(self._audit_record(payload, action, actor, command_id,
                                           "error", error=error))
            raise error
        with self._lock:
            muted = bool(self._audio["muted"])
            safety_holding = self._safety_holding_locked()
        if action in ("say_text", "audio_upload") and (muted or safety_holding):
            error = ShowCommandError(
                "现场已静音，不能发起播报" if muted else "安全画面中不能发起播报",
                409, "safety_hold")
            self._audit(self._audit_record(payload, action, actor, command_id,
                                           "error", error=error))
            raise error

        duplicate_error = None
        inflight_error = None
        duplicate_result = None
        inflight = None
        with self._lock:
            if command_id in self._results:
                if self._result_fingerprints.get(command_id) != fingerprint:
                    duplicate_error = ShowCommandError("command_id 已用于其它请求",
                                                       409, "command_id_reused")
                else:
                    duplicate_result = self._duplicate_result(command_id)
            else:
                inflight = self._inflight.get(command_id)
                if (inflight is not None
                        and self._inflight_fingerprints.get(command_id) != fingerprint):
                    inflight_error = ShowCommandError("command_id 已用于其它请求",
                                                      409, "command_id_reused")
                    inflight = None
        if duplicate_error is not None:
            self._audit(self._audit_record(payload, action, actor, command_id,
                                           "error", error=duplicate_error))
            raise duplicate_error
        if inflight_error is not None:
            self._audit(self._audit_record(payload, action, actor, command_id,
                                           "error", error=inflight_error))
            raise inflight_error
        if duplicate_result is not None:
            replay_error = self._replay_error(action, lease_id, duplicate_result, now)
            if replay_error is not None:
                self._audit(self._audit_record(payload, action, actor, command_id,
                                               "error", error=replay_error))
                raise replay_error
            result = duplicate_result
            if action == "presenter_set":
                result = self._current_presenter_replay(result)
            self._audit(self._audit_record(payload, action, actor, command_id,
                                           "ok", duplicate=True, result=result))
            return result
        if inflight is not None:
            # Cancelling a waiter must not cancel the shared in-flight result;
            # shield it so the primary set_result cannot raise InvalidStateError.
            result = await asyncio.shield(inflight)
            result = copy.deepcopy(result)
            fresh_now = int(now_ms if now_ms is not None else self._clock())
            replay_error = self._replay_error(action, lease_id, result, fresh_now)
            if replay_error is not None:
                self._audit(self._audit_record(payload, action, actor, command_id,
                                               "error", error=replay_error))
                raise replay_error
            result["duplicate"] = True
            if action == "presenter_set":
                result = self._current_presenter_replay(result)
            self._audit(self._audit_record(payload, action, actor, command_id,
                                           "ok", duplicate=True, result=result))
            return result

        loop = asyncio.get_running_loop()
        fut: asyncio.Future = loop.create_future()
        with self._lock:
            self._inflight[command_id] = fut
            self._inflight_fingerprints[command_id] = fingerprint
        try:
            result = await self._execute_new(payload, command_id, action, actor,
                                             deliver, executor, now, internal,
                                             prepare, fingerprint)
            self._remember(command_id, result, fingerprint)
            if not fut.done():
                fut.set_result(result)
            return result
        except BaseException as exc:
            if not fut.done():
                with self._lock:
                    cached = self._results.get(command_id)
                if isinstance(exc, asyncio.CancelledError) and cached is not None:
                    # A committed command interrupted while awaiting its ack stays
                    # replayable for any concurrent duplicate waiter.
                    fut.set_result(copy.deepcopy(cached))
                else:
                    fut.set_exception(exc)
                    fut.add_done_callback(self._consume_future)
            raise
        finally:
            with self._lock:
                if self._inflight.get(command_id) is fut:
                    self._inflight.pop(command_id, None)
                    self._inflight_fingerprints.pop(command_id, None)
                self._pending_output_cuts.pop(command_id, None)

    @staticmethod
    def _consume_future(fut: asyncio.Future) -> None:
        try:
            if not fut.cancelled():
                fut.exception()
        except Exception:
            pass

    @staticmethod
    def _guarded_material(args):
        return (isinstance(args, dict) and "graphic" not in args
                and args.get("kind") == "material" and "expected_material_meeting" in args)

    def _audit_record(self, payload: Dict[str, Any], action: str, actor: str,
                      command_id: str, status: str, *, duplicate: bool = False,
                      result: Optional[Dict[str, Any]] = None,
                      error: Optional[ShowCommandError] = None) -> Dict[str, Any]:
        args = payload.get("args")
        cleaned_args = _clean(args) if isinstance(args, dict) else {}
        if action == "graphic_preview" and self._guarded_material(args):
            # A rejected late KB preview must not disclose a previous answer in audit.
            cleaned_args = {"kind": "material"}
        if isinstance(cleaned_args, dict):
            # 文本类参数在审计里截断，避免审计文件被长台词撑大
            for key in ("text", "question", "note"):
                if isinstance(cleaned_args.get(key), str):
                    cleaned_args[key] = cleaned_args[key][:1000]
        with self._lock:
            item: Dict[str, Any] = {
                "command_id": command_id,
                "actor": actor,
                "action": action or "(空)",
                "args": cleaned_args,
                "lease_id": _text(payload.get("lease_id"), 128) or None,
                "status": status,
                "duplicate": bool(duplicate),
            }
            if result is not None:
                ack = result.get("ack") if isinstance(result.get("ack"), dict) else {}
                item.update({
                    "revision": result.get("revision", self._revision),
                    "degraded": bool(result.get("degraded")),
                    "ack": copy.deepcopy(ack),
                })
                if action == "lease_takeover" and "previous_actor" in result:
                    item["previous_actor"] = result["previous_actor"]
            if error is not None:
                item.update({"code": error.code, "message": error.message,
                             "revision": self._revision})
        return item

    def _committed_interruption_result(self, payload: Dict[str, Any], action: str,
                                       actor: str, command_id: str,
                                       commit: Dict[str, Any], internal: bool,
                                       fingerprint: tuple,
                                       error: str = "cancelled_during_ack") -> Dict[str, Any]:
        """Build, audit and cache the result when a committed command is interrupted."""
        snapshot = commit.get("snapshot") or self.snapshot()
        result: Dict[str, Any] = {
            "revision": snapshot["revision"],
            "state": snapshot,
            "duplicate": False,
            "degraded": True,
            "ack": {
                "stage_online": bool(commit.get("online")),
                "delivered": False,
                "acked": False,
                "effect_ms": None,
                "error": error,
            },
            "cancelled_during_ack": True,
        }
        if not commit.get("persisted", True):
            result["persisted"] = False
        for key, value in (commit.get("extra") or {}).items():
            if key not in _RESERVED_RESULT_KEYS and key not in result:
                result[key] = copy.deepcopy(value)
        record = self._audit_record(payload, action, actor, command_id,
                                    "ok", result=result)
        record["cancelled_during_ack"] = True
        self._audit(record)
        self._remember(command_id, result, fingerprint)
        return result

    async def _execute_new(self, payload: Dict[str, Any], command_id: str,
                           action: str, actor: str, deliver: Any,
                           executor: Optional[Callable], now: int,
                           internal: bool,
                           prepare: Optional[Callable] = None,
                           fingerprint: Optional[tuple] = None) -> Dict[str, Any]:
        if fingerprint is None:
            lease_id = _text(payload.get("lease_id"), 128)
            fingerprint = self._command_fingerprint(payload, action, actor,
                                                    lease_id, internal)
        commit: Dict[str, Any] = {}
        try:
            result = await self._run_command(payload, command_id, action, actor,
                                             deliver, executor, now, internal,
                                             prepare, commit=commit)
        except ShowCommandError as exc:
            self._audit(self._audit_record(payload, action, actor, command_id,
                                           "error", error=exc))
            raise
        except asyncio.CancelledError:
            if commit.get("committed"):
                self._committed_interruption_result(
                    payload, action, actor, command_id, commit, internal, fingerprint)
            raise
        except BaseException as exc:
            if commit.get("committed"):
                self._committed_interruption_result(
                    payload, action, actor, command_id, commit, internal,
                    fingerprint, error=str(exc)[:200] or "cancelled_during_ack")
            raise
        self._audit(self._audit_record(payload, action, actor, command_id,
                                       "ok", result=result))
        return result

    def _safety_after_allowed(self, after: Dict[str, Any], expected: int,
                              actor: str, lease_id: str, deliver: Any) -> bool:
        """Only the same in-flight output command in this lease/meeting may be preempted."""
        with self._lock:
            if self._pending_host_cut and self._pending_host_cut(after, actor, lease_id, deliver):
                return True
            command_id = after.get("command_id")
            if not isinstance(command_id, str):
                return False
            pending = self._pending_output_cuts.get(command_id)
            if not pending or pending.get("action") not in PENDING_CUT_ACTIONS:
                return False
            future = self._inflight.get(command_id)
            if future is None or future.done() or future.cancelled():
                return False
            if pending.get("deliver") is not deliver:
                return False
            if pending.get("actor") != actor or pending.get("lease_id") != lease_id:
                return False
            if pending.get("meeting") != self._host_meeting_stamp():
                return False
            # Calling _control_run_stamp may rotate/bump on a live-host boundary;
            # compare revision again after it so a stale crossing cannot rebase.
            if pending.get("control_run") != self._control_run_stamp():
                return False
            if not (pending.get("expected") == expected
                    and pending.get("revision") == after.get("revision") == self._revision
                    and self._revision == expected + 1):
                return False
            pending["preempted"] = True
            return True

    async def _run_command(self, payload: Dict[str, Any], command_id: str,
                           action: str, actor: str, deliver: Any,
                           executor: Optional[Callable], now: int,
                           internal: bool,
                           prepare: Optional[Callable] = None,
                           commit: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        if not action:
            raise ShowCommandError("action is required", 400, "invalid")
        if action not in ALLOWED_ACTIONS or (action in INTERNAL_ACTIONS and not internal):
            raise ShowCommandError("不支持的动作：%s" % action, 400, "invalid")
        args = payload.get("args")
        if args is None:
            args = {}
        if not isinstance(args, dict):
            raise ShowCommandError("args 必须是对象", 400, "invalid")

        lease_id = _text(payload.get("lease_id"), 128)
        is_lease_action = action in LEASE_ACTIONS
        expected = None

        # All synchronous reads/writes are serialized with worker-thread
        # snapshots (e.g. deck deletion's reference check). Never await while
        # holding this RLock; prepare/effects/delivery happen below.
        with self._lock:
            if action in ("lease_renew", "lease_release"):
                lease = self.active_lease(now)
                if not lease or not lease_id or lease_id != lease.get("id"):
                    raise ShowCommandError("需要有效的编导租约：请先 lease_acquire",
                                           403, "lease_required",
                                           data={"revision": self._revision,
                                                 "state": self.snapshot(now)})
            if not is_lease_action:
                expected = payload.get("expected_revision")
                if expected is None:
                    raise ShowCommandError("expected_revision is required", 400, "invalid")
                if isinstance(expected, bool) or not isinstance(expected, int):
                    raise ShowCommandError("expected_revision must be an integer",
                                           400, "invalid")
                lease = self.active_lease(now)
                if not lease or not lease_id or lease_id != lease.get("id"):
                    raise ShowCommandError("需要有效的编导租约：请先 lease_acquire",
                                           403, "lease_required",
                                           data={"revision": self._revision,
                                                 "state": self.snapshot(now)})
                # A safety gesture can arrive after its own output command committed
                # but before its receipt returned. No other operation can name a
                # second revision, and only that same command can be superseded.
                cut = action == "panic" and not args or action == "program_set" and args == {"scene": "blackout"}
                after = payload.get("safety_after")
                if (cut and expected + 1 == self._revision and isinstance(after, dict)
                        and type(after.get("revision")) is int and after["revision"] == self._revision
                        and self._safety_after_allowed(after, expected, actor, lease_id, deliver)):
                    expected = after["revision"]
                if expected != self._revision:
                    raise ShowCommandError("revision 已变化（当前 %d）" % self._revision,
                                           409, "conflict",
                                           data={"revision": self._revision,
                                                 "state": self.snapshot(now)})

        if prepare is not None:
            # Runs only for a new command that passed idempotency, lease and
            # revision checks (e.g. resolve deck metadata before preview).
            prepared_meeting = self._host_meeting_stamp()
            prepared = prepare(payload, action)
            if asyncio.iscoroutine(prepared) or isinstance(prepared, asyncio.Future):
                await prepared
            # Async preparation (e.g. deck meta) yields to other commands. The
            # earlier checks are stale by now: revalidate before mutating so a
            # slower older selection cannot overwrite a newer preview.
            with self._lock:
                fresh_now = max(now, int(self._clock()))
                if not is_lease_action:
                    lease = self.active_lease(fresh_now)
                    if not lease or not lease_id or lease_id != lease.get("id"):
                        raise ShowCommandError("需要有效的编导租约：请先 lease_acquire", 403,
                                               "lease_required",
                                               data={"revision": self._revision,
                                                     "state": self.snapshot(fresh_now)})
                    if expected != self._revision:
                        raise ShowCommandError("revision 已变化（当前 %d）" % self._revision,
                                               409, "conflict",
                                               data={"revision": self._revision,
                                                     "state": self.snapshot(fresh_now)})
                if self._host_meeting_stamp() != prepared_meeting:
                    raise ShowCommandError("会议已变化，请核对后再操作。", 409, "conflict",
                                           data={"revision": self._revision,
                                                 "state": self.snapshot(fresh_now)})

        mutated = False
        effect_result: Optional[Dict[str, Any]] = None
        extra: Dict[str, Any] = {}
        effect_request = None
        presenter_request = None
        revoke_lane_before_effect = False

        with self._lock:
            rundown_saved = self._capture_rundown_state() if action == "rundown_take" and internal else None
            if action == "lease_acquire":
                ttl = self._lease_ttl(args.get("ttl_sec"))
                current = self.active_lease(now)
                requested = lease_id or _text(args.get("lease_id"), 128)
                if current and (not requested or requested != current.get("id")):
                    raise ShowCommandError(
                        "租约已被 %s 持有" % current.get("actor"), 409, "lease_held",
                        data={"revision": self._revision, "state": self.snapshot(now),
                              "lease": current})
                plan = self._lease_plan_arg(args)
                if current:
                    current["expires_at"] = now + int(ttl * 1000)
                    current["heartbeat_at"] = now
                    if plan:
                        current["rundown_id"] = plan
                    self._lease = current
                else:
                    self._lease = self._new_lease(actor, now, ttl, rundown_id=plan)
                self._updated_at = now
                extra["lease_id"] = self._lease["id"]

            elif action == "lease_takeover":
                expected_id = args.get("expected_lease_id")
                if not isinstance(expected_id, str) or not expected_id.strip():
                    raise ShowCommandError("expected_lease_id is required", 400, "invalid")
                # 读取与替换之间不让出事件循环，确保确认针对当前有效租约。
                current = self.active_lease(now)
                if not current or expected_id != current["id"]:
                    raise ShowCommandError(
                        "编导租约已变化，请重新确认", 409, "lease_changed",
                        data={"revision": self._revision, "state": self.snapshot(now)})
                ttl = self._lease_ttl(args.get("ttl_sec"))
                self._lease = self._new_lease(actor, now, ttl,
                                              rundown_id=self._lease_plan_arg(args))
                self._updated_at = now
                extra["lease_id"] = self._lease["id"]
                extra["previous_actor"] = current["actor"]

            elif action == "lease_renew":
                lease = self.active_lease(now)
                # 上方校验已保证租约有效且 lease_id 匹配。
                ttl = self._lease_ttl(args.get("ttl_sec"))
                lease["expires_at"] = now + int(ttl * 1000)
                lease["heartbeat_at"] = now
                plan = self._lease_plan_arg(args)
                if plan:
                    lease["rundown_id"] = plan
                self._lease = lease
                self._updated_at = now
                extra["lease_id"] = lease["id"]

            elif action == "lease_release":
                lease = self.active_lease(now)
                self._lease = None
                self._updated_at = now
                extra["lease_id"] = lease.get("id") if lease else lease_id or None

            elif action == "preview_set":
                scene, data = self._scene_args(args)
                self._preview = {"scene": scene, "data": data}
                # Sending a programme scene to Preview supersedes a staged full-screen deck,
                # never the deck already on the stage.
                if (_rundown_binding(data) and (self._graphic.get("preview") or {}).get("kind") == "deck"
                        and (self._graphic["preview"].get("layout") or "") == "full"):
                    self._graphic["preview"] = None
                if (args.get("compose_deck_preview") is True and scene not in DECK_SCENES
                        and (self._graphic.get("preview") or {}).get("kind") == "deck"):
                    # The operator explicitly queued a new incompatible scene AFTER
                    # the deck. Drop only the draft graphic, not the live document.
                    self._graphic["preview"] = None
                self._bump(now)
                mutated = True

            elif action == "rundown_take":
                # Only the meeting-bound route can derive this composite from its saved plan.
                # Never flash an intermediate scene or disturb another private Preview.
                if self._program["scene"] not in DECK_SCENES or self._audio["muted"]:
                    raise ShowCommandError("请先解除暂停或静音，再推进环节。", 409, "safety_hold")
                scene, data = self._scene_args(args)
                if scene not in DECK_SCENES or not _rundown_binding(data):
                    raise ShowCommandError("环节画面未绑定节目单。", 400, "invalid")
                graphic = None
                if args.get("graphic") is not None:
                    graphic = self._graphic_args(args, now)
                    if (graphic["kind"] != "deck" or graphic["layout"] != "full" or
                            _rundown_binding(graphic) != _rundown_binding(data)):
                        raise ShowCommandError("演示文稿未绑定当前环节。", 400, "invalid")
                    graphic["taken_at"] = now
                self._push_prev()
                self._set_program(scene, data, now)
                host_voice = _text(args.get("voice"), 64)
                if host_voice and HOST_VOICE_RE.fullmatch(host_voice):
                    self._display["voice"] = host_voice
                    theme = _text(args.get("voice_theme"), 12)
                    self._display["voice_theme"] = (
                        theme if theme in ("male", "female") else cue_voice.voice_theme(host_voice))
                old = self._graphic.get("program")
                if graphic and old and old.get("kind") == "deck" and old["id"] != graphic["id"]:
                    self._graphic["previous_deck"] = copy.deepcopy(old)
                else:
                    self._graphic.pop("previous_deck", None)
                self._graphic["program"] = graphic
                self._bump(now)
                mutated = True

            elif action == "take":
                preview = copy.deepcopy(self._preview)
                self._push_prev()
                self._set_program(preview.get("scene") or "avatar_live",
                                  copy.deepcopy(preview.get("data") or {}), now)
                # A title card or bound avatar cue may explicitly replace the current deck.
                preview_data = preview.get("data") or {}
                takes_full_scene = (preview.get("scene") == "lower_third"
                                    and preview_data.get("note") == "kunyu:title-card") or (
                                        preview.get("scene") == "avatar_live" and _rundown_binding(preview_data))
                if (args.get("replace_deck") is True and takes_full_scene
                        and (self._graphic.get("program") or {}).get("kind") == "deck"):
                    deck = self._graphic["program"]
                    staged = self._graphic.get("preview") or {}
                    if (staged.get("id") == deck.get("id")
                            and (staged.get("page") == deck.get("page")
                                 or int(staged.get("since") or 0) <= int(deck.get("taken_at") or 0))):
                        self._graphic["preview"] = None
                    self._graphic["program"] = None
                    self._graphic.pop("previous_deck", None)
                self._bump(now)
                mutated = True

            elif action == "program_set":
                scene, data = self._scene_args(args)
                confirm = _as_bool(args.get("confirm"))
                if confirm is None:
                    confirm = _as_bool(payload.get("confirm"))
                if scene not in SAFE_PROGRAM_SCENES and confirm is not True:
                    raise ShowCommandError(
                        "切到 %s 需要 confirm=true 二次确认" % scene,
                        400, "confirm_required")
                self._push_prev()
                self._set_program(scene, data, now)
                self._bump(now)
                mutated = True

            elif action == "rollback":
                prev = self._program.get("prev")
                if not isinstance(prev, list):
                    prev = []
                index = len(prev) - 1
                while index >= 0:
                    entry = prev[index]
                    if (isinstance(entry, dict)
                            and not _safety_program_state(entry.get("scene") or "avatar_live",
                                                          entry.get("data"))):
                        break
                    index -= 1
                if index < 0:
                    raise ShowCommandError("没有可回退的普通画面", 400, "invalid")
                entry = prev[index]
                del prev[index:]
                self._set_program(entry.get("scene") or "avatar_live",
                                  copy.deepcopy(entry.get("data") or {}), now)
                self._bump(now)
                mutated = True

            elif action == "panic":
                title = _text(args.get("title"), 200) or "直播暂停"
                text = _text(args.get("text"), 2000) or "现场信号调整中，请稍候。"
                self._push_prev()
                self._set_program("holding", {"title": title, "text": text}, now)
                self._audio["muted"] = True
                self._captions["visible"] = False
                # 安全画面是最高优先级：图形层也必须下屏，不能压在“直播暂停”上。
                self._graphic.pop("previous_deck", None)
                self._graphic["program"] = None
                self._bump(now)
                mutated = True

            elif action == "recover":
                self._push_prev()
                self._set_program("avatar_live", {}, now)
                self._audio["muted"] = False
                self._captions["visible"] = True
                if self._captions["mode"] == "off":
                    self._captions["mode"] = "all"
                self._bump(now)
                mutated = True

            elif action == "captions_set":
                visible_present = "visible" in args
                mode_present = "mode" in args
                if not visible_present and not mode_present:
                    raise ShowCommandError("captions_set 需要 visible 或 mode", 400, "invalid")
                # Validate every field before writing either: a rejected command
                # must leave the whole snapshot and revision untouched.
                visible = None
                if visible_present:
                    visible = _as_bool(args.get("visible"))
                    if visible is None:
                        raise ShowCommandError("visible 必须是布尔值", 400, "invalid")
                mode = None
                if mode_present:
                    mode = _text(args.get("mode"), 20)
                    if mode not in CAPTION_MODES:
                        raise ShowCommandError("mode 必须是 all/host_only/off",
                                               400, "invalid")
                resulting_visible = visible if visible_present else self._captions["visible"]
                if self._safety_holding_locked() and resulting_visible:
                    raise ShowCommandError("安全静音中，不能打开字幕，请先退出安全画面",
                                           409, "safety_hold")
                if visible_present:
                    self._captions["visible"] = visible
                if mode_present:
                    self._captions["mode"] = mode
                self._bump(now)
                mutated = True

            elif action == "audio_set":
                muted = _as_bool(args.get("muted"))
                if muted is None:
                    raise ShowCommandError("muted 必须是布尔值", 400, "invalid")
                if not muted and self._safety_holding_locked():
                    raise ShowCommandError("安全静音中，请先退出安全画面", 409, "safety_hold")
                self._audio["muted"] = muted
                self._bump(now)
                mutated = True

            elif action == "presenter_set":
                presenter = args.get("presenter")
                if presenter not in ("native", "a924-glide-b") or args.get("confirm") is not True:
                    raise ShowCommandError("请确认所选主持形象", 400, "invalid")
                if args.get("take_preview") is True:
                    # Never unmask the previous presenter between TAKE and a mode switch.
                    source = self._covered_host_source()
                    if (not source or not callable(getattr(deliver, "push_confirmed_output", None))
                            or args.get("sessionid") != source[0] or args.get("control_run") != self._control_run_stamp()
                            or args.get("meeting_instance") != self.meeting_instance_id()
                            or presenter == self._display.get("presenter", "a924-glide-b")):
                        raise ShowCommandError("待机画面、待播或连接已变化，请核对", 409, "scene_conflict")
                    presenter_request = (presenter, source, True)
                else:
                    if (self._program["scene"] not in ("avatar_live", "lower_third")
                            or self._program.get("data", {}).get("note") == "kunyu:title-card"
                            or (self._graphic.get("program") or {}).get("kind") == "deck"
                            or (self._graphic.get("program") or {}).get("layout") == "full"):
                        raise ShowCommandError("请先切回主持画面", 409, "scene_conflict")
                    if not self._deliver_online(deliver):
                        raise ShowCommandError("主舞台尚未连接", 409, "stage_offline")
                    presenter_request = (presenter, None, False)

            elif action == "display_set":
                bigscreen = _as_bool(args.get("bigscreen"))
                if bigscreen is None:
                    raise ShowCommandError("bigscreen 必须是布尔值", 400, "invalid")
                self._display["bigscreen"] = bigscreen
                self._bump(now)
                mutated = True

            elif action == "graphic_preview":
                if self._guarded_material(args):
                    # Meeting changes need not bump revision. Compare on receipt, after
                    # the normal lease + revision checks, before writing any preview.
                    current = {key: self._meeting.get(key)
                               for key in ("instance_id", "event_id", "started_at", "running")}
                    if args["expected_material_meeting"] != current:
                        raise ShowCommandError("会议已变化，请重新检索本场资料", 409, "conflict")
                graphic = self._graphic_args(args, now)
                self._validate_graphic_guard(args, "graphic_preview", graphic)
                self._graphic["preview"] = graphic
                if (args.get("compose_deck_preview") is True and graphic["kind"] == "deck"
                        and self._preview["scene"] not in DECK_SCENES
                        and self._program["scene"] in DECK_SCENES):
                    # Rollback deliberately leaves scene preview untouched. When a
                    # director now stages a deck, use the compatible live scene as
                    # its preview base; do not re-TAKE yesterday's holding slide.
                    self._preview = self._restore_preview(self._program)
                self._bump(now)
                mutated = True

            elif action == "graphic_take":
                preview = self._graphic.get("preview")
                if not isinstance(preview, dict):
                    raise ShowCommandError("预览没有屏幕资料，先应用预览",
                                           400, "invalid")
                self._validate_graphic_guard(args, "graphic_take", preview)
                if preview.get("temporary_cue") is True:
                    binding = _rundown_binding(preview)
                    if not binding or binding != self._confirmed_program_binding():
                        raise ShowCommandError("播出环节已变化，请重新选择或关联环节",
                                               409, "conflict")
                if _safety_program_state(self._program["scene"], self._program.get("data")):
                    raise ShowCommandError("安全画面中不能上屏资料，请先恢复正常播出场景",
                                           409, "unsafe_scene")
                if preview.get("kind") == "deck" and self._program["scene"] not in DECK_SCENES:
                    raise ShowCommandError("先恢复正常播出场景，再上屏 PPT", 409, "unsafe_scene")
                old = self._graphic.get("program")
                if old and old.get("kind") == "deck" and preview["id"] != old["id"]:
                    self._graphic["previous_deck"] = copy.deepcopy(old)
                program = copy.deepcopy(preview)
                program["taken_at"] = now
                program["since"] = now
                self._graphic["program"] = program
                self._bump(now)
                mutated = True

            elif action == "deck_back":
                old, current = self._graphic.get("previous_deck"), self._graphic.get("program")
                if (not old or not current or current.get("kind") != "deck"
                        or self._program["scene"] not in DECK_SCENES):
                    raise ShowCommandError("当前不能回切文稿", 409, "invalid")
                self._graphic["previous_deck"], self._graphic["program"] = current, old
                self._bump(now)
                mutated = True

            elif action == "graphic_clear":
                target = _text(args.get("target"), 20).lower() or "program"
                if target not in ("program", "preview", "all"):
                    raise ShowCommandError("target 必须是 program/preview/all",
                                           400, "invalid")
                if target in ("program", "all"):
                    self._graphic.pop("previous_deck", None)
                    self._graphic["program"] = None
                if target in ("preview", "all"):
                    self._graphic["preview"] = None
                self._bump(now)
                mutated = True

            elif action == "graphic_page":
                target = _text(args.get("target"), 20).lower() or "program"
                if target not in ("program", "preview"):
                    raise ShowCommandError("target 必须是 program/preview",
                                           400, "invalid")
                graphic = self._graphic.get(target)
                if not isinstance(graphic, dict):
                    raise ShowCommandError("当前没有可翻页的资料", 400, "invalid")
                if target == "program" and graphic.get("kind") == "deck" and self._program["scene"] not in DECK_SCENES:
                    raise ShowCommandError("当前场景不可翻页", 409, "unsafe_scene")
                page = _as_int(args.get("page"))
                if page is None:
                    raise ShowCommandError("page 必须是整数", 400, "invalid")
                pages = max(1, _as_int(graphic.get("pages")) or 1)
                page = max(1, min(page, pages))
                if graphic.get("page") != page:
                    graphic["page"] = page
                    self._bump(now, bound_page=bool(
                        target == "program" and graphic.get("kind") == "deck"
                        and graphic.get("layout") == "full" and _rundown_binding(graphic)))
                    mutated = True

            elif action == "avatar_start":
                self._avatar["desired"] = "connected"
                self._avatar_intent_revision = self._bump(now)
                mutated = True

            elif action == "avatar_stop":
                self._avatar["desired"] = "disconnected"
                self._avatar_intent_revision = self._bump(now)
                mutated = True

            elif action == "avatar_reconnect":
                self._avatar["desired"] = "connected"
                self._avatar_intent_revision = self._bump(now)
                mutated = True

            elif action in ("record_start", "record_stop"):
                # 此处受理命令，不把期望值冒充实际录制状态；确认后由 ACK/舞台上报写入。
                self._bump(now)
                mutated = True

            elif action == "captions_clear":
                self._clear_live_captions_locked()
                self._bump(now)
                mutated = True

            elif action == "say_text":
                if self._audio["muted"] or self._safety_holding_locked():
                    raise ShowCommandError("安全静音中，不能发起播报", 409, "safety_hold")
                raw_text = args.get("text")
                text = _text(raw_text, MAX_TEXT + 1)
                if not text:
                    raise ShowCommandError("text is required", 400, "invalid")
                if isinstance(raw_text, str) and len(raw_text) > MAX_TEXT:
                    raise ShowCommandError("text exceeds %d characters" % MAX_TEXT,
                                           400, "invalid")
                kind = _text(args.get("type"), 20).lower() or "echo"
                if kind not in ("echo", "chat"):
                    raise ShowCommandError("type must be echo or chat", 400, "invalid")
                interrupt = _as_bool(args.get("interrupt")) if "interrupt" in args else False
                if interrupt is None:
                    raise ShowCommandError("interrupt 必须是布尔值", 400, "invalid")
                if interrupt:
                    self._cue_epoch += 1
                effect_request = (action, {"text": text, "type": kind,
                                           "interrupt": bool(interrupt)})

            elif action == "interrupt":
                self._cue_epoch += 1
                revoke_lane_before_effect = True
                effect_request = (action, {})

            elif action == "audio_upload":
                if self._audio["muted"] or self._safety_holding_locked():
                    raise ShowCommandError("安全静音中，不能发起播报", 409, "safety_hold")
                effect_request = (action, args)

        # ── async effects never hold the state RLock ────────────────
        if presenter_request is not None:
            presenter, source, covered = presenter_request
            if covered:
                return await self._confirm_presenter(presenter, lease_id, expected, deliver,
                                                     source, command_id, actor)
            return await self._confirm_presenter(presenter, lease_id, expected, deliver)

        lane = getattr(deliver, "stage_audio", None)
        if revoke_lane_before_effect and lane is not None:
            lane.revoke()
        if effect_request is not None:
            effect_action, effect_args = effect_request
            effect_result = await self._invoke_effect(executor, effect_action, effect_args)

        # Invalidate reminders before yielding; cancelling survives unmute/reconnect.
        with self._lock:
            invalidate_lane = (action in ("lease_release", "lease_takeover", "panic")
                               or (action == "audio_set" and self._audio["muted"]))
            if invalidate_lane:
                self._cue_epoch += 1
        if invalidate_lane and lane is not None:
            lane.revoke()
        if action == "panic" and executor is not None:
            # Safety must not depend on the avatar helper: best effort only.
            try:
                await self._invoke_effect(executor, "panic", {})
            except Exception:  # noqa: BLE001
                logger.debug("[SHOW] panic speech flush failed", exc_info=True)

        if effect_result:
            for key, value in effect_result.items():
                if key not in _RESERVED_RESULT_KEYS:
                    extra[key] = value

        # 控制面变更先落盘，再下发舞台；重启后 revision 与节目不会回退。
        # 租约/服务端动作也落盘（内容不含租约），保证 state.json 与最近一次
        # 被接受的命令同步更新。落盘失败不阻断控制面（可用性优先），但必须在
        # 回执里如实标记 persisted=false，避免“成功”掩盖磁盘状态滞后。
        persisted = self.save_state()

        snapshot = self.snapshot(now)
        online = self._deliver_online(deliver)
        if commit is not None:
            # The state is authoritative from here on; any interruption while
            # acknowledging still has to be audited and cached for replay.
            commit.update({
                "committed": True,
                "snapshot": snapshot,
                "online": online,
                "extra": copy.deepcopy(extra),
                "persisted": persisted,
            })
        if lane is not None and action in LEASE_ACTIONS and lane.ws is not None:
            await lane.sync_lease()
        degraded = False
        if (mutated and action in PENDING_CUT_ACTIONS
                and snapshot["revision"] == expected + 1):
            with self._lock:
                self._pending_output_cuts[command_id] = {
                    "action": action,
                    "actor": actor,
                    "lease_id": lease_id,
                    "expected": expected,
                    "revision": snapshot["revision"],
                    "meeting": self._host_meeting_stamp(),
                    "control_run": self._control_run_stamp(),
                    "deliver": deliver,
                }
        if mutated:
            action_is_stage = action in STAGE_ACTIONS
            # The bridge also fans out state to read-only audience screens;
            # their updates must not depend on the main stage being online.
            on_air = (action in {"rundown_take", "take", "rollback", "program_set", "graphic_take", "deck_back"} or
                      (action in {"graphic_page", "graphic_clear"} and _text(args.get("target"), 20).lower() != "preview"))
            receipt = getattr(deliver, "push_confirmed_output", None)
            if action == "rundown_take":
                receipt = getattr(deliver, "push_confirmed_rundown", receipt)
            if on_air and callable(receipt):
                ack_meta = await receipt(snapshot)
                degraded = not (ack_meta["delivered"] and ack_meta["acked"] and not ack_meta["error"])
            else:
                pushed = await self._deliver_push(deliver, snapshot)
            if on_air:
                if not callable(receipt):
                    ack_meta = {"stage_online": online, "delivered": bool(pushed), "acked": False,
                                "effect_ms": None, "error": "主舞台未确认当前画面" if pushed else None}
                    degraded = True
            elif action_is_stage:
                if online:
                    with self._lock:
                        audio_superseded = (action == "audio_set"
                                            and self._audio["muted"] != snapshot["audio"]["muted"])
                        avatar_superseded = (action in ("avatar_start", "avatar_reconnect", "avatar_stop")
                                             and self._avatar_intent_revision != snapshot["revision"])
                    if audio_superseded:
                        # A newer audio decision (e.g. PANIC) won during push_state.
                        # Never send its opposite or wait for its ACK.
                        ack = {"stage_online": True, "delivered": False, "acked": False,
                               "effect_ms": None, "error": "音频指令已被更新的状态取代"}
                    elif avatar_superseded:
                        # An old close must never reach a stage that has since restarted.
                        ack = {"stage_online": True, "delivered": False, "acked": False,
                               "effect_ms": None, "error": "数字人连接指令已被更新的状态取代"}
                    else:
                        stage_args = _clean(args) or {}
                        if action == "audio_set" and args.get("restore_stage_output") is True:
                            # Bind this explicit restore to the lease the backend actually verified.
                            stage_args["lease_id"] = lease_id
                        ack = await self._deliver_command(deliver, action,
                                                          stage_args,
                                                          snapshot["revision"])
                    ack_meta = {
                        "stage_online": bool(ack.get("stage_online", online)),
                        "delivered": bool(ack.get("delivered")),
                        "acked": bool(ack.get("acked")),
                        "effect_ms": ack.get("effect_ms"),
                        "error": ack.get("error"),
                    }
                    degraded = not (pushed and ack_meta["delivered"]
                                    and ack_meta["acked"] and not ack_meta["error"])
                    stage_result = ack.get("result")
                    if isinstance(stage_result, dict) and stage_result:
                        extra["stage_result"] = stage_result
                        refreshed = False
                        with self._lock:
                            if (action == "audio_set" and not degraded and snapshot["revision"] == self._revision
                                    and isinstance(stage_result.get("local_muted"), bool)):
                                self._stage_output_local_muted = stage_result["local_muted"]
                                refreshed = True
                            if (action in ("record_start", "record_stop") and not degraded
                                    and snapshot["revision"] == self._revision
                                    and stage_result.get("recording") is (action == "record_start")):
                                self._avatar["recording"] = stage_result["recording"]
                                refreshed = True
                        if refreshed:
                            snapshot = self.snapshot(now)
                else:
                    ack_meta = {"stage_online": False, "delivered": False,
                                "acked": False, "effect_ms": None,
                                "error": "舞台页离线"}
                    degraded = True
            elif online:
                ack_meta = {"stage_online": online, "delivered": bool(pushed),
                            "acked": bool(pushed), "effect_ms": 0,
                            "error": None if pushed else "state push failed"}
                degraded = not pushed
            else:
                ack_meta = {"stage_online": False, "delivered": False,
                            "acked": False, "effect_ms": None, "error": None}
                degraded = True
        else:
            # 租约取得/接管/续租/交还不改节目版本，但舞台页必须立即拿到新的
            # lease id、场次和过期时间（后台回执与语音提醒都依赖它），黑场接管
            # 也要同版下发到普通首页。这是普通状态同步，不能冒充上屏回执。
            if online and action in LEASE_ACTIONS:
                sync_state = getattr(deliver, "sync_stage_state", None)
                if callable(sync_state):
                    await sync_state(snapshot)
                else:
                    await self._deliver_push(deliver, snapshot)
            # 租约/服务端动作不因舞台离线而 degraded。
            ack_meta = {"stage_online": online, "delivered": False,
                        "acked": False, "effect_ms": None, "error": None}
            if action in EFFECT_ACTIONS or action in INTERNAL_ACTIONS:
                degraded = not online

        with self._lock:
            pending_cut = self._pending_output_cuts.get(command_id)
            preempted = bool(pending_cut and pending_cut.get("preempted"))
        if preempted:
            # A safety gesture superseded this output receipt; never let a late
            # TAKE/clear receipt report success or publish its stale snapshot.
            degraded = True
            ack_meta = {
                "stage_online": bool(ack_meta.get("stage_online", online)),
                "delivered": False,
                "acked": False,
                "effect_ms": ack_meta.get("effect_ms"),
                "error": "已被安全操作取代",
            }
            extra.pop("stage_result", None)
            snapshot = self.snapshot(now)
        if action == "rundown_take" and degraded and rundown_saved is not None:
            reverted = self._revert_failed_rundown(rundown_saved, snapshot["revision"], now,
                                                   committed=snapshot)
            if reverted is not None:
                failed_revision = snapshot["revision"]
                snapshot = reverted
                if not self.save_state():
                    persisted = False
                sync_state = getattr(deliver, "sync_stage_state", None)
                if callable(sync_state):
                    await sync_state(snapshot)
                elif deliver is not None:
                    await self._deliver_push(deliver, snapshot)
                logger.warning(
                    "[SHOW] rundown_take unconfirmed at revision %s; reverted to revision %s",
                    failed_revision, snapshot["revision"])

        result: Dict[str, Any] = {
            "revision": snapshot["revision"],
            "state": snapshot,
            "duplicate": False,
            "degraded": bool(degraded),
            "ack": ack_meta,
        }
        if not persisted:
            # 磁盘落盘失败：命令仍已受理并下发，但重启后可能回退到上一个
            # revision。标记出来供前端/运维感知（不改变命令成功语义）。
            result["persisted"] = False
        result.update(extra)
        return result

    def _current_presenter_replay(self, result):
        # Idempotency must not re-publish a cached programme snapshot from a different live decision.
        with self._lock:
            state = self.snapshot()
            old_lease, lease = result["state"].get("lease") or {}, self.active_lease() or {}
            changed = (result["revision"] != state["revision"] or result["state"]["display"] != state["display"]
                       or old_lease.get("id") != lease.get("id"))
            result.update(state=state, revision=state["revision"])
            if changed:
                result["degraded"] = True
                result["ack"] = dict(result["ack"], acked=False, error="主持形象或会议状态已经变化")
                result.pop("stage_result", None)
            return result

    def _covered_host_source(self):
        """An explicit brand cover and a decoded, still hidden primary feed. Never PANIC or slides."""
        with self._lock:
            avatar, video, vp = self._avatar, self._avatar["video"], self._stage_viewport or {}
            sid = self.stage_session_id()
            if (self._program["scene"] != "holding" or not self._program["data"].get("cover_id")
                    or self._audio["muted"] or self._meeting.get("running") or self._graphic.get("program")
                    or self._graphic.get("preview") or self._preview["scene"] != "avatar_live" or self._preview.get("data")
                    or not self.stage_heartbeat()[0] or self._stage_applied_revision != self._revision
                    or vp.get("visible") is not True or (_as_int(vp.get("width")) or 0) <= 0 or (_as_int(vp.get("height")) or 0) <= 0
                    or not sid or avatar["desired"] != "connected" or avatar["conn"] != "connected" or avatar["stalled"]
                    or video["width"] <= 2 or video["height"] <= 2 or not video["frames"]):
                return None
            return sid, self._host_meeting_stamp()

    def _host_meeting_stamp(self):
        with self._lock:
            return tuple(self._meeting.get(k) for k in (
                "instance_id", "event_id", "program_session_id", "state", "running", "started_at", "ended_at"))

    async def _confirm_presenter(self, presenter, lease_id, revision, deliver, covered=None,
                                 command_id=None, actor=None):
        """Try only on the primary; commit exclusively after its matching visible-surface receipt."""
        with self._lock:
            run = self._control_run_stamp()
            self._presenter_attempt += 1
            attempt = self._presenter_attempt
            ws = getattr(deliver, "stage_ws", None)
            previous = self._display.get("presenter")
            prior_owner = self._presenter_owner
        accepted = committed = False
        ack = {}
        persisted = True

        def entitled(latest=True):
            with self._lock:
                lease = self.active_lease()
                return ((not latest or self._presenter_attempt == attempt)
                        and self._control_run_stamp() == run
                        and bool(lease and lease["id"] == lease_id)
                        and self._deliver_online(deliver)
                        and getattr(deliver, "stage_ws", None) is ws)

        def can_trial():
            with self._lock:
                return (entitled() and self._revision == revision
                        and (not covered or (ws is not None and self._covered_host_source() == covered)))

        try:
            # Synchronize the actual revision first. No proposed pixels enter the public snapshot.
            if await self._deliver_push(deliver, self.snapshot()) and can_trial():
                trial = {"presenter": presenter, "attempt": attempt, "lease_id": lease_id}
                if covered:
                    trial.update(prepare_covered=True, sessionid=covered[0], control_run=run)
                ack = await self._deliver_command(deliver, "presenter_set", trial, revision)
            receipt = ack.get("result")
            if (ack.get("acked") and ack.get("delivered") and not ack.get("error")
                    and isinstance(receipt, dict) and receipt.get("presenter") == presenter
                    and can_trial()
                    and receipt.get("prepared" if covered else "applied") is True):
                with self._lock:
                    if (can_trial() and receipt.get("presenter") == presenter
                            and receipt.get("prepared" if covered else "applied") is True):
                        if covered:
                            self._push_prev()
                            self._set_program("avatar_live", {}, int(self._clock()))
                        self._display["presenter"] = presenter
                        self._presenter_owner = attempt
                        self._bump(int(self._clock()))
                        committed = True
                if committed:
                    # The confirmed choice survives a page reconnection, not a server restart or a meeting change.
                    persisted = self.save_state()
                    if covered:
                        # Prepared under the cover is not visible. Publish the two fields together;
                        # only a fresh primary surface receipt may turn this into a green result.
                        def same_commit():
                            with self._lock:
                                return (entitled() and self._revision == revision + 1
                                        and self._presenter_owner == attempt
                                        and self.stage_session_id() == covered[0]
                                        and self._host_meeting_stamp() == covered[1]
                                        and self._program["scene"] == "avatar_live"
                                        and self._display.get("presenter") == presenter
                                        and not self._graphic.get("program")
                                        and not self._audio["muted"])

                        # Process-local, not a credential, snapshot or replay token.
                        # The lease check precedes this predicate. A different surface,
                        # receipt, command, meeting or owner can never match.
                        deadline = time.monotonic() + 2.0
                        def named_cut(after, sender, lease, bridge):
                            waiting = getattr(deliver, "awaiting_presenter_output", None)
                            with self._lock:
                                return (bridge is deliver and sender == actor and lease == lease_id
                                        and after.get("command_id") == command_id
                                        and command_id in self._inflight
                                        and time.monotonic() < deadline and callable(waiting)
                                        and waiting(revision + 1) and same_commit())

                        self._pending_host_cut = named_cut
                        try:
                            ack = await deliver.push_confirmed_output(dict(self.snapshot(), confirm_presenter=True))
                        finally:
                            if self._pending_host_cut is named_cut:
                                self._pending_host_cut = None
                        accepted = bool(ack.get("delivered") and ack.get("acked") and not ack.get("error")
                                        and same_commit())
                    else:
                        pushed = await self._deliver_push(deliver, self.snapshot())
                        accepted = bool(pushed and entitled(latest=False))
                        if accepted:
                            with self._lock:
                                accepted = self._presenter_owner == attempt
        finally:
            if not accepted:
                # Undo only this assignment, never a later confirmed presenter or other programme fields.
                # After the atomic TAKE an absent output receipt is inconclusive, not authority
                # to cut away from an already visible presenter or replay an old scene.
                with self._lock:
                    own_commit = (not covered and committed and self._presenter_owner == attempt
                                  and self._control_run_stamp() == run)
                    if own_commit:
                        if previous is None:
                            self._display.pop("presenter", None)
                        else:
                            self._display["presenter"] = previous
                        self._presenter_owner = prior_owner
                    # A fresh revision retires a provisional primary frame or late command; a concurrent
                    # graphic/meeting change already carries its own fence. Never overwrite that revision.
                    need_bump = (own_commit or (self._presenter_attempt == attempt
                                                and self._revision == revision))
                    if need_bump:
                        self._bump(int(self._clock()))
                if need_bump:
                    persisted = self.save_state()
                    await self._deliver_push(deliver, self.snapshot())
        snapshot = self.snapshot()
        meta = {"stage_online": self._deliver_online(deliver), "delivered": bool(ack.get("delivered")),
                "acked": accepted, "effect_ms": ack.get("effect_ms"),
                "error": None if accepted else (ack.get("error") or "主舞台未确认，或当前播控状态已变化")}
        result = {"revision": snapshot["revision"], "state": snapshot, "duplicate": False,
                  "degraded": not accepted, "ack": meta}
        if accepted:
            result["stage_result"] = {"applied": True, "presenter": presenter}
            if covered:
                result["stage_result"]["took_preview"] = True
        if not persisted:
            result["persisted"] = False
        return result

    @staticmethod
    def _lease_plan_arg(args: Any) -> Optional[str]:
        raw = args.get("rundown_id") if isinstance(args, dict) else None
        if not isinstance(raw, str):
            return None
        value = raw.strip()[:128]
        if not value or not value.isascii() or any(ch.isspace() for ch in value):
            return None
        return value

    @staticmethod
    def _new_lease(actor: str, now: int, ttl: float,
                   rundown_id: Optional[str] = None) -> Dict[str, Any]:
        lease = {
            "id": "lease-" + uuid.uuid4().hex[:16],
            "actor": actor,
            "expires_at": now + int(ttl * 1000),
            "heartbeat_at": now,
        }
        if rundown_id:
            lease["rundown_id"] = rundown_id
        return lease

    @staticmethod
    def _lease_ttl(value: Any) -> float:
        ttl = _as_float(value)
        if ttl is None:
            return DEFAULT_LEASE_TTL_SEC
        if ttl <= 0:
            raise ShowCommandError("ttl_sec 必须大于 0", 400, "invalid")
        return min(max(ttl, 0.1), MAX_LEASE_TTL_SEC)

    async def _invoke_effect(self, executor: Optional[Callable], action: str,
                             args: Dict[str, Any]) -> Dict[str, Any]:
        if executor is None:
            raise ShowCommandError("服务端动作执行器未配置", 503, "unavailable")
        try:
            outcome = executor(action, args)
            if asyncio.iscoroutine(outcome) or hasattr(outcome, "__await__"):
                outcome = await outcome
        except ShowCommandError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise ShowCommandError(str(exc), 503, "unavailable") from exc
        return outcome if isinstance(outcome, dict) else {}

    @staticmethod
    def _deliver_online(deliver: Any) -> bool:
        if deliver is None:
            return False
        fn = getattr(deliver, "online", None)
        if callable(fn):
            try:
                return bool(fn())
            except Exception:  # noqa: BLE001
                return False
        return False

    @staticmethod
    async def _deliver_push(deliver: Any, state: Dict[str, Any]) -> bool:
        if deliver is None:
            return False
        fn = getattr(deliver, "push_state", None)
        if not callable(fn):
            return False
        try:
            outcome = fn(state)
            if asyncio.iscoroutine(outcome) or hasattr(outcome, "__await__"):
                outcome = await outcome
            return bool(outcome) if outcome is not None else True
        except Exception as exc:  # noqa: BLE001
            logger.debug("[SHOW] push state failed: %s", exc)
            return False

    @staticmethod
    async def _deliver_command(deliver: Any, action: str, args: Dict[str, Any],
                               revision: int) -> Dict[str, Any]:
        fn = getattr(deliver, "send_command", None)
        if not callable(fn):
            return {"stage_online": False, "delivered": False, "acked": False,
                    "effect_ms": None, "error": None}
        try:
            outcome = fn(action, args, revision)
            if asyncio.iscoroutine(outcome) or hasattr(outcome, "__await__"):
                outcome = await outcome
            return outcome if isinstance(outcome, dict) else {}
        except Exception as exc:  # noqa: BLE001
            return {"stage_online": False, "delivered": False, "acked": False,
                    "effect_ms": None, "error": str(exc)}
