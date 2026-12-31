"""Explicit, one-use opening of a rehearsed programme on the existing primary.

No lease acquisition, reservation adoption, input capture, media creation or
legacy start fallback. An attempt id is a read receipt, never a write token.
"""
import asyncio
import datetime
import hashlib
import json
import os
import re
import secrets
import sqlite3
import sys
import time
import uuid
from contextlib import closing
from pathlib import Path
from urllib.parse import unquote

from host.minutes import director as db
from host.minutes.store import close_meeting, meeting_now_iso
from server import cue_voice, meeting_routes as meetings, meeting_session, programme_routes
from server.rehearsal_plan import REHEARSAL_READER, PlanCorrupt, valid_actor
from server.session_manager import session_manager
from tts.voice_guard import clean_voice
from utils.logger import logger
from utils.storage import data_root


PATH = "/api/show/rundown/start"
IDENTITY = {"plan_version", "rundown_id", "plan_sha256"}
FIELDS = IDENTITY | {"lease_id", "actor", "expected_revision", "capture", "start_token"}
TOKEN_TTL = 60
MAX_SAFE = 2**53 - 1


class Refused(Exception):
    """A definite refusal, before publication or speech."""

    def __init__(self, reason, detail=""):
        super().__init__(reason)
        self.detail = detail


def _first_cue_detail(cue):
    """Classify why the first enabled cue is not an approved fixed opening."""
    if cue["kind"] != "fixed":
        return "not_fixed"
    if cue.get("deck"):
        return "has_deck"
    if not cue["content"].strip():
        return "empty_script"
    return ""


def identity(values):
    rid, version, digest = (values.get(k) for k in ("rundown_id", "plan_version", "plan_sha256"))
    if not (db.match(db.RUNDOWN, rid) and db.integer(version, 1, MAX_SAFE)
            and isinstance(digest, str) and re.fullmatch("[0-9a-f]{64}", digest)):
        raise ValueError
    return dict(rundown_id=rid, plan_version=version, plan_sha256=digest)


def read_plan(record, expected, *, fixed_opening=True):
    """Identify the exact plan and its first enabled cue.

    ``fixed_opening`` requires the first enabled cue to be the approved fixed
    opening (no deck, non-empty host line): the WebRTC contract. The lowband
    frame channel proves itself with a frame source instead and needs no host
    line, so its capability check passes ``fixed_opening=False``. A plan with
    no enabled cue can never open. ``approved`` reports the WebRTC-shaped
    opening so a caller can still enforce it after the transport is proven.
    """
    if (not record or record.get("meeting_key") != "" or record["version"] != expected["plan_version"]
            or record["rundown_id"] != expected["rundown_id"]):
        raise Refused("plan_changed")
    plan = record["plan"]
    raw = json.dumps(plan, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    if hashlib.sha256(raw.encode()).hexdigest() != expected["plan_sha256"]:
        raise Refused("plan_changed")
    portable = {k: v for k, v in plan.items() if k not in ("stage_host", "stage_presenter")}
    try:
        serialized = db.clean_plan(portable)
    except ValueError as exc:
        raise Refused("plan_changed") from exc
    active = [cue for cue in portable["cues"] if cue["minutes"] > 0]
    if not active:
        raise Refused("first_cue", "no_active_cue")
    first_detail = _first_cue_detail(active[0])
    approved = not first_detail
    if fixed_opening and not approved:
        raise Refused("first_cue", first_detail)
    agenda = [dict(id=c["id"], title=c["title"], minutes=c["minutes"], type=c["kind"],
                   owner=c["owner"], speaker=c["owner"], script=c["content"],
                   voice=c.get("voice", "")) for c in active]
    return plan, agenda, serialized, approved


AUTHORIZATION_FILE = Path("voice-seeds", "owner-authorizations.json")
# Owner decisions must survive production INFO filtering: a dedicated JSONL file
# next to the service logs, plus one WARNING line in the application log.
AUDIT_FILE = Path(__file__).resolve().parents[1] / "logs" / "voice-auth-audit.log"


def _authorization_path():
    return data_root(Path(__file__).resolve().parents[1] / "data") / AUTHORIZATION_FILE


def _audit_path():
    return AUDIT_FILE


def _audit_error(message):
    """Best-effort error report: it must never become the audit's failure."""
    try:
        logger.error(message)
    except Exception:
        pass


def _record_owner_authorization(voice, item):
    """Append one audit line and one WARNING for an owner authorization hit.

    Both sinks are best effort and independent: a read-only ``logs/`` directory
    still yields the WARNING, and a broken handler still yields the audit line.
    The opening never depends on either. No audio, path or token is recorded.
    """
    path = _audit_path()
    try:
        line = json.dumps({
            "voice": voice, "authorized_by": item["authorized_by"], "at": item["at"],
            "reason": item["reason"], "scope": item["scope"],
            "ts": datetime.datetime.now(datetime.timezone.utc)
                  .isoformat(timespec="seconds").replace("+00:00", "Z"),
            "pid": os.getpid(),
        }, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
        try:
            os.write(fd, (line + "\n").encode("utf-8"))
        finally:
            os.close(fd)
    except Exception as exc:
        _audit_error("[VOICE-AUTH] audit append failed (%s): %s"
                     % (path, type(exc).__name__))
    try:
        logger.warning("[VOICE-AUTH] owner authorized voice=%s scope=%s by=%s at=%s",
                       voice, item["scope"], item["authorized_by"], item["at"])
    except Exception as exc:
        _audit_error("[VOICE-AUTH] warning failed: %s" % type(exc).__name__)


def owner_authorization(voice, *, log=False):
    """Explicit owner registration: exact voice, formal_host scope, full provenance.

    Advertised names, descriptions and deployment seeds never grant this. A
    missing, unreadable, corrupt or ambiguous registry grants nothing.
    """
    if not isinstance(voice, str) or not voice.strip():
        return None
    try:
        payload = json.loads(_authorization_path().read_text(encoding="utf-8"))
        records = payload["authorizations"]
        if not isinstance(records, list):
            return None
        matched = [r for r in records if isinstance(r, dict) and r.get("voice") == voice]
        if len(matched) != 1:
            return None
        item = matched[0]
        by, at, reason = (item.get(k) for k in ("authorized_by", "at", "reason"))
        if (item.get("scope") != "formal_host"
                or not all(isinstance(v, str) and v.strip() for v in (by, at, reason))):
            return None
        datetime.datetime.fromisoformat(at.strip().replace("Z", "+00:00"))
        if log:
            _record_owner_authorization(voice, item)
        return item
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError):
        return None


def voice_source(catalogue, voice):
    """Match the provider's preset/upload distinction, never display text.

    Curated uploads also need an independent deployment seed record. Neither
    the advertised name nor free-form uploaded metadata grants permission; only
    an explicit owner registration for this exact voice replaces that refusal.
    """
    if (not isinstance(catalogue, dict) or not isinstance(catalogue.get("voices"), list)
            or not isinstance(catalogue.get("uploaded_voices"), list)):
        raise Refused("voice_unverified")
    presets, uploads = catalogue["voices"], catalogue["uploaded_voices"]
    if (any(not isinstance(n, str) or not n.strip() for n in presets)
            or any(not isinstance(u, dict) or not isinstance(u.get("name"), str)
                   or not u["name"].strip() for u in uploads)):
        raise Refused("voice_unverified")
    aliases = [v for v in presets if v.strip().casefold() == voice.casefold()]
    matching = [u for u in uploads if u["name"].strip().casefold() == voice.casefold()]
    if (aliases and aliases != [voice]) or len(matching) > 1:
        raise Refused("voice_unverified")
    if not matching:
        if aliases:
            return "preset"
        raise Refused("voice_unverified")
    item = matching[0]
    consent = item.get("consent")
    if item["name"] != voice or not isinstance(consent, str) or not consent.strip():
        raise Refused("voice_unverified")
    # See scripts/seed_{aishell,fleurs}_voices.py and web/manage.html.
    source = re.fullmatch(r"consent_seed_(aishell|fleurs)_[0-9]+", consent)
    if not source:
        if owner_authorization(voice, log=True) is not None:
            return "owner-authorization"
        raise Refused("voice_restricted")
    try:
        folder = data_root(Path(__file__).resolve().parents[1] / "data") / "voice-seeds"
        manifest = folder / ("aishell/seeds.json" if source[1] == "aishell" else "seeds.json")
        seed = json.loads(manifest.read_text(encoding="utf-8"))
        records = [v for v in seed["voices"] if v["name"] == voice]
        if (seed["consent"] != consent or len(records) != 1 or records[0].get("status") not in (None, "ok")):
            raise Refused("voice_unverified")
    except (OSError, ValueError, RuntimeError, TypeError, KeyError, AttributeError) as exc:
        raise Refused("voice_unverified") from exc
    return consent


def resolve_plan_voices(catalogue, agenda, base_voice):
    """Validate each cue's explicit voice and resolve award/effective voices."""
    cache = {}

    def check(voice):
        key = voice.casefold()
        if key not in cache:
            try:
                cache[key] = (True, voice_source(catalogue, voice))
            except Refused as exc:
                cache[key] = (False, str(exc))
        ok, value = cache[key]
        if ok:
            return value
        raise cue_voice.CueVoiceError(value)

    available = cue_voice.catalogue_names(catalogue)
    for item in agenda:
        item["voice"] = cue_voice.resolve_cue_voice(
            item, base_voice, available=available, check=check)
    return agenda


async def check_voice(proof, agenda=None):
    base, voice = proof[-2:]
    try:
        catalogue = await programme_routes._voice_catalogue(base)
    except programme_routes.VoiceCatalogueUnavailable as exc:
        # TTS/音色服务不可达是依赖故障；不要改写成 voice_unverified，
        # 否则页面会误导操作员去改主持设置（#922）。
        raise Refused(programme_routes.VOICE_SERVICE_UNAVAILABLE) from exc
    source = await asyncio.to_thread(voice_source, catalogue, voice)
    if agenda is not None:
        try:
            await asyncio.to_thread(resolve_plan_voices, catalogue, agenda, voice)
        except cue_voice.CueVoiceError as exc:
            raise Refused(exc.reason) from exc
    return source


def _webrtc_base(app, state, bridge, snap, receiver=None):
    """Live WebRTC proof: media/presentation only, without the start-only gates."""
    screen = snap["stage"]
    vp = screen.get("viewport") or {}
    avatar = snap["avatar"]
    video = avatar["video"]
    sid = state.stage_session_id() if receiver else state.presented_stage_sid()
    view = snap["program"]
    current = session_manager.get_session(sid) if sid else None
    rtc = app.get("rtc_manager")
    bg = getattr(bridge, "background_opening_ack", None)
    if receiver:
        # Do not treat an earlier visible ACK or someone else's background
        # page as the receipt for this director-paired document.
        now = time.monotonic()
        media = bool(bg and bg[0] == (bridge.media_key, sid, snap["revision"])
                     and bg[1] == receiver and vp.get("visible") is False
                     and 0 <= (now-bg[2])*1000 + bg[3] <= 2500
                     and 0 <= (now-bg[2])*1000 + bg[4] <= 2000)
    else:
        media = (vp.get("visible") is True
                 and getattr(bridge, "opening_ack", None) == (bridge.media_key, sid, snap["revision"])
                 and video["presented"] and video["width"] > 2 and video["height"] > 2
                 and video["frames"] > 0 and db.integer(video.get("last_frame_age_ms"), 0, 2500))
    pre_meeting_leftover = (snap["meeting"].get("running") is not True
                            and view.get("scene") == "lower_third")
    ready = bool(
        state.stage_heartbeat()[0] and bridge.online() and bridge.media_key
        and bridge.stage_owner and sid and current is not None
        and rtc is not None and rtc.current_program_session() == sid
        and avatar["sessionid"] == sid
        and screen["applied_revision"] == snap["revision"]
        and screen["last_seen_age_sec"] is not None
        and screen["last_seen_age_sec"] <= 4.5
        and avatar["desired"] == "connected" and avatar["conn"] == "connected"
        and not avatar["stalled"] and media
        and db.integer(vp.get("width"), 1, MAX_SAFE) and db.integer(vp.get("height"), 1, MAX_SAFE)
        and ((view["scene"] == "avatar_live" and not snap["graphic"].get("program"))
             or pre_meeting_leftover)
        and not state._pending_host_cut and snap["mode"] == "live")
    return ready, sid, current


def stage_mode(app, snap=None):
    """主权舞台当前能被证明的传输：webrtc | lowband | none。

    与开场判定共用同一份判据：webrtc 证明现役页/媒体回执齐全；低带宽只在
    有真实且新鲜的低带宽画面时成立 —— 渲染旁路画面在 2.5s 内，或舞台帧在
    2.5s 内且舞台页在线、心跳不陈旧、视口可见。待机静帧、陈旧帧或后台/离线
    舞台都只是 none，不能把过期画面说成低带宽预览。
    """
    from server import show_routes as show
    state, bridge = show.get_show_state(app), app.get(show.SHOW_STAGE)
    if snap is None:
        snap = state.snapshot()
    if bridge is not None and _webrtc_base(app, state, bridge, snap)[0]:
        return "webrtc"
    return "lowband" if _lowband_proven(app, state, snap) else "none"


LOWBAND_FRAME_FRESH_SEC = 2.5
LOWBAND_FRAME_SOURCES = {"live", "render", "stage"}


def _viewport_proven(viewport):
    """舞台视口必须可见且非零尺寸；缺失视口不能当作可见。"""
    if not isinstance(viewport, dict):
        return False
    width, height = viewport.get("width"), viewport.get("height")
    if (not isinstance(width, (int, float)) or isinstance(width, bool) or width <= 0
            or not isinstance(height, (int, float)) or isinstance(height, bool) or height <= 0):
        return False
    return viewport.get("visible") is not False


def _lowband_proven(app, state, snap):
    """新鲜且可证明的低带宽画面证据；受与前端一致的新鲜度约束。"""
    from server import show_routes as show
    picked = show.pick_frame(app)
    if picked is None:
        return False
    _blob, ts, _size, source = picked
    if source not in LOWBAND_FRAME_SOURCES:
        return False
    stage = snap.get("stage") or {}
    if source == "stage":
        if not (stage.get("connected") and not stage.get("stale")):
            return False
        if not _viewport_proven(stage.get("viewport")):
            return False
        age = (stage.get("frame") or {}).get("age_sec")
    else:
        if not isinstance(ts, (int, float)) or isinstance(ts, bool):
            return False
        age = (state._now() - ts) / 1000.0
    return (isinstance(age, (int, float)) and not isinstance(age, bool)
            and 0 <= age <= LOWBAND_FRAME_FRESH_SEC)


# 开场可用的帧源：舞台帧 stage、渲染旁路（内部 live / 对外 render）。
# 待机静帧 still 能让页面看到画面（frame/ws 照推），但不是舞台画面，
# 不算可开场 —— 「能看不等于能开」。
OPENING_FRAME_SOURCES = {"live", "render", "stage"}


def opening_frame(app):
    """能证明开场的帧源；待机静帧或没有帧时返回 None。"""
    from server import show_routes as show
    picked = show.pick_frame(app)
    return picked if picked is not None and picked[3] in OPENING_FRAME_SOURCES else None


def audio_source(app):
    """当前是否有音源在推：``/api/show/audio`` 那一路 20ms PCM 旁路 3s 内有新帧。

    仅信息字段，不参与开场判定；没有音频服务或旁路静默时为 False。
    """
    from server import show_audio
    server = app.get(show_audio.AUDIO_SERVER)
    tap = getattr(server, "tap", None) or show_audio.SOURCE
    try:
        return bool(tap.fresh())
    except Exception:  # noqa: BLE001 - 诊断字段失败不能拦住开场
        return False


def observe(app, owner, expected, plan, first, *, dispatch=False, receiver=None):
    """Capture only scalars, never retain a media session or socket in a ticket."""
    from server import show_routes as show
    state, bridge = show.get_show_state(app), app[show.SHOW_STAGE]
    snap = state.snapshot()
    lease = state.active_lease()
    if not lease or (lease["id"], lease["actor"]) != owner:
        raise Refused("lease_changed")
    meeting = snap["meeting"]
    if not dispatch and (meeting.get("running") or meeting.get("state") in (
            "starting", "discussing", "live", "closing") or meeting.get("phase") == "starting"):
        raise Refused("meeting_changed")
    screen = snap["stage"]
    avatar = snap["avatar"]
    view = snap["program"]
    binding = view.get("data") or {}
    ready, sid, current = _webrtc_base(app, state, bridge, snap, receiver)
    if ready and (dispatch or not avatar["speaking"]) \
            and not snap["audio"]["muted"] and screen["output_local_muted"] is False:
        mode = "webrtc"
    elif ready or receiver:
        raise Refused("stage_unready")
    else:
        # 低带宽：没有 WebRTC 画面回执时，开场前置只看帧源（舞台帧 / 渲染
        # 旁路）；待机静帧不算，首项台词也不参与这一层判定。主持仍要投到
        # 当前节目会话，没有会话就没有可播的节目（POST 要 proof[1]）。
        rtc = app.get("rtc_manager")
        sid = rtc.current_program_session() if rtc is not None else None
        current = session_manager.get_session(sid) if sid else None
        if opening_frame(app) is None:
            raise Refused("no_frame_source")
        if not (sid and current is not None):
            raise Refused("stage_unready")
        mode = "lowband"
    leftover = (snap["meeting"].get("running") is not True
                and view.get("scene") == "lower_third")
    if not leftover and (binding.get("rundown_id", expected["rundown_id"]) != expected["rundown_id"]
            or binding.get("cue_id", first) != first):
        raise Refused("first_cue", "binding_mismatch")
    presenter = snap["display"]["presenter"]
    pair = plan.get("stage_host")
    opt = getattr(current, "opt", None)
    native = getattr(opt, "avatar_id", None)
    # programme_voice records the setting at build, not what is audible.
    # Explicit refaudio and per-line HOST_TTS_VOICE can independently override it.
    voice = getattr(opt, "REF_FILE", None)
    fixed = os.getenv("HOST_TTS_VOICE", "").strip()
    loaded = getattr(sys.modules.get("host.brain"), "TTS_VOICE", fixed)
    if (not isinstance(voice, str) or not voice or clean_voice(voice) != voice
            or voice != getattr(opt, "programme_voice", None)
            or fixed and fixed != voice or loaded and loaded != voice):
        raise Refused("host_changed")
    if (voice.casefold().startswith("zh_spark_")
            or voice.casefold() in {"zh_f5_basic", "yanwh", "lele"}) \
            and owner_authorization(voice) is None:
        raise Refused("voice_restricted")
    base = str(getattr(app.get("opt"), "TTS_SERVER", "") or os.getenv("TTS_SERVER", "")).rstrip("/")
    if not base or str(getattr(opt, "TTS_SERVER", base) or base).rstrip("/") != base:
        raise Refused(programme_routes.VOICE_SERVICE_UNAVAILABLE)
    if ("stage_presenter" in plan and plan["stage_presenter"] != presenter
            or "stage_host" in plan and (not isinstance(pair, dict)
            or set(pair) != {"avatar_id", "voice"} or pair["voice"] != voice
            or not pair["avatar_id"] or "stage_presenter" not in plan
            or pair["avatar_id"] != (native if presenter == "native" else presenter))):
        raise Refused("host_changed")
    return (snap["revision"], sid, id(current), id(bridge.stage_ws), bridge.media_key,
            bridge.stage_owner, state.avatar_intent_revision, state._cue_epoch,
            snap["lease"]["control_run"], presenter, native, mode, base, voice)


def proof_compatible(ticket_proof, current_proof) -> bool:
    """An otherwise identical stage may upgrade lowband -> webrtc mid-ticket.

    Downgrade, identity/revision/lease/session changes and any non-forward mode
    change remain refused, so a stale ticket can never open a different stage.
    """
    if current_proof == ticket_proof:
        return True
    if not isinstance(ticket_proof, tuple) or not isinstance(current_proof, tuple):
        return False
    if len(ticket_proof) != len(current_proof) or len(ticket_proof) < 3:
        return False
    mode_index = len(ticket_proof) - 3
    return (ticket_proof[mode_index] == "lowband" and current_proof[mode_index] == "webrtc"
            and ticket_proof[:mode_index] == current_proof[:mode_index]
            and ticket_proof[mode_index + 1:] == current_proof[mode_index + 1:])


def register(brain, registry, expected, actor, serialized, revision, verify):
    """No event-loop interleaving between final guard and publication.

    All preparation, schema setup and media checks are off-loop. Take a
    non-waiting SQLite write lock and INSERT (never upsert a previous run).
    Registry failure rolls both rows back. A partial file commit is marked
    failed, never treated as a successful meeting or replayed.
    """
    store = brain.minutes_engine.store
    key = store.meeting_key
    record = None
    with closing(sqlite3.connect(str(store.db_path), timeout=0, isolation_level=None)) as con:
        con.execute("BEGIN IMMEDIATE")
        try:
            verify()
            stamp = meeting_now_iso()
            con.execute("""INSERT INTO meetings(meeting_key,meeting_id,title,status,started_at,
                agenda_json,session_dir,created_at,updated_at) VALUES(?,?,?,'live',?,?,?,?,?)""",
                (key, brain.meeting_id, brain.agenda[0]["title"], stamp,
                 db.compact(brain.agenda), str(store.session_dir), stamp, stamp))
            con.execute("""INSERT INTO meeting_director(meeting_key,version,rundown_id,plan_json,
                program_revision,program_json) VALUES(?,1,?,?,?,?)""",
                (key, expected["rundown_id"], serialized, revision, db.compact({"scene": "avatar_live"})))
            record = registry.create(instance_id=brain.meeting_id, program_session_id=brain.sessionid,
                                     agenda=brain.agenda, event=brain.event, host=actor)
            verify()
            con.commit()
        except BaseException:
            con.rollback()
            if record:
                registry.close(brain.meeting_id, state="failed")
            raise
    return record


def setup(app):
    from server import show_routes as show
    tickets, receipts, running = {}, {}, set()
    state = show.get_show_state(app)
    if getattr(state, "stage_mode_provider", None) is None:
        state.stage_mode_provider = lambda snapshot: stage_mode(app, snapshot)

    def reply(**data):
        return show._no_store({"code": 0, "data": data})

    def denied(reason, status=409):
        return show._no_store({"code": reason, "message": "开场条件已变化，请先核对。"}, status)

    def dependencies():
        rtc = app.get("rtc_manager")
        if (not callable(getattr(rtc, "current_program_session", None))
                or meetings.LIFECYCLE_LOCK not in app or not app.get(meetings.REGISTRY_KEY)
                or os.getenv("HOST_MINUTES_RESUME_DIR")
                or os.getenv("HOST_MINUTES_DISABLED", "").strip().lower() in ("1", "true", "yes", "on")):
            raise Refused("unsupported")
        return app[meetings.LIFECYCLE_LOCK], app[meetings.REGISTRY_KEY], app[REHEARSAL_READER][0]

    async def inspect_plan(expected, owner, receiver):
        lock, registry, store = dependencies()
        if lock.locked() or store._lock.locked():
            raise Refused("busy")
        record = await store.load(expected["rundown_id"], "")
        state = show.get_show_state(app)
        # mode 取自状态机快照（同一份 webrtc|lowband|none 判据）：只有 WebRTC
        # 要求首项是已批准的正式开场；低带宽的 ready 只看帧源（见 observe）。
        plan, agenda, _, approved = read_plan(
            record, expected, fixed_opening=state.snapshot()["stage"]["mode"] == "webrtc")
        if await asyncio.to_thread(registry.active) is not None:
            raise Refused("meeting_changed")
        proof = observe(app, owner, expected, plan, agenda[0]["id"], receiver=receiver)
        if proof[-3] == "webrtc" and not approved:
            first_raw = next(c for c in plan["cues"] if c["minutes"] > 0)
            raise Refused("first_cue", _first_cue_detail(first_raw))
        prior = state._host_meeting_stamp()
        source = await check_voice(proof, agenda)
        second = observe(app, owner, expected, plan, agenda[0]["id"], receiver=receiver)
        if state._host_meeting_stamp() != prior or not proof_compatible(proof, second):
            raise Refused("stage_unready")
        if second[-3] == "webrtc" and not approved:
            first_raw = next(c for c in plan["cues"] if c["minutes"] > 0)
            raise Refused("first_cue", _first_cue_detail(first_raw))
        if len(tickets) >= 128:
            raise Refused("busy")
        token, attempt = secrets.token_urlsafe(32), uuid.uuid4().hex
        tickets[token] = (time.monotonic() + TOKEN_TTL, expected, owner, proof,
                          prior, source, attempt, receiver)
        data = dict(supported=True, ready=True, capture=["none"],
                    reason="lowband_stage_ok" if proof[-3] == "lowband" else "",
                    start_token=token, expected_revision=proof[0], attempt_id=attempt)
        if proof[-3] != "webrtc":
            # 仅信息字段，不参与 ready：/api/show/audio 那一路 PCM 是否在推。
            data["audio_source"] = audio_source(app)
        if receiver:
            data['opening_receiver'] = receiver
        return reply(**data)

    async def start(ticket, receipt):
        deadline, expected, owner, proof, prior, source, _, receiver = ticket
        try:
            lock, registry, store = dependencies()
            if lock.locked() or store._lock.locked():
                raise Refused("busy")
            async with lock, store._lock:
                record = await asyncio.to_thread(store._load_sync, expected["rundown_id"])
                plan, agenda, serialized, _ = read_plan(
                    record, expected, fixed_opening=proof[-3] == "webrtc")
                state = show.get_show_state(app)

                def verify():
                    if time.monotonic() >= deadline or state._host_meeting_stamp() != prior:
                        raise Refused("meeting_changed")
                    current = observe(app, owner, expected, plan, agenda[0]["id"], receiver=receiver)
                    if not proof_compatible(proof, current):
                        raise Refused("stage_unready")
                    # A lowband ticket upgraded to WebRTC must satisfy the
                    # WebRTC fixed-opening contract; the upgrade never relaxes it.
                    if current[-3] == "webrtc":
                        read_plan(record, expected, fixed_opening=True)

                verify()
                from host.runner import runner
                if runner._meeting_live() or await asyncio.to_thread(registry.active) is not None:
                    raise Refused("meeting_changed")
                event = {"rundown_id": expected["rundown_id"], "plan_sha256": expected["plan_sha256"]}
                instance = uuid.uuid4().hex
                try:
                    brain = await asyncio.to_thread(runner.prepare_playback, proof[1], agenda, instance, event)
                except ValueError as exc:
                    raise Refused("stage_unready") from exc
                try:
                    verify()
                    if await check_voice(proof, agenda) != source:
                        raise Refused("voice_unverified")
                    by_id = {str(item.get("id")): item for item in brain.agenda if item.get("id")}
                    for resolved in agenda:
                        target = by_id.get(str(resolved.get("id")))
                        if target is not None:
                            target["voice"] = str(resolved.get("voice") or "")
                    brain.base_voice = str(proof[-1] or "")
                    first_voice = str(agenda[0].get("voice") or proof[-1] or "").strip()
                    if first_voice:
                        state.set_host_voice(first_voice, cue_voice.voice_theme(first_voice))
                    if await asyncio.to_thread(registry.active) is not None:
                        raise Refused("meeting_changed")
                    # Also catch a previously cancelled save's worker completing
                    # after we took the plan lock. Never substitute the newer plan.
                    latest = await asyncio.to_thread(store._load_sync, expected["rundown_id"])
                    if latest != record:
                        raise Refused("plan_changed")
                    live_record = None

                    def register_run():
                        nonlocal live_record
                        live_record = register(brain, registry, expected, owner[1], serialized, proof[0], verify)

                    def opening_guard():
                        try:
                            return (runner.brain is brain and brain.sessionid == proof[1]
                                    and brain.state == "discussing" and brain.current == 0
                                    and brain._cue_epoch == 0 and not brain._standby and not brain._muted
                                    and proof_compatible(proof, observe(app, owner, expected, plan, agenda[0]["id"], dispatch=True, receiver=receiver)))
                        except Exception:
                            return False

                    try:
                        if not runner.install_playback(brain, register_run, opening_guard):
                            raise Refused("busy")
                    except Exception:
                        if live_record is not None:
                            # Startup failed after publication. Record only this new
                            # instance as failed, never issue a closing announcement.
                            saved = brain.minutes_engine.store
                            try:
                                await asyncio.to_thread(registry.close, instance, state="failed")
                            finally:
                                await asyncio.to_thread(close_meeting, saved.meeting_key, db_path=saved.db_path)
                        raise
                finally:
                    if runner.brain is not brain:
                        brain.release_speech_worker()
                receipt.update(state="started", started=True, stage_confirmed=True,
                               instance_id=instance, mode=proof[-3],
                               meeting_key=brain.minutes_engine.store.meeting_key)
                await meetings._publish_meeting(app, live_record, running=True, state="discussing")
                return reply(**receipt)
        except Refused as exc:
            receipt.update(state="declined", reason=str(exc))
            return denied(str(exc))
        except Exception:
            if receipt["state"] == "pending":
                receipt.update(state="unknown")
            logger.exception("[SHOW] cannot establish the result of a guarded opening")
            return denied("unknown", 503)

    async def handler(req):
        if not show._authorized(req):
            return show._unauthorized()
        now = time.monotonic()
        # Expiration before POST is a certain refusal. Differentiate this
        # from a consumed POST whose receipt may have been lost in transit.
        for key in [key for key, ticket in tickets.items() if ticket[0] <= now]:
            _, target, _, _, _, _, attempt, _ = tickets.pop(key)
            receipts[attempt] = dict(target, state="declined", reason="expired")
        while len(receipts) > 256:
            receipts.pop(next(iter(receipts)))
        try:
            if req.method == "GET":
                if set(req.query) != IDENTITY or len(req.query) != len(IDENTITY):
                    raise ValueError
                expected = identity({**req.query, "plan_version": int(req.query["plan_version"])})
                if "X-Show-Attempt" in req.headers:
                    receipt = receipts.get(req.headers["X-Show-Attempt"])
                    if not receipt or any(receipt[k] != v for k, v in expected.items()):
                        return reply(state="unknown")
                    if receipt["state"] == "started":
                        ctx = meeting_session.live_context()
                        if (not ctx or ctx[2] != receipt["meeting_key"]
                                or ctx[0].meeting_id != receipt["instance_id"]):
                            return reply(state="changed")
                    return reply(**receipt)
                owner = req.headers.get("X-Show-Lease"), unquote(req.headers.get("X-Show-Actor", ""))
                if not owner[0] or not valid_actor(owner[1]):
                    raise Refused("lease_changed")
                receiver = req.headers.get("X-Show-Opening-Receiver")
                if receiver is not None and not re.fullmatch(r"[0-9a-f]{32}", receiver):
                    raise ValueError
                return await inspect_plan(expected, owner, receiver)

            raw = bytearray()
            async for part in req.content.iter_chunked(2048):
                raw.extend(part)
                if len(raw) > 4096:
                    return denied("too_large", 413)
            p = json.loads(raw)
            if (not isinstance(p, dict) or set(p) != FIELDS or p["capture"] != "none"
                    or not isinstance(p["start_token"], str)
                    or not db.integer(p["expected_revision"], 0, MAX_SAFE)):
                raise ValueError
            expected = identity(p)
            ticket = tickets.pop(p["start_token"], None)
            if ticket is None:
                return denied("unknown")
            _, target, owner, proof, _, _, attempt, _ = ticket
            receipt = receipts[attempt] = dict(target, state="pending")
            if (target != expected or (p["lease_id"], p["actor"]) != owner
                    or p["expected_revision"] != proof[0]):
                receipt.update(state="declined", reason="changed")
                return denied("changed", 422)
            # Client timeout/disconnect must not release lifecycle ownership
            # while a worker is still preparing the brain. Never replay POST.
            task = asyncio.create_task(start(ticket, receipt))
            running.add(task)
            task.add_done_callback(running.discard)
            return await asyncio.shield(task)
        except Refused as exc:
            extra = {"detail": exc.detail} if exc.detail else {}
            return reply(supported=str(exc) != "unsupported", ready=False, reason=str(exc), **extra)
        except (ValueError, RecursionError, PlanCorrupt):
            return denied("invalid", 400)

    app.router.add_get("/api/show/rundown/start", handler, allow_head=False)
    app.router.add_post("/api/show/rundown/start", handler)
