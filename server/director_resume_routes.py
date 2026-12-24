"""Authenticated browser return: separate from the generic, cached show command JSON.

A persistent host-only cookie is opt-in. Existing no-token installations keep
their normal behavior; no automatic reclaim is enabled there.

A page unload (refresh/close) releases the public lease immediately so another
operator/tab can acquire it without waiting.  Separately, the same browser may
reclaim that exact lease for a short bounded window if it still holds the
private handback cookie bound to the released lease.  This keeps a same-tab
refresh on its original control without using actor/lease ids/sessionStorage as
authority, and never overwrites a successor owner.
"""
import copy
import hashlib
import hmac
import re
import secrets
import sqlite3
import uuid
from functools import lru_cache
from aiohttp import web
from utils.logger import logger
from server.director_resume_store import DirectorReturnStore
from server.meeting_session import live_context

_COOKIE = "__Secure-kunyu_director_return"
_HAND_COOKIE = "__Secure-kunyu_director_handback"
_FLAG = "X-Kunyu-Director-Return"
_HEX64 = re.compile(r"[0-9a-f]{64}\Z")
_HAND_GRACE_MS = 30_000
_PREMEETING_TTL_MS = 30_000
_MEETING_TTL_MS = 300_000


@lru_cache(maxsize=4)
def _vault(path):
    return DirectorReturnStore(path, timeout=0)


def _requested(request):
    # Cannot be sent by an HTML form; explicitly decline cross-site and
    # sibling-origin browsers, before checking the existing X-Control-Token.
    return (request.headers.get(_FLAG) == "1"
            and request.headers.get("Sec-Fetch-Site", "same-origin") == "same-origin")


def _set_cookie(response, name, proof):
    response.set_cookie(name, proof, path="", secure=True, httponly=True,
                        samesite="Strict", max_age=86400)


def _cookie(response, proof):
    _set_cookie(response, _COOKIE, proof)


def _handback_cookie(response, proof):
    _set_cookie(response, _HAND_COOKIE, proof)


def _digest(proof):
    if not isinstance(proof, str) or not _HEX64.fullmatch(proof):
        return None
    return hashlib.sha256(bytes.fromhex(proof)).digest()


def _clear_handback(state):
    state._director_handback = None


def _issue_handback(req, state, raw, now):
    """Bind a private unload-recovery proof to a genuinely new lease."""
    if not _requested(req):
        _clear_handback(state)
        return None
    proof = secrets.token_hex(32)
    state._director_handback = {
        "digest": _digest(proof),
        "lease": copy.deepcopy(raw),
        "control_run": raw.get("control_run") or "",
        "released": False,
        "expires_ms": now + _HAND_GRACE_MS,
    }
    return proof


def _mark_unload_release(req, state, prior, now):
    """Keep only the released lease for a short, private same-browser return."""
    record = getattr(state, "_director_handback", None)
    digest = _digest(req.cookies.get(_HAND_COOKIE))
    if not record or digest is None or not prior:
        _clear_handback(state)
        return
    if (not hmac.compare_digest(record.get("digest") or b"", digest)
            or record.get("lease", {}).get("id") != prior.get("id")
            or record.get("lease", {}).get("actor") != prior.get("actor")
            or record.get("control_run") != (prior.get("control_run") or "")):
        _clear_handback(state)
        return
    record["lease"] = copy.deepcopy(prior)
    record["released"] = True
    record["expires_ms"] = now + _HAND_GRACE_MS


def observe(req, response, state, before, payload, result, *, configured):
    """Call directly after state.execute. before=(live_context, previous active lease).

    Never return proof through result: execute() caches it for later duplicate
    commands. Only SET cookies for a fresh explicit acquisition, never a
    recovery of an already active id.
    """
    action = payload.get("action")
    if action not in ("lease_acquire","lease_release","lease_takeover") or result.get("duplicate"):
        return
    context, prior = before
    lease_id = result.get("lease_id")
    snap = state.snapshot()
    raw = snap.get("lease")
    args = payload.get("args") or {}
    with state._lock:
        now = state._now()
        if action == "lease_release":
            unload = isinstance(args, dict) and args.get("unload") is True
            if unload:
                _mark_unload_release(req, state, prior, now)
            else:
                rec = getattr(state, "_director_handback", None)
                if rec and prior and rec.get("lease", {}).get("id") == prior.get("id"):
                    _clear_handback(state)
            if context and context == live_context() and configured() and prior and prior["id"] == lease_id:
                try:
                    # A real tab close/reload handback keeps the existing durable
                    # meeting proof; only an explicit manual handback revokes it.
                    if not unload:
                        _vault(context[1]).released(
                            meeting_key=context[2], epoch=prior.get("control_run"), lease_id=lease_id)
                except (OSError, sqlite3.Error):
                    logger.warning("[SHOW] director return binding unavailable")
            return
        if not raw or raw.get("id") != lease_id or not state.active_lease():
            return
        fresh = (not prior or prior["id"] != lease_id) and (action == "lease_takeover" or
                    (not payload.get("lease_id") and not args.get("lease_id")))
        if not fresh:
            return
        enabled = _requested(req)
        hand_proof = _issue_handback(req, state, raw, now)
        live_proof = None
        try:
            if context and context == live_context() and configured():
                live_proof = _vault(context[1]).after_new_owner(
                    meeting_key=context[2], epoch=raw.get("control_run"),
                    actor=raw["actor"], lease_id=lease_id, consent=enabled)
        except (OSError, sqlite3.Error):
            # Never turn an already-applied acquisition into a failed response,
            # expose secrets, or fabricate a durable grant when storage is down.
            logger.warning("[SHOW] director return binding unavailable")
        if live_proof:
            _cookie(response, live_proof)
        if hand_proof:
            _handback_cookie(response, hand_proof)
        if live_proof or hand_proof:
            response.headers["X-Kunyu-Return-Enabled"] = "1"
        if live_proof:
            # Only the durable live-meeting proof can replace the same-tab local
            # lease on refresh; a handback-only hint must not trigger that path.
            response.headers["X-Kunyu-Live-Return"] = "1"


def _resume_handback(state, proof, now):
    """Restore the exact released lease for its private proof, never a successor."""
    digest = _digest(proof)
    if digest is None:
        return None
    with state._lock:
        record = getattr(state, "_director_handback", None)
        if (not record or not record.get("released")
                or int(record.get("expires_ms") or 0) <= now
                or not hmac.compare_digest(record.get("digest") or b"", digest)):
            return None
        if state._control_run_stamp() != record.get("control_run"):
            _clear_handback(state)
            return False
        lease = copy.deepcopy(record["lease"])
        active = state.active_lease(now)
        if active:
            if active.get("id") == lease.get("id") and active.get("actor") == lease.get("actor"):
                return {"actor": lease.get("actor"), "lease_id": lease.get("id"),
                        "state": state.snapshot(now)}
            return False
        ttl = _MEETING_TTL_MS if state._meeting.get("running") is True else _PREMEETING_TTL_MS
        lease["expires_at"] = now + ttl
        lease["heartbeat_at"] = now
        state._lease, state._updated_at = lease, now
        record["lease"] = copy.deepcopy(lease)
        record["released"] = False
        state._audit({"command_id": uuid.uuid4().hex, "actor": lease["actor"],
                      "action": "lease_resume", "args": {}, "lease_id": lease["id"],
                      "status": "ok", "duplicate": False})
        return {"actor": lease["actor"], "lease_id": lease["id"], "state": state.snapshot(now)}


def setup(app, *, authorized, configured, get_state):
    async def resume(request):
        from server.show_routes import _no_store, _unauthorized
        denied = {"code":"return_unavailable","message":"此场会议的控制权不能自动恢复。"}
        if not authorized(request):
            return _unauthorized()
        if not _requested(request):
            return _no_store(denied, 403) if configured() else _unauthorized()
        proof = request.cookies.get(_COOKIE)
        hand = request.cookies.get(_HAND_COOKIE)
        state = get_state(request.app)
        if hand:
            restored = _resume_handback(state, hand, state._now())
            if restored:
                response = _no_store({"code": 0, "data": restored})
                _handback_cookie(response, hand)
                return response
            if restored is False:
                return _no_store(denied, 403)
        if not configured() or not proof:
            return _unauthorized() if not configured() else _no_store(denied, 403)
        ctx = live_context()
        if ctx is None:
            return _no_store(denied,403)
        with state._lock:
            # Same event-loop turn as ownership installation. Do not await an
            # external service, renew by public id, or issue any media command.
            now = state._now()
            raw = state.snapshot(now).get("lease")
            if not raw or not raw.get("control_run"):
                return _no_store(denied,403)
            old_id, actor, epoch = raw["id"], raw["actor"], raw["control_run"]
            active = state.active_lease(now)
            if active:
                proposed = active
                proposed.update(heartbeat_at=now, expires_at=now+300000)
            else:
                proposed = state._new_lease(actor, now, 300)
            try:
                ok = _vault(ctx[1]).restore(meeting_key=ctx[2],epoch=epoch,actor=actor,
                                    last_lease=old_id,next_lease=proposed["id"],proof=proof)
            except (OSError,sqlite3.Error):
                return _no_store({"code":"unavailable","message":"会议恢复暂不可用，请重试。"},503)
            if not ok or ctx != live_context():
                return _no_store(denied,403)
            state._lease, state._updated_at = proposed, now
            state._audit({"command_id":uuid.uuid4().hex,"actor":actor,"action":"lease_resume",
                          "args":{},"lease_id":proposed["id"],"status":"ok","duplicate":False})
            response = _no_store({"code":0,"data":{"actor":actor,"lease_id":proposed["id"],"state":state.snapshot(now)}})
            response.headers["X-Kunyu-Return-Enabled"] = "1"
            response.headers["X-Kunyu-Live-Return"] = "1"
            _cookie(response, proof)
            return response
    async def unload(request):
        """Page unload releases the public lease immediately; a private proof
        may reclaim the exact lease briefly, with no media/effect commands."""
        from server.show_routes import _error_response, _no_store, _unauthorized, SHOW_STAGE
        from server.show_state import ShowCommandError
        if not authorized(request):
            return _unauthorized()
        if not _requested(request):
            return _no_store({"code": "invalid", "message": "expected handback request"}, 403)
        try:
            payload = await request.json()
        except Exception:  # noqa: BLE001
            return _no_store({"code": "invalid", "message": "invalid JSON"}, 400)
        if not isinstance(payload, dict):
            return _no_store({"code": "invalid", "message": "expected a JSON object"}, 400)
        state = get_state(request.app)
        record = getattr(state, "_director_handback", None)
        digest = _digest(request.cookies.get(_HAND_COOKIE))
        if (not record or digest is None
                or not hmac.compare_digest(record.get("digest") or b"", digest)):
            return _no_store({"code": "return_unavailable",
                              "message": "播控交还凭证已失效。"}, 403)
        prior = (live_context(), state.snapshot().get("lease"))
        action_payload = dict(payload, action="lease_release", args={"unload": True})
        try:
            result = await state.execute(action_payload, deliver=request.app.get(SHOW_STAGE))
        except ShowCommandError as exc:
            return _error_response(exc)
        except Exception as exc:  # noqa: BLE001
            logger.exception("[SHOW] unload handback failed:")
            return _no_store({"code": "internal", "message": str(exc)}, 500)
        response = _no_store({"code": 0, "data": result})
        observe(request, response, state, prior, action_payload, result, configured=configured)
        return response

    app.router.add_post("/api/show/director-return", resume)
    app.router.add_post("/api/show/director-unload", unload)
