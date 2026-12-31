"""Owner-editable action items for finished minutes (#326).

The extractor writes `minutes_docs.doc_json["items"]`; operators may then
assign an owner, set a due date, or mark an action done/blocked. Those edits
live next to the document, never inside the extracted items:

    minutes_docs.doc_json["actions_json"] = {
        "version": 1,
        "items": {"it_…": {"owner": "张三", "due": "2026-12-20",
                            "status": "done", "updated_at": "…"}},
    }

Only fields that differ from the extracted baseline are stored, so a patch
that matches the baseline removes the override again and repeating the same
patch is a no-op (idempotent). A document without `actions_json` behaves
exactly like before this feature.

The rendered Markdown is a projection: the `## 待办（action）` section is
rewritten in place using the effective items, so the minutes page and the
read-only share page show the new owner/due/status after a refresh.

Writes are addressed only by an exact `meeting_key` (#390): `meeting_id` is
never used to guess which session to edit. Reads accept `meeting_key` too,
while `file=` (the `minutes_docs.md_name` basename) remains a legacy selector.
"""
import csv
import io
import json
import re
from datetime import datetime

from host.minutes import summarizer
from host.minutes.doc_ref import normalize_minutes_file as _normalize_file
from host.minutes.store import connect, now_iso, resolve_db


STATUSES = ("open", "done", "blocked")
# `disputed` is produced by the extractor when two sources conflict; the API
# exposes it read-only and CSV keeps it visible under this label.
STATUS_LABELS = {"open": "待办", "done": "已完成", "blocked": "阻塞", "disputed": "有冲突"}
_STATUS_BY_LABEL = {label: code for code, label in STATUS_LABELS.items()}

MAX_OWNER_CHARS = 64
MAX_MEETING_ID_CHARS = 200
MAX_MEETING_KEY_CHARS = 200
ACTION_HEADING = "## 待办（action）"
CSV_COLUMNS = ("序号", "待办", "负责人", "截止", "状态")
_OVERLAY_KEYS = ("owner", "due", "status")
_DUE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
_FORMULA_START = ("=", "+", "-", "@", "\t", "\r")


class ActionError(Exception):
    """A client-visible failure: `code`/`message` go into the JSON body."""

    def __init__(self, code, message, status):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


def _invalid(message):
    return ActionError("invalid", message, 400)


def _not_found(message="待办不存在"):
    return ActionError("not_found", message, 404)


# ── field validation ─────────────────────────────────────────────

def normalize_owner(value):
    """`None`/blank clears the override; otherwise trimmed text ≤64 chars."""
    if value is None:
        return ""
    if not isinstance(value, str):
        raise _invalid("owner 需为字符串")
    owner = value.strip()
    if len(owner) > MAX_OWNER_CHARS:
        raise _invalid(f"owner 最长 {MAX_OWNER_CHARS} 字符")
    if "\r" in owner or "\n" in owner:
        raise _invalid("owner 不能包含换行")
    return owner


def normalize_due(value):
    """ISO date `YYYY-MM-DD`; `None`/blank clears the due date."""
    if value is None:
        return ""
    if not isinstance(value, str):
        raise _invalid("due 需为 YYYY-MM-DD 字符串或 null")
    due = value.strip()
    if not due:
        return ""
    if not _DUE_RE.fullmatch(due):
        raise _invalid("due 需为 YYYY-MM-DD 或 null")
    try:
        datetime.strptime(due, "%Y-%m-%d")
    except ValueError:
        raise _invalid("due 不是有效日期")
    return due


def normalize_status(value):
    if not isinstance(value, str):
        raise _invalid("status 需为 open/done/blocked")
    status = value.strip().lower()
    if status not in STATUSES:
        raise _invalid("status 仅支持 open/done/blocked")
    return status


def normalize_meeting_id(value):
    if not isinstance(value, str) or not value.strip():
        raise _invalid("meeting_id 不能为空")
    meeting_id = value.strip()
    if len(meeting_id) > MAX_MEETING_ID_CHARS:
        raise _invalid("meeting_id 过长")
    return meeting_id


def normalize_meeting_key(value):
    """#390 精确会次键：必填、非空白、不含控制/空白字符。"""
    if value is None or (isinstance(value, str) and not value.strip()):
        raise _invalid("需要 meeting_key")
    if not isinstance(value, str):
        raise _invalid("meeting_key 需为字符串")
    key = value.strip()
    if len(key) > MAX_MEETING_KEY_CHARS:
        raise _invalid("meeting_key 过长")
    if any(ch.isspace() or not ch.isprintable() for ch in key):
        raise _invalid("meeting_key 不合法")
    return key


# ── document view ────────────────────────────────────────────────

def _doc_items(doc):
    items = doc.get("items")
    return [x for x in items if isinstance(x, dict)] if isinstance(items, list) else []


def overlay_items(doc):
    """`actions_json` overlay map; absent/garbage means "nothing overridden"."""
    raw = doc.get("actions_json")
    if not isinstance(raw, dict) or not isinstance(raw.get("items"), dict):
        return {}
    return {str(key): dict(value) for key, value in raw["items"].items()
            if isinstance(value, dict)}


def effective_item(item, overlay):
    """Apply the operator overlay to one extracted item (never mutates it)."""
    out = dict(item)
    if "owner" in overlay and isinstance(overlay["owner"], str):
        out["owner"] = overlay["owner"]
    if "status" in overlay and isinstance(overlay["status"], str):
        out["status"] = overlay["status"]
    if "due" in overlay and isinstance(overlay["due"], str):
        due = overlay["due"]
        out["due"] = due
        out["due_iso"] = due
        out["due_unparsed"] = False
    out.setdefault("status", "open")
    out.setdefault("owner", "")
    return out


def effective_items(doc):
    """Full items with the operator overlay applied (Markdown projection)."""
    overlays = overlay_items(doc)
    return [effective_item(item, overlays.get(str(item.get("id")), {}))
            for item in _doc_items(doc)]


def effective_actions(doc):
    """Action rows in ledger order with `index` (0-based) for the API/CSV."""
    overlays = overlay_items(doc)
    actions = []
    for item in _doc_items(doc):
        if item.get("type") != "action":
            continue
        merged = effective_item(item, overlays.get(str(item.get("id")), {}))
        actions.append({
            "index": len(actions),
            "item_id": str(item.get("id") or ""),
            "text": str(item.get("text") or ""),
            "owner": str(merged.get("owner") or ""),
            "due": str(merged.get("due") or ""),
            "due_iso": str(merged.get("due_iso") or ""),
            "due_unparsed": bool(merged.get("due_unparsed")),
            "status": str(merged.get("status") or "open"),
            "agenda_title": str(item.get("agenda_title") or ""),
            "evidence_count": len(item.get("evidence") or []),
        })
    return actions


def normalize_minutes_file(value):
    """Explicit session (`file=` / md_name): ``None`` keeps the legacy path."""
    if value is None:
        return None
    try:
        return _normalize_file(value)
    except ValueError as exc:
        raise _invalid(str(exc))


def _find_meeting_doc(conn, meeting_id, file_name=None, meeting_key=None):
    # Explicit meeting_key is the exact session identity (#390); meeting_id
    # alone is only kept for legacy read paths that still pass file=.
    if meeting_key is not None:
        row = conn.execute(
            "SELECT d.meeting_key, m.meeting_id, d.doc_json, d.markdown, d.md_name "
            "FROM minutes_docs d JOIN meetings m ON m.meeting_key=d.meeting_key "
            "WHERE d.meeting_key=? AND d.md_name IS NOT NULL AND d.md_name<>'' LIMIT 1",
            (meeting_key,),
        ).fetchone()
        if row is not None:
            if file_name is not None and row["md_name"] != file_name:
                raise ActionError("conflict", "meeting_key 与 file 不一致", 409)
            if meeting_id and row["meeting_id"] != meeting_id:
                raise ActionError("conflict", "meeting_key 与 meeting_id 不一致", 409)
        return row
    # No explicit session: byte-for-byte the pre-#390 query and ordering.
    if file_name is None:
        return conn.execute(
            "SELECT d.meeting_key, m.meeting_id, d.doc_json, d.markdown, d.md_name "
            "FROM minutes_docs d "
            "JOIN meetings m ON m.meeting_key=d.meeting_key "
            "WHERE m.meeting_id=? AND d.md_name IS NOT NULL AND d.md_name<>'' "
            "ORDER BY d.generated_at DESC, d.meeting_key DESC LIMIT 1",
            (meeting_id,),
        ).fetchone()
    return conn.execute(
        "SELECT d.meeting_key, m.meeting_id, d.doc_json, d.markdown, d.md_name "
        "FROM minutes_docs d "
        "JOIN meetings m ON m.meeting_key=d.meeting_key "
        "WHERE m.meeting_id=? AND d.md_name=? LIMIT 1",
        (meeting_id, file_name),
    ).fetchone()


def load_actions(db_path=None, meeting_id="", file_name=None, meeting_key=None):
    """(meeting_key, effective actions): exact key, named session or latest one."""
    if meeting_key is not None:
        meeting_key = normalize_meeting_key(meeting_key)
    conn = connect(resolve_db(db_path))
    try:
        row = _find_meeting_doc(conn, meeting_id, file_name, meeting_key)
        if not row:
            raise ActionError("not_found", "纪要不存在或尚未生成", 404)
        doc = json.loads(row["doc_json"] or "{}")
        if not isinstance(doc, dict):
            doc = {}
        return row["meeting_key"], effective_actions(doc)
    finally:
        conn.close()


# ── CSV projection (export and import) ──────────────────────────

def _csv_safe(value):
    """Excel formula-injection guard, mirrored by `_csv_unsafe` on import."""
    text = str(value or "")
    return "'" + text if text[:1] in _FORMULA_START else text


def _csv_unsafe(value):
    text = str(value or "")
    if text[:1] == "'" and text[1:2] in _FORMULA_START:
        return text[1:]
    return text


def render_actions_csv(actions):
    """RFC4180 quoting via `csv`; BOM+CRLF so Excel/WPS open it directly."""
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\r\n")
    writer.writerow(CSV_COLUMNS)
    for row in actions:
        writer.writerow([
            int(row.get("index", 0)) + 1,
            _csv_safe(row.get("text")),
            _csv_safe(row.get("owner")),
            _csv_safe(row.get("due")),
            STATUS_LABELS.get(str(row.get("status")), str(row.get("status") or "")),
        ])
    return "\ufeff" + buf.getvalue()


def parse_actions_csv(text):
    """Inverse of `render_actions_csv`; raises ValueError on a broken sheet."""
    body = str(text or "")
    if body.startswith("\ufeff"):
        body = body[1:]
    rows = list(csv.reader(io.StringIO(body)))
    if not rows:
        raise ValueError("CSV 为空")
    if tuple(rows[0]) != CSV_COLUMNS:
        raise ValueError("CSV 表头不对")
    out = []
    for row in rows[1:]:
        if not row:
            continue
        if len(row) != len(CSV_COLUMNS):
            raise ValueError("CSV 列数不对")
        try:
            index = int(row[0]) - 1
        except ValueError:
            raise ValueError("序号不是整数")
        if index < 0:
            raise ValueError("序号需从 1 开始")
        status = _STATUS_BY_LABEL.get(row[4])
        if status is None:
            status = row[4].strip()
            if status not in STATUS_LABELS:
                raise ValueError("状态列无法识别")
        out.append({
            "index": index,
            "text": _csv_unsafe(row[1]),
            "owner": _csv_unsafe(row[2]),
            "due": _csv_unsafe(row[3]),
            "status": status,
        })
    return out


# ── Markdown projection ─────────────────────────────────────────

def _section_span(lines):
    start = None
    for index, line in enumerate(lines):
        if line.strip() == ACTION_HEADING:
            start = index
            break
    if start is None:
        return None
    end = len(lines)
    for index in range(start + 1, len(lines)):
        stripped = lines[index].strip()
        if stripped.startswith("## ") or (stripped.startswith("# ") and stripped):
            end = index
            break
    return start, end


def rewrite_action_section(markdown, actions):
    """Replace the action lines inside the rendered Markdown, keep the rest."""
    lines = str(markdown or "").split("\n")
    span = _section_span(lines)
    if span is None:
        return markdown, False
    start, end = span
    body = summarizer.item_lines(actions, "action") or ["- 未识别到"]
    new_lines = lines[:start + 1] + body
    tail = lines[end:]
    if tail and tail[0].strip() != "":
        new_lines.append("")
    new_lines += tail
    return "\n".join(new_lines), True


# ── PATCH ───────────────────────────────────────────────────────

def _pick_action(doc, item_id, index):
    actions = effective_actions(doc)
    if item_id:
        for row in actions:
            if row["item_id"] == item_id:
                return row
        if any(str(x.get("id") or "") == item_id for x in _doc_items(doc)):
            raise ActionError("not_action", "该条目不是待办", 400)
        raise _not_found()
    if index is not None:
        if not 0 <= index < len(actions):
            raise _not_found("待办行号不存在")
        return actions[index]
    raise _invalid("需要 item_id 或 index")


def _baseline(item):
    return {
        "owner": str(item.get("owner") or ""),
        "due": str(item.get("due_iso") or ""),
        "status": str(item.get("status") or "open"),
    }


def patch_action(db_path=None, meeting_id="", item_id=None, index=None,
                 fields=None, now=None, file_name=None, meeting_key=None):
    """Validate, merge, persist and return the idempotent PATCH payload.

    ``meeting_key`` is required (#390): never resolve a write by guessing a
    session from a shared ``meeting_id``. ``file``/``meeting_id`` still act as
    consistency checks when supplied.
    """
    meeting_key = normalize_meeting_key(meeting_key)
    fields = dict(fields or {})
    if not fields:
        raise _invalid("没有可更新的字段")
    requested = {}
    if "owner" in fields:
        requested["owner"] = normalize_owner(fields["owner"])
    if "due" in fields:
        requested["due"] = normalize_due(fields["due"])
    if "status" in fields:
        requested["status"] = normalize_status(fields["status"])
    if not requested:
        raise _invalid("没有可更新的字段")
    stamp = str(now or now_iso())

    conn = connect(resolve_db(db_path))
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            row = _find_meeting_doc(conn, meeting_id, file_name, meeting_key)
            if not row:
                raise ActionError("not_found", "纪要不存在或尚未生成", 404)
            if not meeting_id:
                meeting_id = str(row["meeting_id"] or "")
            doc = json.loads(row["doc_json"] or "{}")
            if not isinstance(doc, dict):
                doc = {}
            picked = _pick_action(doc, item_id, index)
            overlay = overlay_items(doc)
            item = next((x for x in _doc_items(doc)
                         if str(x.get("id") or "") == picked["item_id"]), None)
            base = _baseline(item or {})
            current = {"owner": picked["owner"], "due": picked["due_iso"],
                       "status": picked["status"]}
            merged = {
                "owner": requested.get("owner", current["owner"]),
                "due": requested.get("due", current["due"]),
                "status": requested.get("status", current["status"]),
            }
            # Deterministic for identical requests: "changed" describes the
            # override against the extracted baseline, not who wrote first.
            changed = any(requested[key] != base[key] for key in requested)
            if merged == current:
                # Exact same effective state: no write, identical response.
                payload = _payload(meeting_id, row["meeting_key"], doc,
                                   picked["item_id"], changed)
                conn.execute("COMMIT")
                return payload
            entry = {key: value
                     for key, value in (overlay.get(picked["item_id"]) or {}).items()
                     if key in _OVERLAY_KEYS}
            for key, value in requested.items():
                if value == base[key]:
                    entry.pop(key, None)
                else:
                    entry[key] = value
            items_map = {}
            if entry:
                entry["updated_at"] = stamp
                items_map[picked["item_id"]] = entry
            for key, value in overlay.items():
                if key != picked["item_id"]:
                    items_map[key] = value
            if items_map:
                doc["actions_json"] = {"version": 1, "items": items_map}
            else:
                doc.pop("actions_json", None)
            markdown, markdown_changed = rewrite_action_section(
                row["markdown"], effective_items(doc))
            conn.execute(
                "UPDATE minutes_docs SET doc_json=?, markdown=? WHERE meeting_key=?",
                (json.dumps(doc, ensure_ascii=False),
                 markdown if markdown_changed else row["markdown"],
                 row["meeting_key"]),
            )
            conn.execute("COMMIT")
            return _payload(meeting_id, row["meeting_key"], doc,
                            picked["item_id"], changed)
        except Exception:
            conn.execute("ROLLBACK")
            raise
    finally:
        conn.close()


def _payload(meeting_id, meeting_key, doc, item_id, changed=False):
    actions = effective_actions(doc)
    item = next((row for row in actions if row["item_id"] == item_id), None)
    return {
        "meeting_id": meeting_id,
        "meeting_key": meeting_key,
        "changed": bool(changed),
        "item": item,
        "actions": actions,
    }
