"""大会复盘简报、备份台词与会前日程分析（纯函数，不联网）。

设计约束：
- 只读入参，不修改 pack/live；不依赖 aiohttp、不依赖 host/runner，便于单测。
- live 兼容两种形态：
  1) runner.status() 的原始快照（brain 子对象里有 host_log/transcript）；
  2) control.live_state() 的聚合结果（可能只有 agenda/current）。
- 未开始、无 live、字段缺失时仍返回可用的静态复盘骨架。
- 输出为 Markdown 文本，供 /api/event/recap 与 /api/event/backup 直接返回。
"""
from __future__ import annotations

import re
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

STATUS_LABELS = {
    "pending": "待开始",
    "active": "进行中",
    "done": "已完成",
    "skipped": "已跳过",
}

# HH:MM（1-2 位小时也接受，方便现场手填）；范围另行检查
TIME_RE = re.compile(r"^([0-9]{1,2}):([0-9]{2})$")

MAX_LOG_LINES = 40
MAX_ITEMS = 60

ITEM_TYPE_LABELS = {
    "decision": "结论",
    "action": "待办",
    "risk": "风险",
    "issue": "问题",
    "question": "问题",
}

HOST_LOG_KIND_LABELS = {
    "opening": "开场",
    "host": "主持",
    "advance": "推进",
    "jump": "跳项",
    "yield": "让出话权",
    "interrupt": "打断",
    "mute": "静音",
    "standby": "待机",
    "closing": "收尾",
    "script": "台本",
    "manual": "手动播报",
}


# ── 通用小工具 ────────────────────────────────────────────────
def _as_dict(value: Any) -> Dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _text(value: Any, default: str = "") -> str:
    if value is None:
        return default
    text = str(value).strip()
    return text or default


def _int_value(value: Any, default: Optional[int] = None) -> Optional[int]:
    """宽松整数：int / 整数值 float / 纯数字字符串；bool 视为非法。"""
    if isinstance(value, bool):
        return default
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, str) and re.fullmatch(r"-?[0-9]+", value.strip()):
        return int(value.strip())
    return default


def _one_line(value: Any, default: str = "") -> str:
    """表格单元/标题里不允许出现换行和竖线。"""
    return re.sub(r"\r?\n", " ", _text(value, default)).replace("|", "｜")


def _clock(epoch: Any) -> str:
    """epoch 秒 -> HH:MM:SS；非法值返回 --:--:--。"""
    if isinstance(epoch, bool) or not isinstance(epoch, (int, float)):
        return "--:--:--"
    try:
        return datetime.fromtimestamp(float(epoch)).strftime("%H:%M:%S")
    except (OverflowError, OSError, ValueError):
        return "--:--:--"


def _now_text() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _speaker_of(item: Any) -> str:
    """从 agenda 项提取「姓名 · 职务」，兼容 speaker 为对象/列表。"""
    if not isinstance(item, dict):
        return "—"

    name = ""
    role = ""

    people = item.get("speakers")
    if not isinstance(people, list):
        people = item.get("speaker_list")
    if isinstance(people, list) and people:
        names = []
        for index, person in enumerate(people):
            if isinstance(person, str):
                if person.strip():
                    names.append(person.strip())
            elif isinstance(person, dict):
                name_one = _text(
                    person.get("name")
                    or person.get("display_name")
                    or person.get("title")
                )
                if name_one:
                    names.append(name_one)
                if index == 0:
                    role = _text(
                        person.get("role")
                        or person.get("position")
                        or person.get("job")
                    )
        name = "、".join(names)

    if not name:
        speaker = item.get("speaker")
        if isinstance(speaker, dict):
            name = _text(
                speaker.get("name")
                or speaker.get("display_name")
                or speaker.get("title")
            )
            role = _text(
                speaker.get("role")
                or speaker.get("position")
                or speaker.get("job")
            )
        else:
            name = _text(
                speaker
                or item.get("presenter")
                or item.get("speaker_name")
                or item.get("presenter_name")
            )

    role = role or _text(
        item.get("speaker_title")
        or item.get("speaker_role")
        or item.get("role")
        or item.get("position")
        or item.get("job")
    )
    org = _text(item.get("org") or item.get("organization") or item.get("company"))
    org = _text(item.get("org") or item.get("organization") or item.get("company"))
    detail = role
    if org and org != role:
        detail = f"{role} · {org}" if role else org

    title_field = _one_line(item.get("speaker_title") or item.get("speaker_role"))
    if title_field and name:
        first_name = name.split("、")[0]
        # 样例里的多人环节把「姓名 · 职务」全写在 speaker_title，避免重复姓名
        if title_field.startswith(name) or title_field.startswith(first_name):
            return title_field
        return f"{_one_line(name)} · {title_field}"

    if name and detail:
        return f"{_one_line(name)} · {_one_line(detail)}"
    return _one_line(name) or _one_line(detail) or "—"


def _status_label(value: Any) -> str:
    text = _text(value, "pending").lower()
    return STATUS_LABELS.get(text, text)


def _agenda_items(pack: Any) -> List[Dict[str, Any]]:
    agenda = pack.get("agenda") if isinstance(pack, dict) else None
    if not isinstance(agenda, list):
        return []
    return [item for item in agenda if isinstance(item, dict)]


def _brain_of(live: Any) -> Dict[str, Any]:
    """runner.status() 的 brain 子对象；没有时退回 live 本身。"""
    if not isinstance(live, dict):
        return {}
    brain = live.get("brain")
    if isinstance(brain, dict) and brain:
        return brain
    return live


def _live_agenda(pack: Dict[str, Any], live: Any) -> List[Dict[str, Any]]:
    """优先用实时 agenda（带最新 status），否则用事件包里的。"""
    brain = _brain_of(live)
    for source in (brain.get("agenda"), _as_dict(live).get("agenda")):
        if isinstance(source, list) and source:
            items = [item for item in source if isinstance(item, dict)]
            if items:
                return items
    return _agenda_items(pack)


def _live_current(live: Any) -> Optional[int]:
    brain = _brain_of(live)
    current = _int_value(brain.get("current"))
    if current is None:
        current = _int_value(_as_dict(live).get("current"))
    return current


def _history(live: Any, key: str) -> List[Dict[str, Any]]:
    """取 host_log / transcript 列表；runner.status 与聚合状态都兼容。"""
    brain = _brain_of(live)
    fallback: List[Dict[str, Any]] = []
    for source in (brain.get(key), _as_dict(live).get(key)):
        if isinstance(source, list):
            entries = [entry for entry in source if isinstance(entry, dict)]
            if entries:
                return entries
            fallback = entries
    return fallback


def _host_name(pack: Dict[str, Any]) -> str:
    for key in ("host", "host_name", "mc", "presenter"):
        value = pack.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
        if isinstance(value, dict):
            name = _text(value.get("name") or value.get("display_name"))
            if name:
                return name
    operator = _as_dict(pack.get("operator"))
    for key in ("host", "host_name", "mc"):
        value = operator.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return "小泰 AI 主持"


def load_minutes_source(meeting_id: Any = "", db_path: Any = None) -> Dict[str, Any]:
    """只读打开纪要库，取一场会的纪要正文、结构化条目和转写 turns（#237）。

    约束：**只读**（sqlite URI `mode=ro`），不建表、不写盘、不改库；库不存在或没有
    这场会时返回 ``available=False``，调用方继续输出原有的静态骨架。

    返回 ``{"available", "db", "meeting_id", "meeting", "markdown", "items", "turns"}``。
    """
    result: Dict[str, Any] = {
        "available": False, "db": "", "meeting_id": str(meeting_id or ""),
        "meeting": {}, "markdown": "", "items": [], "turns": [],
    }
    try:
        from host.minutes import store as minutes_store  # noqa: PLC0415 - 只读失败不影响复盘骨架
        db = Path(db_path) if db_path else minutes_store.meeting_db_path()
    except Exception:  # noqa: BLE001
        return result
    result["db"] = str(db)
    if not db.is_file():
        return result
    try:
        conn = sqlite3.connect(f"{db.as_uri()}?mode=ro", uri=True, timeout=5.0)
    except Exception:  # noqa: BLE001
        return result
    try:
        conn.row_factory = sqlite3.Row
        if result["meeting_id"]:
            row = conn.execute(
                "SELECT meeting_key, meeting_id, title, status, started_at, ended_at "
                "FROM meetings WHERE meeting_id=? ORDER BY updated_at DESC LIMIT 1",
                (result["meeting_id"],),
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT meeting_key, meeting_id, title, status, started_at, ended_at "
                "FROM meetings ORDER BY COALESCE(ended_at, started_at, updated_at) DESC "
                "LIMIT 1",
            ).fetchone()
        if row is None:
            return result
        key = row["meeting_key"]
        result["meeting"] = {
            "meeting_key": key, "meeting_id": row["meeting_id"] or "",
            "title": row["title"] or "", "status": row["status"] or "",
            "started_at": row["started_at"], "ended_at": row["ended_at"],
        }
        result["meeting_id"] = result["meeting_id"] or (row["meeting_id"] or "")
        doc = conn.execute(
            "SELECT markdown FROM minutes_docs WHERE meeting_key=? "
            "ORDER BY generated_at DESC LIMIT 1", (key,),
        ).fetchone()
        result["markdown"] = (doc["markdown"] if doc else "") or ""
        result["items"] = [
            {"type": r["type"] or "", "text": r["text"] or "", "owner": r["owner"] or "",
             "due": r["due"] or "", "agenda_index": r["agenda_index"]}
            for r in conn.execute(
                "SELECT type, text, owner, due, agenda_index FROM minutes_items "
                "WHERE meeting_key=? ORDER BY rowid", (key,))
        ]
        result["turns"] = [
            {"t": r["t"], "text": r["text"] or "",
             "agenda_index": r["agenda_index"], "agenda_title": r["agenda_title"] or ""}
            for r in conn.execute(
                "SELECT t, text, agenda_index, agenda_title FROM minutes_turns "
                "WHERE meeting_key=? ORDER BY seq DESC LIMIT 200", (key,))
        ][::-1]
        result["available"] = True
    except Exception:  # noqa: BLE001 - 读库失败按“没有纪要源”处理，不阻断复盘
        return result
    finally:
        conn.close()
    return result



def _total_minutes(items: Iterable[Dict[str, Any]]) -> int:
    total = 0
    for item in items:
        minutes = _int_value(item.get("minutes"), 0) or 0
        if minutes > 0:
            total += minutes
    return total


def _progress_line(pack: Dict[str, Any], live: Any, meeting_status: str = "") -> str:
    agenda = _live_agenda(pack, live)
    total = len(agenda)
    if not total:
        return "当前：暂无议程 ｜ 已完成：0/0 ｜ 总时长：0 分钟"

    current = _live_current(live)
    invocation = "会议尚未开始"
    if not (isinstance(current, int) and 0 <= current < total) and meeting_status == "closed":
        # #237：复盘连着纪要库时不能再说“尚未开始”——这场会是开过并已收尾的。
        invocation = "会议已结束（纪要已生成）"
    if isinstance(current, int) and 0 <= current < total:
        title = _text(agenda[current].get("title"), "未命名环节")
        invocation = f"第 {current + 1} 项「{_one_line(title)}」"
        state = _text(_brain_of(live).get("state") or _as_dict(live).get("state"))
        if state and state not in ("discussing", "closing"):
            state_label = {
                "idle": "未开始",
                "closed": "已结束",
            }.get(state, state)
            invocation = f"第 {current + 1} 项「{_one_line(title)}」（{state_label}）"

    completed = sum(
        1 for item in agenda if _text(item.get("status")).lower() == "done"
    )
    return (
        f"当前：{invocation} ｜ 已完成：{completed}/{total} ｜ "
        f"总时长：{_total_minutes(agenda)} 分钟"
    )


# ── 可选 Q&A 数据（event_host.qa 不存在时完全忽略）──────────────
_QA_FUNCTIONS = (
    "answered_questions",
    "answered",
    "get_answered",
    "list_answered",
    "recap_questions",
)


def _normalize_qa_entry(entry: Any) -> Optional[Tuple[str, str]]:
    if isinstance(entry, dict):
        question = _text(
            entry.get("q")
            or entry.get("question")
            or entry.get("query")
            or entry.get("ask")
        )
        answer = _text(
            entry.get("a")
            or entry.get("answer")
            or entry.get("reply")
            or entry.get("response")
        )
        if question:
            return question, answer or "（已记录，未填写回答）"
        return None
    if isinstance(entry, (list, tuple)) and len(entry) >= 2:
        question = _text(entry[0])
        answer = _text(entry[1])
        if question:
            return question, answer or "（已记录，未填写回答）"
    return None


def _collect_qa(pack: Dict[str, Any], live: Any) -> List[Tuple[str, str]]:
    """按多种可能的 Q&A 数据结构收集已回答问题；任何异常都忽略。"""
    candidates: List[Any] = []

    for holder in (
        _as_dict(live).get("qa"),
        _brain_of(live).get("qa"),
        _as_dict(pack.get("qa")),
    ):
        if not isinstance(holder, dict):
            continue
        for key in ("answered", "answered_questions", "asked", "history"):
            value = holder.get(key)
            if isinstance(value, list):
                candidates.extend(value)

    for key in ("qa_answered", "answered_questions"):
        value = pack.get(key)
        if isinstance(value, list):
            candidates.extend(value)
        value = _as_dict(live).get(key)
        if isinstance(value, list):
            candidates.extend(value)

    # 可选模块：event_host.qa 目前可能不存在，失败一律忽略
    try:
        import importlib

        qa = importlib.import_module("event_host.qa")
    except Exception:
        qa = None

    if qa is not None:
        for func_name in _QA_FUNCTIONS:
            func = getattr(qa, func_name, None)
            if not callable(func):
                continue
            result = None
            for args in ((pack, live), (pack,), (live,), ()):
                try:
                    result = func(*args)
                    break
                except TypeError:
                    continue
                except Exception:
                    result = None
                    break
            if isinstance(result, list):
                candidates.extend(result)
            elif isinstance(result, dict):
                for key in ("answered", "items", "questions", "history"):
                    if isinstance(result.get(key), list):
                        candidates.extend(result[key])

    seen = set()
    normalized: List[Tuple[str, str]] = []
    for entry in candidates:
        pair = _normalize_qa_entry(entry)
        if not pair:
            continue
        key = (pair[0], pair[1])
        if key in seen:
            continue
        seen.add(key)
        normalized.append(pair)
    return normalized


# ── 复盘简报 ──────────────────────────────────────────────────
def build_recap(pack: Any, live: Any = None, minutes: Any = None) -> str:
    """生成 Markdown 复盘简报；pack 缺失/未开始也返回静态骨架。

    ``minutes`` 来自 :func:`load_minutes_source`（#237）：有纪要/转写时用它补
    主持过程与关键发言，并追加「纪要要点」，不再把开过的会写成“尚未开始”。
    """
    pack = _as_dict(pack)
    minutes = _as_dict(minutes)
    minutes_ok = bool(minutes.get("available"))
    minutes_meeting = _as_dict(minutes.get("meeting"))
    minutes_turns = [t for t in (minutes.get("turns") or []) if isinstance(t, dict)]
    minutes_items = [i for i in (minutes.get("items") or []) if isinstance(i, dict)]
    agenda = _live_agenda(pack, live)

    title = _text(pack.get("title"), "未命名大会")
    subtitle = _text(pack.get("subtitle"))
    date = _text(pack.get("date"), "未填写")
    venue = _text(pack.get("venue"), "未填写")

    lines: List[str] = [f"# {title} · 大会复盘简报", ""]
    if subtitle:
        lines.append(f"- 副标题：{subtitle}")
    lines.append(f"- 日期：{date}")
    lines.append(f"- 场地：{venue}")
    lines.append(f"- 主持人：{_host_name(pack)}")
    lines.append(f"- 生成时间：{_now_text()}")
    lines.append("")

    lines.append("## 议程与进度")
    lines.append("")
    lines.append(_progress_line(
        pack, live,
        meeting_status=_text(minutes_meeting.get("status")) if minutes_ok else ""))
    lines.append("")
    lines.append("| 开始 | 时长 | 环节 | 演讲者 | 状态 |")
    lines.append("| --- | --- | --- | --- | --- |")
    if agenda:
        for item in agenda:
            start = _one_line(item.get("start_at")) or "—"
            minutes = _int_value(item.get("minutes"))
            duration = f"{minutes} 分钟" if minutes is not None else "—"
            lines.append(
                "| {start} | {duration} | {title} | {speaker} | {status} |".format(
                    start=start,
                    duration=duration,
                    title=_one_line(item.get("title"), "未命名环节"),
                    speaker=_speaker_of(item),
                    status=_status_label(item.get("status")),
                )
            )
    else:
        lines.append("| — | — | 事件包没有议程 | — | — |")
    lines.append("")

    host_log = _history(live, "host_log")[-MAX_LOG_LINES:]
    lines.append(f"## 主持过程（最近 {MAX_LOG_LINES} 条）")
    lines.append("")
    if host_log:
        for entry in host_log:
            kind = _text(entry.get("kind"))
            label = HOST_LOG_KIND_LABELS.get(kind, kind or "记录")
            text = _one_line(entry.get("text"))
            if text:
                lines.append(f"- {_clock(entry.get('t'))} [{label}] {text}")
    elif minutes_ok:
        lines.append("- 主持动作没有进复盘数据源（本场只留下纪要与转写）。")
    else:
        lines.append("- 会议尚未开始，暂无主持过程记录。")
    lines.append("")

    transcript = _history(live, "transcript")[-MAX_LOG_LINES:]
    if not transcript and minutes_turns:
        transcript = [{"t": t.get("t"), "text": t.get("text")}
                      for t in minutes_turns if _one_line(t.get("text"))][-MAX_LOG_LINES:]
    lines.append(f"## 关键发言（最近 {MAX_LOG_LINES} 条）")
    lines.append("")
    if transcript:
        for entry in transcript:
            speaker = _one_line(
                entry.get("speaker") or entry.get("who") or entry.get("name")
            )
            text = _one_line(entry.get("text"))
            if not text:
                continue
            prefix = f"{speaker}：" if speaker else ""
            lines.append(f"- {_clock(entry.get('t'))} {prefix}{text}")
    elif minutes_ok:
        lines.append("- 纪要库里本场也没有转写记录。")
    else:
        lines.append("- 暂无转写发言记录（未开始、未接入收音或没有收到语音）。")
    lines.append("")


    if minutes_ok and minutes_items:
        counts: Dict[str, int] = {}
        for item in minutes_items:
            counts[item.get("type") or "other"] = counts.get(item.get("type") or "other", 0) + 1
        summary = "、".join(
            f"{ITEM_TYPE_LABELS.get(kind, kind)} {n} 条" for kind, n in counts.items())
        lines.append("## 纪要要点（来自纪要库）")
        lines.append("")
        lines.append(f"- 条目：{summary}")
        for item in minutes_items[:MAX_ITEMS]:
            kind = ITEM_TYPE_LABELS.get(item.get("type") or "", "记录")
            text = _one_line(item.get("text"))
            if not text:
                continue
            extra = []
            if item.get("owner"):
                extra.append("负责人 " + _one_line(item.get("owner")))
            if item.get("due"):
                extra.append("截止 " + _one_line(item.get("due")))
            suffix = "（" + "，".join(extra) + "）" if extra else ""
            lines.append(f"- [{kind}] {text}{suffix}")
        if len(minutes_items) > MAX_ITEMS:
            lines.append(f"- …共 {len(minutes_items)} 条，其余见纪要原文。")
        lines.append("")

    answered = _collect_qa(pack, live)
    if answered:
        lines.append("## 问答回顾（已回答）")
        lines.append("")
        for index, (question, answer) in enumerate(answered, 1):
            lines.append(f"{index}. **问：** {_one_line(question)}")
            lines.append(f"   **答：** {_one_line(answer)}")
        lines.append("")

    lines.append("---")
    lines.append("")
    lines.append("本简报由小泰自动整理，请人工复核。")
    lines.append("")
    return "\n".join(lines)


# ── 备份台词 ──────────────────────────────────────────────────
def _section(number: int, title: str, body: Sequence[str]) -> List[str]:
    lines = [f"## {number}. {title}", ""]
    if body:
        lines.extend(body)
    else:
        lines.append("（未提供）")
    lines.append("")
    return lines


def build_backup_script(pack: Any) -> str:
    """生成按顺序编号的备份台词（开场 / 每项 script+cue / 收尾 / 应急）。

    只输出对外可播的内容，不包含 notes、goal、done_when 等内部备注。
    """
    pack = _as_dict(pack)
    title = _text(pack.get("title"), "未命名大会")
    date = _text(pack.get("date"))
    venue = _text(pack.get("venue"))
    agenda = _agenda_items(pack)
    total = len(agenda)
    closing_index = total + 2  # 开场占 1，议程占 2..total+1
    emergency_index = closing_index + 1

    lines: List[str] = [f"# {title} · 备份台词", ""]
    meta = []
    if date:
        meta.append(f"日期：{date}")
    if venue:
        meta.append(f"场地：{venue}")
    if meta:
        lines.append("- " + " ｜ ".join(meta))
    lines.append("- 用途：OBS 提词器 / 录音笔 / 手机朗读备份")
    lines.append("- 说明：按顺序编号，可直接复制到 TTS 或录音软件；不含内部备注。")
    lines.append("- 生成时间：" + _now_text())
    lines.append("")

    opening = _text(pack.get("opening"))
    lines.extend(_section(1, "开场白", [opening] if opening else []))

    for index, item in enumerate(agenda):
        number = index + 2
        item_title = _one_line(item.get("title"), "未命名环节")
        minutes = _int_value(item.get("minutes"))
        heading = f"{item_title}（{minutes} 分钟）" if minutes is not None else item_title
        body: List[str] = []
        script = _text(item.get("script"))
        cue = _text(item.get("cue"))
        av_cue = _text(item.get("av_cue"))
        speaker_cue = _text(item.get("speaker_cue"))
        if script:
            body.extend(["台词：", script, ""])
        if cue:
            body.extend(["CUE：", cue])
        if av_cue:
            body.extend(["AV CUE：", av_cue])
        if speaker_cue:
            body.extend(["舞台 CUE：", speaker_cue])
        lines.extend(_section(number, heading, body))

    closing = _text(pack.get("closing"))
    lines.extend(_section(closing_index, "收尾词", [closing] if closing else []))

    emergency = _text(pack.get("emergency"))
    lines.extend(_section(emergency_index, "应急话术", [emergency] if emergency else []))

    lines.append("---")
    lines.append("")
    lines.append("（备份台词结束）")
    lines.append("")
    return "\n".join(lines)


# ── 会前日程分析（/api/event/preflight 复用）────────────────────
def _minutes_text(total: int) -> str:
    if total <= 0:
        return "00:00"
    return f"{total // 60:02d}:{total % 60:02d}"


def parse_start_at(value: Any) -> Tuple[Optional[int], Optional[str]]:
    """解析 HH:MM -> 当天分钟数；返回 (分钟, 错误说明)。"""
    if value is None or (isinstance(value, str) and not value.strip()):
        return None, "缺少 start_at"
    if not isinstance(value, str):
        return None, "start_at 必须是 HH:MM 字符串"
    match = TIME_RE.match(value.strip())
    if not match:
        return None, f"start_at 格式错误：{value}（应为 HH:MM）"
    hour = int(match.group(1))
    minute = int(match.group(2))
    if hour > 23 or minute > 59:
        return None, f"start_at 超出范围：{value}（小时 0-23，分钟 0-59）"
    return hour * 60 + minute, None


def analyze_schedule(pack: Any) -> Dict[str, Any]:
    """计算每项计划起止、总时长、重叠/逆序/格式错误与 start_at_index 合法性。"""
    pack = _as_dict(pack)
    agenda = _agenda_items(pack)

    items: List[Dict[str, Any]] = []
    previous: Optional[Dict[str, Any]] = None
    overlap: List[Dict[str, Any]] = []
    reverse: List[Dict[str, Any]] = []
    invalid_start: List[Dict[str, Any]] = []
    missing_start: List[Dict[str, Any]] = []
    gaps: List[Dict[str, Any]] = []

    for index, item in enumerate(agenda):
        minutes = _int_value(item.get("minutes"))
        start_min, error = parse_start_at(item.get("start_at"))
        planned_start = _minutes_text(start_min) if start_min is not None else None
        planned_end = (
            _minutes_text(start_min + minutes)
            if start_min is not None and minutes is not None
            else None
        )
        entry: Dict[str, Any] = {
            "index": index,
            "id": _one_line(item.get("id")),
            "title": _one_line(item.get("title"), "未命名环节"),
            "minutes": minutes,
            "start_at": _text(item.get("start_at")) or None,
            "planned_start": planned_start,
            "planned_end": planned_end,
            "status": _text(item.get("status"), "pending"),
            "error": error,
            "overlap": False,
            "reverse": False,
            "gap_after": False,
        }
        items.append(entry)

        if start_min is None:
            bucket = missing_start if error == "缺少 start_at" else invalid_start
            bucket.append({"index": index, "title": entry["title"], "detail": error})
        else:
            if previous is not None:
                if start_min < previous["planned_start_min"]:
                    entry["reverse"] = True
                    reverse.append({
                        "index": index,
                        "previous": previous["index"],
                        "detail": (
                            f"第 {index + 1} 项 {entry['start_at']} 早于上一项 "
                            f"{_minutes_text(previous['planned_start_min'])}"
                        ),
                    })
                elif planned_end and start_min < previous["planned_end_min"]:
                    entry["overlap"] = True
                    overlap.append({
                        "index": index,
                        "previous": previous["index"],
                        "overlap_minutes": previous["planned_end_min"] - start_min,
                        "detail": (
                            f"第 {index + 1} 项 {entry['start_at']} 与上一项结束 "
                            f"{_minutes_text(previous['planned_end_min'])} 重叠 "
                            f"{previous['planned_end_min'] - start_min} 分钟"
                        ),
                    })
                elif start_min > previous["planned_end_min"]:
                    items[previous["index"]]["gap_after"] = True
                    gaps.append({
                        "index": index,
                        "previous": previous["index"],
                        "gap_minutes": start_min - previous["planned_end_min"],
                        "detail": (
                            f"第 {index + 1} 项与上一项之间空档 "
                            f"{start_min - previous['planned_end_min']} 分钟"
                        ),
                    })
            previous = {
                "index": index,
                "start_min": start_min,
                "planned_start_min": start_min,
                "planned_end_min": start_min + (minutes or 0),
            }

    raw_index = pack.get("start_at_index", 0)
    index_value = _int_value(raw_index, None)
    if index_value is None:
        start_at_index = {
            "value": raw_index,
            "ok": False,
            "detail": "start_at_index 必须是整数",
        }
    elif not 0 <= index_value < len(items):
        start_at_index = {
            "value": index_value,
            "ok": False,
            "detail": (
                f"start_at_index={index_value} 超出范围（议程共 {len(items)} 项）"
                if items else "start_at_index 无法用于空议程"
            ),
        }
    else:
        start_at_index = {"value": index_value, "ok": True, "detail": "有效"}

    return {
        "count": len(items),
        "total_minutes": _total_minutes(items),
        "items": items,
        "overlap": overlap,
        "reverse": reverse,
        "invalid_start": invalid_start,
        "missing_start": missing_start,
        "gaps": gaps,
        "start_at_index": start_at_index,
        "ok": bool(items) and not (overlap or reverse or invalid_start),
    }


def _check(check_id: str, label: str, ok: bool, detail: str,
           level: Optional[str] = None) -> Dict[str, Any]:
    if level is None:
        level = "pass" if ok else "fail"
    return {
        "id": check_id,
        "label": label,
        "ok": bool(ok),
        "level": level,
        "detail": detail,
    }


def _health_checks(health: Any) -> List[Dict[str, Any]]:
    health = _as_dict(health)
    checks = health.get("checks")
    if not isinstance(checks, list):
        checks = []
    labels = {
        "host": "主持服务 8010",
        "render": "渲染服务 18830",
        "tts": "TTS 8002",
        "asr": "ASR 18800",
        "llm": "LLM 18010",
    }
    rows = []
    for check in checks:
        if not isinstance(check, dict):
            continue
        name = _text(check.get("name"), "unknown")
        rows.append(_check(
            f"health_{name}",
            labels.get(name, f"依赖 {name}"),
            bool(check.get("ok")),
            _text(check.get("detail")) or ("正常" if check.get("ok") else "不可用"),
        ))
    if not rows:
        rows.append(_check("health_all", "五项依赖健康检查", False, "健康检查未返回结果"))
    return rows


def _kb_doc_summary(doc: Any) -> Dict[str, Any]:
    """只公开文档摘要；兼容旧文件名，不把原始对象、正文或解析错误转成字符串。"""
    source = {"filename": doc} if isinstance(doc, str) else _as_dict(doc)
    summary = {}
    for key in ("doc_id", "title", "status", "filename", "name", "file"):
        value = source.get(key)
        if not isinstance(value, str) or not value.strip():
            continue
        value = value.strip()
        if (value[0], value[-1]) in (("{", "}"), ("[", "]")):
            continue  # 不显示被上游字符串化的旧对象
        if key in ("filename", "name", "file", "title"):
            # 旧包有时保存整个文件路径；只取最后一段。
            name = value.replace("\\", "/").rsplit("/", 1)[-1]
            if name:
                summary.setdefault("title" if key == "title" else "filename", name)
        else:
            summary[key] = value
    for key in ("chunks", "chars"):
        value = source.get(key)
        if type(value) is int and value >= 0:
            summary[key] = value
    return summary


def _normalize_kb(kb: Any, meeting_id: str) -> Dict[str, Any]:
    """把 /api/kb/status 的 {code,data} 或裸对象归一化为页面易读结构。"""
    kb = _as_dict(kb)
    raw = _as_dict(kb.get("data", kb))
    building = raw.get("building") is True
    if (isinstance(kb.get("code"), bool) or kb.get("code") not in (0, "0", None)
            or raw.get("available", True) is not True
            or raw.get("meeting_id", meeting_id) != meeting_id
            or (raw.get("shared") and meeting_id != "default")
            or (not isinstance(raw.get("ready"), bool) and not building)):
        return {
            "ok": False,
            "available": False,
            "ready": False,
            "building": False,
            "docs_count": 0,
            "docs": [],
            "meeting_id": meeting_id,
            "detail": "无法读取 KB 状态",
        }
    docs = raw.get("docs")
    if not isinstance(docs, list):
        docs = []
    doc_count = len(docs)
    if not doc_count:
        doc_count = max(0, _int_value(
            raw.get("docs_count") or raw.get("doc_count") or raw.get("files")
        ) or 0)
    # 不透传索引器的异常正文（可能包含路径或资料片段）。
    error = "资料索引异常" if raw.get("error") or raw.get("failed") else ""
    chunks = max(0, _int_value(raw.get("chunk_count"), 0) or 0)
    empty = not chunks and ("chunk_count" in raw or not doc_count)
    empty = empty or raw.get("has_text") is False
    ready = raw.get("ready") is True and not building and not error and not empty

    if ready:
        detail = f"ready，{doc_count} 份文档"
    elif building:
        detail = f"正在构建索引，{doc_count} 份文档"
    elif error:
        detail = f"未就绪：{error}"
    else:
        detail = f"未就绪，{doc_count} 份文档（请先上传资料或等待索引）"
    return {
        "ok": ready,
        "available": True,
        "ready": ready,
        "building": building,
        "docs_count": doc_count,
        "docs": [_kb_doc_summary(doc) for doc in docs[:50]],
        "meeting_id": meeting_id,
        "provider": raw.get("provider") if isinstance(raw.get("provider"), str) else None,
        "chunk_count": chunks,
        "error": error,
        "shared": bool(raw.get("shared")),
        "detail": detail,
    }


def build_preflight(pack: Any, health: Any = None, kb: Any = None) -> Dict[str, Any]:
    """构造 /api/event/preflight 的 JSON 数据（纯函数，便于测试）。"""
    pack = _as_dict(pack)
    schedule = analyze_schedule(pack)
    meeting_id = _text(pack.get("meeting_id")) or _text(pack.get("id")) or "default"
    kb_summary = _normalize_kb(kb, meeting_id)

    title = _text(pack.get("title"))
    fields = {
        "title": bool(title),
        "date": bool(_text(pack.get("date"))),
        "venue": bool(_text(pack.get("venue"))),
        "meeting_id": bool(_text(pack.get("meeting_id"))),
        "opening": bool(_text(pack.get("opening"))),
        "closing": bool(_text(pack.get("closing"))),
        "emergency": bool(_text(pack.get("emergency"))),
    }
    missing = [key for key, present in fields.items() if not present]

    checks: List[Dict[str, Any]] = []
    checks.extend(_health_checks(health))
    checks.append(_check(
        "pack",
        "事件包已加载",
        True,
        f"{title or pack.get('id') or '未知事件包'}"
        + ("；缺失字段：" + "、".join(missing) if missing else "；必要字段齐全"),
        level="warn" if missing else "pass",
    ))
    checks.append(_check(
        "agenda",
        "议程项 >= 1",
        schedule["count"] >= 1,
        f"共 {schedule['count']} 项",
    ))
    checks.append(_check(
        "duration",
        "总时长",
        schedule["total_minutes"] > 0,
        f"{schedule['total_minutes']} 分钟",
        level="pass" if schedule["total_minutes"] > 0 else "fail",
    ))

    schedule_ok = schedule["ok"]
    schedule_detail = []
    if schedule["count"] == 0:
        schedule_detail.append("没有议程")
    if schedule["overlap"]:
        schedule_detail.append(f"{len(schedule['overlap'])} 处重叠")
    if schedule["reverse"]:
        schedule_detail.append(f"{len(schedule['reverse'])} 处逆序")
    if schedule["invalid_start"]:
        schedule_detail.append(f"{len(schedule['invalid_start'])} 项 start_at 格式错误")
    if schedule["missing_start"]:
        schedule_detail.append(f"{len(schedule['missing_start'])} 项缺少 start_at")
    if not schedule_detail:
        schedule_detail.append("起止时间无重叠、无逆序")
    checks.append(_check(
        "schedule",
        "start_at 格式 / 顺序 / 重叠",
        schedule_ok,
        "；".join(schedule_detail),
        level="warn" if schedule_ok and schedule["missing_start"] else None,
    ))

    index_info = schedule["start_at_index"]
    checks.append(_check(
        "start_at_index",
        "start_at_index 范围",
        bool(index_info["ok"]),
        _text(index_info["detail"]),
    ))

    checks.append(_check(
        "kb",
        "KB 知识库",
        kb_summary["ok"],
        kb_summary["detail"],
        level="pass" if kb_summary["ok"] else "warn",
    ))

    hard_fail = any(check["level"] == "fail" for check in checks)
    return {
        "ok": not hard_fail,
        "generated_at": _now_text(),
        "pack": {
            "id": _text(pack.get("id")),
            "title": title,
            "date": _text(pack.get("date")),
            "venue": _text(pack.get("venue")),
            "meeting_id": meeting_id,
            "exists": True,
            "fields": fields,
            "missing": missing,
        },
        "agenda": schedule,
        "kb": kb_summary,
        "health": _as_dict(health),
        "checks": checks,
    }
