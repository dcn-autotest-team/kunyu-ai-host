"""One explicit, meeting-scoped transition; never start, retry or replay on page load."""
import asyncio
import json
import os
import sqlite3
import uuid

from host.minutes import director as db
from server import cue_voice, meeting_session, programme_routes
from server.show_state import ShowCommandError, onair_output_signature

def conflict(message="节目单、环节或播控状态已变化，请刷新核对。", *, confirmed=False):
    raise ShowCommandError(message, 409, "rundown_changed",
                           data={"stage_confirmed": confirmed, "advanced": False})


def plan_row(con, key, p, *, confirmed=False):
    row = con.execute("SELECT version,rundown_id,plan_json FROM meeting_director WHERE meeting_key=?",
                      (key,)).fetchone()
    if not row or row[0] != p["plan_version"] or row[1] != p["rundown_id"] or not row[2]:
        conflict("请先保存本场节目单，并核对最新版本。", confirmed=confirmed)
    return row


def prepare(path, key, p):
    with db.transaction(path, key) as con:
        row = plan_row(con, key, p)
        plan = json.loads(row[2])
        prior = db.last_step(con, key)
    cues = [c for c in plan["cues"] if c["minutes"] > 0]
    ids = [c["id"] for c in cues]
    try:
        i = ids.index(p["from_cue_id"])
    except ValueError:
        conflict()
    if i + 1 >= len(ids) or ids[i + 1] != p["to_cue_id"]:
        conflict("只能推进到节目单的下一项；结束会议请单独确认。")
    cue = cues[i + 1]
    binding = {"rundown_id": p["rundown_id"], "cue_id": cue["id"]}
    args = {"scene": "avatar_live", "data": binding}
    deck = cue.get("deck")
    if deck:
        from server.deck_routes import ROOT, _deck_entry
        folder = ROOT / deck["id"]
        entry = _deck_entry(folder / "meta.json")
        page = deck.get("startPage", 1)
        if (not entry or entry["pages"] != deck["pages"] or
                not (folder / (str(page) + ".jpg")).is_file()):
            conflict("本环节的演示文稿或起始页不可用，请重新选择。")
        args["graphic"] = {**binding, "id": deck["id"], "title": deck["title"],
                           "text": deck["title"], "kind": "deck", "layout": "full",
                           "source": "console", "pages": entry["pages"], "page": page}
    # 有主持台词的环节必须上小泰（avatar_live）；只有无台词的过渡环节才用标题卡。裁决（2026-12-22）：大屏默认主持人始终是小泰。
    elif cue["kind"] != "fixed" and not str(cue.get("content") or "").strip():
        args = {"scene": "lower_third", "data": {**binding, "name": cue["title"],
                                                    "title": "", "note": "kunyu:title-card"}}
        if cue.get("titleStyle"):
            args["data"]["titleStyle"] = cue["titleStyle"]
    return ids, i, cue, args, prior


def deck_in_plan(path, key, deck_id):
    """True when the saved rundown of this meeting binds the deck to a cue.

    Deleting such a deck would make the next advance fail with
    「本环节的演示文稿…不可用」; the library refuses instead (#301).
    """
    saved = db.read(path, key)
    plan = (saved or {}).get("plan") or {}
    if not isinstance(plan, dict):
        return False
    return any(isinstance(cue, dict) and isinstance(cue.get("deck"), dict)
               and cue["deck"].get("id") == deck_id for cue in plan.get("cues") or ())


def request_shape(p):
    return (isinstance(p, dict) and db.match(db.RUNDOWN, p.get("rundown_id"))
            and db.match(db.CUE, p.get("from_cue_id")) and db.match(db.CUE, p.get("to_cue_id"))
            and isinstance(p.get("meeting_key"), str) and 0 < len(p["meeting_key"]) <= 96
            and isinstance(p.get("lease_id"), str) and 0 < len(p["lease_id"]) <= 128
            and db.integer(p.get("plan_version"), 1, 2**53 - 1)
            and db.integer(p.get("expected_revision"), 0, 2**53 - 1))


async def resolve_advance_voice(brain, cue):
    """Resolve the effective voice for the cue being taken, server-side."""
    base = str(getattr(brain, "base_voice", "") or "").strip()
    if not base:
        try:
            from server.session_manager import session_manager
            session = session_manager.get_session(brain.sessionid)
            base = str(getattr(getattr(session, "opt", None), "REF_FILE", "") or "").strip()
        except Exception:
            pass
    if not base:
        from host import brain as brain_module
        base = str(getattr(brain_module, "TTS_VOICE", "") or "").strip()
    raw_voice = cue.get("voice") if isinstance(cue, dict) else None
    if raw_voice in (None, "") and not cue_voice.cue_is_award(cue):
        return base
    tts_base = ""
    try:
        from server.session_manager import session_manager
        session = session_manager.get_session(brain.sessionid)
        tts_base = str(getattr(getattr(session, "opt", None), "TTS_SERVER", "") or "")
    except Exception:
        pass
    tts_base = (tts_base or os.getenv("TTS_SERVER", "")).rstrip("/")
    try:
        catalogue = await programme_routes._voice_catalogue(tts_base)
    except programme_routes.VoiceCatalogueUnavailable as exc:
        # #922：TTS/音色服务不可达时明确报依赖故障，不误报音色未核验。
        raise ShowCommandError(
            "语音合成（TTS）服务不可用，未切换环节。请检查语音服务后重试。",
            409, programme_routes.VOICE_SERVICE_UNAVAILABLE,
            data={"stage_confirmed": False, "advanced": False}) from exc

    def check(voice):
        try:
            from server import rundown_start
            rundown_start.voice_source(catalogue, voice)
        except Exception as exc:
            raise cue_voice.CueVoiceError(str(exc) or "voice_unverified")

    try:
        return cue_voice.resolve_cue_voice(
            cue, base, available=cue_voice.catalogue_names(catalogue), check=check) or base
    except cue_voice.CueVoiceError as exc:
        raise ShowCommandError("环节音色未通过核验，未切换。", 409, exc.reason,
                               data={"stage_confirmed": False, "advanced": False}) from exc

async def transition(ctx, state, stage, p):
    brain, path, key = ctx
    def lease():
        current = state.active_lease()
        if not current or current["id"] != p["lease_id"]:
            raise ShowCommandError("请先接管编导。", 403, "lease_required")
        return current

    lease()
    if key != p["meeting_key"]:
        conflict()
    # Capture before SQLite contention. A hold followed by handback is not consent
    # to finish the previous operator's click, even if the visible state looks identical.
    intent = (brain._cue_epoch, state._cue_epoch)
    ids, index, cue, args, prior = await asyncio.to_thread(prepare, path, key, p)
    identity = {k: p[k] for k in ("rundown_id", "plan_version", "from_cue_id", "to_cue_id")}

    def same_meeting():
        return (meeting_session.live_context() == ctx and brain.state == "discussing"
                and brain.event.get("rundown_id") == p["rundown_id"])

    def host_at(pos):
        return (brain.current == pos and [item.get("id") for item in brain.agenda] == ids)

    def available():
        return (intent == (brain._cue_epoch, state._cue_epoch) and not
                (brain._standby or brain._muted or brain._speaking or brain._speech_worker_closed))

    def current_output():
        snap = state.snapshot()
        return snap, db.program_view(snap)

    def primary(snap=None):
        info = (snap or state.snapshot())["stage"]
        page = (info.get("page") or "").rstrip("/").rsplit("/", 1)[-1]
        return info["online"] and stage.online() and page in ("index", "index.html")

    def current_revision(revision):
        return state.snapshot()["revision"] == revision

    def reply(revision):
        return {**identity, "meeting_key": key, "revision": revision,
                "stage_confirmed": True, "advanced": True}

    current_lease = lease()
    if not same_meeting():
        conflict()
    if (prior and prior.get("rundown_id") == p["rundown_id"]
            and prior.get("to_cue_id") == cue["id"]):
        # Saving a plan changes its version, not whether this line may already have played.
        # An exact replay may return its receipt, but never stage or queue this cue again.
        with brain._lock:
            already = host_at(index + 1)
        if (prior.get("done") and all(prior.get(k) == v for k, v in identity.items())
                and prior.get("base") == p["expected_revision"] and already
                and current_revision(prior["revision"]) and primary()
                and getattr(stage, "rundown_last_ack", None) == (stage.media_key, prior["revision"])):
            return reply(prior["revision"])
        conflict("本次切换已有记录，未重播；请核对当前环节与大屏。")
    if not current_revision(p["expected_revision"]) or not primary():
        conflict("大屏未就绪或节目版本已变化。")
    with brain._lock:
        if not host_at(index) or not available():
            conflict("主持正在播报、待命或议程未对齐，未切换。")
    line_voice = await resolve_advance_voice(brain, cue)
    if line_voice:
        args["voice"] = line_voice
        args["voice_theme"] = cue_voice.voice_theme(line_voice)
    # The command ID is generated internally; a cached client command must never substitute a receipt.
    primary_socket, primary_key = stage.stage_ws, stage.media_key
    result = await state.execute({"action": "rundown_take", "actor": current_lease["actor"],
                                  "lease_id": p["lease_id"], "expected_revision": p["expected_revision"],
                                  "command_id": uuid.uuid4().hex, "args": args},
                                 deliver=stage, internal=True)
    ack = result.get("ack") or {}
    revision = result["revision"]
    committed = result.get("state") if isinstance(result.get("state"), dict) else None
    if result.get("degraded") or not (ack.get("delivered") and ack.get("acked")) or ack.get("error"):
        conflict("大屏未确认画面，主持未推进；请核对大屏后重试。")
    step = {**identity, "revision": revision, "base": p["expected_revision"], "done": False}

    def valid_output(*, dispatch=False):
        snap, visual = current_output()
        deck = cue.get("deck")
        current = state.active_lease()
        # A private preview edit may advance revision without changing the live cue.
        same_onair = dispatch or snap["revision"] == revision or (
            committed is not None
            and onair_output_signature(snap) == onair_output_signature(committed))
        return (current and current["id"] == p["lease_id"] and same_meeting() and primary(snap)
                and primary_socket is stage.stage_ws and stage.media_key == primary_key
                and intent == (brain._cue_epoch, state._cue_epoch) and not snap["audio"]["muted"]
                and same_onair
                and visual.get("cue_id") == cue["id"] and visual.get("rundown_id") == p["rundown_id"]
                and (not deck or (visual.get("deck_id") == deck["id"] and
                                  (dispatch or visual.get("page") == deck.get("startPage", 1)))))

    def can_dispatch():
        # A preview or a page turn may change revision without changing the live cue.
        return host_at(index + 1) and valid_output(dispatch=True)

    def can_advance():
        # Called under the host lock, both before and after reserving the step.
        return available() and host_at(index) and valid_output()

    def finish():
        # Commit a durable at-most-once fence BEFORE touching speech. A crash anywhere after
        # this point yields 'check manually', not automatic playback. No schema migration.
        with db.transaction(path, key) as con:
            plan_row(con, key, p, confirmed=True)
            with brain._lock:
                ready = can_advance()
            if not ready or db.last_step(con, key) != prior:
                conflict("画面已确认，但会议或控制权已变化，未推进。", confirmed=True)
            db.write_step(con, key, step)
        with db.transaction(path, key) as con:
            if db.last_step(con, key) != step:
                conflict(confirmed=True)
            try:
                plan_row(con, key, p, confirmed=True)
            except ShowCommandError:
                advanced = False  # no host call
            else:
                advanced = brain.advance("operator", cue_guard=can_advance, cue_dispatch=can_dispatch,
                                         cue_script=cue.get("content") or "", cue_voice=line_voice)
            if advanced is False:
                # The guarded host declined before mutating. Commit the restoration BEFORE
                # reporting the conflict. Exceptions and ambiguous outcomes keep the fence.
                db.write_step(con, key, prior)
            elif advanced is True:
                with brain._lock:
                    phase = dict(state=brain.state, current=brain.current, item_started_at=brain.item_started_at,
                                 standby=bool(brain._standby))
                db.write_step(con, key, {**step, "done": True}, phase=phase)
        if advanced is not True:
            conflict("画面已确认，但主持状态已变化，没有推进。", confirmed=True)
    try:
        await asyncio.to_thread(finish)
    except (sqlite3.Error, OSError, db.Conflict) as exc:
        # The display did acknowledge. If storage failed near the speech boundary, do not
        # imply that no line was queued and do not turn a retry into a second announcement.
        raise ShowCommandError("大屏已确认，主持进度未能核实；请核对现场，不要重播。",
                               503, "rundown_uncertain", data={
                                   "stage_confirmed": True, "advanced": None}) from exc
    if stage.stage_ws is primary_socket and stage.media_key == primary_key:
        # Only this display may reuse its receipt. Never persist a stage credential.
        stage.rundown_last_ack = (primary_key, revision)
    await meeting_session.capture_program(ctx, result)
    return reply(revision)


def setup(app):
    from server import show_routes as show
    busy = asyncio.Lock()

    async def handler(req):
        if not show._authorized(req):
            return show._unauthorized()
        try:
            raw = bytearray()
            async for chunk in req.content.iter_chunked(2048):
                raw.extend(chunk)
                if len(raw) > 4096:
                    return show._no_store({"code": "too_large", "message": "请求过大。"}, 413)
            p = json.loads(raw)
            if not request_shape(p):
                raise ValueError
        except (ValueError, RecursionError):
            return show._no_store({"code": "invalid", "message": "缺少本场会议或环节标记。"}, 400)
        if busy.locked():
            return show._no_store({"code": "in_progress", "message": "正在等待本次切换，请稍候。"}, 409)
        async with busy:
            ctx = meeting_session.live_context()
            if not ctx:
                return show._no_store({"code": "meeting_changed", "message": "正式会议尚未开始。"}, 409)
            try:
                result = await transition(ctx, show.get_show_state(app), app[show.SHOW_STAGE], p)
            except ShowCommandError as exc:
                return show._error_response(exc)
            except db.Conflict:
                return show._no_store({"code": "meeting_changed", "message": "本场会议已结束。"}, 409)
            except (sqlite3.Error, OSError):
                return show._no_store({"code": "unavailable", "message": "会议记录暂不可用，请核对后再操作。"}, 503)
        return show._no_store({"code": 0, "data": result})

    app.router.add_post("/api/show/rundown/advance", handler)
