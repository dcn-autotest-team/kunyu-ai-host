"""管理后台监控 API + 后台采样。

- GET  /api/admin/metrics                 实时快照（页面 3 秒轮询）
- GET  /api/admin/metrics/history         趋势采样 + 最近会议 SLI
- GET  /api/admin/health/live            进程存活
- GET  /api/admin/health/ready           核心链路就绪（依赖缓存探针）
"""
import asyncio
import os
import subprocess
import time
from pathlib import Path

from aiohttp import web

from server.admin_metrics import collect
from server import metrics_store
from server.probe_manager import ProbeManager
from utils.logger import logger

_ROOT = Path(__file__).resolve().parents[1]
_VERSION_CACHE = None


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def _git_head() -> str:
    """Best-effort immutable build identity; never fail the health endpoint."""
    try:
        result = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=_ROOT, capture_output=True,
            text=True, timeout=2,
        )
        return result.stdout.strip() if result.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def _version_info():
    global _VERSION_CACHE
    if _VERSION_CACHE is None:
        version = _read_text(_ROOT / "VERSION")
        web_version = _read_text(_ROOT / "web" / "VERSION")
        head = _git_head()
        _VERSION_CACHE = {
            "version": version,
            "web_version": web_version,
            "git_head": head,
            "consistent": bool(version and head and version.split("-", 1)[0] == head),
            "source": "git" if head else "snapshot",
        }
    return dict(_VERSION_CACHE)


async def version(request):
    """GET /api/version — build identity for operators and support tickets."""
    data = _version_info()
    opt = request.app.get("opt")
    if opt is not None:
        data.update({
            "model": getattr(opt, "model", ""),
            "avatar_id": getattr(opt, "avatar_id", ""),
            "tts": getattr(opt, "tts", ""),
            "listenport": getattr(opt, "listenport", ""),
        })
    return web.json_response({"code": 0, "data": data})

_METRICS_TASK = "metrics_sample_task"
_PROBE_MANAGER = "probe_manager"


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default


def _persist(data):
    """SQLite 写入放到线程池，避免分钟采样阻塞 WebRTC/音频事件循环。"""
    metrics_store.record_sample(data)
    metrics_store.observe_meeting(data)


async def admin_metrics(request):
    opt = request.app.get("opt")
    rtc = request.app.get("rtc_manager")
    probes = request.app.get(_PROBE_MANAGER)
    force = request.query.get("refresh", "").lower() in ("1", "true", "yes", "on")
    try:
        data = await collect(opt, rtc, force=force, probes=probes)
        return web.json_response(
            {"code": 0, "data": data},
            headers={"Cache-Control": "no-store"},
        )
    except Exception as exc:
        logger.exception("[METRICS] admin metrics failed:")
        return web.json_response(
            {"code": "internal", "message": str(exc)},
            status=500, headers={"Cache-Control": "no-store"},
        )


async def metrics_history(request):
    try:
        minutes = int(request.query.get("minutes", "120"))
    except (TypeError, ValueError):
        minutes = 120
    try:
        points = int(request.query.get("points", "240"))
    except (TypeError, ValueError):
        points = 240
    try:
        data = await asyncio.to_thread(metrics_store.history,
                                       minutes=minutes, max_points=points)
        return web.json_response(
            {"code": 0, "data": data},
            headers={"Cache-Control": "no-store"},
        )
    except Exception as exc:
        logger.exception("[METRICS] history failed:")
        return web.json_response(
            {"code": "internal", "message": str(exc)},
            status=500, headers={"Cache-Control": "no-store"},
        )


async def health_live(request):
    return web.json_response(
        {"ok": True, "ts": time.time()},
        headers={"Cache-Control": "no-store"},
    )


async def health_ready(request):
    probes = request.app.get(_PROBE_MANAGER)
    if probes is None:
        return web.json_response(
            {"ready": False, "error": "probe manager not started"},
            status=503, headers={"Cache-Control": "no-store"},
        )
    core = [x.strip() for x in request.query.get("core", "").split(",") if x.strip()]
    data = probes.health(core=core or None)
    return web.json_response(
        {"ready": bool(data.get("ready")), **data},
        status=200 if data.get("ready") else 503,
        headers={"Cache-Control": "no-store"},
    )


async def _metrics_loop(app):
    opt = app.get("opt")
    rtc = app.get("rtc_manager")
    probes = app.get(_PROBE_MANAGER)
    interval = max(10.0, _env_float("HOST_METRICS_SAMPLE_SEC", 60))
    while True:
        try:
            data = await collect(opt, rtc, probes=probes)
            await asyncio.to_thread(_persist, data)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("[METRICS] sample loop failed:")
        await asyncio.sleep(interval)


async def _on_startup(app):
    opt = app.get("opt")
    probe_interval = _env_float("HOST_PROBE_INTERVAL_SEC", 15)
    probes = ProbeManager(opt, interval=probe_interval)
    app[_PROBE_MANAGER] = probes
    probes.start()
    try:
        metrics_store.init_db(os.getenv("HOST_METRICS_DB", "meeting_host/metrics.db"))
    except Exception:
        logger.exception("[METRICS] history db init failed:")
    app[_METRICS_TASK] = asyncio.create_task(_metrics_loop(app), name="admin-metrics-loop")
    logger.info("[METRICS] background sampler started: probe=%ss sample=%ss",
                probe_interval, os.getenv("HOST_METRICS_SAMPLE_SEC", "60"))


async def _on_cleanup(app):
    task = app.get(_METRICS_TASK)
    if task is not None:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
    probes = app.get(_PROBE_MANAGER)
    if probes is not None:
        await probes.stop()


def setup_monitor_routes(app):
    app.router.add_get("/api/version", version)
    app.router.add_get("/api/admin/metrics", admin_metrics)
    app.router.add_get("/api/admin/metrics/history", metrics_history)
    app.router.add_get("/api/admin/health/live", health_live)
    app.router.add_get("/api/admin/health/ready", health_ready)
    app.on_startup.append(_on_startup)
    app.on_cleanup.append(_on_cleanup)
