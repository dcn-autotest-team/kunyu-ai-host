"""Optional access-control, audit and response-security baseline.

Commercial deployments must not expose meeting control, minutes and KB data to
anyone who can reach the port. This module is intentionally opt-in: when
``KUNYU_ACCESS_KEY`` is unset the server behaves exactly as before (the
current 150 deployment keeps working), and an operator can enable a single
access key without changing the UI flow.

Scope of this first step:
- one shared access key (SSO / per-user roles belong to the enterprise
  reverse-proxy integration and are a later phase);
- login page + HttpOnly cookie, header and query key support for scripts/WS;
- append-only JSONL audit trail for authenticated mutations;
- baseline response headers and no wildcard CORS by default.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import time
from pathlib import Path
from typing import Dict, List, Tuple
from urllib.parse import quote

from aiohttp import web

COOKIE_NAME = "kunyu_auth"
COOKIE_MAX_AGE = 12 * 3600
LOGIN_WINDOW_SEC = 60.0
LOGIN_MAX_ATTEMPTS = 5

PUBLIC_EXACT = {
    "/health",
    "/api/version",
    "/api/admin/health/live",
    "/api/admin/health/ready",
    "/login.html",
    "/api/auth/login",
    "/api/auth/logout",
}
PUBLIC_PREFIXES = ("/assets/", "/favicon")

_LOGIN_ATTEMPTS: Dict[str, List[float]] = {}


def access_key() -> str:
    return os.getenv("KUNYU_ACCESS_KEY", "").strip()


def auth_enabled() -> bool:
    return bool(access_key())


def _session_token(key: str) -> str:
    return hmac.new(key.encode("utf-8"), b"kunyu-session-v1", hashlib.sha256).hexdigest()


def _safe_equal(left: str, right: str) -> bool:
    return hmac.compare_digest(str(left), str(right))


def _is_public(path: str) -> bool:
    return path in PUBLIC_EXACT or path.startswith(PUBLIC_PREFIXES)


def _client_ip(request: web.Request) -> str:
    forwarded = request.headers.get("X-Forwarded-For", "")
    if forwarded:
        return forwarded.split(",", 1)[0].strip()[:64]
    peer = request.remote or ""
    return peer[:64]


def _login_rate_limited(ip: str) -> bool:
    now = time.time()
    recent = [t for t in _LOGIN_ATTEMPTS.get(ip, []) if now - t < LOGIN_WINDOW_SEC]
    _LOGIN_ATTEMPTS[ip] = recent
    return len(recent) >= LOGIN_MAX_ATTEMPTS


def _remember_attempt(ip: str) -> None:
    _LOGIN_ATTEMPTS.setdefault(ip, []).append(time.time())


def _audit_path() -> Path:
    configured = os.getenv("KUNYU_AUDIT_LOG", "").strip()
    return Path(configured).expanduser() if configured else Path("data/audit.log")


def audit(event: str, request: web.Request, **fields) -> None:
    """Append one JSONL record. Never include request bodies or secrets."""
    record = {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "event": event,
        "ip": _client_ip(request),
        "method": request.method,
        "path": request.path,
    }
    record.update({k: v for k, v in fields.items() if v is not None})
    try:
        path = _audit_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    except OSError:
        # Audit must never take the meeting down.
        pass


def _valid_request_key(request: web.Request) -> bool:
    key = access_key()
    if not key:
        return True
    if _safe_equal(request.cookies.get(COOKIE_NAME, ""), _session_token(key)):
        return True
    header = request.headers.get("X-Kunyu-Key", "")
    if header and _safe_equal(header, key):
        return True
    # WebSocket / capture clients cannot always set headers; the query form
    # stays supported for those integrations. Prefer the header in scripts.
    query = request.query.get("access_key") or request.query.get("key") or ""
    return bool(query) and _safe_equal(query, key)


def _secure_cookie(request: web.Request) -> bool:
    if request.secure:
        return True
    return request.headers.get("X-Forwarded-Proto", "").lower() == "https"


@web.middleware
async def security_middleware(request: web.Request, handler):
    """Gate non-public requests only when an access key is configured."""
    if auth_enabled() and not _is_public(request.path):
        if not _valid_request_key(request):
            if request.path.startswith("/api/") or request.headers.get(
                    "Upgrade", "").lower() == "websocket":
                return web.json_response(
                    {"code": -1, "msg": "需要访问密钥"}, status=401)
            next_path = request.path
            raise web.HTTPFound(f"/login.html?next={quote(next_path)}")

    response = await handler(request)
    if not isinstance(response, web.StreamResponse):
        return response
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault(
        "Permissions-Policy",
        "microphone=(self), camera=(self), display-capture=(self)",
    )

    if auth_enabled() and request.method not in ("GET", "HEAD", "OPTIONS") \
            and request.path.startswith("/api/") \
            and not request.path.startswith("/api/auth/"):
        audit("mutation", request, status=getattr(response, "status", None))
    return response


async def auth_login(request: web.Request) -> web.StreamResponse:
    ip = _client_ip(request)
    if _login_rate_limited(ip):
        audit("login_rate_limited", request)
        return web.json_response(
            {"code": -1, "msg": "尝试次数过多，请稍后再试"}, status=429)
    key = access_key()
    if not key:
        return web.json_response({"code": 0, "data": {"enabled": False}})
    supplied = ""
    content_type = request.headers.get("Content-Type", "")
    try:
        if "application/json" in content_type:
            payload = await request.json()
            supplied = str((payload or {}).get("key") or "")
        else:
            form = await request.post()
            supplied = str(form.get("key") or "")
    except Exception:
        supplied = ""
    if not _safe_equal(supplied, key):
        _remember_attempt(ip)
        audit("login_failed", request)
        return web.json_response({"code": -1, "msg": "访问密钥不正确"}, status=401)
    response = web.json_response({"code": 0, "data": {"enabled": True}})
    response.set_cookie(
        COOKIE_NAME, _session_token(key),
        max_age=COOKIE_MAX_AGE, httponly=True, secure=_secure_cookie(request),
        samesite="Lax", path="/",
    )
    audit("login_ok", request)
    return response


async def auth_logout(request: web.Request) -> web.StreamResponse:
    response = web.json_response({"code": 0})
    response.del_cookie(COOKIE_NAME, path="/")
    audit("logout", request)
    return response


def setup_security_routes(app: web.Application) -> None:
    app.router.add_post("/api/auth/login", auth_login)
    app.router.add_post("/api/auth/logout", auth_logout)
