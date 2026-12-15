"""拒答问题台账（#344）。

`answer_with_kb` 的拒答文案承诺「我先记下来，会后确认」；这里把每次真正
承诺过的拒答写进 meetings.db:kb_open_questions，供会后「未解决问题」清单
查询。存储与资料包/会议记忆同一个 SQLite 文件，但单独一张表：kb_memories
是会后已确认产出，会进 BM25 召回且受单场 30 条上限，拒答问题混进去会污染
召回并挤掉真记忆。

去重键是 meeting_id + 归一化 question，重复拒答只累加 hit_count；建表是
只追加迁移（CREATE TABLE IF NOT EXISTS），老库不受影响。
"""
import hashlib
import json
import re
import unicodedata
from datetime import datetime
from typing import Dict, List, Optional

from host.kb.pack_db import db_file
from host.minutes.store import connect

REASONS = ("no_kb_hit", "low_confidence", "llm_error")
REASON_LABELS = {
    "no_kb_hit": "资料未覆盖",
    "low_confidence": "依据不足",
    "llm_error": "生成失败",
}
# 索引未建好/资料解析中不是「资料缺口」，文案也没有承诺记录；brain 同样
# 明确不把 build_in_progress 记成资料缺口。
TRANSIENT_ERRORS = frozenset({"build_in_progress", "index_not_built"})
# 与 /api/kb/ask、会议记忆同口径的单条正文上限。
MAX_QUESTION_CHARS = 500
MAX_CITATIONS = 10
_ID_PREFIX = "oq-"
_TRAILING = " \t\r\n\u3000。．.！？!?；;，,、"


def normalize_question(value) -> str:
    """Dedupe key: NFKC + casefold + collapsed whitespace + trimmed end punctuation."""
    text = unicodedata.normalize("NFKC", str(value or "")).casefold()
    text = re.sub(r"\s+", " ", text).strip()
    return text.rstrip(_TRAILING).strip()[:MAX_QUESTION_CHARS]


def question_id(meeting_id: str, normalized: str) -> str:
    raw = "\u0001".join((str(meeting_id), str(normalized)))
    return _ID_PREFIX + hashlib.sha1(raw.encode("utf-8")).hexdigest()[:12]


def refusal_reason(result) -> str:
    """Map the answer branch to a stable enum; '' means "don't record"."""
    error = str(getattr(result, "error", "") or "")
    if error in TRANSIENT_ERRORS:
        return ""
    if error == "no_evidence":
        return "no_kb_hit"
    if error in ("unsupported_number", "uncited_number_claim"):
        return "low_confidence"
    if error:
        # LLM exception / empty_llm / empty_answer: generation failed, so the
        # question still needs a human follow-up.
        return "llm_error"
    text = str(getattr(result, "text", "") or "")
    return "no_kb_hit" if "资料里没有" in text else "low_confidence"


def _citations(value) -> List[Dict]:
    if not isinstance(value, list):
        return []
    return [dict(item) for item in value[:MAX_CITATIONS] if isinstance(item, dict)]


def record_refusal(meeting_id: str, question: str, result, db_path=None) -> Optional[str]:
    """Upsert one refused question; returns the row id, or None when skipped.

    Skips non-refusals, empty questions and transient build states. Storage
    failures propagate to the caller, which logs them without touching the
    spoken answer.
    """
    if not getattr(result, "refused", False):
        return None
    raw_question = str(question or "").strip()
    normalized = normalize_question(raw_question)
    if not normalized:
        return None
    reason = refusal_reason(result)
    if not reason:
        return None
    now = datetime.now().isoformat(timespec="seconds")
    qid = question_id(meeting_id, normalized)
    citations = _citations(getattr(result, "citations", None))
    payload = json.dumps(citations, ensure_ascii=False) if citations else None
    conn = connect(db_file(db_path))
    try:
        conn.execute(
            "INSERT INTO kb_open_questions ("
            "id, meeting_id, question, norm_question, refused_reason, citations_json, "
            "created_at, last_refused_at, hit_count) VALUES (?,?,?,?,?,?,?,?,1) "
            "ON CONFLICT(id) DO UPDATE SET "
            "hit_count=kb_open_questions.hit_count + 1, "
            "last_refused_at=excluded.last_refused_at, "
            "refused_reason=excluded.refused_reason, "
            "citations_json=COALESCE(excluded.citations_json, "
            "kb_open_questions.citations_json)",
            (qid, meeting_id, raw_question[:MAX_QUESTION_CHARS], normalized, reason,
             payload, now, now),
        )
    finally:
        conn.close()
    return qid


def _row(row) -> Dict:
    data = dict(row)
    try:
        data["citations"] = json.loads(data.pop("citations_json") or "[]")
    except (TypeError, ValueError):
        data["citations"] = []
    if not isinstance(data["citations"], list):
        data["citations"] = []
    data["reason_label"] = REASON_LABELS.get(data.get("refused_reason"), "")
    return data


def list_open_questions(meeting_id: str, reason: Optional[str] = None,
                        limit: int = 100, db_path=None) -> Dict:
    """Read-side list for the post-meeting panel; never writes a row."""
    if reason and reason not in REASONS:
        raise ValueError("reason must be one of: " + ", ".join(REASONS))
    limit = max(1, min(500, int(limit or 100)))
    conn = connect(db_file(db_path))
    try:
        where = ["meeting_id=?"]
        params: List = [meeting_id]
        if reason:
            where.append("refused_reason=?")
            params.append(reason)
        clause = " WHERE " + " AND ".join(where)
        rows = conn.execute(
            "SELECT id, meeting_id, question, refused_reason, citations_json, "
            "created_at, last_refused_at, hit_count FROM kb_open_questions"
            + clause + " ORDER BY created_at DESC, id LIMIT ?",
            params + [limit],
        ).fetchall()
        summary = conn.execute(
            "SELECT COUNT(*) AS total, COALESCE(SUM(hit_count), 0) AS hits "
            "FROM kb_open_questions" + clause, params,
        ).fetchone()
        return {
            "meeting_id": meeting_id,
            "total": int(summary["total"] or 0),
            "total_hits": int(summary["hits"] or 0),
            "items": [_row(row) for row in rows],
        }
    finally:
        conn.close()
