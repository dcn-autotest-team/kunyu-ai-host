"""Lightweight local meeting pack.

Build (pre-meeting):
    raw files + optional manual card
      -> text extraction (pandoc / pdftotext / plain text)
      -> heading/paragraph chunks (chunks.jsonl)
      -> brief.md (one local-LLM call, deterministic fallback)
      -> meta.json

Retrieve (in-meeting):
    pure-Python character-bigram BM25 over chunks.jsonl, loaded once per pack.
    No service, no network, no vector store.

Warm / prefetch (before the first question):
    warm() loads and tokenizes the index into a process-wide LRU cache.
    prefetch() scores likely questions in a thread pool and stores answers in
    a TTL/LRU query cache keyed by normalize(query)+top_k (+ budgets/filters).
    Both caches are module-level: HTTP handlers build a fresh provider per
    request, so per-instance caches would never be shared.
"""
import concurrent.futures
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
from collections import OrderedDict
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from utils.logger import logger

from host.kb.base import (
    Evidence,
    default_evidence_chars,
    default_top_k,
    env_int,
    validate_meeting_id,
)

KB_DIR = Path(os.getenv("KB_DIR", "meeting_host/kb"))
LLM_BASE = os.getenv("MAGPIE_BASE_URL", "http://127.0.0.1:3425/v1")
LLM_MODEL = os.getenv("HOST_LLM_MODEL", "npu/deepseek-v41-flash-1017-w4a8")

SUPPORTED_EXT = {".md", ".markdown", ".txt", ".pdf", ".docx", ".pptx"}
MAX_FILE_BYTES = int(os.getenv("KB_MAX_FILE_BYTES", str(50 * 1024 * 1024)))
MAX_BRIEF_INPUT = 12000

# Chunk budget: 350-400 chars with a 50-char overlap when a paragraph is cut.
CHUNK_CHARS = max(350, min(400, env_int("KB_CHUNK_CHARS", 380)))
CHUNK_OVERLAP = max(0, min(100, env_int("KB_CHUNK_OVERLAP", 50)))

_CJK_RE = re.compile(r"[\u4e00-\u9fff]+")
_TOKEN_RE = re.compile(r"[\u4e00-\u9fff]+|[a-z0-9]+(?:\.[a-z0-9]+)?")
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+)$")

_BUILD_LOCKS: Dict[str, threading.Lock] = {}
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

# Process-wide caches (see module docstring). Keys are (root, meeting_id, ...).
_INDEX_CACHE: "OrderedDict[Tuple[str, str], Dict]" = OrderedDict()
_QUERY_CACHE: "OrderedDict[Tuple, Dict]" = OrderedDict()
_CACHE_LOCK = threading.RLock()
_MAX_INDEX_ENTRIES = max(4, env_int("KB_INDEX_MAX_ENTRIES", 16))
_MAX_QUERY_ENTRIES = max(16, env_int("KB_CACHE_MAX_ENTRIES", 256))
_PREFETCH_POOL: Optional[concurrent.futures.ThreadPoolExecutor] = None
_PREFETCH_POOL_LOCK = threading.Lock()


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


def _cache_key(root: str, meeting_id: str, query: str, top_k: int,
               max_chars: int, filters: Optional[Dict]) -> Tuple:
    return (root, meeting_id, normalize_query(query), int(top_k), int(max_chars),
            _filters_key(filters))


def _filters_key(filters: Optional[Dict]) -> Tuple:
    if not filters:
        return ()
    return tuple(sorted((str(k), json.dumps(v, ensure_ascii=False, sort_keys=True))
                        for k, v in filters.items()))


def _invalidate(root: str, meeting_id: str) -> int:
    """Drop the index and every cached query for one meeting. Returns count."""
    removed = 0
    with _CACHE_LOCK:
        _INDEX_CACHE.pop((root, meeting_id), None)
        for key in [k for k in _QUERY_CACHE if k[0] == root and k[1] == meeting_id]:
            _QUERY_CACHE.pop(key, None)
            removed += 1
    return removed



def _lock_for(meeting_id: str) -> threading.Lock:
    with _BUILD_LOCKS_GUARD:
        return _BUILD_LOCKS.setdefault(meeting_id, threading.Lock())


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


def _write_json(path: Path, data: Dict) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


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

    def __init__(self, root: Optional[Path] = None, enable_brief: Optional[bool] = None):
        self.root = Path(root) if root else KB_DIR
        self._cache_root = str(self.root.resolve())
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
        path = (self.root / meeting_id).resolve()
        if self.root.resolve() not in path.parents and path != self.root.resolve():
            raise ValueError("meeting_id escapes KB_DIR")
        return path

    def staging_dir(self, meeting_id: str) -> Path:
        path = self._dir(meeting_id) / "inbox" / f"job-{int(time.time() * 1000)}"
        path.mkdir(parents=True, exist_ok=True)
        return path

    def status(self, meeting_id: str) -> Dict:
        path = self._dir(meeting_id)
        meta_path = path / "meta.json"
        base = {
            "provider": self.name,
            "meeting_id": validate_meeting_id(meeting_id),
            "ready": False,
            "building": False,
            "docs": [],
            "chunk_count": 0,
            "brief_ready": False,
            "error": "",
        }
        if not meta_path.is_file():
            return base
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except Exception as exc:
            base["error"] = f"meta.json 读取失败: {exc}"
            return base
        base.update({
            "ready": meta.get("status") == "ready",
            "building": meta.get("status") in ("queued", "building"),
            "docs": meta.get("docs", []),
            "chunk_count": meta.get("chunk_count", 0),
            "brief_ready": bool(meta.get("brief_ready")),
            "error": meta.get("error", ""),
            "updated_at": meta.get("updated_at"),
        })
        if base["building"]:
            started = meta.get("started_at") or meta.get("queue_at") or 0
            if started and time.time() - started > 600:
                base["building"] = False
                base["error"] = "上次资料解析中断，请重新上传或点重建"
        return base

    # ── build ─────────────────────────────────────────────────
    def queue_build(self, meeting_id: str, files: List[str], manual: str = "") -> Dict:
        meeting_id = validate_meeting_id(meeting_id)
        path = self._dir(meeting_id)
        path.mkdir(parents=True, exist_ok=True)
        if manual.strip():
            (path / "manual.md").write_text(manual.strip()[:20000], encoding="utf-8")
        meta_path = path / "meta.json"
        try:
            old = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.is_file() else {}
        except Exception:
            old = {}
        old.update({
            "provider": self.name,
            "meeting_id": meeting_id,
            "status": "queued",
            "error": "",
            "queue_at": int(time.time()),
        })
        _write_json(meta_path, old)
        _invalidate(self._cache_root, meeting_id)

        thread = threading.Thread(
            target=self._build_job, args=(meeting_id, list(files or []), manual),
            name=f"kb-build-{meeting_id}", daemon=True,
        )
        thread.start()
        return self.status(meeting_id)

    def build(self, meeting_id: str, files: List[str], manual: str = "") -> Dict:
        """Synchronous build, used by tests and scripts."""
        return self._build_job(meeting_id, list(files or []), manual)

    def _build_job(self, meeting_id: str, files: List[str], manual: str) -> Dict:
        lock = _lock_for(meeting_id)
        if not lock.acquire(blocking=False):
            return self.status(meeting_id)
        path = self._dir(meeting_id)
        path.mkdir(parents=True, exist_ok=True)
        meta_path = path / "meta.json"
        try:
            _invalidate(self._cache_root, meeting_id)
            meta = {
                "provider": self.name,
                "meeting_id": meeting_id,
                "status": "building",
                "started_at": int(time.time()),
                "updated_at": int(time.time()),
                "docs": [],
                "error": "",
            }
            _write_json(meta_path, meta)
            raw_dir = path / "raw"
            docs_dir = path / "docs"
            raw_dir.mkdir(parents=True, exist_ok=True)
            docs_dir.mkdir(parents=True, exist_ok=True)
            if manual.strip():
                (path / "manual.md").write_text(manual.strip()[:20000], encoding="utf-8")

            raw_index_path = path / "raw_index.json"
            try:
                raw_index = json.loads(raw_index_path.read_text(encoding="utf-8"))
            except Exception:
                raw_index = {}

            # Move new uploads into raw/ by content hash; keep original names in raw_index.
            for src in files:
                src_path = Path(src)
                if not src_path.is_file():
                    continue
                if src_path.stat().st_size > MAX_FILE_BYTES:
                    raise RuntimeError(f"{src_path.name} 超过单文件大小限制")
                ext = src_path.suffix.lower()
                if ext not in SUPPORTED_EXT:
                    raise RuntimeError(f"{src_path.name}: 不支持的类型 {ext}")
                sha = _sha256(src_path)
                raw_name = f"{sha[:16]}{ext}"
                target = raw_dir / raw_name
                if not target.is_file():
                    shutil.copy2(src_path, target)
                raw_index[raw_name] = {
                    "orig": src_path.name,
                    "sha256": sha,
                    "size": src_path.stat().st_size,
                    "added_at": int(time.time()),
                }
            _write_json(raw_index_path, raw_index)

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
                    (docs_dir / f"{doc_id}.md").write_text(text, encoding="utf-8")
                    doc_texts[doc_id] = text
                    doc_chunks = []
                    if pages:
                        for page_no, page_text in pages:
                            doc_chunks.extend(_chunk_text(page_text, doc_id, title, page=page_no))
                    else:
                        doc_chunks = _chunk_text(text, doc_id, title)
                    if not doc_chunks:
                        raise RuntimeError("没有可用的文本片段")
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

            # Manual card is a first-class document, but it is replaced on every build.
            manual_path = path / "manual.md"
            if manual_path.is_file() and manual_path.read_text(encoding="utf-8").strip():
                manual_text = manual_path.read_text(encoding="utf-8").strip()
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

            tmp = path / "chunks.jsonl.tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                for chunk in chunks:
                    f.write(json.dumps(chunk, ensure_ascii=False) + "\n")
            os.replace(tmp, path / "chunks.jsonl")

            brief = self._make_brief(docs, doc_texts, chunks)
            (path / "brief.md").write_text(brief, encoding="utf-8")

            meta.update({
                "status": "ready",
                "updated_at": int(time.time()),
                "docs": docs,
                "chunk_count": len(chunks),
                "brief_ready": bool(brief.strip()),
            })
            _write_json(meta_path, meta)
            _invalidate(self._cache_root, meeting_id)
            logger.info("[KB] pack ready: %s docs=%d chunks=%d", meeting_id, len(docs), len(chunks))
            return self.status(meeting_id)
        except Exception as exc:
            logger.exception("[KB] build failed for %s:", meeting_id)
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.is_file() else {}
            except Exception:
                meta = {}
            meta.update({
                "status": "failed",
                "updated_at": int(time.time()),
                "error": str(exc)[:500],
            })
            _write_json(meta_path, meta)
            return self.status(meeting_id)
        finally:
            lock.release()
            # best effort: clear empty inbox dirs
            inbox = path / "inbox"
            if inbox.is_dir():
                for child in inbox.iterdir():
                    if child.is_dir() and not any(child.iterdir()):
                        try:
                            child.rmdir()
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
            )
            content = (resp.choices[0].message.content or "").strip()
            if content:
                return "# 会议资料简报\n\n" + content
        except Exception as exc:
            logger.warning("[KB] brief generation failed, using fallback: %s", exc)
        return _fallback_brief(docs, doc_texts)

    # ── retrieval ─────────────────────────────────────────────
    def _load_index(self, meeting_id: str) -> Optional[Dict]:
        """Load/tokenize chunks.jsonl, reusing a process-wide LRU index cache."""
        path = self._dir(meeting_id)
        chunks_path = path / "chunks.jsonl"
        meta_path = path / "meta.json"
        if not chunks_path.is_file() or not meta_path.is_file():
            self.last_index_hit = False
            return None
        try:
            if json.loads(meta_path.read_text(encoding="utf-8")).get("status") != "ready":
                self.last_index_hit = False
                return None
        except Exception:
            self.last_index_hit = False
            return None
        stamp = chunks_path.stat().st_mtime_ns
        key = (self._cache_root, meeting_id)
        with _CACHE_LOCK:
            cached = _INDEX_CACHE.get(key)
            if cached and cached.get("stamp") == stamp:
                _INDEX_CACHE.move_to_end(key)
                self.last_index_hit = True
                return cached
        self.last_index_hit = False
        chunks = []
        df: Dict[str, int] = {}
        total_len = 0
        with open(chunks_path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                item = json.loads(line)
                item["_tokens"] = tokens(item.get("text", ""))
                item["_tf"] = {}
                for token in item["_tokens"]:
                    item["_tf"][token] = item["_tf"].get(token, 0) + 1
                for token in set(item["_tokens"]):
                    df[token] = df.get(token, 0) + 1
                total_len += len(item["_tokens"])
                chunks.append(item)
        index = {
            "stamp": stamp,
            "chunks": chunks,
            "df": df,
            "avgdl": (total_len / len(chunks)) if chunks else 0.0,
        }
        with _CACHE_LOCK:
            # Another thread may have loaded the same stamp meanwhile.
            current = _INDEX_CACHE.get(key)
            if current and current.get("stamp") == stamp:
                _INDEX_CACHE.move_to_end(key)
                return current
            _INDEX_CACHE[key] = index
            _INDEX_CACHE.move_to_end(key)
            while len(_INDEX_CACHE) > _MAX_INDEX_ENTRIES:
                _INDEX_CACHE.popitem(last=False)
        return index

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
               filters: Optional[Dict]) -> List[Dict]:
        """BM25 scoring only; returns plain dicts so they can be cached."""
        index = self._load_index(meeting_id)
        if not index or not index["chunks"]:
            return []
        qtokens = set(tokens(normalize_query(query)))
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
            items.append({
                "chunk_id": chunk["chunk_id"],
                "doc_id": chunk.get("doc_id", ""),
                "title": chunk.get("title", ""),
                "section": chunk.get("section", ""),
                "page": int(chunk.get("page") or 0),
                "text": text,
                "score": float(score),
                "uri": chunk.get("uri", ""),
            })
            if used >= max_chars:
                break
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
    def _cache_put(key: Tuple, items: List[Dict], ttl_s: float) -> None:
        if ttl_s <= 0:
            return
        with _CACHE_LOCK:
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
        if not query:
            self.last_retrieve_ms = 0.0
            return []
        key = _cache_key(self._cache_root, meeting_id, query, top_k, max_chars, filters)
        items, hit = self._cache_get(key)
        if hit:
            self.last_cache_hit = True
        else:
            items = self._score(meeting_id, query, top_k, max_chars, filters)
            ttl = float(env_int("KB_PREFETCH_TTL_S", 300))
            self._cache_put(key, items, ttl)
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
            key = _cache_key(self._cache_root, meeting_id, text, top_k, max_chars, filters)
            items, hit = self._cache_get(key)
            if hit:
                return True
            items = self._score(meeting_id, text, top_k, max_chars, filters)
            self._cache_put(key, items, ttl_s)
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
            index_loaded = (self._cache_root, meeting_id) in _INDEX_CACHE
            per_meeting = sum(1 for k in _QUERY_CACHE
                              if k[0] == self._cache_root and k[1] == meeting_id)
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
        path = self._dir(meeting_id) / "brief.md"
        try:
            return path.read_text(encoding="utf-8") if path.is_file() else ""
        except OSError:
            return ""

    def delete(self, meeting_id: str) -> None:
        path = self._dir(meeting_id)
        if path.is_dir():
            shutil.rmtree(path, ignore_errors=True)
        _invalidate(self._cache_root, validate_meeting_id(meeting_id))
