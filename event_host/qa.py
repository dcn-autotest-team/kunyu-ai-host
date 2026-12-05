"""大会观众问答（Q&A）文件存储。

数据契约 ``kunyu.event_qa.v1``::

    {
      "schema": "kunyu.event_qa.v1",
      "pack_id": "sample-conference-20261205",
      "questions": [
        {"id": "q-...", "name": "", "text": "...",
         "status": "pending|approved|answered|rejected",
         "created_at": "ISO", "updated_at": "ISO",
         "answer": "", "citations": [], "answered_at": "",
         "source": "audience|operator"}
      ]
    }

存储位置
--------
- 环境变量 ``EVENT_QA_DIR``；未设置时为 ``EVENT_PACK_DIR/qa``
  （``EVENT_PACK_DIR`` 默认 ``meeting_host/events``）。
- 放在 events 的**子目录**里，避免被 ``event_host.store.list_packs`` 的
  ``*.json`` 扫描当成事件包。
- 文件名固定 ``<pack>.json``，pack id 走 ``event_host.schema.validate_name``；
  解析后的路径必须仍在问答目录内，路径穿越直接拒绝。

可靠性
------
- 全部写操作在进程内 ``threading.Lock`` 下“读-改-写”，临时文件 + fsync +
  ``os.replace`` 原子落盘，不会出现半截 JSON。
- 读取遇到非法 JSON / 目录里被手动改坏的文件时不抛异常：返回空问题列表和
  告警文本（API 层照常 200），下一次写入会用合法结构覆盖坏文件。
- 根级与问题级的未知字段原样保留，方便后续扩展。
"""
from __future__ import annotations

import copy
import json
import os
import tempfile
import threading
import uuid
from datetime import datetime
from pathlib import Path

from event_host.schema import PackValidationError, validate_name
from event_host.store import pack_dir
from utils.logger import logger

QA_SCHEMA_ID = "kunyu.event_qa.v1"

STATUSES = ("pending", "approved", "answered", "rejected")
STATUS_RANK = {"pending": 0, "approved": 1, "answered": 2, "rejected": 3}
STATUS_LABELS = {
    "pending": "待处理",
    "approved": "已通过",
    "answered": "已回答",
    "rejected": "已拒绝",
}

MAX_QUESTIONS = 500
MAX_QUESTION_CHARS = 300
MAX_NAME_CHARS = 40
MAX_ANSWER_CHARS = 2000
MAX_CITATIONS = 20
SOURCE_VALUES = ("audience", "operator")

_WRITE_LOCK = threading.Lock()


class QAError(ValueError):
    """问答输入/状态不合法（HTTP 层统一转 400 invalid）。"""


class QuestionNotFound(QAError):
    """问题 id 不存在（HTTP 层转 404 not_found）。"""


# ── 目录 / 路径 ───────────────────────────────────────────────────────────

def qa_dir():
    """当前问答目录（每次读取环境变量，便于测试与运维切换）。"""
    env = os.getenv("EVENT_QA_DIR", "").strip()
    if env:
        return Path(env).expanduser()
    return pack_dir() / "qa"


def _ensure_dir():
    directory = qa_dir()
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def qa_path(pack):
    """把事件包 id 映射为问答文件路径；路径穿越直接拒绝。"""
    validate_name(pack)
    directory = _ensure_dir()
    path = directory / f"{pack}.json"
    # 双保险：即使目录被软链或 id 校验被绕过，也不允许落到目录外
    if path.resolve().parent != directory.resolve():
        raise PackValidationError("invalid qa path")
    return path


# ── 小工具 ───────────────────────────────────────────────────────────────

def _stamp(now=None):
    """ISO 时间戳（秒级）；测试可传入固定 datetime。"""
    value = now if isinstance(now, datetime) else datetime.now()
    return value.isoformat(timespec="seconds")


def new_question_id(now=None):
    value = now if isinstance(now, datetime) else datetime.now()
    return "q-" + value.strftime("%Y%m%d%H%M%S") + "-" + uuid.uuid4().hex[:6]


def _text(value, limit, where, allow_empty=False):
    if value is None and allow_empty:
        return ""
    if not isinstance(value, str):
        raise QAError(f"{where}必须是文本")
    clean = value.strip()
    if not allow_empty and not clean:
        raise QAError(f"{where}不能为空")
    if len(clean) > limit:
        raise QAError(f"{where}最多 {limit} 字")
    return clean


def _citations(value):
    """规范化资料依据：只保留标量字段，最多 20 条。"""
    if value is None:
        return []
    if isinstance(value, str):
        text = value.strip()
        return [{"title": text}] if text else []
    if not isinstance(value, list):
        raise QAError("citations 必须是数组")

    out = []
    for item in value[:MAX_CITATIONS]:
        if isinstance(item, dict):
            clean = {}
            for key, val in item.items():
                if isinstance(val, (str, int, float)) and not isinstance(val, bool):
                    clean[str(key)] = val
            out.append(clean)
        elif isinstance(item, str) and item.strip():
            out.append({"title": item.strip()})
    return out


def _ts(value):
    if not isinstance(value, str) or not value.strip():
        return 0.0
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def sort_questions(items):
    """pending 优先，同一状态内新到旧；未知状态排最后。

    时间戳只到秒，同一秒内按文件里的追加顺序（越靠后越新）倒序。
    """
    indexed = list(enumerate(items))
    indexed.sort(
        key=lambda pair: (
            STATUS_RANK.get(str(pair[1].get("status")), 9),
            -_ts(pair[1].get("created_at")),
            -pair[0],
        )
    )
    return [question for _index, question in indexed]


# ── 读取 / 规范化 ─────────────────────────────────────────────────────────

def _read_raw(path):
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}, []
    except (OSError, UnicodeDecodeError) as exc:
        logger.warning("[EVENT-QA] read %s failed: %s", path.name, exc)
        return {}, [f"问答文件读取失败：{exc}"]
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        logger.warning("[EVENT-QA] %s is not valid JSON: %s", path.name, exc)
        return {}, ["问答文件不是合法 JSON，已按空数据读取"]
    if not isinstance(data, dict):
        logger.warning("[EVENT-QA] %s root is not an object", path.name)
        return {}, ["问答文件格式异常，已按空数据读取"]
    return data, []


def _normalize_question(item):
    """返回 (问题字典, 告警)；结构不可救时返回 (None, 告警)。"""
    if not isinstance(item, dict):
        return None, "问题条目不是对象，已跳过"
    question = copy.deepcopy(item)

    qid = question.get("id")
    if not isinstance(qid, str) or not qid.strip():
        return None, "问题缺少 id，已跳过"
    qid = qid.strip()
    text = question.get("text")
    if not isinstance(text, str) or not text.strip():
        return None, f"问题 {qid} 缺少文本，已跳过"

    question["id"] = qid
    question["text"] = text.strip()
    name = question.get("name")
    question["name"] = name if isinstance(name, str) else ""

    status = question.get("status")
    if status not in STATUSES:
        question["status"] = "pending"

    answer = question.get("answer")
    question["answer"] = answer if isinstance(answer, str) else ""
    citations = question.get("citations")
    question["citations"] = citations if isinstance(citations, list) else []

    answered_at = question.get("answered_at")
    question["answered_at"] = answered_at if isinstance(answered_at, str) else ""
    source = question.get("source")
    question["source"] = source if source in SOURCE_VALUES else "audience"

    created_at = question.get("created_at")
    question["created_at"] = created_at if isinstance(created_at, str) else ""
    updated_at = question.get("updated_at")
    question["updated_at"] = (
        updated_at if isinstance(updated_at, str) else question["created_at"]
    )
    return question, None


def _normalize_doc(pack, raw):
    """把磁盘内容规范化为合法文档，同时保留未知字段。"""
    warnings = []
    doc = copy.deepcopy(raw) if isinstance(raw, dict) else {}

    if doc.get("schema") != QA_SCHEMA_ID:
        if doc.get("schema") is not None:
            warnings.append("问答文件 schema 不匹配，已按 kunyu.event_qa.v1 处理")
    doc["schema"] = QA_SCHEMA_ID

    if doc.get("pack_id") != pack:
        if doc.get("pack_id") is not None:
            warnings.append(f"问答文件 pack_id 与 {pack} 不一致，已按文件名归位")
    doc["pack_id"] = pack

    raw_questions = doc.get("questions")
    if not isinstance(raw_questions, list):
        if raw_questions is not None:
            warnings.append("questions 不是数组，已按空列表处理")
        raw_questions = []

    questions = []
    seen = set()
    for item in raw_questions:
        question, warning = _normalize_question(item)
        if question is None:
            if warning:
                warnings.append(warning)
            continue
        if question["id"] in seen:
            warnings.append(f"问题 id 重复，已跳过：{question['id']}")
            continue
        seen.add(question["id"])
        questions.append(question)
    doc["questions"] = questions
    return doc, warnings


def load_doc(pack):
    """读取并规范化问答文档；损坏文件返回空文档 + 告警，绝不抛异常。"""
    path = qa_path(pack)
    raw, warnings = _read_raw(path)
    doc, more = _normalize_doc(pack, raw)
    warnings.extend(more)
    return doc, warnings


def load_questions(pack, status=None):
    """返回 (排序后的问题列表, 告警列表)。"""
    if status is not None and status not in STATUSES:
        raise QAError(f"status 必须是 {', '.join(STATUSES)} 之一")
    doc, warnings = load_doc(pack)
    items = doc["questions"]
    if status is not None:
        items = [q for q in items if q["status"] == status]
    return sort_questions(items), warnings


def answered_questions(pack):
    """已回答问题（复盘简报用）：[{"q": question, "a": answer}, ...]。"""
    # recap.py 传入的是事件包对象；也兼容直接传 pack id。
    if isinstance(pack, dict):
        pack = str(pack.get("id") or pack.get("pack_id") or "").strip()
    if not pack:
        return []
    items, _warnings = load_questions(pack, "answered")
    return [
        {"q": q.get("text", ""), "a": q.get("answer", "")}
        for q in items
        if q.get("text")
    ]


def find_question(pack, qid):
    """按 id 取问题副本；不存在返回 None。"""
    if not isinstance(qid, str) or not qid.strip():
        raise QAError("id is required")
    doc, _warnings = load_doc(pack)
    for question in doc["questions"]:
        if question["id"] == qid:
            return copy.deepcopy(question)
    return None


def require_question(pack, qid):
    question = find_question(pack, qid)
    if question is None:
        raise QuestionNotFound(f"question not found: {qid}")
    return question


# ── 写入 ─────────────────────────────────────────────────────────────────

def _write_doc_locked(pack, doc):
    """调用方必须已持有 _WRITE_LOCK；临时文件 + os.replace 原子写。"""
    path = qa_path(pack)
    doc["schema"] = QA_SCHEMA_ID
    doc["pack_id"] = pack
    payload = json.dumps(doc, ensure_ascii=False, indent=2, sort_keys=False) + "\n"
    tmp_path = None
    try:
        fd, tmp_name = tempfile.mkstemp(
            prefix=f".{pack}.", suffix=".tmp", dir=str(path.parent)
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


def _load_for_update(pack):
    """读-改-写事务内使用：损坏文件按空文档处理。"""
    raw, _warnings = _read_raw(qa_path(pack))
    doc, _more = _normalize_doc(pack, raw)
    return doc


def add_question(pack, text, name="", source="audience", now=None):
    """追加一条问题，返回 (问题字典, 当前总条数)。"""
    validate_name(pack)
    clean_text = _text(text, MAX_QUESTION_CHARS, "问题")
    clean_name = _text(name, MAX_NAME_CHARS, "姓名", allow_empty=True)
    if source not in SOURCE_VALUES:
        raise QAError(f"source 必须是 {', '.join(SOURCE_VALUES)} 之一")
    stamp = _stamp(now)
    question = {
        "id": new_question_id(now),
        "name": clean_name,
        "text": clean_text,
        "status": "pending",
        "created_at": stamp,
        "updated_at": stamp,
        "answer": "",
        "citations": [],
        "answered_at": "",
        "source": source,
    }

    with _WRITE_LOCK:
        doc = _load_for_update(pack)
        if len(doc["questions"]) >= MAX_QUESTIONS:
            raise QAError(f"问题数量已达上限（{MAX_QUESTIONS} 条）")
        doc["questions"].append(question)
        _write_doc_locked(pack, doc)
        return copy.deepcopy(question), len(doc["questions"])


def moderate(pack, qid, action, now=None):
    """状态流转：approve / reject / reset；返回更新后的问题副本。"""
    if action not in ("approve", "reject", "reset"):
        raise QAError("action 必须是 approve、reject 或 reset")
    if not isinstance(qid, str) or not qid.strip():
        raise QAError("id is required")

    with _WRITE_LOCK:
        doc = _load_for_update(pack)
        question = next(
            (q for q in doc["questions"] if q["id"] == qid.strip()), None
        )
        if question is None:
            raise QuestionNotFound(f"question not found: {qid}")
        if action == "approve":
            question["status"] = "approved"
        elif action == "reject":
            question["status"] = "rejected"
        else:
            question["status"] = "pending"
            question["answer"] = ""
            question["citations"] = []
            question["answered_at"] = ""
        question["updated_at"] = _stamp(now)
        _write_doc_locked(pack, doc)
        return copy.deepcopy(question)


def save_draft(pack, qid, answer, citations=None, now=None):
    """保存草稿：只写 answer/citations，不改状态、不播报。"""
    if not isinstance(qid, str) or not qid.strip():
        raise QAError("id is required")
    clean_answer = _text(answer, MAX_ANSWER_CHARS, "回答")
    clean_citations = _citations(citations)

    with _WRITE_LOCK:
        doc = _load_for_update(pack)
        question = next(
            (q for q in doc["questions"] if q["id"] == qid.strip()), None
        )
        if question is None:
            raise QuestionNotFound(f"question not found: {qid}")
        question["answer"] = clean_answer
        question["citations"] = clean_citations
        question["updated_at"] = _stamp(now)
        _write_doc_locked(pack, doc)
        return copy.deepcopy(question)


def save_answer(pack, qid, answer, citations=None, now=None):
    """播报成功后落库：status=answered + answer/citations/answered_at。"""
    if not isinstance(qid, str) or not qid.strip():
        raise QAError("id is required")
    clean_answer = _text(answer, MAX_ANSWER_CHARS, "回答")
    clean_citations = _citations(citations)
    stamp = _stamp(now)

    with _WRITE_LOCK:
        doc = _load_for_update(pack)
        question = next(
            (q for q in doc["questions"] if q["id"] == qid.strip()), None
        )
        if question is None:
            raise QuestionNotFound(f"question not found: {qid}")
        question["status"] = "answered"
        question["answer"] = clean_answer
        question["citations"] = clean_citations
        question["answered_at"] = stamp
        question["updated_at"] = stamp
        _write_doc_locked(pack, doc)
        return copy.deepcopy(question)


def status_counts(pack):
    """各状态计数，始终包含四个状态与 total。"""
    doc, _warnings = load_doc(pack)
    counts = {status: 0 for status in STATUSES}
    for question in doc["questions"]:
        status = question.get("status")
        if status in counts:
            counts[status] += 1
    counts["total"] = len(doc["questions"])
    return counts


# ── 导出 ─────────────────────────────────────────────────────────────────

def _one_line(value):
    return " ".join(str(value or "").split())


def _block(value):
    return "\n".join("> " + line for line in str(value or "").splitlines())


def _citation_text(item):
    if not isinstance(item, dict):
        return ""
    location = str(item.get("title") or "资料")
    if item.get("section"):
        location += " › " + str(item["section"])
    if item.get("n") is not None:
        return f"[资料{item['n']}] {location}"
    return location


def export_markdown(pack, meta=None, warning=None):
    """生成操作者可读的 Markdown 导出（问题/状态/回答/依据）。"""
    meta = meta if isinstance(meta, dict) else {}
    doc, warnings = load_doc(pack)
    questions = sort_questions(doc["questions"])
    if warning:
        warnings.append(str(warning))
    counts = {status: 0 for status in STATUSES}
    for question in questions:
        status = question.get("status")
        if status in counts:
            counts[status] += 1

    title = str(meta.get("title") or pack).strip() or pack
    lines = [
        f"# {title} · 观众问答",
        "",
        f"- 事件包：`{pack}`",
    ]
    for key, label in (("subtitle", "副标题"), ("date", "日期"), ("venue", "场地")):
        value = meta.get(key)
        if isinstance(value, str) and value.strip():
            lines.append(f"- {label}：{value.strip()}")
    lines.append(f"- 导出时间：{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    lines.append(
        f"- 问题总数：{len(questions)}（待处理 {counts['pending']} / "
        f"已通过 {counts['approved']} / 已回答 {counts['answered']} / "
        f"已拒绝 {counts['rejected']}）"
    )
    for item in warnings:
        lines.append(f"- 注意：{_one_line(item)}")
    lines.append("")

    if not questions:
        lines.append("_暂无观众提问。_")
        lines.append("")
        return "\n".join(lines)

    for index, question in enumerate(questions, 1):
        status = question.get("status")
        label = STATUS_LABELS.get(status, status)
        lines.append(f"## {index}. [{label}] {_one_line(question.get('text'))}")
        lines.append("")
        lines.append(f"- 状态：{label}（{status}）")
        name = str(question.get("name") or "").strip()
        lines.append(f"- 提问人：{name or '匿名观众'}")
        lines.append(f"- 提交时间：{question.get('created_at') or '未知'}")
        if question.get("answered_at"):
            lines.append(f"- 回答时间：{question['answered_at']}")
        answer = str(question.get("answer") or "").strip()
        if answer:
            heading = "回答" if status == "answered" else "草稿"
            lines.append(f"- {heading}：")
            lines.append(_block(answer))
            cites = [
                text for text in (_citation_text(x) for x in question.get("citations") or [])
                if text
            ]
            if cites:
                lines.append("- 资料依据：" + "；".join(cites))
        lines.append("")

    return "\n".join(lines)
