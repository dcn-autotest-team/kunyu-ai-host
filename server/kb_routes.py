"""HTTP API for the meeting knowledge base.

Routes are deliberately thin: provider selection, validation, background build,
and query logging. All retrieval/answer logic lives in host/kb.
"""
import asyncio
import json
import os
import re
import threading
import time
from pathlib import Path

from aiohttp import web

from host.kb import get_provider, list_providers, validate_meeting_id
from host.kb.answer import answer_with_kb
from utils.logger import logger

KB_DIR = Path(os.getenv("KB_DIR", "meeting_host/kb"))
MAX_UPLOAD_FILES = int(os.getenv("KB_MAX_UPLOAD_FILES", "20"))
MAX_PREFETCH_QUERIES = int(os.getenv("KB_MAX_PREFETCH_QUERIES", "32"))


def _safe_filename(value: str) -> str:
    """Filesystem-safe name; repairs common multipart filename mis-decoding."""
    name = os.path.basename(str(value or ""))
    # Some clients send UTF-8 bytes that aiohttp decodes as latin-1.
    if name and all(ord(ch) < 0x100 for ch in name) and any(ord(ch) >= 0x80 for ch in name):
        try:
            name = name.encode("latin-1").decode("utf-8")
        except (UnicodeEncodeError, UnicodeDecodeError):
            pass
    try:
        name = name.encode("utf-8", "surrogateescape").decode("utf-8", "replace")
    except (UnicodeEncodeError, UnicodeDecodeError):
        pass
    name = "".join(ch if not (0xD800 <= ord(ch) <= 0xDFFF) else "_" for ch in name)
    name = name.replace("\ufffd", "_")
    name = re.sub(r'[\\/:*?"<>|]', "_", name).strip()
    return name or "upload.bin"


def _provider(request):
    name = request.query.get("provider") or os.getenv("KB_PROVIDER", "local")
    return get_provider(name)


def _json_error(message, status=400):
    return web.json_response({"code": "invalid", "message": str(message)}, status=status)


async def providers(request):
    return web.json_response({"code": 0, "data": list_providers()})


async def status(request):
    try:
        meeting_id = validate_meeting_id(request.query.get("meeting_id"))
    except ValueError as exc:
        return _json_error(exc)
    try:
        data = _provider(request).status(meeting_id)
        return web.json_response({"code": 0, "data": data})
    except Exception as exc:
        logger.exception("[KB] status failed:")
        return _json_error(exc, 500)


async def upload(request):
    try:
        form = await request.post()
    except Exception as exc:
        return _json_error(exc)
    try:
        meeting_id = validate_meeting_id(form.get("meeting_id"))
    except ValueError as exc:
        return _json_error(exc)
    provider = _provider(request)
    files = []
    for value in form.values():
        if hasattr(value, "file") and getattr(value, "filename", ""):
            files.append(value)
    if not files:
        return _json_error("至少上传一个文件")
    if len(files) > MAX_UPLOAD_FILES:
        return _json_error(f"一次最多上传 {MAX_UPLOAD_FILES} 个文件")

    staging = None
    if hasattr(provider, "staging_dir"):
        staging = provider.staging_dir(meeting_id)
    if staging is None:
        staging = KB_DIR / meeting_id / "inbox" / f"job-{int(time.time() * 1000)}"
        staging.mkdir(parents=True, exist_ok=True)

    saved = []
    try:
        for field in files:
            name = _safe_filename(field.filename or "upload.bin")
            target = staging / name
            target.write_bytes(field.file.read())
            saved.append(str(target))
    except Exception as exc:
        return _json_error(f"保存上传文件失败: {exc}", 500)

    manual = str(form.get("manual") or "")
    try:
        if hasattr(provider, "queue_build"):
            data = provider.queue_build(meeting_id, saved, manual)
        else:
            threading.Thread(
                target=provider.build, args=(meeting_id, saved, manual), daemon=True
            ).start()
            data = provider.status(meeting_id)
        return web.json_response({"code": 0, "data": data})
    except Exception as exc:
        logger.exception("[KB] upload/build failed:")
        return _json_error(exc, 500)


async def manual(request):
    try:
        params = await request.json()
    except Exception:
        return _json_error("invalid JSON")
    try:
        meeting_id = validate_meeting_id(params.get("meeting_id"))
    except ValueError as exc:
        return _json_error(exc)
    text = str(params.get("text") or "").strip()
    if not text:
        return _json_error("text is required")
    provider = _provider(request)
    if not hasattr(provider, "queue_build"):
        return _json_error("当前 provider 不支持资料卡")
    try:
        data = provider.queue_build(meeting_id, [], text)
        return web.json_response({"code": 0, "data": data})
    except Exception as exc:
        return _json_error(exc, 500)


async def rebuild(request):
    try:
        params = await request.json()
    except Exception:
        return _json_error("invalid JSON")
    try:
        meeting_id = validate_meeting_id(params.get("meeting_id"))
    except ValueError as exc:
        return _json_error(exc)
    provider = _provider(request)
    if not hasattr(provider, "queue_build"):
        return _json_error("当前 provider 不支持重建")
    try:
        data = provider.queue_build(meeting_id, [], "")
        return web.json_response({"code": 0, "data": data})
    except Exception as exc:
        return _json_error(exc, 500)


async def warm(request):
    """Preload the provider index before the first question (会前预热)."""
    try:
        params = await request.json() or {}
    except Exception:
        params = {}
    if not isinstance(params, dict):
        params = {}
    try:
        meeting_id = validate_meeting_id(params.get("meeting_id"))
    except ValueError as exc:
        return _json_error(exc)
    provider = _provider(request)
    warm_fn = getattr(provider, "warm", None)
    if not callable(warm_fn):
        return web.json_response({"code": 0, "data": {
            "provider": getattr(provider, "name", ""),
            "meeting_id": meeting_id,
            "ready": False,
            "warm": False,
            "reason": "provider 不支持 warm",
        }})
    try:
        data = await asyncio.to_thread(warm_fn, meeting_id)
        data.setdefault("warm", True)
        return web.json_response({"code": 0, "data": data})
    except Exception as exc:
        logger.exception("[KB] warm failed:")
        return _json_error(exc, 500)


async def prefetch(request):
    """Score predicted questions into the TTL cache (会中预取)."""
    try:
        params = await request.json() or {}
    except Exception:
        return _json_error("invalid JSON")
    if not isinstance(params, dict):
        return _json_error("invalid JSON")
    try:
        meeting_id = validate_meeting_id(params.get("meeting_id"))
    except ValueError as exc:
        return _json_error(exc)
    raw_queries = params.get("queries")
    if raw_queries is None and params.get("query"):
        raw_queries = [params.get("query")]
    if isinstance(raw_queries, str):
        raw_queries = [raw_queries]
    queries = [str(q).strip() for q in (raw_queries or []) if str(q).strip()][:MAX_PREFETCH_QUERIES]
    if not queries:
        return _json_error("queries is required")
    try:
        ttl_s = max(1, min(3600, int(params.get("ttl_s") or 300)))
    except (TypeError, ValueError):
        ttl_s = 300
    provider = _provider(request)
    prefetch_fn = getattr(provider, "prefetch", None)
    if not callable(prefetch_fn):
        return web.json_response({"code": 0, "data": {
            "provider": getattr(provider, "name", ""),
            "meeting_id": meeting_id,
            "queued": 0,
            "ready_count": 0,
            "prefetch": False,
            "reason": "provider 不支持 prefetch",
        }})
    try:
        data = await asyncio.to_thread(prefetch_fn, meeting_id, queries, ttl_s)
        data.setdefault("prefetch", True)
        return web.json_response({"code": 0, "data": data})
    except Exception as exc:
        logger.exception("[KB] prefetch failed:")
        return _json_error(exc, 500)


async def ask(request):
    started = time.perf_counter()
    try:
        params = await request.json()
    except Exception:
        return _json_error("invalid JSON")
    try:
        meeting_id = validate_meeting_id(params.get("meeting_id"))
    except ValueError as exc:
        return _json_error(exc)
    question = str(params.get("question") or "").strip()
    if not question:
        return _json_error("question is required")
    provider = _provider(request)
    try:
        result = await asyncio.to_thread(
            answer_with_kb, provider, meeting_id, question, transcript=""
        )
        elapsed = round((time.perf_counter() - started) * 1000)
        timings = getattr(result, "timings", {}) or {}
        record = {
            "t": int(time.time()),
            "question": question,
            "answer": result.text,
            "citations": result.citations,
            "refused": result.refused,
            "verified": result.verified,
            "latency_ms": elapsed,
            "error": result.error,
        }
        # Split only when measured; older call paths may omit timings.
        if timings.get("retrieve_ms") is not None:
            record["retrieve_ms"] = timings["retrieve_ms"]
        if timings.get("llm_ms") is not None:
            record["llm_ms"] = timings["llm_ms"]
        _log_query(meeting_id, record)
        response = {
            "answer": result.text,
            "citations": result.citations,
            "refused": result.refused,
            "verified": result.verified,
            "latency_ms": elapsed,
        }
        if "retrieve_ms" in record:
            response["retrieve_ms"] = record["retrieve_ms"]
        if "llm_ms" in record:
            response["llm_ms"] = record["llm_ms"]
        return web.json_response({"code": 0, "data": response})
    except Exception as exc:
        logger.exception("[KB] ask failed:")
        return _json_error(exc, 500)


async def chunk(request):
    try:
        meeting_id = validate_meeting_id(request.query.get("meeting_id"))
    except ValueError as exc:
        return _json_error(exc)
    chunk_id = str(request.query.get("id") or "").strip()
    if not chunk_id:
        return _json_error("id is required")
    try:
        data = _provider(request).read(meeting_id, chunk_id)
        if not data:
            return _json_error("chunk not found", 404)
        return web.json_response({"code": 0, "data": data})
    except Exception as exc:
        return _json_error(exc, 500)


async def metrics(request):
    try:
        meeting_id = validate_meeting_id(request.query.get("meeting_id"))
    except ValueError as exc:
        return _json_error(exc)
    rows = _read_queries(meeting_id)
    if not rows:
        return web.json_response({"code": 0, "data": {"count": 0, "p50_ms": 0, "p95_ms": 0}})
    latencies = sorted(int(row.get("latency_ms") or 0) for row in rows)
    return web.json_response({"code": 0, "data": {
        "count": len(rows),
        "refused": sum(1 for row in rows if row.get("refused")),
        "p50_ms": latencies[len(latencies) // 2],
        "p95_ms": latencies[min(len(latencies) - 1, int(len(latencies) * 0.95))],
        "last": rows[-1],
    }})


def _log_query(meeting_id: str, record: dict) -> None:
    try:
        path = KB_DIR / meeting_id / "queries.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
    except Exception:
        logger.exception("[KB] query log failed:")


def _read_queries(meeting_id: str):
    path = KB_DIR / meeting_id / "queries.jsonl"
    rows = []
    try:
        if path.is_file():
            for line in path.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    rows.append(json.loads(line))
    except Exception:
        pass
    return rows[-200:]


def setup_kb_routes(app):
    app.router.add_get("/api/kb/providers", providers)
    app.router.add_get("/api/kb/status", status)
    app.router.add_post("/api/kb/upload", upload)
    app.router.add_post("/api/kb/manual", manual)
    app.router.add_post("/api/kb/rebuild", rebuild)
    app.router.add_post("/api/kb/warm", warm)
    app.router.add_post("/api/kb/prefetch", prefetch)
    app.router.add_post("/api/kb/ask", ask)
    app.router.add_get("/api/kb/chunk", chunk)
    app.router.add_get("/api/kb/metrics", metrics)
