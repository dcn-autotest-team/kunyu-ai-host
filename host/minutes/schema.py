"""Ledger schema: item types, evidence/owner/due validation, dedup and conflicts.

Every ledger item carries evidence[{turn_id,t,quote}]. A quote that cannot be
found in the referenced turn is dropped; an item without evidence is dropped.
"""
import hashlib
import re
import unicodedata
from datetime import datetime, timedelta

ITEM_TYPES = ("decision", "action", "risk", "issue", "open_question")
TYPE_LABELS = {
    "decision": "结论",
    "action": "待办",
    "risk": "风险",
    "issue": "问题",
    "open_question": "待确认",
}
TYPE_ALIASES = {
    "decision": "decision", "conclusion": "decision", "结论": "decision", "决定": "decision",
    "action": "action", "todo": "action", "task": "action", "待办": "action", "动作": "action",
    "risk": "risk", "风险": "risk", "隐患": "risk",
    "issue": "issue", "problem": "issue", "问题": "issue", "故障": "issue",
    "open_question": "open_question", "question": "open_question", "待确认": "open_question",
    "open": "open_question",
}
PENDING_OWNER = "待确认"
PRONOUN_OWNERS = {"我", "我们", "咱们", "大家", "各位", "所有人", "团队", "双方"}

_NEGATION_RE = re.compile(r"不|没有|未|取消|无法|不能|别|暂缓")
_DATE_PATTERNS = [
    re.compile(r"\d{4}\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*[日号]?"),
    re.compile(r"\d{1,2}\s*月\s*\d{1,2}\s*[日号]"),
    re.compile(r"\d{4}[-/]\d{1,2}[-/]\d{1,2}"),
    re.compile(r"\d{1,2}[-/]\d{1,2}"),
    re.compile(r"(?:下|本|这)?(?:个)?(?:周|星期)[一二三四五六日天]"),
    re.compile(r"(?:下个?月)\s*\d{1,2}\s*[日号]"),
    re.compile(r"(?:月|年)底(?:前)?|本?月(?:底)?\d{1,2}[日号]?\s*前?"),
    re.compile(r"今天|今日|明天|明日|后天|大后天|年底(?:前)?|月底(?:前)?"),
    re.compile(r"(?:T|D)\s*\+\s*\d+"),
]
_WEEKDAY = {"一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6, "天": 6}


def norm_text(value):
    text = unicodedata.normalize("NFKC", str(value or ""))
    return re.sub(r"\s+", " ", text).strip()


def action_key(text):
    """Normalize an action/statement for idempotent dedup."""
    value = unicodedata.normalize("NFKC", str(text or "")).lower()
    value = re.sub(r"[^\w\u4e00-\u9fff]+", "", value)
    return value


def make_dedup_key(item_type, owner, text):
    return f"{item_type}|{owner or PENDING_OWNER}|{action_key(text)}"


def make_item_id(dedup_key):
    return "it_" + hashlib.sha1(dedup_key.encode("utf-8")).hexdigest()[:12]


def _valid_date(year, month, day):
    try:
        datetime(year, month, day)
        return True
    except ValueError:
        return False


def _next_weekday(now, target, next_week=False, this_week=False):
    monday = now - timedelta(days=now.weekday())
    if next_week:
        monday += timedelta(days=7)
    date = monday + timedelta(days=target)
    if this_week:
        return date
    if date.date() < now.date():
        date += timedelta(days=7)
    return date


def _date_from_month_day(now, month, day):
    year = now.year
    if not _valid_date(year, month, day):
        return None
    if datetime(year, month, day).date() < now.date():
        if _valid_date(year + 1, month, day):
            year += 1
    return datetime(year, month, day)


def parse_due(raw, now=None):
    """Return (due, due_iso, due_unparsed).

    `due` always keeps the original wording. `due_unparsed` is True only when
    the wording exists but our parser cannot resolve it; a missing due is not
    an unparsed one.
    """
    text = norm_text(raw)
    if not text:
        return "", "", False
    now = now or datetime.now()
    value = text.replace(" ", "")

    explicit = re.search(r"(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*[日号]?", value)
    if explicit:
        y, m, d = int(explicit.group(1)), int(explicit.group(2)), int(explicit.group(3))
        if _valid_date(y, m, d):
            return text, datetime(y, m, d).strftime("%Y-%m-%d"), False
        return text, "", True

    explicit2 = re.search(r"(\d{4})[-/](\d{1,2})[-/](\d{1,2})", value)
    if explicit2:
        y, m, d = int(explicit2.group(1)), int(explicit2.group(2)), int(explicit2.group(3))
        if _valid_date(y, m, d):
            return text, datetime(y, m, d).strftime("%Y-%m-%d"), False
        return text, "", True

    month_day = re.search(r"(\d{1,2})\s*月\s*(\d{1,2})\s*[日号]", value)
    if month_day:
        dt = _date_from_month_day(now, int(month_day.group(1)), int(month_day.group(2)))
        if dt:
            return text, dt.strftime("%Y-%m-%d"), False
        return text, "", True

    slash = re.search(r"(\d{1,2})[-/](\d{1,2})", value)
    if slash:
        dt = _date_from_month_day(now, int(slash.group(1)), int(slash.group(2)))
        if dt:
            return text, dt.strftime("%Y-%m-%d"), False
        return text, "", True

    if "今天" in value or "今日" in value:
        return text, now.strftime("%Y-%m-%d"), False
    if "后天" in value:
        return text, (now + timedelta(days=2)).strftime("%Y-%m-%d"), False
    if "大后天" in value:
        return text, (now + timedelta(days=3)).strftime("%Y-%m-%d"), False
    if "明天" in value or "明日" in value:
        return text, (now + timedelta(days=1)).strftime("%Y-%m-%d"), False

    relative_week = re.search(r"(下下|下|本|这)?(?:个)?(?:周|星期)([一二三四五六日天])", value)
    if relative_week:
        prefix, day_char = relative_week.group(1), relative_week.group(2)
        dt = _next_weekday(
            now, _WEEKDAY[day_char],
            next_week=(prefix == "下" or prefix == "下下"),
            this_week=(prefix in ("本", "这")),
        )
        if prefix == "下下":
            dt += timedelta(days=7)
        return text, dt.strftime("%Y-%m-%d"), False

    if "下周" in value or "下星期" in value:
        return text, _next_weekday(now, 0, next_week=True).strftime("%Y-%m-%d"), False
    if "本周" in value or "这周" in value:
        return text, _next_weekday(now, 0, this_week=True).strftime("%Y-%m-%d"), False

    if "年底" in value:
        return text, datetime(now.year, 12, 31).strftime("%Y-%m-%d"), False
    if "月底" in value:
        nxt = (now.replace(day=28) + timedelta(days=4)).replace(day=1)
        return text, (nxt - timedelta(days=1)).strftime("%Y-%m-%d"), False

    next_month = re.search(r"下个?月(\d{1,2})[日号]", value)
    if next_month:
        y, m = now.year, now.month + 1
        if m > 12:
            y, m = y + 1, 1
        d = int(next_month.group(1))
        if _valid_date(y, m, d):
            return text, datetime(y, m, d).strftime("%Y-%m-%d"), False

    day_only = re.search(r"(\d{1,2})\s*[日号]", value)
    if day_only:
        d = int(day_only.group(1))
        y, m = now.year, now.month
        if not _valid_date(y, m, d):
            y, m = (y + 1, 1) if m == 12 else (y, m + 1)
        if _valid_date(y, m, d):
            return text, datetime(y, m, d).strftime("%Y-%m-%d"), False

    t_plus = re.search(r"(?:T|D)\s*\+\s*(\d+)", value, re.IGNORECASE)
    if t_plus:
        return text, (now + timedelta(days=int(t_plus.group(1)))).strftime("%Y-%m-%d"), False

    return text, "", True


def find_due_text(text):
    """Find the first date/time phrase in a sentence (for the local fallback)."""
    value = norm_text(text)
    for pattern in _DATE_PATTERNS:
        match = pattern.search(value)
        if match:
            return match.group(0)
    return ""


_NAME = r"([\u4e00-\u9fff·]{2,6}?|[A-Za-z][A-Za-z0-9_.-]{1,30})"
_WHEN = "|".join(pattern.pattern for pattern in _DATE_PATTERNS)
_LEAD = rf"\s*(?:老师)?(?:在?(?:{_WHEN})前?)?(?:将|会)?(?:来|继续|先|尽快|按时)?\s*"
_ACTION = r"(?:负责(?!人(?!员|事|力|才|数))|跟进|推进|对接|牵头)"
_OTHER_ACTION = r"(?:确认|完成|提交|处理|落实|安排)"
_OWNER_PATTERNS = (
    re.compile(rf"(?:由|(?:请|麻烦)(?:安排|让|由)?|让|叫|安排)\s*{_NAME}{_LEAD}(?:{_ACTION}|{_OTHER_ACTION})"),
    re.compile(rf"^(?:改为|是)?{_NAME}{_LEAD}{_ACTION}"),
    re.compile(rf"^{_NAME}老师确认"),
    # "负责人" can be a job title ("由部门负责人审核"), not a name field.
    re.compile(rf"负责人\s*(?:是|为|:)\s*{_NAME}$"),
)
# A direct request ("张三明天提交") can support a proposed model owner;
# avoid guessing owners for generic fallback text such as "方案完成".
_MODEL_PATTERNS = _OWNER_PATTERNS + (re.compile(rf"^{_NAME}{_LEAD}{_OTHER_ACTION}"),)
# A name before the verb is not enough if the sentence leaves the assignment
# open or withdraws it. Choices between objects ("设备表或纪要") are fine.
_UNRESOLVED_ASSIGNMENT = re.compile(
    rf"\?|还是|或.{{0,12}}(?:负责人|{_ACTION})|(?:吗|呢|吧|么)\s*(?:[,。!;]|$)|"
    r"(?:负责人|人选)\s*(?:是|为|:)?\s*(?:还|尚)?[暂未没待另](?:定|确定|确认|指定|安排|分配)|"
    r"(?:已|被)(?:撤回|撤销|取消|作废)了?\s*(?:[,。!;]|$)"
)
_UNCERTAIN_OWNER = re.compile(
    r"并非|无需|避免|禁止|严禁|拒绝|撤回|建议|可能|考虑|能否|是否|假如|如果|或|谁|待定|待确认|待分配|尚无|暂无|空缺|没定|没选"
)
_NON_NAME = re.compile(
    r"我|你|您|他|她|咱|自己|大家|各位|某人|这项|这件|这次|说|^请|..[和与及]..|"
    r"会后|之后|后续|稍后|下次|需要|必须|决定|继续|尽快|及时|抓紧|有人|专人|相关人员|负责人|"
    r"配合|协助|协调|通知|指定|安排|认真|悉心|密切|直接|统一"
)


def _owner_context(text, quote):
    """Keep negation before a shortened quote and punctuation after it."""
    if text == quote:
        return text
    start = text.find(quote)
    if start < 0 or text.find(quote, start + 1) >= 0:
        return ""  # A repeated fragment may refer to opposite assignments.
    end = start + len(quote)
    boundaries = ",，。!?！？;；\n"
    if quote[-1] not in "。!?！？;；\n":
        tail = re.split(r"[。!！;；\n]", text[end:], maxsplit=1)[0]
        if _UNRESOLVED_ASSIGNMENT.search(norm_text(tail)):
            return ""  # "小王负责，还是小林负责" clipped before the comma.
    if quote[0] not in boundaries:
        while start and text[start - 1] not in boundaries:
            start -= 1
    if quote[-1] not in boundaries:
        while end < len(text) and text[end] not in boundaries:
            end += 1
        end += 1
    return text[start:end]


def _owner_in_clause(clause, patterns):
    for pattern in patterns:
        match = pattern.search(clause)
        if not match:
            continue
        name = match.group(1)
        # Negation in the task itself ("李娜负责处理未完成的任务") is fine.
        lead = clause[:match.end()]
        if (_NEGATION_RE.search(lead) or _UNCERTAIN_OWNER.search(lead)
                or name in PRONOUN_OWNERS or _NON_NAME.search(name) or find_due_text(name)):
            return ""
        return name
    return ""


def _named_owners(text, patterns=_OWNER_PATTERNS):
    value = norm_text(str(text or "").replace("\n", "。"))
    for sentence in re.split(r"(?<=[。!?;])", value):
        sentence = sentence.strip().rstrip("。!;")
        if _UNRESOLVED_ASSIGNMENT.search(sentence):
            continue
        for clause in sentence.split(","):
            name = _owner_in_clause(clause.strip(), patterns)
            if name:
                yield name


def find_owner_text(text):
    names = set(_named_owners(text))
    return names.pop() if len(names) == 1 else ""


def resolve_owner(raw, source_texts):
    """Both model and local candidates need an explicit assignment, not a mention."""
    owner = re.sub(r"\(.*?\)", "", norm_text(raw)).strip()
    if owner and any(owner in _named_owners(text, _MODEL_PATTERNS) for text in source_texts or []):
        return owner
    return PENDING_OWNER


def _compact_with_map(text):
    """NFKC + whitespace-stripped text and each char's index in the source."""
    chars, indices = [], []
    for index, char in enumerate(str(text or "")):
        normalized = unicodedata.normalize("NFKC", char)
        for item in normalized:
            if item.isspace():
                continue
            chars.append(item)
            indices.append(index)
    return "".join(chars), indices


def locate_quote(quote, text):
    """Return the verbatim substring of `text` that the model quoted, else ''.

    Models often emit ASCII punctuation for full-width source text; matching is
    NFKC/whitespace tolerant, but what we store is the raw source substring so
    evidence quotes stay byte-for-byte verbatim.
    """
    raw_quote = str(quote or "").strip()
    raw_text = str(text or "")
    if not raw_quote or not raw_text:
        return ""
    if raw_quote in raw_text:
        return raw_quote
    compact_text, mapping = _compact_with_map(raw_text)
    compact_quote, _ = _compact_with_map(raw_quote)
    if not compact_quote:
        return ""
    start = compact_text.find(compact_quote)
    if start < 0:
        return ""
    first = mapping[start]
    last = mapping[start + len(compact_quote) - 1]
    candidate = raw_text[first:last + 1].strip()
    candidate_compact, _ = _compact_with_map(candidate)
    return candidate if candidate_compact == compact_quote else ""


def turn_key(value):
    """Normalize a turn id from the model: '#12', 12, '12.0' all map to '12'."""
    text = str(value if value is not None else "").strip().lstrip("#").strip()
    if re.fullmatch(r"\d+\.0", text):
        text = text[:-2]
    return text


def normalize_evidence(raw_evidence, turns_by_id):
    out = []
    for raw in raw_evidence or []:
        if not isinstance(raw, dict):
            continue
        key = turn_key(raw.get("turn_id"))
        turn = turns_by_id.get(key)
        if not turn:
            continue
        quote = locate_quote(raw.get("quote"), turn.get("text"))
        if not quote:
            continue
        ev = {"turn_id": turn.get("turn_id"), "t": turn.get("t"), "quote": quote}
        if not any(x["turn_id"] == ev["turn_id"] and x["quote"] == ev["quote"] for x in out):
            out.append(ev)
    return out


def _subject_key(text):
    value = norm_text(text)
    value = re.sub(r"\d{4}\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*[日号]?", "", value)
    value = re.sub(r"\d{1,2}\s*月\s*\d{1,2}\s*[日号]", "", value)
    value = re.sub(r"\d{1,2}[-/]\d{1,2}", "", value)
    value = re.sub(r"\d{1,2}\s*[日号]", "", value)
    value = re.sub(r"(?:下下|下|本|这)?(?:个)?(?:周|星期)[一二三四五六日天]", "", value)
    value = re.sub(r"月底|年底|本周|下周|今天|明天|后天", "", value)
    value = re.sub(r"\d+", "", value)
    for word in ("确定", "决定", "确认", "结论", "定在", "改到", "改为", "调整", "安排",
                 "计划", "预计", "推迟", "延期", "提前", "取消", "时间",
                 "日期", "截止", "之前", "以前", "前", "在", "于", "为", "是", "到",
                 "把", "的", "了", "要", "会", "就", "还", "再", "已", "将"):
        value = value.replace(word, "")
    return action_key(value)


def _conflicts(existing, new):
    if existing.get("type") != new.get("type"):
        return False
    if existing.get("agenda_index") != new.get("agenda_index"):
        return False
    key_a = _subject_key(existing.get("text"))
    key_b = _subject_key(new.get("text"))
    if len(key_a) < 2 or len(key_b) < 2 or key_a != key_b:
        return False
    due_a = existing.get("due") or ""
    due_b = new.get("due") or ""
    if due_a and due_b and due_a != due_b:
        return True
    neg_a = bool(_NEGATION_RE.search(existing.get("text") or ""))
    neg_b = bool(_NEGATION_RE.search(new.get("text") or ""))
    return neg_a != neg_b


def merge_item(existing, new):
    """Idempotent merge by dedup_key; keep first wording, append novel evidence."""
    known = {(x.get("turn_id"), x.get("quote")) for x in existing.get("evidence") or []}
    for ev in new.get("evidence") or []:
        if (ev.get("turn_id"), ev.get("quote")) not in known:
            existing.setdefault("evidence", []).append(ev)
            known.add((ev.get("turn_id"), ev.get("quote")))
    if not existing.get("due") and new.get("due"):
        existing["due"] = new["due"]
        existing["due_unparsed"] = new.get("due_unparsed", False)
        existing["due_iso"] = new.get("due_iso", "")
    existing["updated_at"] = new.get("updated_at")
    return existing


def build_item(raw, turns_by_id, agenda_item=None, now=None):
    """Validate one LLM/local item. Returns (item, None) or (None, reason)."""
    if not isinstance(raw, dict):
        return None, "not_object"
    item_type = TYPE_ALIASES.get(norm_text(raw.get("type")).lower())
    if not item_type:
        return None, "bad_type"
    text = norm_text(raw.get("text") or raw.get("action") or raw.get("content"))
    if not text:
        return None, "empty_text"
    evidence = normalize_evidence(raw.get("evidence"), turns_by_id)
    if not evidence:
        return None, "no_valid_evidence"
    source_texts = []
    for ev in evidence:
        turn = turns_by_id.get(str(ev.get("turn_id")))
        if turn:
            source_texts.append(_owner_context(turn.get("text"), ev["quote"]))
    owner = resolve_owner(raw.get("owner") or raw.get("assignee"), source_texts)
    due, due_iso, due_unparsed = parse_due(raw.get("due") or raw.get("deadline"), now=now)
    agenda = agenda_item
    if not agenda:
        first = turns_by_id.get(str(evidence[0].get("turn_id"))) or {}
        agenda = {"index": first.get("agenda_index", 0),
                  "title": first.get("agenda_title", "")}
    stamp = (now or datetime.now()).isoformat(timespec="seconds")
    dedup = make_dedup_key(item_type, owner, text)
    return {
        "id": make_item_id(dedup),
        "type": item_type,
        "text": text,
        "owner": owner,
        "due": due,
        "due_iso": due_iso,
        "due_unparsed": due_unparsed,
        "status": "open",
        "agenda_index": agenda.get("index", agenda.get("agenda_index", 0)),
        "agenda_title": agenda.get("title", ""),
        "evidence": evidence,
        "dedup_key": dedup,
        "conflicts_with": [],
        "created_at": stamp,
        "updated_at": stamp,
    }, None


def merge_into_ledger(items, new_item):
    """Merge or append; mark deterministic conflicts as disputed."""
    for existing in items:
        if existing.get("dedup_key") == new_item.get("dedup_key"):
            merge_item(existing, new_item)
            return existing
    for existing in items:
        if _conflicts(existing, new_item):
            existing["status"] = "disputed"
            new_item["status"] = "disputed"
            if new_item["id"] not in existing.setdefault("conflicts_with", []):
                existing["conflicts_with"].append(new_item["id"])
            if existing["id"] not in new_item.setdefault("conflicts_with", []):
                new_item["conflicts_with"].append(existing["id"])
    items.append(new_item)
    return new_item
