"""管理后台 Profile 切换 API（stable / c2w）。

切换会重启 8010，所以 HTTP 请求不能同步等待：POST 通过 systemd-run 拉起
独立的一次性 unit，页面轮询 /api/admin/profiles/switch/status。
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import subprocess
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from aiohttp import web

from utils.logger import logger

ROOT = Path(os.getenv("KUNYU_ROOT", "/root/kunyu-app"))
PROFILE_DIR = ROOT / "deploy" / "profiles"
CONFIG = ROOT / "config.yaml"
ENVFILE = ROOT / ".env"
ACTIVE = ROOT / "data" / ".active_profile"
CURRENT_PROFILE = ROOT / "data" / "profiles" / "current.json"
JOB_FILE = ROOT / "data" / "profile_switch_job.json"
SWITCH_SCRIPT = ROOT / "scripts" / "switch-profile.sh"
JOB_WRAPPER = ROOT / "scripts" / "profile-switch-job.sh"
APP_SERVICE = os.getenv("KUNYU_SERVICE", "kunyu-app")
C2W_SERVICE = os.getenv("KUNYU_C2W_SERVICE", "kunyu-tts-c2w")
C2W_READY = Path(os.getenv("KUNYU_C2W_READY", "/tmp/kunyu-tts-c2w-ready"))

_TOKEN = uuid.uuid4().hex


def _json(name: str) -> Optional[Dict[str, Any]]:
    try:
        path = PROFILE_DIR / f"{name}.json"
        if not path.exists():
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
        data["name"] = name
        return data
    except Exception:
        return None


def _profiles() -> List[Dict[str, Any]]:
    result = []
    if PROFILE_DIR.is_dir():
        for path in sorted(PROFILE_DIR.glob("*.json")):
            data = _json(path.stem)
            if data:
                result.append(data)
    current = _json("current") if CURRENT_PROFILE.exists() else None
    if current is None and CURRENT_PROFILE.exists():
        try:
            current = json.loads(CURRENT_PROFILE.read_text(encoding="utf-8"))
            current["name"] = "current"
        except Exception:
            current = None
    if current:
        result.append(current)
    return result


def _value_line(path: Path, key: str, kind: str) -> Optional[str]:
    try:
        raw = path.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return None
    if kind == "config":
        pat = re.compile(rf"^\s*{re.escape(key)}:\s*(.*)$")
        matches = [m.group(1).strip() for m in (pat.match(l) for l in raw.splitlines()) if m]
    else:
        pat = re.compile(rf"^\s*{re.escape(key)}=(.*)$")
        matches = [m.group(1).strip() for m in (pat.match(l) for l in raw.splitlines()) if m]
    return matches[-1] if matches else None


def _current_values(profiles: List[Dict[str, Any]]) -> Dict[str, Dict[str, Optional[str]]]:
    config_keys, env_keys = set(), set()
    for p in profiles:
        config_keys.update((p.get("config") or {}).keys())
        env_keys.update((p.get("env") or {}).keys())
    return {
        "config": {k: _value_line(CONFIG, k, "config") for k in sorted(config_keys)},
        "env": {k: _value_line(ENVFILE, k, "env") for k in sorted(env_keys)},
    }


def _read_text(path: Path, default: str = "") -> str:
    try:
        return path.read_text(encoding="utf-8").strip()
    except Exception:
        return default


def _service_active(name: str) -> bool:
    if not shutil.which("systemctl"):
        return False
    try:
        return subprocess.run(["systemctl", "is-active", "--quiet", name],
                              timeout=3).returncode == 0
    except Exception:
        return False


def _read_job() -> Optional[Dict[str, Any]]:
    try:
        data = json.loads(JOB_FILE.read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    age = time.time() - float(data.get("started_at") or 0)
    if data.get("status") in ("starting", "running") and age > 900:
        data["status"] = "failed"
        data["error"] = "切换超时（>15 分钟）"
    return data


def _write_job(data: Dict[str, Any]):
    JOB_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = JOB_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, JOB_FILE)


def _meeting_state() -> Dict[str, Any]:
    """当前是否允许切换：会议 discussing/closing 或 runner.running 时禁止。"""
    try:
        from host.runner import runner
        st = runner.status()
        brain = st.get("brain") or {}
        state = brain.get("state")
        running = bool(st.get("running"))
        busy = running or state in ("discussing", "closing")
        return {
            "available": True,
            "running": running,
            "state": state,
            "sessionid": st.get("sessionid"),
            "capture": st.get("capture"),
            "switching_allowed": not busy,
            "reason": "会议进行中，禁止切换 Profile" if busy else None,
        }
    except Exception as exc:
        return {
            "available": False, "running": None, "state": None,
            "switching_allowed": False,
            "reason": f"无法确认会议状态：{type(exc).__name__}",
        }


def _snapshot() -> Dict[str, Any]:
    profiles = _profiles()
    return {
        "profiles": [{k: v for k, v in p.items() if k in
                      ("name", "description", "config", "env", "requires_service")}
                     for p in profiles],
        "active": _read_text(ACTIVE) or None,
        "current": _current_values(profiles),
        "current_profile_exists": CURRENT_PROFILE.exists(),
        "meeting": _meeting_state(),
        "services": {
            "app": {"name": APP_SERVICE, "active": _service_active(APP_SERVICE)},
            "c2w": {"name": C2W_SERVICE, "active": _service_active(C2W_SERVICE),
                    "ready": C2W_READY.exists()},
        },
        "job": _read_job(),
    }


async def list_profiles(request):
    try:
        data = await asyncio.to_thread(_snapshot)
        data["token"] = _TOKEN
        return web.json_response({"code": 0, "data": data},
                                 headers={"Cache-Control": "no-store"})
    except Exception as exc:
        logger.exception("[PROFILE] snapshot failed:")
        return web.json_response({"code": "internal", "message": str(exc)}, status=500)


async def switch_status(request):
    try:
        job = await asyncio.to_thread(_read_job)
        return web.json_response({"code": 0, "data": {"job": job}},
                                 headers={"Cache-Control": "no-store"})
    except Exception as exc:
        return web.json_response({"code": "internal", "message": str(exc)}, status=500)


async def switch_profile(request):
    try:
        params = await request.json()
    except Exception:
        return web.json_response({"code": "invalid", "message": "invalid JSON"}, status=400)
    if not isinstance(params, dict):
        return web.json_response({"code": "invalid", "message": "invalid JSON"}, status=400)
    if params.get("token") != _TOKEN:
        return web.json_response({"code": "invalid", "message": "token expired; reload page"},
                                 status=403)
    name = str(params.get("name") or "").strip()
    if name not in ("stable", "c2w", "current"):
        return web.json_response({"code": "invalid", "message": "unknown profile"}, status=400)
    profile = _json(name) if name != "current" else (
        json.loads(CURRENT_PROFILE.read_text(encoding="utf-8")) if CURRENT_PROFILE.exists() else None
    )
    if not profile:
        return web.json_response({"code": "invalid", "message": "profile not found"}, status=404)

    dry = bool(params.get("dry_run"))
    if dry:
        try:
            proc = await asyncio.to_thread(
                subprocess.run,
                [str(SWITCH_SCRIPT), "--dry-run", name],
                capture_output=True, text=True, timeout=40, cwd=str(ROOT),
            )
        except subprocess.TimeoutExpired:
            return web.json_response({"code": "timeout", "message": "dry-run timeout"}, status=504)
        return web.json_response({
            "code": 0 if proc.returncode == 0 else "failed",
            "data": {"name": name, "diff": (proc.stdout or "") + (proc.stderr or "")},
        }, headers={"Cache-Control": "no-store"})

    if not dry:
        meeting = await asyncio.to_thread(_meeting_state)
        if not meeting.get("switching_allowed"):
            return web.json_response({
                "code": "busy",
                "message": meeting.get("reason") or "会议进行中，禁止切换 Profile",
                "data": {"meeting": meeting},
            }, status=409, headers={"Cache-Control": "no-store"})

    job = _read_job()
    if job and job.get("status") in ("starting", "running"):
        age = time.time() - float(job.get("started_at") or 0)
        if age < 900:
            return web.json_response({"code": "busy", "message": "已有切换任务在进行"}, status=409)

    if not SWITCH_SCRIPT.exists() or not JOB_WRAPPER.exists():
        return web.json_response({"code": "missing", "message": "switch scripts missing"},
                                 status=503)
    if not shutil.which("systemd-run"):
        return web.json_response({"code": "missing", "message": "systemd-run not available"},
                                 status=503)

    unit = f"kunyu-profile-switch-{int(time.time())}-{uuid.uuid4().hex[:6]}"
    started = time.time()
    _write_job({
        "status": "starting", "target": name, "unit": unit,
        "started_at": started, "requested_by": "web",
    })
    try:
        proc = await asyncio.to_thread(
            subprocess.run,
            ["systemd-run", "--no-block", f"--unit={unit}", "--collect",
             "--property=Type=oneshot", "--property=RemainAfterExit=no",
             str(JOB_WRAPPER), name, str(JOB_FILE)],
            capture_output=True, text=True, timeout=15, cwd=str(ROOT),
        )
    except Exception as exc:
        _write_job({"status": "failed", "target": name, "unit": unit,
                    "started_at": started, "finished_at": time.time(),
                    "error": str(exc)[:400], "requested_by": "web"})
        return web.json_response({"code": "internal", "message": str(exc)}, status=500)
    if proc.returncode != 0:
        msg = (proc.stderr or proc.stdout or "").strip()[:400]
        _write_job({"status": "failed", "target": name, "unit": unit,
                    "started_at": started, "finished_at": time.time(),
                    "error": msg, "requested_by": "web"})
        return web.json_response({"code": "internal", "message": msg}, status=500)

    logger.info("[PROFILE] switch started: target=%s unit=%s", name, unit)
    return web.json_response({
        "code": 0,
        "data": {"job": _read_job(), "message": "切换已启动，服务会重启，页面会自动重连"},
    }, status=202, headers={"Cache-Control": "no-store"})


def setup_profile_routes(app):
    app.router.add_get("/api/admin/profiles", list_profiles)
    app.router.add_get("/api/admin/profiles/switch/status", switch_status)
    app.router.add_post("/api/admin/profiles/switch", switch_profile)
