"""HTTP API for the meeting knowledge base.

Routes are deliberately thin: provider selection, validation, background build,
and query logging. All retrieval/answer logic lives in host/kb.
"""
import asyncio
import json
import os
import re
import shutil
import threading
import time
from pathlib import Path

from aiohttp import web

from host.kb import (
    get_provider,
    list_providers,
    meeting_id_scope,
    require_meeting_id,
    validate_meeting_id,
)
from host.kb.answer import answer_with_kb
from host.kb.local_pack import BuildInProgress, MAX_FILE_BYTES, SUPPORTED_EXT
from host.kb.refusals import record_refusal
from host.minutes.store import log_kb_query, read_kb_queries
from tts.base_tts import has_pronounceable_text
from utils.logger import logger

KB_DIR = Path(os.getenv("KB_DIR", "meeting_host/kb"))
MAX_UPLOAD_FILES = int(os.getenv("KB_MAX_UPLOAD_FILES", "20"))
MAX_PREFETCH_QUERIES = int(os.getenv("KB_MAX_PREFETCH_QUERIES", "32"))
# 与 /api/show/materials 同一口径（#249）：同一个「提问」概念不能一处 200 字
# 上限、另一处无上限。超限直接 400，不进入检索/LLM，避免低成本打满 CPU。
MAX_QUESTION_CHARS = 200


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
    raw_meeting_id = request.query.get("meeting_id")
    try:
        meeting_id = meeting_id_scope(raw_meeting_id)
    except ValueError as exc:
        return _json_error(exc)
    implicit_default = not str(raw_meeting_id or "").strip()
    try:
        data = await asyncio.to_thread(_provider(request).status, meeting_id)
        if isinstance(data, dict) and implicit_default:
            # Never silently read the shared scope: tag it so callers know.
            data = dict(data)
            data["shared"] = True
            data.setdefault("meeting_id", "default")
        return web.json_response({"code": 0, "data": data})
    except Exception as exc:
        logger.exception("[KB] status failed:")
        return _json_error(exc, 500)


async def upload(request):
    try:
        form = await request.post()
    except web.HTTPRequestEntityTooLarge:
        raise
    except Exception as exc:
        return _json_error(exc)
    try:
        meeting_id = require_meeting_id(form.get("meeting_id"))
    except ValueError as exc:
        return _json_error(exc)
    provider = _provider(request)
    if not callable(getattr(provider, "queue_build", None)):
        return _json_error("当前 provider 不支持上传")
    files = []
    for value in form.values():
        if hasattr(value, "file") and getattr(value, "filename", ""):
            files.append(value)
    if not files:
        return _json_error("至少上传一个文件")
    if len(files) > MAX_UPLOAD_FILES:
        return _json_error(f"一次最多上传 {MAX_UPLOAD_FILES} 个文件")
    names = [_safe_filename(field.filename) for field in files]
    for field, name in zip(files, names):
        if Path(name).suffix.lower() not in SUPPORTED_EXT:
            return _json_error(f"不支持的资料类型：{name}")
        size = field.file.seek(0, os.SEEK_END)
        field.file.seek(0)
        if size > MAX_FILE_BYTES:
            return _json_error("资料超过单文件大小限制", 413)

    saved = []
    accepted = False
    staging = provider.staging_dir(meeting_id)

    try:
        for field, name in zip(files, names):
            target = staging / name
            counter = 2
            while target.exists():
                suffix = Path(name).suffix
                target = staging / f"{Path(name).stem}-{counter}{suffix}"
                counter += 1
            saved.append(str(target))
            with target.open("xb") as out:
                shutil.copyfileobj(field.file, out)

        manual = str(form.get("manual") or "")
        data = provider.queue_build(meeting_id, saved, manual)
        accepted = True
        return web.json_response({"code": 0, "data": data})
    except BuildInProgress as exc:
        return _json_error(exc, 409)
    except Exception as exc:
        logger.exception("[KB] upload/build failed:")
        return _json_error(exc, 500)
    finally:
        if not accepted:
            for filename in saved:
                Path(filename).unlink(missing_ok=True)
            try:
                staging.rmdir()
            except OSError:
                pass


async def manual(request):
    try:
        params = await request.json()
    except Exception:
        return _json_error("invalid JSON")
    if not isinstance(params, dict):
        return _json_error("invalid JSON")
    try:
        meeting_id = require_meeting_id(params.get("meeting_id"))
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
    except BuildInProgress as exc:
        return _json_error(exc, 409)
    except Exception as exc:
        return _json_error(exc, 500)


async def rebuild(request):
    try:
        params = await request.json()
    except Exception:
        return _json_error("invalid JSON")
    if not isinstance(params, dict):
        return _json_error("invalid JSON")
    try:
        meeting_id = require_meeting_id(params.get("meeting_id"))
    except ValueError as exc:
        return _json_error(exc)
    provider = _provider(request)
    if not hasattr(provider, "queue_build"):
        return _json_error("当前 provider 不支持重建")
    try:
        data = provider.queue_build(meeting_id, [], "")
        return web.json_response({"code": 0, "data": data})
    except BuildInProgress as exc:
        return _json_error(exc, 409)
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
    if not isinstance(raw_queries, list) or not all(isinstance(q, str) for q in raw_queries):
        return _json_error("queries must be a list of strings")
    queries = [q.strip() for q in raw_queries if q.strip()][:MAX_PREFETCH_QUERIES]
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
    if not isinstance(params, dict):
        return _json_error("invalid JSON")
    try:
        meeting_id = require_meeting_id(params.get("meeting_id"))
    except ValueError as exc:
        return _json_error(exc)
    question = str(params.get("question") or "").strip()
    if not question:
        return _json_error("question is required")
    if len(question) > MAX_QUESTION_CHARS:
        return _json_error(
            f"问题太长了：最多 {MAX_QUESTION_CHARS} 字，当前 {len(question)} 字。")
    if not has_pronounceable_text(question):
        return _json_error("问题需要包含文字内容；纯标点或空白没有可检索的信息。")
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
        if result.refused:
            # #344: the refusal text promises "记下来"; persist it. A write
            # failure is logged and never replaces the spoken answer.
            try:
                await asyncio.to_thread(
                    record_refusal, meeting_id, question, result,
                    getattr(provider, "db_path", None))
            except Exception:
                logger.exception("[KB] refused-question record failed:")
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
        meeting_id = require_meeting_id(request.query.get("meeting_id"))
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
        meeting_id = require_meeting_id(request.query.get("meeting_id"))
    except ValueError as exc:
        return _json_error(exc)
    rows = _read_queries(meeting_id)
    if not rows:
        return web.json_response({"code": 0, "data": {"count": 0, "p50_ms": 0, "p95_ms": 0}})
    latencies = sorted(int(row.get("latency_ms") or 0) for row in rows)
    # 只返回聚合计数与耗时：问答原文（含真实人名/分工）由 #182 定为敏感内容，
    # 排查走受保护的 /api/host/minutes 等接口，不再从这里直出。
    return web.json_response({"code": 0, "data": {
        "count": len(rows),
        "refused": sum(1 for row in rows if row.get("refused")),
        "p50_ms": latencies[len(latencies) // 2],
        "p95_ms": latencies[min(len(latencies) - 1, int(len(latencies) * 0.95))],
    }})


def _log_query(meeting_id: str, record: dict) -> None:
    try:
        log_kb_query(meeting_id, record)
    except Exception:
        logger.exception("[KB] query log failed:")


def _read_queries(meeting_id: str):
    try:
        return read_kb_queries(meeting_id, 200)
    except Exception:
        logger.warning("[KB] query log read failed")
        return []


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
