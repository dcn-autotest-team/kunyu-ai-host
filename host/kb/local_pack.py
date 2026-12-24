"""Lightweight local meeting pack.

Build (pre-meeting):
    raw files + optional manual card
      -> text extraction (pandoc / pdftotext / plain text)
      -> heading/paragraph chunks -> meetings.db (kb_chunks)
      -> brief -> meetings.db (kb_packs) + brief.md export

Retrieve (in-meeting):
    pure-Python character-bigram BM25 over kb_chunks, loaded once per pack.
    No service, no network, no vector store.

Warm / prefetch (before the first question):
    warm() loads and tokenizes the index into a process-wide LRU cache.
    prefetch() scores likely questions in a thread pool and stores answers in
    a TTL/LRU query cache keyed by normalize(query)+top_k (+ budgets/filters).
    Both caches are module-level: HTTP handlers build a fresh provider per
    request, so per-instance caches would never be shared.
"""
import concurrent.futures
import tempfile
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import threading
import time
import unicodedata
import weakref
from collections import OrderedDict
from pathlib import Path
from typing import Dict, List, Optional, Tuple, Union

from utils.logger import logger
from utils.llm_compat import thinking_off_extra_body

from host import vocab
from host.kb.base import (
    Evidence,
    default_evidence_chars,
    default_top_k,
    env_int,
    validate_meeting_id,
)

from host.kb import memory as kb_memory
from host.kb.pack_db import delete_pack, get_pack, load_chunks, probe_pack, save_chunks, upsert_pack
from host.minutes.store import meeting_db_path

KB_DIR = Path(os.getenv("KB_DIR", "meeting_host/kb"))
LLM_BASE = os.getenv("MAGPIE_BASE_URL", "http://127.0.0.1:3425/v1")
LLM_MODEL = os.getenv("HOST_LLM_MODEL", "npu/deepseek-v41-flash-1214-w4a8")

SUPPORTED_EXT = {".md", ".markdown", ".txt", ".pdf", ".docx", ".pptx"}
MAX_FILE_BYTES = int(os.getenv("KB_MAX_FILE_BYTES", str(50 * 1024 * 1024)))
MAX_BRIEF_INPUT = 12000

# Chunk budget: 350-400 chars with a 50-char overlap when a paragraph is cut.
CHUNK_CHARS = max(350, min(400, env_int("KB_CHUNK_CHARS", 380)))
CHUNK_OVERLAP = max(0, min(100, env_int("KB_CHUNK_OVERLAP", 50)))

_CJK_RE = re.compile(r"[\u4e00-\u9fff]+")
_TOKEN_RE = re.compile(r"[\u4e00-\u9fff]+|[a-z0-9]+(?:\.[a-z0-9]+)?")
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+)$")

# Strong refs: WeakValueDictionary let an in-flight lock be GC'd (no holder
# notion), which broke mutual exclusion for concurrent builds of one meeting.
# One lock per (root, meeting_id) lives for the process life: popping on
# release raced blocked waiters, where a thread parked in acquire() kept the
# popped object while a later _lock_for minted a fresh uncontended lock, so
# two builds could run at once. Bounded memory (a Lock per meeting) is fine.
_BUILD_LOCKS: Dict[Tuple[str, str], threading.Lock] = {}
_BUILD_LOCKS_GUARD = threading.Lock()

# Query normalization: drop punctuation and spoken fillers before BM25/cache.
_FILLERS = (
    "就是说", "也就是说", "那个", "这个", "嗯", "呃", "额", "啊", "哦", "呀",
    "吧", "呢", "嘛", "请问", "麻烦问一下", "我想问一下", "想问一下", "问一下",
    "想问一问", "问一问", "然后呢",
)
# Term/homophone alias table: interface only, intentionally empty for now.
# Format: {"spoken variant": "canonical term"}.
QUERY_ALIASES: Dict[str, str] = {}

# File build locks are root-scoped; retrieval caches additionally identify the SQLite source.
_CacheScope = Tuple[str, str]
_INDEX_RETRY = object()


class _QueryGeneration:
    """Held strongly only by query scorers that might still publish a result."""


_QUERY_GENERATIONS = weakref.WeakValueDictionary()
_INDEX_FLIGHTS: Dict[Tuple[_CacheScope, str], Tuple[float, concurrent.futures.Future]] = {}
_INDEX_CACHE: "OrderedDict[Tuple[_CacheScope, str], Dict]" = OrderedDict()
_QUERY_CACHE: "OrderedDict[Tuple, Dict]" = OrderedDict()
_CACHE_LOCK = threading.RLock()
_MAX_INDEX_ENTRIES = max(4, env_int("KB_INDEX_MAX_ENTRIES", 16))
_MAX_QUERY_ENTRIES = max(16, env_int("KB_CACHE_MAX_ENTRIES", 256))
_PREFETCH_POOL: Optional[concurrent.futures.ThreadPoolExecutor] = None
_PREFETCH_POOL_LOCK = threading.Lock()
# Meeting memory (#332): ingestion checks are throttled per (db, client scope)
# because HTTP handlers build a fresh provider per request; instance state
# would re-scan the meetings table on every request.
_MEMORY_TICKS: Dict[Tuple[str, str], float] = {}
_MEMORY_TICK_GUARD = threading.Lock()
_MEMORY_TOP_K = max(1, min(6, env_int("KB_MEMORY_TOP_K", 2)))
_MEMORY_EVIDENCE_CHARS = max(120, min(1500, env_int("KB_MEMORY_EVIDENCE_CHARS", 600)))
_MEMORY_INGEST_THROTTLE_S = max(1, env_int("KB_MEMORY_INGEST_THROTTLE_S", 5))


def normalize_query(text: str) -> str:
    """NFKC + lowercase, punctuation -> space, spoken fillers removed.

    Alias expansion is reserved (QUERY_ALIASES is empty); this function is the
    single entry point for both the cache key and BM25 tokens.
    """
    value = unicodedata.normalize("NFKC", str(text or "")).lower()
    chars: List[str] = []
    for i, ch in enumerate(value):
        category = unicodedata.category(ch)
        if category.startswith("P") or category.startswith("Z"):
            # Keep the decimal point in "9.0" / "v1.2".
            if (ch == "." and 0 < i < len(value) - 1
                    and value[i - 1].isdigit() and value[i + 1].isdigit()):
                chars.append(ch)
            else:
                chars.append(" ")
        else:
            chars.append(ch)
    text_ = "".join(chars)
    for filler in _FILLERS:
        text_ = text_.replace(filler, " ")
    text_ = re.sub(r"\s+", " ", text_).strip()
    if not text_:
        # Fillers-only question: keep something usable rather than empty.
        text_ = re.sub(r"\s+", " ", "".join(chars)).strip()
    for variant, canonical in QUERY_ALIASES.items():
        text_ = text_.replace(variant, canonical)
    return text_


# Question scaffolding carries no content but adds OOV bigrams to BM25. On a
# small pack those OOV bigrams dominate the confidence denominator, so a
# natural phrasing such as "评审是哪天" was rejected while "评审时间" hit.
_QUESTION_NOISE = tuple(sorted(set((
    "什么时候", "什么时间", "哪一天", "几点钟", "多长时间", "是什么", "是哪些",
    "有哪些", "是不是", "能不能", "可不可以", "有没有", "怎么样", "为什么",
    "哪一些", "哪一项", "哪几项", "哪几个", "哪几种", "哪些", "哪项",
    "多少", "多久", "几点", "哪天", "几号", "是谁", "如何", "什么", "请问",
    "一下", "安排", "今天", "现在", "本次", "这次", "呢", "吗", "呀", "吧",
    "啊", "嘛",
)), key=len, reverse=True))


def content_query(text: str, aliases: Optional[Dict[str, str]] = None) -> str:
    """normalize_query + drop question scaffolding, for BM25 scoring only.

    ``aliases`` is the meeting glossary's synonym map (#324): a spoken variant
    becomes its canonical term *before* tokenization, so BM25 looks for the
    spelling the documents use. Cache keys still use ``normalize_query`` so
    prefetch and retrieve keep sharing one entry for the same spoken question.
    """
    value = normalize_query(text)
    for word in _QUESTION_NOISE:
        value = value.replace(word, " ")
    cleaned = re.sub(r"\s+", " ", value).strip()
    if aliases:
        return vocab.apply_aliases(cleaned or normalize_query(text), aliases)
    return cleaned or normalize_query(text)


def _pool() -> concurrent.futures.ThreadPoolExecutor:
    global _PREFETCH_POOL
    if _PREFETCH_POOL is None:
        with _PREFETCH_POOL_LOCK:
            if _PREFETCH_POOL is None:
                _PREFETCH_POOL = concurrent.futures.ThreadPoolExecutor(
                    max_workers=max(1, env_int("KB_PREFETCH_WORKERS", 4)),
                    thread_name_prefix="kb-prefetch",
                )
    return _PREFETCH_POOL


def _cache_key(root: Union[str, _CacheScope], meeting_id: str, query: str, top_k: int,
               max_chars: int, filters: Optional[Dict]) -> Tuple:
    # Older callers pass just the containing directory of meetings.db.
    if isinstance(root, str):
        root = (root, str(Path(root) / "meetings.db"))
    # The memory switch decides whether a hit may come from the memory route;
    # toggling it must not serve an old cached answer from the other policy.
    return (root, meeting_id, normalize_query(query), int(top_k), int(max_chars),
            _filters_key(filters), kb_memory.enabled())


def _filters_key(filters: Optional[Dict]) -> Tuple:
    if not filters:
        return ()
    return tuple(sorted((str(k), json.dumps(v, ensure_ascii=False, sort_keys=True))
                        for k, v in filters.items()))


def _invalidate(root: Union[str, _CacheScope], meeting_id: str) -> int:
    """Drop the index and every cached query for one meeting. Returns count."""
    removed = 0
    with _CACHE_LOCK:
        if isinstance(root, str):
            # A root-only purge predates multiple DBs per root. Drop every
            # matching namespace (including unpublished builds), not just one.
            scopes = {k[0] for cache in (_INDEX_CACHE, _INDEX_FLIGHTS, _QUERY_CACHE, _QUERY_GENERATIONS)
                      for k in cache if k[0][0] == root and k[1] == meeting_id}
        else:
            scopes = {root}
        for scope in scopes:
            _QUERY_GENERATIONS.pop((scope, meeting_id), None)
            _INDEX_FLIGHTS.pop((scope, meeting_id), None)
            _INDEX_CACHE.pop((scope, meeting_id), None)
        for key in [k for k in _QUERY_CACHE if k[0] in scopes and k[1] == meeting_id]:
            _QUERY_CACHE.pop(key, None)
            removed += 1
    return removed


def invalidate_query_cache(meeting_id: Optional[str] = None) -> int:
    """Drop cached query results after a glossary write (#324).

    Alias expansion happens inside ``_score``/``content_query``; a cached
    answer from before the edit would keep the old spelling for its TTL.
    ``meeting_id=None`` means the global layer changed and every meeting's
    cached answers may be stale, so the whole query cache goes.
    """
    removed = 0
    with _CACHE_LOCK:
        keys = [k for k in _QUERY_CACHE if meeting_id is None or k[1] == meeting_id]
        for key in keys:
            _QUERY_CACHE.pop(key, None)
            removed += 1
        if meeting_id is None:
            _QUERY_GENERATIONS.clear()
        else:
            for scope in {k[0] for k in _QUERY_GENERATIONS if k[1] == meeting_id}:
                _QUERY_GENERATIONS.pop((scope, meeting_id), None)
    return removed


def _lock_for(root: str, meeting_id: str) -> threading.Lock:
    with _BUILD_LOCKS_GUARD:
        return _BUILD_LOCKS.setdefault((root, meeting_id), threading.Lock())


def _release_build_lock(root: str, meeting_id: str) -> None:
    """Release the meeting's build lock without dropping it.

    Callers must hold the lock. The registry keeps one lock per meeting for
    the process life so a thread blocked in acquire() and a later _lock_for()
    always see the same object; popping here let a fresh uncontended lock be
    minted while the old one still had waiters, breaking exclusion.
    """
    with _BUILD_LOCKS_GUARD:
        lock = _BUILD_LOCKS.get((root, meeting_id))
    if lock is not None:
        try:
            lock.release()
        except RuntimeError:
            # Not held (e.g. double release); harmless.
            pass


class BuildInProgress(ValueError):
    """An existing build owns this meeting's index."""


def tokens(text: str) -> List[str]:
    """Chinese character bigrams + latin/digit words. No dictionary needed."""
    out: List[str] = []
    for match in _TOKEN_RE.finditer((text or "").lower()):
        seg = match.group(0)
        if _CJK_RE.fullmatch(seg):
            if len(seg) == 1:
                out.append(seg)
            else:
                out.extend(seg[i:i + 2] for i in range(len(seg) - 1))
        else:
            out.append(seg)
    return out


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def _read_text(path: Path) -> str:
    data = path.read_bytes()
    for encoding in ("utf-8", "utf-8-sig", "gb18030"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def _which(env_name: str, binary: str) -> Optional[str]:
    value = os.getenv(env_name)
    if value and Path(value).is_file():
        return value
    return shutil.which(binary)


def _extract(path: Path) -> Tuple[str, Optional[List[Tuple[int, str]]], str]:
    """Return (text, page_list, parser_name). page_list is set for PDF only."""
    ext = path.suffix.lower()
    if ext in (".md", ".markdown", ".txt"):
        return _read_text(path), None, "text"
    if ext == ".pdf":
        binary = _which("KB_PDFTOTEXT_BIN", "pdftotext")
        if not binary:
            raise RuntimeError("缺少 pdftotext；请安装 poppler-utils 或设置 KB_PDFTOTEXT_BIN")
        proc = subprocess.run(
            [binary, "-layout", "-enc", "UTF-8", str(path), "-"],
            capture_output=True, text=True, encoding="utf-8", timeout=120,
        )
        if proc.returncode != 0:
            raise RuntimeError((proc.stderr or "pdftotext failed").strip()[:300])
        pages = []
        for i, page_text in enumerate((proc.stdout or "").split("\f"), 1):
            if page_text.strip():
                pages.append((i, page_text))
        return (proc.stdout or ""), pages, "pdftotext"
    if ext in (".docx", ".pptx"):
        binary = _which("KB_PANDOC_BIN", "pandoc")
        if not binary:
            raise RuntimeError("缺少 pandoc；请安装 pandoc 或设置 KB_PANDOC_BIN")
        proc = subprocess.run(
            [binary, str(path), "-t", "gfm", "--wrap=none"],
            capture_output=True, text=True, encoding="utf-8", timeout=120,
        )
        if proc.returncode != 0:
            raise RuntimeError((proc.stderr or "pandoc failed").strip()[:300])
        return (proc.stdout or ""), None, "pandoc"
    raise RuntimeError(f"不支持的文件类型 {ext or '(无扩展名)'}；支持 {', '.join(sorted(SUPPORTED_EXT))}")


def _chunk_text(text: str, doc_id: str, title: str, page: Optional[int] = None) -> List[Dict]:
    """Split by headings, then by paragraphs, target CHUNK_CHARS (350-400).

    A paragraph cut only by length carries CHUNK_OVERLAP (50) chars into the
    next chunk so a query can still match across the boundary.
    """
    chunks: List[Dict] = []
    section = f"第{page}页" if page else title
    buf: List[str] = []
    buf_len = 0

    def flush(overlap: bool = False):
        nonlocal buf, buf_len
        body = "\n".join(buf).strip()
        if body:
            chunks.append({"text": body, "section": section, "page": page or 0})
        tail = body[-CHUNK_OVERLAP:] if (overlap and CHUNK_OVERLAP and body) else ""
        buf = [tail] if tail else []
        buf_len = len(tail)

    for raw_line in (text or "").splitlines():
        line = raw_line.rstrip()
        heading = _HEADING_RE.match(line.strip())
        if heading:
            flush()
            section = heading.group(2).strip()
            continue
        if not line.strip():
            # paragraph break: flush only when the current buffer is already sizable
            if buf_len >= CHUNK_CHARS // 2:
                flush()
            else:
                buf.append("")
            continue
        if len(line) > CHUNK_CHARS:
            # A single over-long line: hard split with overlap so chunks stay
            # inside the 350-400 char budget.
            flush()
            pos = 0
            while len(line) - pos > CHUNK_CHARS:
                piece = line[pos:pos + CHUNK_CHARS]
                if piece.strip():
                    chunks.append({"text": piece.strip(), "section": section,
                                   "page": page or 0})
                pos += max(1, CHUNK_CHARS - CHUNK_OVERLAP)
            tail = line[pos:]
            buf = [tail] if tail.strip() else []
            buf_len = len(buf[0]) if buf else 0
            continue
        if buf_len + len(line) > CHUNK_CHARS and buf:
            flush(overlap=True)
        buf.append(line)
        buf_len += len(line)
    flush()

    out = []
    for i, item in enumerate(chunks):
        text_i = re.sub(r"\n{3,}", "\n\n", item["text"]).strip()
        if len(text_i) < 5:
            continue
        out.append({
            "chunk_id": f"{doc_id}-{i:03d}",
            "doc_id": doc_id,
            "title": title,
            "section": item["section"],
            "page": item["page"],
            "text": text_i,
        })
    return out


def _fallback_brief(docs: List[Dict], doc_texts: Dict[str, str]) -> str:
    lines = ["# 会议资料简报", ""]
    for doc in docs:
        if doc.get("status") != "ready":
            continue
        lines.append(f"## {doc['title']}")
        text = doc_texts.get(doc["doc_id"], "")
        paragraphs = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
        for para in paragraphs[:2]:
            lines.append(para[:300])
        facts = [ln.strip() for ln in text.splitlines()
                 if re.search(r"\d|年|月|日|版本|V\d|万元|%", ln)][:4]
        if facts:
            lines.append("关键数字/日期：")
            lines.extend(f"- {x[:200]}" for x in facts)
        lines.append("")
    return "\n".join(lines).strip()[:4000]


class LocalPackProvider:
    name = "local"

    def __init__(self, root: Optional[Path] = None, enable_brief: Optional[bool] = None,
                 db_path: Optional[Path] = None):
        self.root = Path(root) if root else KB_DIR
        self.db_path = Path(db_path) if db_path else meeting_db_path()
        self._cache_root = str(self.root.resolve())
        self._cache_scope = (self._cache_root, str(self.db_path.resolve()))
        self.enable_brief = enable_brief if enable_brief is not None else os.getenv("KB_BRIEF", "1") not in ("0", "false", "off")
        # Per-request observability; safe to read after retrieve/warm.
        self.last_cache_hit = False
        self.last_index_hit = False
        self.last_retrieve_ms = 0.0
        self.last_deadline_ms = 0
        self.last_deadline_exceeded = False

    # ── paths / status ────────────────────────────────────────
    def _dir(self, meeting_id: str) -> Path:
        meeting_id = validate_meeting_id(meeting_id)
        path = self.root.resolve() / meeting_id
        if path.resolve() != path:
            raise ValueError("meeting_id escapes KB_DIR")
        return path

    def staging_dir(self, meeting_id: str) -> Path:
        inbox = self._dir(meeting_id) / "inbox"
        inbox.mkdir(parents=True, exist_ok=True)
        return Path(tempfile.mkdtemp(prefix="job-", dir=inbox))

    def _pack(self, meeting_id: str) -> Dict:
        """DB row; first call imports a pre-SQLite pack (meta.json/chunks.jsonl)."""
        pack = get_pack(meeting_id, self.db_path)
        if pack:
            return pack
        return self._import_legacy(meeting_id)

    def _import_legacy(self, meeting_id: str) -> Dict:
        path = self._dir(meeting_id)
        meta_path = path / "meta.json"
        chunks_path = path / "chunks.jsonl"
        if not meta_path.is_file() and not chunks_path.is_file():
            return {}
        meta: Dict = {}
        try:
            if meta_path.is_file():
                meta = json.loads(meta_path.read_text(encoding="utf-8")) or {}
        except (OSError, ValueError):
            meta = {}
        if not isinstance(meta, dict):
            meta = {}
        raw: Dict = {}
        try:
            raw_path = path / "raw_index.json"
            if raw_path.is_file():
                raw = json.loads(raw_path.read_text(encoding="utf-8")) or {}
        except (OSError, ValueError):
            raw = {}
        chunks: List[Dict] = []
        try:
            if chunks_path.is_file():
                for line in chunks_path.read_text(encoding="utf-8").splitlines():
                    line = line.strip()
                    if line:
                        chunks.append(json.loads(line))
        except (OSError, ValueError):
            chunks = []
        manual_md = ""
        try:
            manual_path = path / "manual.md"
            if manual_path.is_file():
                manual_md = manual_path.read_text(encoding="utf-8")[:20000]
        except OSError:
            manual_md = ""
        brief = ""
        try:
            brief_path = path / "brief.md"
            if brief_path.is_file():
                brief = brief_path.read_text(encoding="utf-8")
        except OSError:
            brief = ""
        docs = meta.get("docs") if isinstance(meta.get("docs"), list) else []
        upsert_pack(
            meeting_id, self.db_path,
            provider=self.name,
            status=str(meta.get("status") or ("ready" if chunks else "")),
            error=str(meta.get("error") or ""),
            docs=docs, raw=raw if isinstance(raw, dict) else {},
            manual_md=manual_md, chunk_count=len(chunks) or int(meta.get("chunk_count") or 0),
            brief_ready=bool(brief.strip() or meta.get("brief_ready")),
            brief_md=brief,
            started_at=meta.get("started_at"), queue_at=meta.get("queue_at"),
            updated_at=meta.get("updated_at") or time.time(),
        )
        if chunks:
            save_chunks(meeting_id, chunks, self.db_path)
        logger.info("[KB] imported legacy pack %s chunks=%d", meeting_id, len(chunks))
        return get_pack(meeting_id, self.db_path)

    def probe_status(self, meeting_id: str) -> Dict:
        """Preflight must not trigger _pack's legacy import or create a DB."""
        meeting_id = validate_meeting_id(meeting_id)
        pack = probe_pack(meeting_id, self.db_path)
        data = self._status(meeting_id, pack, probe=True)
        data["has_text"] = bool(pack.get("has_text"))
        data["failed"] = pack.get("status") == "failed"
        return data

    def status(self, meeting_id: str) -> Dict:
        meeting_id = validate_meeting_id(meeting_id)
        self._maybe_ingest_closed(meeting_id)
        return self._status(meeting_id, self._pack(meeting_id))

    def _memory_counts(self, meeting_id: str, probe: bool = False) -> Dict:
        try:
            if probe:
                return kb_memory.probe_counts(meeting_id, self.db_path)
            if not Path(self.db_path).is_file():
                return {"active": 0, "deleted": 0}
            return kb_memory.counts(meeting_id, self.db_path)
        except Exception as exc:
            # Visibility must never break pack status; the failure is logged.
            logger.warning("[KB] memory count failed for %s: %s", meeting_id, exc)
            return {"active": 0, "deleted": 0}

    def _maybe_ingest_closed(self, meeting_id: str) -> None:
        """Close-time ingestion hook: /api/host/status polls here after close.

        Throttled per (db, client scope); a lock already held by a running
        pack build means "retry on the next tick" rather than waiting.
        """
        if not kb_memory.enabled():
            return
        key = (str(self.db_path), meeting_id)
        now = time.monotonic()
        with _MEMORY_TICK_GUARD:
            if now - _MEMORY_TICKS.get(key, 0.0) < _MEMORY_INGEST_THROTTLE_S:
                return
            _MEMORY_TICKS[key] = now
        try:
            pending = kb_memory.pending_meetings(meeting_id, self.db_path, limit=3)
        except Exception as exc:
            logger.warning("[KB] memory pending scan failed: %s", exc)
            return
        for row in pending:
            meeting_key = row.get("meeting_key") or ""
            lock = _lock_for(self._cache_root, meeting_id)
            if not lock.acquire(blocking=False):
                return
            try:
                self._memory_build_job(meeting_id, meeting_key)
            finally:
                _release_build_lock(self._cache_root, meeting_id)

    def _status(self, meeting_id, pack, probe: bool = False):
        counts = self._memory_counts(meeting_id, probe)
        base = {
            "provider": self.name,
            "meeting_id": meeting_id,
            "ready": False,
            "building": False,
            "docs": [],
            "chunk_count": 0,
            "brief_ready": False,
            "error": "",
            "memory_active": counts["active"],
            "memory_deleted": counts["deleted"],
            "memory_enabled": kb_memory.enabled(),
        }
        if not pack:
            return base
        base.update({
            "ready": pack.get("status") == "ready",
            "building": pack.get("status") in ("queued", "building"),
            "docs": pack.get("docs") or [],
            "chunk_count": pack.get("chunk_count") or 0,
            "brief_ready": pack.get("brief_ready") or False,
            "error": pack.get("error") or "",
            "updated_at": pack.get("updated_at"),
        })
        if base["building"]:
            started = pack.get("started_at") or pack.get("queue_at") or 0
            if started and time.time() - started > 600:
                base["building"] = False
                base["error"] = "上次资料解析中断，请重新上传或点重建"
        return base

    # ── build ─────────────────────────────────────────────────
    def queue_build(self, meeting_id: str, files: List[str], manual: str = "",
                    source: str = "pack", meeting_key: str = "") -> Dict:
        """Queue a pack build, or a meeting-memory build (source="memory").

        Memory ingestion reuses this lock/queue/invalidation pipeline instead
        of starting a second index: the job writes kb_memories and rebuilds
        the meeting_id's memory chunks (kb_chunks.source='memory').
        """
        meeting_id = validate_meeting_id(meeting_id)
        source = "memory" if str(source) == "memory" else "pack"
        lock = _lock_for(self._cache_root, meeting_id)
        if not lock.acquire(blocking=False):
            raise BuildInProgress("资料正在解析，请等待完成后再提交")
        try:
            if source == "pack":
                self._dir(meeting_id).mkdir(parents=True, exist_ok=True)
                upsert_pack(
                    meeting_id, self.db_path, provider=self.name, status="queued", error="",
                    started_at=None, queue_at=time.time(),
                )
            _invalidate(self._cache_scope, meeting_id)
            threading.Thread(
                target=self._run_queued_build,
                args=(meeting_id, list(files or []), manual, lock, source, meeting_key),
                name=f"kb-{source}-{meeting_id}", daemon=True,
            ).start()
        except Exception:
            _release_build_lock(self._cache_root, meeting_id)
            raise
        if source == "memory":
            return {"provider": self.name, "meeting_id": meeting_id,
                    "source": "memory", "queued": True, "meeting_key": meeting_key}
        return self.status(meeting_id)

    def _run_queued_build(self, meeting_id, files, manual, lock, source="pack",
                          meeting_key=""):
        try:
            self._build_job(meeting_id, files, manual, source=source,
                            meeting_key=meeting_key)
        finally:
            _release_build_lock(self._cache_root, meeting_id)

    def build(self, meeting_id: str, files: List[str], manual: str = "",
              source: str = "pack", meeting_key: str = "") -> Dict:
        """Synchronous build, used by the close hook, tests and scripts."""
        meeting_id = validate_meeting_id(meeting_id)
        source = "memory" if str(source) == "memory" else "pack"
        lock = _lock_for(self._cache_root, meeting_id)
        lock.acquire()
        try:
            return self._build_job(meeting_id, list(files or []), manual,
                                   source=source, meeting_key=meeting_key)
        finally:
            _release_build_lock(self._cache_root, meeting_id)

    def _memory_build_job(self, meeting_id: str, meeting_key: str) -> Dict:
        """Ingest one closed run; failures are recorded, never swallowed."""
        if not kb_memory.enabled():
            return {"provider": self.name, "meeting_id": meeting_id,
                    "source": "memory", "skipped": "disabled"}
        try:
            result = kb_memory.ingest_meeting(meeting_id, meeting_key, self.db_path)
            _invalidate(self._cache_scope, meeting_id)
            return {"provider": self.name, **result}
        except Exception as exc:
            logger.exception("[KB] memory ingest failed for %s:", meeting_key)
            try:
                kb_memory.mark_ingest(meeting_key, meeting_id, "error", self.db_path,
                                      error=str(exc)[:500])
                _invalidate(self._cache_scope, meeting_id)
            except Exception:
                logger.exception("[KB] memory ingest error state failed:")
            return {"provider": self.name, "meeting_id": meeting_id,
                    "source": "memory", "ok": False, "error": str(exc)[:300]}

    def _build_job(self, meeting_id: str, files: List[str], manual: str,
                   source: str = "pack", meeting_key: str = "") -> Dict:
        if source == "memory":
            return self._memory_build_job(meeting_id, meeting_key)
        path = self._dir(meeting_id)
        path.mkdir(parents=True, exist_ok=True)
        try:
            _invalidate(self._cache_scope, meeting_id)
            pack = self._pack(meeting_id)
            raw_index = dict(pack.get("raw") or {})
            manual_text = (manual or "").strip()[:20000] or str(pack.get("manual_md") or "")
            upsert_pack(
                meeting_id, self.db_path, provider=self.name, status="building", error="",
                started_at=time.time(), manual_md=manual_text, raw=raw_index,
            )
            raw_dir = path / "raw"
            raw_dir.mkdir(parents=True, exist_ok=True)

            # Move new uploads into raw/ by content hash; keep original names in raw_index.
            sources = [Path(src) for src in files]
            for src_path in sources:
                if not src_path.is_file():
                    raise FileNotFoundError(src_path.name)
                if src_path.stat().st_size > MAX_FILE_BYTES:
                    raise RuntimeError(f"{src_path.name} 超过单文件大小限制")
                if src_path.suffix.lower() not in SUPPORTED_EXT:
                    raise RuntimeError(f"{src_path.name}: 不支持的类型 {src_path.suffix}")
            for src_path in sources:
                sha = _sha256(src_path)
                raw_name = f"{sha[:16]}{src_path.suffix.lower()}"
                target = raw_dir / raw_name
                if not target.is_file():
                    shutil.copy2(src_path, target)
                raw_index[raw_name] = {
                    "orig": src_path.name,
                    "sha256": sha,
                    "size": src_path.stat().st_size,
                    "added_at": int(time.time()),
                }

            raw_files = sorted(raw_dir.glob("*"), key=lambda p: p.name)
            docs: List[Dict] = []
            doc_texts: Dict[str, str] = {}
            chunks: List[Dict] = []

            for raw in raw_files:
                if not raw.is_file():
                    continue
                info = raw_index.get(raw.name, {"orig": raw.name})
                doc_id = info.get("sha256", raw.stem)[:12]
                title = Path(info.get("orig") or raw.name).stem
                try:
                    text, pages, parser = _extract(raw)
                    doc_texts[doc_id] = text
                    doc_chunks = []
                    if pages:
                        for page_no, page_text in pages:
                            doc_chunks.extend(_chunk_text(page_text, doc_id, title, page=page_no))
                    else:
                        doc_chunks = _chunk_text(text, doc_id, title)
                    if not doc_chunks:
                        raise RuntimeError("没有可用的文本片段")
                    # _chunk_text numbers chunks per call; a multi-page PDF calls
                    # it once per page, so renumber per document to keep
                    # chunk_id unique across pages (kb_chunks has UNIQUE(meeting_id, chunk_id)).
                    for i, chunk in enumerate(doc_chunks):
                        chunk["chunk_id"] = f"{doc_id}-{i:03d}"
                    chunks.extend(doc_chunks)
                    docs.append({
                        "doc_id": doc_id,
                        "title": title,
                        "filename": info.get("orig") or raw.name,
                        "status": "ready",
                        "parser": parser,
                        "chunks": len(doc_chunks),
                        "chars": len(text),
                        "sha256": info.get("sha256", ""),
                    })
                except Exception as exc:
                    logger.warning("[KB] parse failed for %s: %s", raw.name, exc)
                    docs.append({
                        "doc_id": doc_id,
                        "title": title,
                        "filename": info.get("orig") or raw.name,
                        "status": "failed",
                        "error": str(exc)[:300],
                    })

            # Manual card is a first-class document, replaced on every manual save.
            if manual_text:
                manual_chunks = _chunk_text(manual_text, "manual", "资料卡")
                if manual_chunks:
                    chunks.extend(manual_chunks)
                    doc_texts["manual"] = manual_text
                    docs.append({
                        "doc_id": "manual",
                        "title": "资料卡",
                        "filename": "manual.md",
                        "status": "ready",
                        "parser": "manual",
                        "chunks": len(manual_chunks),
                        "chars": len(manual_text),
                    })

            if not chunks:
                raise RuntimeError("没有可解析的资料；请检查文件格式或填写资料卡")

            save_chunks(meeting_id, chunks, self.db_path)

            brief = self._make_brief(docs, doc_texts, chunks)
            (path / "brief.md").write_text(brief, encoding="utf-8")

            upsert_pack(
                meeting_id, self.db_path, status="ready", error="", docs=docs, raw=raw_index,
                manual_md=manual_text, chunk_count=len(chunks),
                brief_ready=bool(brief.strip()), brief_md=brief,
            )
            _invalidate(self._cache_scope, meeting_id)
            logger.info("[KB] pack ready: %s docs=%d chunks=%d", meeting_id, len(docs), len(chunks))
            return self.status(meeting_id)
        except Exception as exc:
            logger.exception("[KB] build failed for %s:", meeting_id)
            # A failed rebuild must not destroy a pack that already answers:
            # _load_index only accepts status="ready", so flipping to "failed"
            # would silence every question for the rest of the meeting.
            previous = pack or {}
            if previous.get("status") == "ready" and int(previous.get("chunk_count") or 0) > 0:
                upsert_pack(meeting_id, self.db_path, status="ready",
                            error=f"上次重建失败，仍在用旧资料：{str(exc)[:400]}")
            else:
                upsert_pack(meeting_id, self.db_path, status="failed", error=str(exc)[:500])
            return self.status(meeting_id)
        finally:
            inbox = path / "inbox"
            for name in files:
                upload = Path(name)
                if upload.parent.parent == inbox and upload.parent.name.startswith("job-"):
                    try:
                        upload.unlink(missing_ok=True)
                        upload.parent.rmdir()
                    except OSError:
                        pass

    def _make_brief(self, docs: List[Dict], doc_texts: Dict[str, str], chunks: List[Dict]) -> str:
        if not self.enable_brief:
            return _fallback_brief(docs, doc_texts)
        body_parts = []
        budget = MAX_BRIEF_INPUT
        for doc in docs:
            if doc.get("status") != "ready":
                continue
            text = doc_texts.get(doc["doc_id"], "")
            if not text:
                continue
            take = text[:max(500, budget // max(1, len(docs)))]
            body_parts.append(f"## {doc['title']}\n{take}")
            budget -= len(take)
        source = "\n\n".join(body_parts)
        try:
            from openai import OpenAI
            client = OpenAI(api_key="not-needed", base_url=LLM_BASE, timeout=25.0, max_retries=0)
            kwargs = {}
            extra = thinking_off_extra_body()
            if extra:
                kwargs["extra_body"] = extra
            resp = client.chat.completions.create(
                model=LLM_MODEL,
                messages=[
                    {"role": "system", "content": (
                        "你在为一场会议准备资料简报。只使用给定资料，不补充外部知识。"
                        "输出 Markdown，按资料分节，每节 3-6 条要点；单独列出所有数字、日期、版本号、"
                        "负责人和待办；最后列出资料中没有覆盖的问题。总长不超过 1200 字。"
                    )},
                    {"role": "user", "content": f"资料全文：\n\n{source}"},
                ],
                max_tokens=900,
                **kwargs,
            )
            content = (resp.choices[0].message.content or "").strip()
            if content:
                return "# 会议资料简报\n\n" + content
        except Exception as exc:
            logger.warning("[KB] brief generation failed, using fallback: %s", exc)
        return _fallback_brief(docs, doc_texts)

    # ── retrieval ─────────────────────────────────────────────
    def _load_index(self, meeting_id: str) -> Optional[Dict]:
        """Load/tokenize the DB corpus, reusing a process-wide LRU index cache."""
        key = (self._cache_scope, meeting_id)
        while True:
            pack = self._pack(meeting_id)
            memory_live = False
            if kb_memory.enabled():
                try:
                    memory_live = kb_memory.active_count(meeting_id, self.db_path) > 0
                except Exception as exc:
                    logger.warning("[KB] memory index check failed: %s", exc)
                    memory_live = False
            if not (pack and pack.get("status") == "ready") and not memory_live:
                self.last_index_hit = False
                return None
            stamp = (pack.get("updated_at") or 0) if pack else 0
            with _CACHE_LOCK:
                cached = _INDEX_CACHE.get(key)
                if cached and cached.get("stamp") == stamp:
                    _INDEX_CACHE.move_to_end(key)
                    self.last_index_hit = True
                    return cached
                flight = _INDEX_FLIGHTS.get(key)
                leader = flight is None or flight[0] != stamp
                if leader:
                    flight = (stamp, concurrent.futures.Future())
                    _INDEX_FLIGHTS[key] = flight
            self.last_index_hit = False
            future = flight[1]
            if not leader:
                index = future.result()  # Never wait with the cache lock held.
            else:
                try:
                    index = self._build_index(meeting_id, stamp)
                    # Pack metadata and chunks come from separate DB reads. Do
                    # not label new chunks with a retired stamp (or vice versa).
                    current = get_pack(meeting_id, self.db_path)
                    valid = (bool(current) and (current.get("updated_at") or 0) == stamp
                             and (current.get("status") == "ready"
                                  or (kb_memory.enabled()
                                      and kb_memory.active_count(meeting_id, self.db_path) > 0)))
                    with _CACHE_LOCK:
                        if _INDEX_FLIGHTS.get(key) is not flight:
                            index = _INDEX_RETRY
                        else:
                            del _INDEX_FLIGHTS[key]
                            if valid:
                                _INDEX_CACHE[key] = index
                                _INDEX_CACHE.move_to_end(key)
                                while len(_INDEX_CACHE) > _MAX_INDEX_ENTRIES:
                                    _INDEX_CACHE.popitem(last=False)
                            else:
                                index = _INDEX_RETRY
                except BaseException as exc:
                    with _CACHE_LOCK:
                        if _INDEX_FLIGHTS.get(key) is flight:
                            del _INDEX_FLIGHTS[key]
                    future.set_exception(exc)
                    raise
                future.set_result(index)
            if index is not _INDEX_RETRY:
                return index

    def _build_index(self, meeting_id: str, stamp: float) -> Dict:
        chunks = []
        df: Dict[str, int] = {}
        total_len = 0
        for item in load_chunks(meeting_id, self.db_path):
            item.setdefault("source", "pack")
            item["_tokens"] = tokens(item.get("text", ""))
            item["_tf"] = {}
            for token in item["_tokens"]:
                item["_tf"][token] = item["_tf"].get(token, 0) + 1
            for token in set(item["_tokens"]):
                df[token] = df.get(token, 0) + 1
            total_len += len(item["_tokens"])
            chunks.append(item)
        return {
            "stamp": stamp,
            "chunks": chunks,
            "df": df,
            "avgdl": (total_len / len(chunks)) if chunks else 0.0,
        }

    def warm(self, meeting_id: str) -> Dict:
        """Preload the tokenized index before the first question."""
        meeting_id = validate_meeting_id(meeting_id)
        started = time.perf_counter()
        index = self._load_index(meeting_id)
        ms = round((time.perf_counter() - started) * 1000, 2)
        data = {
            "provider": self.name,
            "meeting_id": meeting_id,
            "ready": bool(index and index.get("chunks")),
            "chunks": len(index["chunks"]) if index else 0,
            "index_cached": bool(index) and self.last_index_hit,
            "warm_ms": ms,
        }
        logger.info("[KB] warm %s ready=%s chunks=%d cached=%s ms=%.2f",
                    meeting_id, data["ready"], data["chunks"],
                    data["index_cached"], ms)
        return data

    @staticmethod
    def _matches_filters(chunk: Dict, filters: Optional[Dict]) -> bool:
        if not filters:
            return True
        doc_ids = filters.get("doc_ids") or filters.get("doc_id")
        if doc_ids:
            allowed = {str(x) for x in (doc_ids if isinstance(doc_ids, (list, tuple, set)) else [doc_ids])}
            if str(chunk.get("doc_id") or "") not in allowed:
                return False
        titles = filters.get("titles") or filters.get("title")
        if titles:
            allowed = {str(x) for x in (titles if isinstance(titles, (list, tuple, set)) else [titles])}
            if str(chunk.get("title") or "") not in allowed:
                return False
        sections = filters.get("sections") or filters.get("section")
        if sections:
            allowed = {str(x) for x in (sections if isinstance(sections, (list, tuple, set)) else [sections])}
            if str(chunk.get("section") or "") not in allowed:
                return False
        return True

    def _score(self, meeting_id: str, query: str, top_k: int, max_chars: int,
               filters: Optional[Dict], sources: Tuple[str, ...] = ("pack",)) -> List[Dict]:
        """BM25 scoring over one partition ("pack" / "memory")."""
        index = self._load_index(meeting_id)
        if not index or not index["chunks"]:
            return []
        # 会议术语表把口语变体换成规范写法后再分词（#324）；缓存键仍用
        # normalize_query，同一句问法在 prefetch/retrieve 间共享。
        qtokens = set(tokens(content_query(query, vocab.aliases(meeting_id))))
        if not qtokens:
            return []
        n = len(index["chunks"])
        df = index["df"]
        avgdl = index["avgdl"] or 1.0
        k1, b = 1.2, 0.75
        idf_sum = sum(
            math.log(1 + (n - df.get(token, 0) + 0.5) / (df.get(token, 0) + 0.5))
            for token in qtokens
        )
        scored = []
        for chunk in index["chunks"]:
            if str(chunk.get("source") or "pack") not in sources:
                continue
            if not self._matches_filters(chunk, filters):
                continue
            tf = chunk["_tf"]
            score = 0.0
            for token in qtokens:
                freq = tf.get(token, 0)
                if not freq:
                    continue
                idf = math.log(1 + (n - df.get(token, 0) + 0.5) / (df.get(token, 0) + 0.5))
                score += idf * (freq * (k1 + 1)) / (freq + k1 * (1 - b + b * len(chunk["_tokens"]) / avgdl))
            if score > 0:
                scored.append((score, chunk))
        if not scored:
            return []
        scored.sort(key=lambda pair: pair[0], reverse=True)
        confidence = scored[0][0] / idf_sum if idf_sum else 0.0
        # 0.08：单份小资料只有 1 个 chunk 时，自然问法（如“评审时间是什么时候”）
        # 的 BM25 置信度会被未命中的口语词稀释到 ~0.11，0.12 会误拒正确答案。
        min_conf = float(os.getenv("KB_MIN_CONFIDENCE", "0.08") or 0)
        if confidence < min_conf:
            logger.info("[KB] low confidence %.2f for query=%s", confidence, query[:80])
            return []
        items: List[Dict] = []
        used = 0
        for score, chunk in scored[:max(1, top_k)]:
            text = chunk["text"]
            remaining = max_chars - used
            if remaining <= 80:
                break
            if len(text) > remaining:
                text = text[:remaining].rstrip() + "…"
            used += len(text)
            item = {
                "chunk_id": chunk["chunk_id"],
                "doc_id": chunk.get("doc_id", ""),
                "title": chunk.get("title", ""),
                "section": chunk.get("section", ""),
                "page": int(chunk.get("page") or 0),
                "text": text,
                "score": float(score),
                "uri": chunk.get("uri", ""),
                "source": chunk.get("source") or "pack",
            }
            if item["source"] == "memory":
                item.update({
                    "memory_id": chunk.get("memory_id") or chunk["chunk_id"],
                    "meeting_key": chunk.get("meeting_key") or "",
                    "meeting_title": chunk.get("memory_title") or "",
                    "created_at": chunk.get("memory_created_at") or "",
                    "source_quote": chunk.get("memory_quote") or "",
                })
            items.append(item)
            if used >= max_chars:
                break
        return items

    def _score_all(self, meeting_id: str, query: str, top_k: int, max_chars: int,
                   filters: Optional[Dict]) -> List[Dict]:
        """Two-way recall: meeting memory first when asked to recap, else pack.

        Each partition is scored from the same BM25 index; the memory route
        gets its own small budget so it cannot be drowned by pack chunks.
        """
        memory_items: List[Dict] = []
        recap = False
        if kb_memory.enabled():
            memory_budget = min(_MEMORY_EVIDENCE_CHARS, max(120, max_chars // 2))
            memory_items = self._score(
                meeting_id, query, _MEMORY_TOP_K, memory_budget, filters,
                sources=("memory",))
            recap = kb_memory.has_recap_cue(query)
            if not memory_items and recap:
                used = 0
                for row in kb_memory.recap_rows(
                        meeting_id, query, min(_MEMORY_TOP_K, max(1, top_k)), self.db_path):
                    if not self._matches_filters(row, filters):
                        continue
                    remaining = memory_budget - used
                    if remaining <= 80:
                        break
                    text = row.get("text") or ""
                    if len(text) > remaining:
                        text = text[:remaining].rstrip() + "…"
                    item = dict(row)
                    item["text"] = text
                    memory_items.append(item)
                    used += len(text)
        memory_used = sum(len(item.get("text") or "") for item in memory_items)
        pack_budget = max_chars - memory_used
        pack_items = (self._score(meeting_id, query, top_k, pack_budget, filters,
                                  sources=("pack",))
                      if pack_budget > 80 else [])
        return (memory_items + pack_items) if recap else (pack_items + memory_items)

    def _score_to_cache(self, key, meeting_id, query, top_k, max_chars, filters, ttl_s):
        # Take this before scoring (including an empty/missing pack). A build
        # or delete can complete before this caller gets to publish its result.
        with _CACHE_LOCK:
            generation = _QUERY_GENERATIONS.setdefault(key[:2], _QueryGeneration())
        items = self._score_all(meeting_id, query, top_k, max_chars, filters)
        self._cache_put(key, items, ttl_s, generation)
        return items

    @staticmethod
    def _cache_get(key: Tuple) -> Tuple[Optional[List[Dict]], bool]:
        with _CACHE_LOCK:
            entry = _QUERY_CACHE.get(key)
            if not entry:
                return None, False
            if entry.get("expires_at", 0) <= time.time():
                _QUERY_CACHE.pop(key, None)
                return None, False
            _QUERY_CACHE.move_to_end(key)
            return [dict(item) for item in entry.get("items", [])], True

    @staticmethod
    def _cache_put(key: Tuple, items: List[Dict], ttl_s: float,
                   generation: Optional[_QueryGeneration] = None) -> None:
        if ttl_s <= 0:
            return
        with _CACHE_LOCK:
            if generation is not None and _QUERY_GENERATIONS.get(key[:2]) is not generation:
                return
            _QUERY_CACHE[key] = {
                "expires_at": time.time() + float(ttl_s),
                "items": [dict(item) for item in items],
            }
            _QUERY_CACHE.move_to_end(key)
            while len(_QUERY_CACHE) > _MAX_QUERY_ENTRIES:
                _QUERY_CACHE.popitem(last=False)

    @staticmethod
    def _as_evidence(items: List[Dict]) -> List[Evidence]:
        return [Evidence(**item) for item in items]

    def retrieve(self, meeting_id: str, query: str, top_k: int = 0,
                 max_chars: int = 0, deadline_ms: int = 800,
                 filters: Optional[Dict] = None) -> List[Evidence]:
        """Cache-first BM25 retrieval. deadline_ms is a contract only (BM25 is
        expected well under it); it is recorded for logs, never enforced."""
        started = time.perf_counter()
        meeting_id = validate_meeting_id(meeting_id)
        query = (query or "").strip()
        top_k = int(top_k or default_top_k())
        max_chars = int(max_chars or default_evidence_chars())
        self.last_deadline_ms = int(deadline_ms or 0)
        self.last_deadline_exceeded = False
        self.last_cache_hit = False
        self._maybe_ingest_closed(meeting_id)
        if not query:
            self.last_retrieve_ms = 0.0
            return []
        key = _cache_key(self._cache_scope, meeting_id, query, top_k, max_chars, filters)
        items, hit = self._cache_get(key)
        if hit:
            self.last_cache_hit = True
        else:
            ttl = float(env_int("KB_PREFETCH_TTL_S", 300))
            items = self._score_to_cache(key, meeting_id, query, top_k, max_chars, filters, ttl)
        elapsed_ms = (time.perf_counter() - started) * 1000
        self.last_retrieve_ms = round(elapsed_ms, 2)
        if self.last_deadline_ms and elapsed_ms > self.last_deadline_ms:
            self.last_deadline_exceeded = True
            logger.warning("[KB] retrieve exceeded deadline: %.2fms > %dms query=%s",
                           elapsed_ms, self.last_deadline_ms, query[:80])
        return self._as_evidence(items)

    def prefetch(self, meeting_id: str, queries: List[str], ttl_s: int = 300,
                 top_k: int = 0, max_chars: int = 0,
                 filters: Optional[Dict] = None) -> Dict:
        """Score likely questions in a thread pool and fill the TTL cache.

        Blocks until all submitted queries finish (BM25 is sub-10ms each).
        Budget defaults match answer_with_kb so prefetched entries are hits.
        """
        started = time.perf_counter()
        meeting_id = validate_meeting_id(meeting_id)
        top_k = int(top_k or default_top_k())
        max_chars = int(max_chars or default_evidence_chars())
        ttl_s = max(0, int(ttl_s if ttl_s is not None else 300))
        cleaned = [str(q).strip() for q in (queries or []) if str(q).strip()][:64]
        warm = self.warm(meeting_id)

        def job(text: str) -> bool:
            key = _cache_key(self._cache_scope, meeting_id, text, top_k, max_chars, filters)
            items, hit = self._cache_get(key)
            if hit:
                return True
            self._score_to_cache(key, meeting_id, text, top_k, max_chars, filters, ttl_s)
            return True

        futures = [_pool().submit(job, text) for text in cleaned]
        done, pending = concurrent.futures.wait(
            futures, timeout=max(2, len(cleaned) * 1.0))
        errors = len(pending)
        for future in done:
            try:
                future.result()
            except Exception as exc:
                errors += 1
                logger.warning("[KB] prefetch failed: %s", exc)
        ms = round((time.perf_counter() - started) * 1000, 2)
        data = {
            "provider": self.name,
            "meeting_id": meeting_id,
            "ready": warm["ready"],
            "queued": len(cleaned),
            "ready_count": len(cleaned) - errors,
            "failed": errors,
            "ttl_s": ttl_s,
            "top_k": top_k,
            "max_chars": max_chars,
            "prefetch_ms": ms,
        }
        logger.info("[KB] prefetch %s queued=%d ready=%d failed=%d ttl=%ds ms=%.2f",
                    meeting_id, data["queued"], data["ready_count"], errors, ttl_s, ms)
        return data

    def cache_info(self, meeting_id: Optional[str] = None) -> Dict:
        """Cache visibility for tests/ops; does not touch the filesystem."""
        with _CACHE_LOCK:
            index_entries = len(_INDEX_CACHE)
            query_entries = len(_QUERY_CACHE)
            if meeting_id is None:
                return {"index_entries": index_entries, "query_entries": query_entries}
            meeting_id = validate_meeting_id(meeting_id)
            index_loaded = (self._cache_scope, meeting_id) in _INDEX_CACHE
            per_meeting = sum(1 for k in _QUERY_CACHE
                              if k[0] == self._cache_scope and k[1] == meeting_id)
            return {
                "index_entries": index_entries,
                "query_entries": query_entries,
                "index_loaded": index_loaded,
                "meeting_query_entries": per_meeting,
            }

    def read(self, meeting_id: str, chunk_id: str) -> Optional[Dict]:
        index = self._load_index(meeting_id)
        if not index:
            return None
        for chunk in index["chunks"]:
            if chunk["chunk_id"] == chunk_id:
                return {
                    "chunk_id": chunk["chunk_id"],
                    "doc_id": chunk.get("doc_id"),
                    "title": chunk.get("title"),
                    "section": chunk.get("section"),
                    "page": chunk.get("page"),
                    "text": chunk.get("text"),
                }
        return None

    def brief(self, meeting_id: str) -> str:
        return str(self._pack(validate_meeting_id(meeting_id)).get("brief_md") or "")

    # ── meeting memory (#332) ─────────────────────────────────
    def memory_list(self, meeting_id: Optional[str] = None, include_deleted: bool = True,
                    limit: int = 200) -> List[Dict]:
        if meeting_id:
            meeting_id = validate_meeting_id(meeting_id)
        return kb_memory.list_memories(meeting_id, include_deleted, limit, self.db_path)

    def memory_ingests(self, meeting_id: Optional[str] = None, limit: int = 50) -> List[Dict]:
        if meeting_id:
            meeting_id = validate_meeting_id(meeting_id)
        return kb_memory.ingest_state(meeting_id, self.db_path, limit)
    def memory_counts(self, meeting_id: Optional[str] = None) -> Dict:
        if meeting_id:
            meeting_id = validate_meeting_id(meeting_id)
        return kb_memory.counts(meeting_id, self.db_path)

    @staticmethod
    def memory_enabled() -> bool:
        return kb_memory.enabled()

    def _memory_locked(self, meeting_id: str):
        lock = _lock_for(self._cache_root, meeting_id)
        lock.acquire()
        return lock

    def memory_delete(self, memory_id: Optional[str] = None,
                      meeting_id: Optional[str] = None) -> Optional[Dict]:
        if meeting_id:
            meeting_id = validate_meeting_id(meeting_id)
        scope = meeting_id
        if memory_id:
            row = kb_memory.get_memory(memory_id, self.db_path)
            if not row:
                return None
            scope = row["meeting_id"]
        if not scope:
            return None
        lock = self._memory_locked(scope)
        try:
            result = kb_memory.set_deleted(memory_id=memory_id, meeting_id=meeting_id,
                                           deleted=True, db_path=self.db_path)
            if result:
                kb_memory.refresh_scope(result.get("meeting_ids") or [], self.db_path)
                _invalidate(self._cache_scope, scope)
            return result
        finally:
            _release_build_lock(self._cache_root, scope)

    def memory_restore(self, memory_id: Optional[str] = None,
                       meeting_id: Optional[str] = None) -> Optional[Dict]:
        if meeting_id:
            meeting_id = validate_meeting_id(meeting_id)
        scope = meeting_id
        if memory_id:
            row = kb_memory.get_memory(memory_id, self.db_path)
            if not row:
                return None
            scope = row["meeting_id"]
        if not scope:
            return None
        lock = self._memory_locked(scope)
        try:
            result = kb_memory.set_deleted(memory_id=memory_id, meeting_id=meeting_id,
                                           deleted=False, db_path=self.db_path)
            if result:
                kb_memory.refresh_scope(result.get("meeting_ids") or [], self.db_path)
                _invalidate(self._cache_scope, scope)
            return result
        finally:
            _release_build_lock(self._cache_root, scope)

    def memory_write(self, meeting_id: str, entries: List[Dict],
                     meeting_key: str = "", meeting_title: str = "") -> Dict:
        meeting_id = validate_meeting_id(meeting_id)
        lock = self._memory_locked(meeting_id)
        try:
            result = kb_memory.write_entries(meeting_id, entries, meeting_key,
                                             meeting_title, self.db_path)
            _invalidate(self._cache_scope, meeting_id)
            return result
        finally:
            _release_build_lock(self._cache_root, meeting_id)

    def delete(self, meeting_id: str) -> None:
        meeting_id = validate_meeting_id(meeting_id)
        path = self._dir(meeting_id)
        lock = _lock_for(self._cache_root, meeting_id)
        lock.acquire()
        try:
            delete_pack(meeting_id, self.db_path)
            if path.is_dir():
                shutil.rmtree(path)
            _invalidate(self._cache_scope, meeting_id)
        finally:
            _release_build_lock(self._cache_root, meeting_id)
