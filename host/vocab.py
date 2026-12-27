"""Meeting glossary: ASR hotwords + KB term aliases (issue #324).

One glossary, two layers:

* global  -> ``VOCAB_DIR/global.json``          - applies to every meeting
* meeting -> ``VOCAB_DIR/meetings/<id>.json``   - overrides the global layer

The merge is per canonical term (the meeting entry wins); a meeting entry also
supersedes a global entry whose term is one of its synonyms, so "同一词两套写法"
resolves to the meeting spelling. A missing file is an empty glossary: there is
no migration step and rollback is deleting ``VOCAB_DIR``. Writes are
temp-file + ``os.replace`` atomic, the same style as ``server/meeting_registry.py``.

Consumers (both are existing surfaces, no second config file):

* ``host/qwen_asr.py`` / ``host/kuntai_asr.py`` / ``host/local_asr.py`` and
  ``server/asr_server.py`` send ``current_hotwords()`` as the request field
  ``hotwords`` — the name ``server/asr_server.py`` already logs from the ASR
  WebSocket config;
* ``host/kb/local_pack.py`` reads ``aliases()`` as the query-side synonym map
  (replace semantics: the shape ``QUERY_ALIASES`` already reserved).
"""
from __future__ import annotations

import json
import os
import re
import tempfile
import threading
import unicodedata
from pathlib import Path
from typing import Dict, List, Optional

from host.kb.base import require_meeting_id, validate_meeting_id
from utils.logger import logger

VOCAB_DIR = Path(os.getenv("VOCAB_DIR", "meeting_host/vocab"))

# 热词上限：条数/单词长度/Synonyms 数。上限存在是为了不让 boosting 被稀释
# （issue #324 风险段：超过 200 条建议截断）。
MAX_TERMS = 200
MAX_TERM_CHARS = 32
MAX_SYNONYMS = 8
MAX_TYPE_CHARS = 16
MAX_READING_CHARS = 32
# #328 双语字幕的锁定译法：每个词条可按目标语言给一条固定译法。
MAX_TRANSLATION_LANGS = 5
MAX_TRANSLATION_CHARS = 64

LIMITS = {
    "max_terms": MAX_TERMS,
    "max_term_chars": MAX_TERM_CHARS,
    "max_synonyms": MAX_SYNONYMS,
    "max_type_chars": MAX_TYPE_CHARS,
    "max_reading_chars": MAX_READING_CHARS,
    "max_translation_langs": MAX_TRANSLATION_LANGS,
    "max_translation_chars": MAX_TRANSLATION_CHARS,
}

# 逗号用于把热词拼进一个表单字段，换行/控制字符会破坏日志与 multipart。
_FORBIDDEN = (",",)
# 译法键是 BCP-47 风格的短标签（en / ja / ko / zh-Hans / zh-Hant ...）。
_LANG_KEY = re.compile(r"[A-Za-z][A-Za-z0-9-]{1,15}")

_LOCK = threading.RLock()
# (mtime_ns, size) -> terms；写入后 os.replace 会换掉 mtime，缓存自然失效。
_READ_CACHE: Dict[str, tuple] = {}
# 每层最多 200 条；JSON 单文件不会因此变大到需要流式读取。
MAX_FILE_BYTES = 512 * 1024

_ACTIVE = {"meeting_id": None}


# ─── 校验 ────────────────────────────────────────────────────────────
def _clean_text(value, field: str, limit: int) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{field} 必须是字符串")
    text = unicodedata.normalize("NFKC", value).strip()
    if any(ch in _FORBIDDEN or unicodedata.category(ch) in ("Cc", "Cf") for ch in text):
        raise ValueError(f"{field} 含非法字符（逗号或控制字符）")
    if len(text) > limit:
        raise ValueError(f"{field} 超过 {limit} 字")
    return text


def validate_terms(raw) -> List[Dict]:
    """Return cleaned term entries or raise ValueError naming the bad row."""
    if not isinstance(raw, list):
        raise ValueError("terms 必须是数组")
    if len(raw) > MAX_TERMS:
        raise ValueError(f"术语最多 {MAX_TERMS} 条，收到 {len(raw)} 条")
    cleaned: List[Dict] = []
    seen = set()
    for i, item in enumerate(raw):
        if not isinstance(item, dict):
            raise ValueError(f"terms[{i}] 必须是对象")
        term = _clean_text(item.get("term"), f"terms[{i}].term", MAX_TERM_CHARS)
        if not term:
            raise ValueError(f"terms[{i}].term 不能为空")
        key = _fold(term)
        if key in seen:
            raise ValueError(f"terms[{i}].term 重复：{term}")
        seen.add(key)
        kind = "" if item.get("type") is None else _clean_text(
            item.get("type"), f"terms[{i}].type", MAX_TYPE_CHARS)
        reading = "" if item.get("reading") is None else _clean_text(
            item.get("reading"), f"terms[{i}].reading", MAX_READING_CHARS)
        raw_syn = item.get("synonyms") or []
        if not isinstance(raw_syn, list):
            raise ValueError(f"terms[{i}].synonyms 必须是数组")
        if len(raw_syn) > MAX_SYNONYMS:
            raise ValueError(f"terms[{i}].synonyms 最多 {MAX_SYNONYMS} 个")
        synonyms: List[str] = []
        seen_syn = set()
        for j, syn in enumerate(raw_syn):
            value = _clean_text(syn, f"terms[{i}].synonyms[{j}]", MAX_TERM_CHARS)
            if not value:
                raise ValueError(f"terms[{i}].synonyms[{j}] 不能为空")
            syn_key = _fold(value)
            if syn_key == key:
                raise ValueError(f"terms[{i}].synonyms[{j}] 与词条相同：{value}")
            if syn_key in seen_syn:
                continue
            seen_syn.add(syn_key)
            synonyms.append(value)
        raw_trans = item.get("translations")
        translations: Dict[str, str] = {}
        if raw_trans is not None:
            if not isinstance(raw_trans, dict):
                raise ValueError(f"terms[{i}].translations 必须是对象")
            if len(raw_trans) > MAX_TRANSLATION_LANGS:
                raise ValueError(
                    f"terms[{i}].translations 最多 {MAX_TRANSLATION_LANGS} 种语言")
            for lang, value in raw_trans.items():
                if not isinstance(lang, str) or not _LANG_KEY.fullmatch(lang):
                    raise ValueError(
                        f"terms[{i}].translations 语言标签非法：{lang!r}")
                text = _clean_text(value, f"terms[{i}].translations.{lang}",
                                   MAX_TRANSLATION_CHARS)
                if not text:
                    raise ValueError(f"terms[{i}].translations.{lang} 不能为空")
                translations[lang] = text
        entry = {"term": term, "type": kind, "reading": reading,
                 "synonyms": synonyms}
        if translations:
            entry["translations"] = translations
        cleaned.append(entry)
    return cleaned


def _fold(text: str) -> str:
    """Query-side key shape: NFKC + lowercase + punctuation -> space.

    Mirrors the character mapping in ``host/kb/local_pack.normalize_query``
    (which additionally strips spoken fillers). Aliases are term names, not
    filler phrases, so fillers are irrelevant here; this module cannot import
    local_pack (local_pack imports it).
    """
    value = unicodedata.normalize("NFKC", str(text or "")).lower()
    chars = [ch if not unicodedata.category(ch).startswith(("P", "Z")) else " "
             for ch in value]
    return re.sub(r"\s+", " ", "".join(chars)).strip()


def fold_term(text: str) -> str:
    """Public key shape: same normalization used for term/synonym matching."""
    return _fold(text)


# ─── 读写 ────────────────────────────────────────────────────────────
def _global_path() -> Path:
    return VOCAB_DIR / "global.json"


def _meeting_path(meeting_id: str) -> Path:
    return VOCAB_DIR / "meetings" / f"{validate_meeting_id(meeting_id)}.json"


def _read(path: Path) -> List[Dict]:
    try:
        stat = path.stat()
    except FileNotFoundError:
        return []
    except OSError as exc:
        logger.warning("[VOCAB] stat failed %s: %s", path, exc)
        return []
    if stat.st_size > MAX_FILE_BYTES:
        logger.warning("[VOCAB] %s larger than %d bytes; ignored", path, MAX_FILE_BYTES)
        return []
    stamp = (stat.st_mtime_ns, stat.st_size)
    with _LOCK:
        cached = _READ_CACHE.get(str(path))
    if cached and cached[0] == stamp:
        return cached[1]
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        logger.warning("[VOCAB] unreadable %s: %s", path, exc)
        return []
    raw = payload.get("terms") if isinstance(payload, dict) else None
    try:
        terms = validate_terms(raw if raw is not None else [])
    except ValueError as exc:
        # 手改坏的文件不能让整场会议失去转写能力：降级为空表并留证据。
        logger.warning("[VOCAB] invalid %s: %s", path, exc)
        return []
    with _LOCK:
        _READ_CACHE[str(path)] = (stamp, terms)
    return terms


def _write(path: Path, terms: List[Dict]) -> None:
    payload = {"version": 1, "terms": terms}
    body = json.dumps(payload, ensure_ascii=False, indent=2)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(body)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass
    with _LOCK:
        _READ_CACHE.pop(str(path), None)


def load_global() -> List[Dict]:
    return _read(_global_path())


def load_meeting(meeting_id: str) -> List[Dict]:
    return _read(_meeting_path(meeting_id))


def save_global(raw_terms) -> List[Dict]:
    terms = validate_terms(raw_terms)
    with _LOCK:
        _write(_global_path(), terms)
    return terms


def save_meeting(meeting_id: str, raw_terms) -> List[Dict]:
    meeting_id = require_meeting_id(meeting_id)
    terms = validate_terms(raw_terms)
    with _LOCK:
        _write(_meeting_path(meeting_id), terms)
    return terms


def clear_meeting(meeting_id: str) -> bool:
    """Drop the meeting layer so the meeting falls back to the global one."""
    meeting_id = require_meeting_id(meeting_id)
    path = _meeting_path(meeting_id)
    with _LOCK:
        _READ_CACHE.pop(str(path), None)
        if not path.exists():
            return False
        path.unlink()
    return True


def clear_global() -> bool:
    path = _global_path()
    with _LOCK:
        _READ_CACHE.pop(str(path), None)
        if not path.exists():
            return False
        path.unlink()
    return True


# ─── 合并 ────────────────────────────────────────────────────────────
def merge(global_terms: List[Dict], meeting_terms: List[Dict]) -> List[Dict]:
    """Global layer first, then the meeting layer overrides per canonical term.

    覆盖是整条替换（含 type/reading/synonyms）；会级条目的 synonyms 命中全局
    词条名时，该全局词条整体让位，避免同一实体两套写法的两个词条同时存在。
    """
    superseded = set()
    for entry in meeting_terms:
        for syn in entry.get("synonyms") or []:
            superseded.add(_fold(syn))
    merged: Dict[str, Dict] = {}
    for entry in global_terms:
        key = _fold(entry.get("term") or "")
        if not key or key in superseded:
            continue
        merged[key] = entry
    for entry in meeting_terms:
        key = _fold(entry.get("term") or "")
        if key:
            merged[key] = entry
    return list(merged.values())


def effective(meeting_id: Optional[str] = None) -> List[Dict]:
    """Global + (when a meeting id is given) the meeting override."""
    meeting_terms = load_meeting(meeting_id) if meeting_id else []
    return merge(load_global(), meeting_terms)


def hotwords(meeting_id: Optional[str] = None) -> List[str]:
    """Canonical terms plus their synonyms, deduped and capped for boosting."""
    seen = set()
    out: List[str] = []
    for entry in effective(meeting_id):
        for word in [entry.get("term") or "", *(entry.get("synonyms") or [])]:
            key = _fold(word)
            if not key or key in seen:
                continue
            seen.add(key)
            out.append(word)
    return out[:MAX_TERMS]


def hotwords_param() -> str:
    """Comma-joined value for the ASR request field; "" means "send nothing".

    总是取本进程正在开的会（全局 + 会级覆盖）：ASR 客户端在请求时调用，
    没有 second argument 就没有"到底读哪一层"的歧义。
    """
    return ",".join(current_hotwords())


def _compact(value: str) -> str:
    """Letters/digits/CJK only, NFKC + casefold (for echo comparison)."""
    return "".join(ch.casefold() for ch in unicodedata.normalize("NFKC", str(value or ""))
                   if ch.isalnum())


def is_hotword_echo(text: str, hotwords: Optional[List[str]] = None) -> bool:
    """Detect Qwen3-ASR prompt-mode echo on silence/noise.

    2026-12-27 live trace: with HOST_ASR_HOTWORDS_MODE=prompt, Qwen3-ASR
    returned "鲲语，昆语，神州鲲泰，严文会。" verbatim for silence/room noise
    (the prompt itself). A transcript made only of glossary terms and
    containing at least two term occurrences is treated as a hallucinated
    prompt echo and dropped. A single real wake word ("鲲语") is kept.
    """
    body = _compact(text)
    if not body:
        return False
    terms = current_hotwords() if hotwords is None else list(hotwords)
    words = []
    for term in terms:
        key = _compact(term)
        if key and key not in words:
            words.append(key)
    if not words:
        return False
    words.sort(key=len, reverse=True)
    remaining, count = body, 0
    while remaining:
        for word in words:
            if remaining.startswith(word):
                remaining = remaining[len(word):]
                count += 1
                break
        else:
            return False
    return count >= 2


# ─── ASR 注入方式（#417）────────────────────────────────────────────────
# 8001 的 vLLM qwen3-asr 接受 hotwords 字段但不消费；它可用的上下文通道是
# OpenAI 转写接口的 prompt 字段（vLLM 映射成 stt_params.request_prompt，
# 拼进 system turn）。field 保持 #324 现状；prompt/off 是可选开关，
# 默认 field，未配置时请求体不变。改默认值需产品/部署决策。
HOTWORDS_MODES = ("field", "prompt", "off")
DEFAULT_HOTWORDS_MODE = "field"


def hotwords_mode() -> str:
    """HOST_ASR_HOTWORDS_MODE 的值；未配置或拼错时按 field（现状）。"""
    raw = (os.getenv("HOST_ASR_HOTWORDS_MODE") or "").strip().lower()
    if not raw:
        return DEFAULT_HOTWORDS_MODE
    if raw not in HOTWORDS_MODES:
        logger.warning(
            "[VOCAB] invalid HOST_ASR_HOTWORDS_MODE=%r; using %s",
            raw, DEFAULT_HOTWORDS_MODE,
        )
        return DEFAULT_HOTWORDS_MODE
    return raw


def aliases(meeting_id: Optional[str] = None) -> Dict[str, str]:
    """KB query-side map {spoken variant: canonical term} (replace semantics)."""
    out: Dict[str, str] = {}
    for entry in effective(meeting_id):
        term_key = _fold(entry.get("term") or "")
        for syn in entry.get("synonyms") or []:
            key = _fold(syn)
            if key and key != term_key:
                out[key] = term_key
    return out


def apply_aliases(text: str, alias_map: Dict[str, str]) -> str:
    """Longest-first replace so a short synonym cannot eat a longer one."""
    if not alias_map or not text:
        return text
    for key in sorted(alias_map, key=len, reverse=True):
        if key in text:
            text = text.replace(key, alias_map[key])
    return text


# ─── 当前会议 ──────────────────────────────────────────────────────────
def set_active_meeting(meeting_id: Optional[str]) -> None:
    """Called from ``host/brain.py`` where a real run's identity is fixed.

    会议 id 来自调用方（实例 id 或事件包里的自由文本）；术语表用不上的 id
    （含汉字/点号/超长）只降级为"全局层"，绝不能因此打断开会。
    """
    if meeting_id is None:
        _ACTIVE["meeting_id"] = None
        return
    try:
        _ACTIVE["meeting_id"] = validate_meeting_id(meeting_id)
    except ValueError:
        logger.warning("[VOCAB] meeting id unusable for the glossary (%r); "
                       "global layer only", meeting_id)
        _ACTIVE["meeting_id"] = None


def active_meeting() -> Optional[str]:
    return _ACTIVE["meeting_id"]


def current_hotwords() -> List[str]:
    """Hotwords for the meeting this process is running (global if none)."""
    return hotwords(active_meeting())
