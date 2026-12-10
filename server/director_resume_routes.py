"""Authenticated browser return: separate from the generic, cached show command JSON.

A persistent host-only cookie is opt-in. Existing no-token installations keep
their normal behavior; no automatic reclaim is enabled there.
"""
import sqlite3
import uuid
from functools import lru_cache
from aiohttp import web
from utils.logger import logger
from server.director_resume_store import DirectorReturnStore
from server.meeting_session import live_context

_COOKIE = "__Secure-kunyu_director_return"
_FLAG = "X-Kunyu-Director-Return"


@lru_cache(maxsize=4)
def _vault(path):
    return DirectorReturnStore(path, timeout=0)


def _requested(request):
    # Cannot be sent by an HTML form; explicitly decline cross-site and
    # sibling-origin browsers, before checking the existing X-Control-Token.
    return (request.headers.get(_FLAG) == "1"
            and request.headers.get("Sec-Fetch-Site", "same-origin") == "same-origin")


def _cookie(response, proof):
    response.set_cookie(_COOKIE, proof, path="", secure=True, httponly=True,
                        samesite="Strict", max_age=86400)


def observe(req, response, state, before, payload, result, *, configured):
    """Call directly after state.execute. before=(live_context, previous active id).

    Never return proof through result: execute() caches it for later duplicate
    commands. Only SET the cookie for a fresh explicit acquisition, never a
    recovery of an already active id.
    """
    action = payload.get("action")
    if action not in ("lease_acquire","lease_release","lease_takeover") or result.get("duplicate"):
        return
    context, prior = before
    if not context or context != live_context() or not configured():
        return
    lease_id = result.get("lease_id")
    snap = state.snapshot()
    raw = snap.get("lease")
    try:
        if action == "lease_release":
            if prior and prior["id"] == lease_id:
                _vault(context[1]).released(meeting_key=context[2], epoch=prior.get("control_run"), lease_id=lease_id)
            return
        if not raw or raw.get("id") != lease_id or not state.active_lease():
            return
        args = payload.get("args") or {}
        fresh = (not prior or prior["id"] != lease_id) and (action == "lease_takeover" or
                    (not payload.get("lease_id") and not args.get("lease_id")))
        if not fresh:
            return
        enabled = _requested(req)
        proof = _vault(context[1]).after_new_owner(meeting_key=context[2],
                    epoch=raw.get("control_run"), actor=raw["actor"], lease_id=lease_id, consent=enabled)
        if proof:
            _cookie(response, proof)
            response.headers["X-Kunyu-Return-Enabled"] = "1"
    except (OSError, sqlite3.Error):
        # Never turn an already-applied acquisition into a failed response,
        # expose secrets, or fabricate a durable grant when storage is down.
        logger.warning("[SHOW] director return binding unavailable")


def setup(app, *, authorized, configured, get_state):
    async def resume(request):
        from server.show_routes import _no_store, _unauthorized
        if not configured() or not authorized(request):
            return _unauthorized()
        denied = {"code":"return_unavailable","message":"此场会议的控制权不能自动恢复。"}
        proof = request.cookies.get(_COOKIE)
        if not _requested(request) or not proof:
            return _no_store(denied,403)
        ctx = live_context()
        state = get_state(request.app)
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
            _cookie(response, proof)
            return response
    app.router.add_post("/api/show/director-return", resume)
