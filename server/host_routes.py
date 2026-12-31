"""HTTP control API for the meeting host runner."""
import asyncio
import errno
import json
import os
import re
import tempfile
import time
import unicodedata
import uuid
from datetime import datetime, timezone
from functools import wraps
from pathlib import Path
from urllib.parse import quote

import aiohttp
from aiohttp import web

from host.runner import devices, runner, MINUTES_DIR, LIVE_STATES
from host.tts_probe import probe_tts
from host.last_chat import read_last_chat
from host import translate as caption_translate
from host.minutes.store import (
    REASON_MAX, close_meeting_row_by_ref, connect, count_minutes_docs,
    find_minutes_docs, latest_minutes_doc, list_minutes_docs, lookup_markdown,
    meeting_db_path,
)
from host.minutes.timebase import (
    CST, normalize_window, seconds_between, sql_stamp_epoch, utc_epoch,
)
from host.minutes.meeting_titles import agenda_titles, read_title, read_titles
from server import deck_routes, share_registry, share_token
from server import meeting_reconcile, wav_rehearsal_routes
from server.minutes_actions_routes import setup_minutes_actions_routes
from server.meeting_routes import LIFECYCLE_LOCK as _lifecycle_lock
from server.meeting_routes import _error as _meeting_error
from server.meeting_routes import _error_summary as _short_error
from server.session_manager import session_manager
from server.stage_audio import ending as stage_audio_ending
from tts.voice_switch import get_gate as get_voice_switch_gate
from utils.logger import logger
from utils.recording import find_recording
from utils.storage import data_root

TMP_DIR = Path(os.getenv("HOST_TMP_DIR", "meeting_host/tmp"))
ASR_URL = (os.environ.get("HOST_ASR_URL") or "http://127.0.0.1:18800").rstrip("/")
MAX_TRANSCRIBE_BYTES = 10 * 1024 * 1024
VOICE_AB_DIR = Path(os.getenv("VOICE_AB_DIR") or data_root() / "voice_ab")
_AVATAR_RE = re.compile(r"[A-Za-z0-9._-]{1,64}")


def _meeting_registry(app: web.Application):
    return app.get("meeting_registry")


async def _meeting_started(app: web.Application, status, params) -> None:
    """Legacy /api/host/start also gets a first-class meeting instance.

    New clients use /api/meeting/start (server-owned programme session); old
    host pages still bring their own sessionid. The first run can adopt it;
    reopening on a retained stage must not revive the previous meeting.
    """
    registry = _meeting_registry(app)
    if registry is None or not isinstance(status, dict):
        return
    sessionid = str(status.get("sessionid") or "").strip()
    if not sessionid:
        return
    instance_id = str(status.get("meeting_id") or sessionid).strip()
    record = registry.get(instance_id)
    if record is None:
        try:
            record = registry.create(
                event_id=(params or {}).get("meeting_id"),
                instance_id=instance_id,
                program_session_id=sessionid,
                agenda=(params or {}).get("agenda"),
            )
        except ValueError:
            record = registry.get(instance_id)
    if record is None or record.get("state") in ("closed", "failed"):
        return
    if record.get("program_session_id") != sessionid:
        record = registry.attach_session(instance_id, sessionid)
    status["instance_id"] = instance_id
    try:
        from server.meeting_routes import _publish_meeting  # noqa: PLC0415
        await _publish_meeting(app, record, running=True, state="discussing")
    except Exception:  # noqa: BLE001
        logger.warning("[HOST] publish meeting instance failed", exc_info=True)


async def _meeting_closed(app: web.Application, sessionid=None,
                          *, publish_state: bool = True,
                          close_media: bool = False) -> None:
    registry = _meeting_registry(app)
    sid = str(sessionid or "").strip()
    record = None
    if registry is not None:
        record = registry.get(sid) if sid else registry.active()
        if record is not None:
            try:
                record = registry.close(record["instance_id"])
            except ValueError:
                record = registry.get(record.get("instance_id") or "")
    rtc = app.get("rtc_manager")
    if close_media and rtc is not None and hasattr(rtc, "close_program_session"):
        target = (record or {}).get("program_session_id") or sid
        if target:
            try:
                await rtc.close_program_session(target)
            except Exception:  # noqa: BLE001
                logger.warning("[HOST] close_program_session failed: %s", target, exc_info=True)
    if record is not None:
        try:
            from server import metrics_store  # noqa: PLC0415
            brain_now = getattr(runner, "brain", None)
            if (brain_now is not None
                    and getattr(brain_now, "meeting_id", None) != record.get("instance_id")):
                brain_now = None
            await asyncio.to_thread(metrics_store.finalize_from_record, record,
                                    brain=brain_now, reason="host_closed")
        except Exception:  # noqa: BLE001
            logger.debug("[HOST] finalize closed meeting metrics failed", exc_info=True)
    if record is not None and publish_state:
        try:
            from server.meeting_routes import _publish_meeting  # noqa: PLC0415
            await _publish_meeting(app, record, running=False, state="closed")
        except Exception:  # noqa: BLE001
            logger.warning("[HOST] publish closed meeting failed", exc_info=True)


async def _finalize_legacy_failed_start(instance_id, was_live, error):
    """#600: an old-page start that failed must not leave a live meetings row."""
    if was_live or not instance_id:
        return
    try:
        await asyncio.to_thread(
            close_meeting_row_by_ref, instance_id,
            ended_reason=("start_failed: " + _short_error(error))[:REASON_MAX])
    except Exception as exc:  # noqa: BLE001 — closing the row must not hide the start error
        logger.warning("[HOST] close failed-start row failed: %s", exc)


def _serialize_lifecycle(handler):
    @wraps(handler)
    async def serialized(request):
        async with request.app[_lifecycle_lock]:
            return await handler(request)
    return serialized


async def _json_object(request):
    params = await request.json()
    if not isinstance(params, dict):
        raise ValueError("expected a JSON object")
    return params


async def _cleanup_old_session(request, sessionid):
    """会议已迁移到新 WebRTC 会话后，关掉旧连接、回收旧数字人会话。"""
    if not sessionid:
        return
    rtc = request.app.get("rtc_manager")
    if rtc is not None:
        await rtc.close_session(sessionid)
    else:
        session_manager.remove_session(sessionid)


@_serialize_lifecycle
async def start(request):
    try:
        params = await _json_object(request)
    except web.HTTPRequestEntityTooLarge:
        raise
    except Exception:
        return web.json_response({"code": "invalid", "message": "invalid JSON"}, status=400)
    event = params.get("event")
    if event is not None and not isinstance(event, dict):
        return web.json_response({"code": "invalid", "message": "event must be an object"}, status=400)
    try:
        start_at = int(params.get("start_at") or 0)
    except (TypeError, ValueError):
        return web.json_response({"code": "invalid", "message": "start_at must be an integer"}, status=400)
    brain = runner.brain
    old = brain.sessionid if brain else None
    was_live = bool(brain and brain.state in LIVE_STATES)
    # 开会前先真合成一小段：端口通不等于能出声（2026-12-13 事故里 8002 进程在、
    # 引擎已死，直到第一句才发现没声）。HOST_TTS_PRECHECK=0 可跳过（离线测试用）。
    if os.getenv("HOST_TTS_PRECHECK", "1") != "0":
        opt = request.app.get("opt")
        base = (getattr(opt, "TTS_SERVER", "") or os.environ.get("TTS_SERVER", "")).rstrip("/")
        try:
            from server import programme_state
            voice = str(programme_state.programme_voice() or "").strip()
        except Exception:
            voice = ""
        voice = voice or str(getattr(opt, "REF_FILE", "") or "")
        if base:
            probe = await asyncio.to_thread(probe_tts, base, voice)
            err = str(probe.get("error") or "")
            if not probe.get("ok") and probe.get("soft"):
                # 连不上/超时/代理层 5xx 都是“不确定”：记 warning 放行。
                # 演示当天被探针挡在“开不了会”比带病开始更糟；确定毒化才拦。
                logger.warning("[HOST] TTS 探针不确定（未拦截，请确认配置）: %s", err)
            elif not probe.get("ok"):
                logger.warning("[HOST] TTS 探针失败，拒绝开始听会: %s", err)
                return web.json_response(
                    {"code": "tts_unavailable", "message": err or "TTS 不可用",
                     "data": probe},
                    status=503, headers={"Cache-Control": "no-store"},
                )
    # 旧页面仍自带 sessionid；把它登记为会议实例，并让 brain 的 meeting_id
    # 直接使用实例 id（KB/纪要/状态快照因此按场隔离）。事件包业务 id
    # (params.meeting_id) 只作为 event_id 留档，开场时把它的 KB 复制到实例。
    registry = _meeting_registry(request.app)
    instance_id = str(params.get("sessionid") or "").strip() if registry is not None else ""
    if instance_id and not was_live:
        previous = registry.get(instance_id)
        if previous and previous["state"] in ("closed", "failed"):
            instance_id = uuid.uuid4().hex
    event_id = str(params.get("meeting_id") or "").strip()
    brain_meeting_id = instance_id or params.get("meeting_id")
    if instance_id and not was_live and event_id and event_id != instance_id:
        try:
            from host.kb.pack_db import clone_pack  # noqa: PLC0415
            clone_pack(event_id, instance_id)
        except Exception:  # noqa: BLE001
            logger.warning("[HOST] clone event KB pack failed: %s -> %s",
                           event_id, instance_id, exc_info=True)
    try:
        status = await asyncio.to_thread(
            runner.start,
            params.get("sessionid"),
            params.get("agenda"),
            params.get("mode") or "loopback",
            params.get("wav_path"),
            params.get("device"),
            brain_meeting_id,
            capture=params.get("capture") or "server",
            event=event,
            start_at=start_at,
        )
    except ValueError as exc:
        await _finalize_legacy_failed_start(instance_id, was_live, exc)
        logger.warning("[HOST] start rejected error=%s", _short_error(exc))
        return _meeting_error("invalid", _short_error(exc), 400)
    except (TimeoutError, asyncio.TimeoutError) as exc:
        await _finalize_legacy_failed_start(instance_id, was_live, exc)
        logger.warning("[HOST] start timed out error=%s", _short_error(exc))
        return _meeting_error("unavailable", "meeting start timed out", 504,
                              detail=_short_error(exc))
    except Exception as exc:
        detail = getattr(exc, "detail", None)
        await _finalize_legacy_failed_start(instance_id, was_live, detail or exc)
        if getattr(exc, "code", None) == "asr_unavailable":
            logger.warning("[HOST] start failed error=%s", detail or _short_error(exc))
            return _meeting_error("asr_unavailable", str(exc), 502,
                                  detail=detail or _short_error(exc))
        logger.warning("[HOST] start failed error=%s", _short_error(exc))
        return _meeting_error("internal", _short_error(exc), 500)
    await _meeting_started(request.app, status, params)
    if was_live and old and status.get("sessionid") and status["sessionid"] != old:
        await _cleanup_old_session(request, old)
    rtc = request.app.get("rtc_manager")
    if rtc is not None:
        try:
            rtc.notice_meeting_change(status.get("sessionid"), live=True)
        except Exception:
            logger.warning("[HOST] rtc meeting-state notify failed:", exc_info=True)
    return web.json_response({"code": 0, "data": status})


@_serialize_lifecycle
async def rebind(request):
    """页面刷新/重连后：把进行中的会议绑到新的 WebRTC 会话，保留全部会议状态。"""
    try:
        params = await _json_object(request)
    except web.HTTPRequestEntityTooLarge:
        raise
    except Exception:
        return web.json_response({"code": "invalid", "message": "invalid JSON"}, status=400)
    sessionid = str(params.get("sessionid") or "").strip()
    old = runner.brain.sessionid if runner.brain else None
    try:
        status = await asyncio.to_thread(runner.rebind, sessionid)
    except ValueError as e:
        return web.json_response({"code": "invalid", "message": str(e)}, status=400)
    except Exception as e:
        logger.exception("[HOST] rebind failed:")
        return web.json_response({"code": "internal", "message": str(e)}, status=500)
    registry = _meeting_registry(request.app)
    new_sid = str(status.get("sessionid") or "").strip() if isinstance(status, dict) else ""
    if registry is not None and old and new_sid and new_sid != old:
        try:
            # The old programme can also belong to a historical, closed run.
            iid = status.get("meeting_id") or getattr(runner.brain, "meeting_id", None)
            record = registry.get(iid) if iid else registry.find_by_program_session(old)
            if (record and record.get("state") in ("live", "closing")
                    and record.get("program_session_id") == old):
                registry.attach_session(record["instance_id"], new_sid)
        except ValueError:
            logger.warning("[HOST] meeting instance rebind failed", exc_info=True)
    if old and status.get("sessionid") and status["sessionid"] != old:
        await _cleanup_old_session(request, old)
    return web.json_response({"code": 0, "data": status})


def _closing_instance(app, brain):
    """A programme session can be shared by consecutive, distinct meetings."""
    sid = getattr(brain, "sessionid", None)
    iid = getattr(brain, "meeting_id", None)
    registry = _meeting_registry(app)
    if registry is not None and iid:
        record = registry.get(iid)
        return iid if record and record.get("program_session_id") == sid else None
    return sid


async def _finish_host(request, *, require_live):
    # Capture before queueing: close(A), start(B), close(A) must never stop B,
    # even if both meetings use the same stage programme.
    brain = runner.brain
    sid = getattr(brain, "sessionid", None)
    iid = getattr(brain, "meeting_id", None)
    was_live = bool(brain and brain.state in LIVE_STATES)

    def still_owner():
        return (runner.brain is brain and getattr(brain, "sessionid", None) == sid
                and getattr(brain, "meeting_id", None) == iid)

    def conflict():
        return web.json_response({"code": "conflict", "message": "会议已变化或尚未结束，请刷新确认"},
                                 status=409, headers={"Cache-Control": "no-store"})

    if request.can_read_body and request.content_type == "application/json":
        try:
            params = await _json_object(request)
        except web.HTTPRequestEntityTooLarge:
            raise
        except Exception:
            return web.json_response({"code": "invalid", "message": "invalid JSON"}, status=400)
        # Standalone host pages without a registry only know the media sid.
        expected = (iid or sid) if _meeting_registry(request.app) is not None else sid
        if params.get("sessionid", sid) != sid or params.get("instance_id", expected) != expected:
            return conflict()

    async def finish():
        target = _closing_instance(request.app, brain)
        status = await asyncio.to_thread(runner.stop)
        reported = status.get("sessionid") if isinstance(status, dict) else None
        if not still_owner():
            # A replacement outside the HTTP lifecycle must retain the display
            # and media. Retire only the *old* instance, never registry.active().
            if (target and getattr(brain, "state", None) == "closed"
                    and target != _closing_instance(request.app, runner.brain)):
                await _meeting_closed(request.app, target, publish_state=False)
            return conflict()
        stopped_id = status.get("meeting_id") if isinstance(status, dict) else None
        if ((sid and reported and reported != sid) or (iid and stopped_id and stopped_id != iid)
                or (isinstance(status, dict) and status.get("running") is True)
                or (brain and brain.state != "closed")):
            return conflict()
        if target:
            await _meeting_closed(request.app, target)
        rtc = request.app.get("rtc_manager")
        if not require_live and rtc is not None and sid:
            try:
                rtc.notice_meeting_change(sid, live=False)
            except Exception:
                logger.warning("[HOST] rtc meeting-state notify failed:", exc_info=True)
        return web.json_response({"code": 0, "data": status}, headers={"Cache-Control": "no-store"})

    async with request.app[_lifecycle_lock]:
        if not still_owner() or (was_live and brain.state == "closed"):
            return conflict()
        if require_live and (not brain or brain.state not in LIVE_STATES):
            # #261：host 已停但登记记录还挂着 live/closing 时，close 是唯一的
            # API 自救入口——把记录补收盘并返回成功，而不是 400 把它留在 live。
            registry = _meeting_registry(request.app)
            reconciled = None
            if registry is not None:
                reconciled = await asyncio.to_thread(
                    meeting_reconcile.reconcile, registry, brain=brain)
            if reconciled is not None:
                return web.json_response(
                    {"code": 0, "data": {
                        "reconciled": True,
                        "instance_id": reconciled.get("instance_id"),
                        "reason": reconciled.get("reconciled_reason"),
                    }},
                    headers={"Cache-Control": "no-store"})
            return web.json_response({"code": "invalid", "message": "host is not running"}, status=400)
        # Canceling the HTTP waiter cannot cancel a running stop thread. Keep
        # ownership through its final registry/display write, then release.
        task = asyncio.create_task(finish())
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            await task
            raise
        except Exception as e:
            logger.exception("[HOST] stop failed:")
            message = "会议结束失败，请确认后重试" if require_live else str(e)
            return web.json_response({"code": "internal", "message": message}, status=500)


async def stop(request):
    return await _finish_host(request, require_live=False)


async def status(request):
    data = await asyncio.to_thread(runner.status)
    # #924：渲染服务探活先于首句播报；把探活结果并入现有 render_error/
    # render_audio_only，页面无需等第一次 /render 失败才知道人物画面降级。
    try:
        from server.render_health import current_render_health
        probe = current_render_health(request.app, include_avatar=False)
    except Exception:  # noqa: BLE001 - 诊断字段失败不能打断状态接口
        probe = {}
    if probe.get("degraded") and not data.get("render_error"):
        data["render_error"] = probe.get("error")
    data["render_degraded"] = bool(
        data.get("render_audio_only") or data.get("render_error") or probe.get("degraded"))
    data["render_probe_healthy"] = probe.get("probe_healthy")
    # 换音色请求随状态一起下发：页面 1s 轮询即可弹出确认条，无需另开 SSE。
    data["tts_voice_switch"] = get_voice_switch_gate().snapshot()
    # #378：管理面可见性——公网入口没配时整条客户分享链路不可用，页面不必猜。
    data["share_base_configured"] = share_token.public_base_url() is not None
    # #328 双语字幕：熔断/限额/缓存状态必须在控制面可见，不能只写日志。
    try:
        data["translation_circuit"] = caption_translate.get_engine().circuit_status()
    except Exception:
        logger.exception("[HOST] translation status unavailable")
    return web.json_response(
        {"code": 0, "data": data},
        headers={"Cache-Control": "no-store"},
    )


async def tts_voice_switch(request):
    """Page-side decision for a pending voice switch (approve / decline)."""
    try:
        params = await _json_object(request)
    except web.HTTPRequestEntityTooLarge:
        raise
    except Exception:
        return web.json_response({"code": "invalid", "message": "invalid JSON"}, status=400)
    approve = params.get("approve")
    if not isinstance(approve, bool):
        return web.json_response(
            {"code": "invalid", "message": "approve must be true or false"}, status=400,
        )
    gate = get_voice_switch_gate()
    if not gate.resolve(approve):
        return web.json_response(
            {"code": "stale", "message": "没有待确认的换音色请求",
             "data": gate.snapshot()}, status=409,
        )
    logger.warning("[HOST] operator %s the voice switch",
                   "approved" if approve else "declined")
    return web.json_response({"code": 0, "data": gate.snapshot()})


def _reset_tts_failover(brain):
    """#923：操作员显式重试本句时清掉 TTS 冷却，立刻重新尝试主链。"""
    try:
        from tts.voice_switch import get_gate as _get_voice_gate
        _get_voice_gate().abort_pending()
    except Exception:  # noqa: BLE001 - best-effort cancellation
        logger.debug("[HOST] abort pending voice switch failed", exc_info=True)
    try:
        from server.session_manager import session_manager
        avatar = session_manager.get_session(getattr(brain, "sessionid", None))
        tts = getattr(avatar, "tts", None)
        reset = getattr(tts, "reset_failover", None)
        if callable(reset):
            reset()
            return True
        fb = getattr(tts, "fallback", None)
        fb_reset = getattr(fb, "reset_failover", None)
        if callable(fb_reset):
            fb_reset()
            return True
    except Exception:  # noqa: BLE001 - reset is best-effort; speak still runs
        logger.exception("[HOST] reset TTS failover failed")
    return False


async def speak(request):
    try:
        params = await _json_object(request)
    except web.HTTPRequestEntityTooLarge:
        raise
    except Exception:
        return web.json_response({"code": "invalid", "message": "invalid JSON"}, status=400)
    brain = runner.brain
    if not brain or brain.state not in LIVE_STATES:
        return web.json_response({"code": "invalid", "message": "host is not running"}, status=400)
    text = params.get("text")
    if not isinstance(text, str) or not text.strip():
        return web.json_response({"code": "invalid", "message": "text is required"}, status=400)
    if params.get("retry") is True:
        _reset_tts_failover(brain)
    await asyncio.to_thread(brain.speak, text.strip(), params.get("kind") or "manual",
                            bool(params.get("interrupt")))
    return web.json_response({"code": 0})


async def interrupt(request):
    if not runner.brain:
        return web.json_response({"code": "invalid", "message": "host is not running"}, status=400)
    await asyncio.to_thread(runner.brain.interrupt)
    return web.json_response({"code": 0})


async def advance(request):
    """操作员推进到下一项议程（等同说“下一项”，但不需要收音）。"""
    brain = runner.brain
    if not brain or brain.state not in LIVE_STATES:
        return web.json_response({"code": "invalid", "message": "host is not running"}, status=400)
    await asyncio.to_thread(brain.advance, "operator")
    return web.json_response({"code": 0, "data": await asyncio.to_thread(runner.status)},
                             headers={"Cache-Control": "no-store"})


async def close_meeting(request):
    """操作员结束会议并出纪要（等同说“散会”）。"""
    return await _finish_host(request, require_live=True)


@_serialize_lifecycle
async def end_with_stage(request):
    """Only an explicit, current director command may end both host and media."""
    from server import show_routes as show
    from server.show_state import ShowCommandError

    if not show._authorized(request):
        return show._unauthorized()
    try:
        params = await _json_object(request)
    except web.HTTPRequestEntityTooLarge:
        raise
    except Exception:
        return show._no_store({"code": "invalid", "message": "invalid JSON"}, 400)
    state, stage = request.app.get(show.SHOW_STATE), request.app.get(show.SHOW_STAGE)
    if state is None or stage is None:
        return show._no_store({"code": "unavailable", "message": "播控未就绪"}, 503)

    lease = state.active_lease()
    if not lease or lease["id"] != params.get("lease_id"):
        return show._no_store({"code": "lease_required", "message": "请先接管播控"}, 403)
    revision = params.get("expected_revision")
    if type(revision) is not int or "expected_started_at" not in params:
        return show._no_store({"code": "invalid", "message": "缺少节目版本或会议标记"}, 400)
    expected = params["expected_started_at"]
    if expected is not None and type(expected) not in (int, float):
        return show._no_store({"code": "invalid", "message": "会议标记无效"}, 400)
    brain = runner.brain
    live = bool(brain and brain.state in LIVE_STATES)
    if (state.snapshot()["revision"] != revision or runner.started_at != expected
            or (live and expected is None)):
        return show._no_store({"code": "conflict", "message": "节目或会议已变化，请重新确认"}, 409)
    with stage_audio_ending(request.app):
        intent_revision = state.avatar_intent_revision

        # Keep the picture through the host's closing line and minute finalisation.
        # The host lifecycle lock also fences start/rebind/normal stop and WAV start.
        if live:
            result = await asyncio.to_thread(runner.stop)
            if runner.brain is not brain or brain.state != "closed":
                return show._no_store({"code": "conflict", "message": "会议未确认结束，舞台仍保留连接"}, 409)
            rtc = request.app.get("rtc_manager")
            if rtc is not None:
                try:
                    rtc.notice_meeting_change(result.get("sessionid"), live=False)
                except Exception:
                    logger.warning("[HOST] rtc meeting-state notify failed:", exc_info=True)

        # A material reset may legitimately bump the programme revision during a
        # closing line. Only a new avatar intent or a new director supersedes this
        # stop. Do not reuse a client-provided command ID for a privileged effect.
        if state.avatar_intent_revision != intent_revision or runner.brain is not brain:
            return show._no_store({"code": "conflict", "message": "数字人或会议已变化，未断开舞台，请重新确认",
                                   "data": {"host_ended": live}}, 409)
        try:
            stopped = await state.execute({
                "action": "avatar_stop", "command_id": uuid.uuid4().hex, "actor": lease["actor"],
                "lease_id": lease["id"], "expected_revision": state.snapshot()["revision"],
            }, deliver=stage)
        except ShowCommandError as exc:
            message = ("会议已收尾，舞台未断开：" if live else "舞台未断开：") + exc.message
            return show._no_store({"code": exc.code, "message": message, "data": {"host_ended": live}},
                                  exc.status)
        if state.avatar_intent_revision != stopped["revision"]:
            return show._no_store({"code": "conflict", "message": "新的连接操作已取代本次断开，请重新确认",
                                   "data": {"host_ended": live}}, 409)
        # End Meeting completes this operator's run. It is not an ordinary
        # media stop. Never release a successor's lease if handoff raced the ack.
        if live:
            target = _closing_instance(request.app, brain)
            if target:
                await _meeting_closed(request.app, target, close_media=True)
        current_lease = state.active_lease()
        if current_lease and current_lease["id"] == lease["id"] and runner.brain is brain:
            try:
                await state.execute({
                    "action": "lease_release", "command_id": uuid.uuid4().hex,
                    "actor": lease["actor"], "lease_id": lease["id"],
                }, deliver=stage)
            except ShowCommandError as exc:
                if exc.code != "lease_required":
                    raise
        return show._no_store({"code": 0, "data": {"host_ended": live,
                               "stage": {key: stopped[key] for key in ("revision", "ack", "degraded")}}})


async def list_devices(request):
    data = await asyncio.to_thread(devices)
    # 150 等无声卡机器：服务端没设备，前端改用浏览器 enumerateDevices()
    return web.json_response({"code": 0, "data": data,
                              "server_capture": bool(data),
                              "capture": runner.capture})


# 浏览器采集上行：同一时间只允许一个页面推音频
_audio_ws_owner = {"ws": None}


async def audio_ws(request):
    ws = web.WebSocketResponse(heartbeat=30)
    await ws.prepare(request)
    if runner.capture not in ("browser", "app"):
        await ws.send_json({"code": -1, "msg": "当前会议不是浏览器/外挂采集模式"})
        await ws.close()
        return ws
    # 来源校验：外挂采集必须显式带 ?source=app（或 X-Capture-Source: app），
    # 防止 capture=app 时浏览器页误连；浏览器模式保持原来的“无参数即浏览器”
    # 兼容行为，只拒绝明确声明为外挂的来源。
    requested_source = (request.query.get("source")
                        or request.headers.get("X-Capture-Source") or "")
    requested_source = str(requested_source).strip().lower()
    if runner.capture == "app" and requested_source != "app":
        await ws.send_json({"code": -1, "msg": "外挂采集来源校验失败：请使用 source=app"})
        await ws.close()
        return ws
    if runner.capture == "browser" and requested_source not in ("", "browser"):
        await ws.send_json({"code": -1, "msg": "当前会议是浏览器采集模式，不接受该采集来源"})
        await ws.close()
        return ws
    if not runner.brain or runner.brain.state not in LIVE_STATES:
        await ws.send_json({"code": -1, "msg": "会议未开始"})
        await ws.close()
        return ws
    source = runner.source
    if not source or not getattr(source, "requires_connection", False):
        await ws.send_json({"code": -1, "msg": "采集收音源不可用，请重新开始听会"})
        await ws.close()
        return ws
    prev = _audio_ws_owner.get("ws")
    # 先更新所有者，旧连接关闭时才不会误清新连接的状态。
    _audio_ws_owner["ws"] = ws
    if prev is not None and prev is not ws:
        try:
            await prev.close(code=4001, message=b"another capture client took over")
        except Exception:
            pass
    if _audio_ws_owner.get("ws") is ws:
        # 新采集流必须重新收到 PCM，不能沿用旧流的连接标记或半帧。
        runner.disconnect_pcm(source)
    logger.info("[HOST] %s audio capture connected", runner.capture)
    try:
        async for msg in ws:
            if _audio_ws_owner.get("ws") is not ws:
                break
            if msg.type == web.WSMsgType.BINARY:
                pcm = msg.data
                if isinstance(pcm, (bytes, bytearray)):
                    if not await asyncio.to_thread(runner.feed_pcm, bytes(pcm), source):
                        break
            elif msg.type == web.WSMsgType.TEXT:
                if msg.data == "stop":
                    break
    finally:
        if _audio_ws_owner.get("ws") is ws:
            _audio_ws_owner["ws"] = None
            runner.disconnect_pcm(source)
        logger.info("[HOST] %s audio capture disconnected", runner.capture)
    return ws


async def webrtc_stats(request):
    """host.html 每 5 秒上报浏览器侧 WebRTC 链路统计，供后台监控页展示。"""
    try:
        params = await _json_object(request)
    except web.HTTPRequestEntityTooLarge:
        raise
    except Exception:
        return web.json_response({"code": "invalid", "message": "invalid JSON"}, status=400)
    sessionid = str(params.get("sessionid") or "").strip()
    if (len(sessionid) > 64 or not sessionid
            or not all(c.isalnum() or c in "-_" for c in sessionid)):
        return web.json_response({"code": "invalid", "message": "invalid sessionid"}, status=400)
    try:
        from server import webrtc_stats as stats_store
        stats_store.record(sessionid, params)
    except Exception as exc:
        logger.warning("[HOST] webrtc stats record failed: %s", exc)
        return web.json_response({"code": "internal", "message": "stats unavailable"}, status=500)
    return web.json_response({"code": 0})


async def last_chat(request):
    """最近一次编导台 chat 的完整回答（朗读可能已按预算截断）。

    `llm.py` 在流结束后把完整文本写到 `meeting_host/chat/last.json`；编导台
    「抓取最近答疑」在没有结构化 host_log 时回退到这里，实现“超出部分只
    显示不朗读”。
    """
    data = await asyncio.to_thread(read_last_chat)
    return web.json_response({"code": 0, "data": data},
                             headers={"Cache-Control": "no-store"})


async def feed(request):
    if request.query.get("mode") == wav_rehearsal_routes.MODE:
        # Upload/inference has its own lock. Never hold the shared meeting
        # lifecycle lock while waiting for the optional offline worker.
        return await wav_rehearsal_routes.upload(request, meeting_live=lambda: bool(
            runner.brain and runner.brain.state in LIVE_STATES
        ))
    return await _feed_legacy(request)


@_serialize_lifecycle
async def _feed_legacy(request):
    """Upload a WAV and start a WAV-mode host run (requires sessionid)."""
    try:
        form = await request.post()
    except Exception as e:
        return web.json_response({"code": "invalid", "message": str(e)}, status=400)
    file_field = form.get("file")
    sessionid = form.get("sessionid")
    if not file_field or not hasattr(file_field, "file"):
        return web.json_response({"code": "invalid", "message": "file is required"}, status=400)
    if not sessionid:
        return web.json_response({"code": "invalid", "message": "sessionid is required"}, status=400)
    if runner.brain and runner.brain.state in LIVE_STATES:
        return web.json_response({"code": "invalid", "message": "meeting in progress; stop it before a test run"}, status=400)
    TMP_DIR.mkdir(parents=True, exist_ok=True)
    path = TMP_DIR / f"upload_{uuid.uuid4().hex}.wav"
    path.write_bytes(file_field.file.read())
    agenda_raw = form.get("agenda")
    if isinstance(agenda_raw, str) and agenda_raw.strip().startswith("["):
        try:
            agenda_raw = json.loads(agenda_raw)
        except Exception:
            pass
    try:
        status = await asyncio.to_thread(
            runner.start, sessionid, agenda_raw, "wav", str(path), None, form.get("meeting_id"), new_only=True
        )
        return web.json_response({"code": 0, "data": status, "path": str(path)})
    except ValueError as e:
        path.unlink(missing_ok=True)
        return web.json_response({"code": "invalid", "message": str(e)}, status=400)
    except Exception as e:
        path.unlink(missing_ok=True)
        if getattr(e, "code", None) == "asr_unavailable":
            detail = getattr(e, "detail", None) or str(e)
            logger.warning("[HOST] feed start failed error=%s", detail)
            return web.json_response({"code": "asr_unavailable", "message": str(e),
                                      "detail": detail}, status=502)
        logger.exception("[HOST] feed failed:")
        return web.json_response({"code": "internal", "message": str(e)}, status=500)


async def agenda_update(request):
    """会议进行中动态调整议程；不重建会议、不重启播报。"""
    if not runner.brain:
        return web.json_response({"code": "invalid", "message": "host is not running"}, status=400)
    try:
        params = await _json_object(request)
    except web.HTTPRequestEntityTooLarge:
        raise
    except Exception:
        return web.json_response({"code": "invalid", "message": "invalid JSON"}, status=400)
    items = params.get("items") or params.get("agenda")
    if not isinstance(items, list) or not items:
        return web.json_response({"code": "invalid", "message": "items is required"}, status=400)
    try:
        status = await asyncio.to_thread(runner.brain.update_agenda, items)
        return web.json_response({"code": 0, "data": status})
    except ValueError as e:
        return web.json_response({"code": "invalid", "message": str(e)}, status=400)
    except Exception as e:
        logger.exception("[HOST] agenda update failed:")
        return web.json_response({"code": "internal", "message": str(e)}, status=500)


MINUTES_LIST_LIMIT = 30
MINUTES_LIST_MAX_LIMIT = 500     # 单次最多发 500 份；更早的用 q 精确检索
MINUTES_LIST_MAX_QUERY = 200     # 与 /api/history/meetings 的 q 上限一致
_MINUTES_FILENAME_BYTES = 255


def _minutes_stamp(row):
    """纪要排序时间：结束时间 → 生成时间 → 开始时间 → 更新时间。

    与 store._MINUTES_DOC_SOURCE 的 ORDER BY 逐键一致（同一套 UTC epoch 口径），
    保证目录 latest 与 /api/host/minutes 解析到同一份纪要。
    """
    start, end = normalize_window(
        row.get("started_at"), row.get("ended_at"), row.get("created_at"))
    if end:
        return end.timestamp()
    generated = utc_epoch(row.get("generated_at"))
    if generated:
        return generated
    if start:
        return start.timestamp()
    return utc_epoch(row.get("updated_at")) or 0.0


def _minutes_agenda(raw):
    """目录副标题单项最多 80 字；搜索始终匹配完整标题。"""
    return [title[:80] for title in agenda_titles(raw)]


def _minutes_item(row):
    """一条纪要目录项；没有生成纪要（md_name 为空）的会议不返回。"""
    file_name = str(row.get("md_name") or "").strip()
    if not file_name:
        return None
    ts = _minutes_stamp(row)
    when = datetime.fromtimestamp(ts, CST) if ts else None
    start, end = normalize_window(
        row.get("started_at"), row.get("ended_at"), row.get("created_at"))
    span = seconds_between(start, end)
    duration = span if span is not None and span <= 86400 else 0
    return {
        "meeting_id": row.get("meeting_id") or "",
        "meeting_key": row.get("meeting_key") or "",
        "title": row.get("title") or "",
        "status": row.get("status") or "",
        "file": file_name,
        "mtime": ts,
        "time": when.strftime("%m-%d %H:%M") if when else "",
        "date": when.strftime("%Y-%m-%d") if when else "",
        "clock": when.strftime("%H:%M") if when else "",
        "size": int(row.get("size") or 0),
        "duration_s": duration,
        "agenda": _minutes_agenda(row.get("agenda_json")),
        "latest": False,
    }


def _minutes_items(rows, limit=MINUTES_LIST_LIMIT):
    """过滤掉没有纪要的会议、按文件名去重、按时间倒序，并标出最新一份。"""
    items, seen = [], set()
    for row in rows:
        item = _minutes_item(row)
        if not item or item["file"] in seen:
            continue
        seen.add(item["file"])
        items.append(item)
        if len(items) >= int(limit):
            break
    items.sort(key=lambda item: item["mtime"], reverse=True)
    if items:
        items[0]["latest"] = True
    return items


def _minutes_limit_param(raw):
    """``limit``：缺省/空白 → (30, False)；1–500 → (n, True)；其余 ValueError。"""
    text = str(raw).strip() if raw is not None else ""
    if not text:
        return MINUTES_LIST_LIMIT, False
    if not re.fullmatch(r"[0-9]+", text):
        raise ValueError(f"limit 必须是 1–{MINUTES_LIST_MAX_LIMIT} 的整数")
    value = int(text)
    if not 1 <= value <= MINUTES_LIST_MAX_LIMIT:
        raise ValueError(f"limit 必须是 1–{MINUTES_LIST_MAX_LIMIT} 的整数")
    return value, True


def _minutes_query_param(raw):
    """``q``：去首尾空白、ASCII 转小写、最多 200 字符；空/全空白 → None。"""
    text = str(raw or "").strip()[:MINUTES_LIST_MAX_QUERY].lower()
    return text or None


async def minutes_list(request):
    """最近的会议与纪要：数据来自 SQLite，不依赖内存里的 brain。

    ``q`` / ``limit`` 都可选；都不带时响应与旧版逐字节一致（页面现有调用不变）。
    带任一参数时 data 多一个 ``total``（匹配份数），其余字段与旧版相同。
    """
    try:
        limit, limit_given = _minutes_limit_param(request.query.get("limit"))
    except ValueError as exc:
        return _minutes_error(400, str(exc))
    needle = _minutes_query_param(request.query.get("q"))
    try:
        if needle is not None:
            registry = _meeting_registry(request.app)
            rows = await asyncio.to_thread(
                find_minutes_docs, needle, registry_root=getattr(registry, "root", None))
            total = len({str(row.get("md_name") or "") for row in rows})
        else:
            rows = await asyncio.to_thread(
                list_minutes_docs, limit if limit_given else MINUTES_LIST_LIMIT)
            total = (await asyncio.to_thread(count_minutes_docs)
                     if limit_given else None)
        items = _minutes_items(rows, limit)
        # 历史纪要行的 title 是空串：按 meeting_id 批量读注册表合成（只读，不改库）。
        missing = [item["meeting_id"] for item in items
                   if not item["title"] and item["meeting_id"]]
        if needle is None and missing:
            registry = _meeting_registry(request.app)
            root = getattr(registry, "root", None) if registry is not None else None
            titles = await asyncio.to_thread(read_titles, missing, root)
            for item in items:
                if not item["title"]:
                    item["title"] = titles.get(item["meeting_id"]) or ""
        data = {"dir": str(meeting_db_path()), "items": items}
        if needle is not None or limit_given:
            data["total"] = total
        return web.json_response({"code": 0, "data": data},
                                 headers={"Cache-Control": "no-store"})
    except Exception as e:
        logger.exception("[HOST] minutes list failed:")
        return web.json_response(
            {"code": "internal", "message": str(e)}, status=500,
            headers={"Cache-Control": "no-store"},
        )


def _minutes_error(status, message, code="invalid"):
    return web.json_response(
        {"code": code, "message": message}, status=status,
        headers={"Cache-Control": "no-store"},
    )


def _minutes_markdown(text, *, meeting_id="", file="", generated_at="", meeting_key=""):
    """纪要正文响应；带来源头，调用方不必再猜正文属于哪一场会。"""
    headers = {"Cache-Control": "no-store"}
    if file or meeting_id or generated_at or meeting_key:
        headers["X-Minutes-Meeting-Id"] = str(meeting_id or "")
        headers["X-Minutes-File"] = str(file or "")
        headers["X-Minutes-Generated-At"] = str(generated_at or "")
        headers["X-Minutes-Meeting-Key"] = str(meeting_key or "")
    return web.Response(text=text, content_type="text/markdown", headers=headers)


async def minutes(request):
    # 指定文件优先：页面从纪要列表点进来时不再只拿“最新一份”
    file_name = request.query.get("file")
    meeting_id = str(request.query.get("meeting_id") or "").strip()
    if file_name is not None:
        # 显式空值不能回退到最新一场。上限按含扩展名的 UTF-8 字节数计算。
        if (not file_name or any(unicodedata.category(ch) in {"Cc", "Cs"} for ch in file_name)
                or Path(file_name).name != file_name or "\\" in file_name
                or Path(file_name).suffix.lower() != ".md"):
            return _minutes_error(400, "invalid file")
        if len(file_name.encode("utf-8")) > _MINUTES_FILENAME_BYTES:
            return _minutes_error(400, f"纪要文件名不能超过 {_MINUTES_FILENAME_BYTES} 字节")
    # default 是历史遗留的共享键（线上实测一个键下 8170 场会），不能当会话标识：
    # 它与缺省一样，只能解析目录里 latest 的那份“真纪要”。其它显式 meeting_id 语义不变。
    latest_only = file_name is None and meeting_id in ("", "default")
    if latest_only:
        try:
            doc = await asyncio.to_thread(latest_minutes_doc)
        except Exception as exc:
            logger.warning("[HOST] minutes latest read failed: %s", exc)
            return _minutes_error(503, "纪要暂时不可用", "unavailable")
        if doc:
            return _minutes_markdown(
                str(doc.get("markdown") or ""),
                meeting_id=doc.get("meeting_id") or "",
                file=doc.get("md_name") or "",
                generated_at=doc.get("generated_at") or "",
                meeting_key=doc.get("meeting_key") or "",
            )
        # 没有任何纪要：明确 404，绝不退回磁盘上的历史 Markdown。
        return _minutes_error(404, "还没有已生成纪要的会议", "minutes_not_found")
    if file_name is None:
        # 显式非 default 的 meeting_id：只认这一场，查不到必须 404。
        try:
            text = await asyncio.to_thread(lookup_markdown, meeting_id=meeting_id)
        except Exception as exc:
            logger.warning("[HOST] minutes db read failed: %s", exc)
            text = ""
        if text:
            return _minutes_markdown(text)
        return _minutes_error(404, "minutes not found", "not_found")
    # 显式 file：先查库，再兼容改造前留下的 Markdown 文件。
    try:
        text = await asyncio.to_thread(lookup_markdown, md_name=file_name)
    except Exception as exc:
        logger.warning("[HOST] minutes db read failed: %s", exc)
        text = ""
    if text:
        return _minutes_markdown(text)
    try:
        path = MINUTES_DIR / file_name
        if path.resolve().parent != MINUTES_DIR.resolve():
            return _minutes_error(400, "invalid file")
        text = await asyncio.to_thread(path.read_text, encoding="utf-8")
    except (FileNotFoundError, IsADirectoryError, NotADirectoryError):
        return _minutes_error(404, "minutes not ready")
    except (OSError, UnicodeDecodeError) as exc:
        if isinstance(exc, OSError) and exc.errno == errno.ENAMETOOLONG:
            return _minutes_error(400, "纪要文件名过长")
        logger.warning("[HOST] minutes file read failed: %s", type(exc).__name__)
        return _minutes_error(503, "纪要暂时不可用", "unavailable")
    return _minutes_markdown(text)


# ── 会后客户查看：单场只读分享 ───────────────────────────────────
# token 只由 server.share_token 解释；这里只信 parse 出来的 meeting_id，
# 绝不用 URL 里的原始文本拼路径。公开接口只返回这一场，不返回列表/目录/
# 文件路径/其它 meeting id。

_SHARE_PAGE_HEADERS = {
    "Cache-Control": "private, max-age=60",
    # token 在 URL 里；避免分享页外链把链接带到第三方 Referer，并禁止搜索引擎索引。
    "Referrer-Policy": "no-referrer",
    "X-Robots-Tag": "noindex, nofollow",
}
_SHARE_ERROR_HEADERS = {
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    "X-Robots-Tag": "noindex, nofollow",
}

# 注册表路径独立于媒体存储，录屏读写统一由 utils.recording 解析。
MEETINGS_ROOT = Path("meeting_host/meetings")
BGM_DEFAULT_PATH = Path("web/assets/audio/bgm-placeholder.mp3")
_BGM_TYPES = {
    ".mp3": "audio/mpeg",
    ".m4a": "audio/mp4",
    ".aac": "audio/aac",
    ".ogg": "audio/ogg",
    ".wav": "audio/wav",
    ".flac": "audio/flac",
}
_SESSION_ID_RE = re.compile(r"[A-Za-z0-9_-]{8,64}")
_PAGE_RE = re.compile(r"[1-9][0-9]?")
_MEDIA_HEADERS = {**_SHARE_PAGE_HEADERS, "X-Content-Type-Options": "nosniff"}


def _share_error(code: str, message: str, status: int, meeting=None,
                 extra: dict | None = None) -> web.Response:
    """公开分享错误体：同时给 ok/error 与既有 code/message，客户端契约统一。

    meeting 只用于 minutes_not_found：调用方仅回显 title/started_at/ended_at/host
    这四个只读字段，绝不带正文、转写或路径。extra 用于只读状态位（如
    ``share_base_configured``），不得带配置值或凭证。
    """
    body = {
        "ok": False,
        "code": code,
        "message": message,
        "error": {"code": code, "message": message},
    }
    if extra:
        body.update(extra)
    if meeting is not None:
        body["meeting"] = meeting
    return web.json_response(
        body, status=status, headers=_SHARE_ERROR_HEADERS,
    )


def _share_actor(request) -> str:
    """管理动作的凭据来源（#182 的审计口径）；不记录 IP 或令牌本身。"""
    if request.headers.get("X-Control-Token"):
        return "token-header"
    if request.query.get("token"):
        return "token-query"
    if request.cookies.get("kunyu_control_token_v1"):
        return "token-cookie"
    return "no-token-intranet"


def _share_registry_unavailable(message: str = "分享管理暂时不可用") -> web.Response:
    """注册表故障的显式 503：绝不降级成“空列表/未撤销”。"""
    return _share_error("share_registry_unavailable", message, 503)


def _share_token_parsed(request):
    """公开 token 的验签前置：返回 (parsed, None) 或 (None, error)。"""
    if not share_token.configured():
        return None, _share_error("share_unavailable", "分享链接未配置", 503)
    parsed = share_token.parse_share_token(request.match_info.get("token", ""))
    if not parsed:
        # 无效/过期/篡改统一同一句，不泄露失败原因或会议是否存在。
        return None, _share_error("invalid_token", "链接无效或已过期", 404)
    return parsed, None


async def _share_token_access(request):
    """公开页面与单场媒体共用：验签 + 查注册表撤销状态（不计数）。

    返回 (parsed, None) 或 (None, error)。注册表不可用 fail closed（503），
    不把“查不到”当成“未撤销”。
    """
    parsed, err = _share_token_parsed(request)
    if err is not None:
        return None, err
    token = request.match_info.get("token", "")
    try:
        revoked = await asyncio.to_thread(share_registry.is_revoked, token)
    except share_registry.ShareRegistryError as exc:
        logger.warning("[HOST] share registry revoked check failed: %s", exc)
        return None, _share_registry_unavailable("分享链接暂时不可用")
    if revoked:
        return None, _share_error(
            "share_revoked", "链接已失效，请联系主持人重新获取", 410)
    return parsed, None


def _share_meeting(meeting_id: str, registry_root=None):
    """读单场：Markdown + 该场元信息（同一 meeting_id 只取最新一次运行）。"""
    text = lookup_markdown(meeting_id=meeting_id)
    meta = {}
    try:
        conn = connect(meeting_db_path())
        try:
            row = conn.execute(
                "SELECT m.title, m.status, m.started_at, m.ended_at, d.generated_at "
                "FROM meetings m JOIN minutes_docs d ON d.meeting_key=m.meeting_key "
                "WHERE m.meeting_id=? AND d.md_name IS NOT NULL AND d.md_name <> '' "
                "ORDER BY d.generated_at DESC LIMIT 1", (meeting_id,),
            ).fetchone()
        finally:
            conn.close()
        if row:
            meta = dict(row)
    except Exception:  # noqa: BLE001 - 元信息缺失不影响正文分享
        logger.warning("[HOST] share minutes meta read failed", exc_info=True)
    if meta and not meta.get("title"):
        # 历史行 title 为空串：只读合成注册表标题，不改库、不编造。
        meta["title"] = read_title(meeting_id, registry_root)
    return meta, text


def _share_meeting_echo(meeting_id: str, registry_root=None):
    """minutes_not_found 的只读回显：meetings 表最近一次运行的 title/起止时间。

    只查 meetings 元数据（不碰 minutes_docs/turns/items/markdown、不拼路径）；
    没有该 meeting_id 或 DB 不可用时返回 None，调用方保持原 404 体，不伪造会议。
    """
    try:
        conn = connect(meeting_db_path())
        try:
            row = conn.execute(
                "SELECT title, started_at, ended_at FROM meetings "
                "WHERE meeting_id=? "
                f"ORDER BY COALESCE({sql_stamp_epoch('updated_at')}, "
                f"{sql_stamp_epoch('created_at')}) DESC, meeting_key DESC "
                "LIMIT 1", (meeting_id,),
            ).fetchone()
        finally:
            conn.close()
        if not row:
            return None
        meta = dict(row)
        if not meta.get("title"):
            meta["title"] = read_title(meeting_id, registry_root)
        return meta
    except Exception:  # noqa: BLE001 - 回显元信息失败不影响错误码与隐私边界
        logger.warning("[HOST] share minutes 404 meta read failed", exc_info=True)
        return None


def _share_iso(ms: int) -> str:
    return (
        datetime.fromtimestamp(ms / 1000, tz=timezone.utc)
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z")
    )


async def public_minutes(request):
    """GET /api/public/minutes/{token}：无鉴权、单场、只读。

    200 带 meeting.title（无标题给空串，不伪造）；minutes_not_found 404 只对
    已验签 token 回显该 meeting_id 的 title/started_at/ended_at/host，不带正文。
    """
    parsed, err = await _share_token_access(request)
    if err is not None:
        return err
    try:
        meta, text = await asyncio.to_thread(
            _share_meeting, parsed["meeting_id"], _share_meetings_root(request.app))
    except Exception:  # noqa: BLE001 - DB 暂不可用时给受控 503，不回显异常
        logger.exception("[HOST] public minutes read failed")
        return _share_error("unavailable", "纪要暂时不可用", 503)
    if not text:
        # 只回显会议元信息；没有 meetings 行时保持原 404 体（不伪造标题/时间）。
        echo_meta = await asyncio.to_thread(
            _share_meeting_echo, parsed["meeting_id"],
            _share_meetings_root(request.app))
        echo = None
        if echo_meta:
            try:
                host = await asyncio.to_thread(
                    _share_meeting_host, request.app, parsed["meeting_id"])
            except Exception:  # noqa: BLE001 - 主持人缺失不影响空态
                host = None
            echo = {
                "id": parsed["meeting_id"],
                "title": echo_meta.get("title") or "",
                "started_at": echo_meta.get("started_at"),
                "ended_at": echo_meta.get("ended_at"),
                "host": host,
            }
        return _share_error(
            "minutes_not_found", "纪要不存在或尚未生成", 404, meeting=echo)
    try:
        host = await asyncio.to_thread(
            _share_meeting_host, request.app, parsed["meeting_id"])
    except Exception:  # noqa: BLE001 - 主持人缺失不影响纪要正文
        host = None
    try:
        visit = await asyncio.to_thread(
            share_registry.record_visit, request.match_info.get("token", ""),
            parsed["meeting_id"], parsed["exp_ms"])
    except share_registry.ShareRegistryError as exc:
        logger.warning("[HOST] share registry visit failed: %s", exc)
        return _share_registry_unavailable("分享链接暂时不可用")
    if not visit["allowed"] or visit.get("revoked"):
        return _share_error(
            "share_revoked", "链接已失效，请联系主持人重新获取", 410)
    return web.json_response({"ok": True, "code": 0, "data": {
        "meeting": {
            "id": parsed["meeting_id"],
            "title": meta.get("title") or "",
            "status": meta.get("status") or "",
            "started_at": meta.get("started_at"),
            "ended_at": meta.get("ended_at"),
            "host": host,
        },
        "markdown": text,
        "closed_at": meta.get("ended_at"),
        "generated_at": meta.get("generated_at"),
    }}, headers=_SHARE_PAGE_HEADERS)


def _share_meetings_root(app: web.Application) -> Path:
    """优先用运行时 registry 的根（可能被自定义），否则默认注册表目录。"""
    registry = _meeting_registry(app)
    root = getattr(registry, "root", None) if registry is not None else None
    return Path(root) if root is not None else MEETINGS_ROOT


def _share_meeting_host(app: web.Application, meeting_id: str):
    """单场 registry 里的操作员显示名；缺失/空白/非法一律 None（不冒充）。"""
    try:
        record = json.loads(
            (_share_meetings_root(app) / f"{meeting_id}.json")
            .read_text(encoding="utf-8")
        )
    except (OSError, ValueError):
        return None
    if not isinstance(record, dict):
        return None
    host = record.get("host")
    return host.strip()[:120] if isinstance(host, str) and host.strip() else None


def _share_program_session(app: web.Application, meeting_id: str):
    """单场 registry JSON → program_session_id；缺失/损坏/非法一律 None。

    meeting_id 来自已验签 token（8–64 位字母数字-_），文件名拼接不穿越；
    返回前再校验一次会话 id 形状，非法 id 不进入任何路径。
    """
    try:
        record = json.loads(
            (_share_meetings_root(app) / f"{meeting_id}.json")
            .read_text(encoding="utf-8")
        )
    except (OSError, ValueError):
        return None
    if not isinstance(record, dict):
        return None
    pid = record.get("program_session_id")
    return pid if isinstance(pid, str) and _SESSION_ID_RE.fullmatch(pid) else None


def _share_deck_id(meeting_id: str):
    """meeting_id → 本场（出纪要那次运行）→ plan cue.deck / program_json.deck_id。

    优先用 plan_json 里 cue.deck.id（编导台排定的文稿），没有 plan 时回退
    直播最后画面的 program_json.deck_id；两者都限定 32 位小写 hex。
    """
    conn = connect(meeting_db_path())
    try:
        row = conn.execute(
            "SELECT d.plan_json, d.program_json FROM meetings m "
            "JOIN minutes_docs n ON n.meeting_key=m.meeting_key "
            "AND n.md_name IS NOT NULL AND n.md_name <> '' "
            "LEFT JOIN meeting_director d ON d.meeting_key=m.meeting_key "
            "WHERE m.meeting_id=? ORDER BY n.generated_at DESC LIMIT 1",
            (meeting_id,),
        ).fetchone()
    finally:
        conn.close()
    if not row:
        return None
    deck_re = deck_routes.DECK_ID

    def valid(value):
        return (value if isinstance(value, str) and deck_re.fullmatch(value)
                else None)

    for column in ("plan_json", "program_json"):
        raw = row[column]
        if not raw:
            continue
        try:
            data = json.loads(raw)
        except (TypeError, ValueError):
            continue
        if column == "plan_json" and isinstance(data, dict):
            cues = data.get("cues")
            if isinstance(cues, list):
                for cue in cues:
                    deck = cue.get("deck") if isinstance(cue, dict) else None
                    found = valid(deck.get("id")) if isinstance(deck, dict) else None
                    if found:
                        return found
        if column == "program_json" and isinstance(data, dict):
            found = valid(data.get("deck_id"))
            if found:
                return found
    return None


def _share_deck_meta(meeting_id: str):
    """deck_id → presentations/<deck>/meta.json 的 title/pages；不可用返回 None。"""
    deck_id = _share_deck_id(meeting_id)
    if not deck_id:
        return None
    try:
        meta = json.loads(
            (deck_routes.ROOT / deck_id / "meta.json").read_text(encoding="utf-8")
        )
    except (OSError, ValueError):
        return None
    if not isinstance(meta, dict):
        return None
    pages = meta.get("pages")
    if (not isinstance(pages, int) or isinstance(pages, bool)
            or not 1 <= pages <= deck_routes.MAX_PAGES):
        return None
    title = meta.get("title")
    return {
        "deck_id": deck_id,
        "title": title.strip()[:160] if isinstance(title, str) else "",
        "pages": pages,
    }


async def public_minutes_recording(request):
    """GET/HEAD .../recording：本场录屏只读挂载（Range/HEAD 由 FileResponse 处理）。

    只认 registry 里本场的 program_session_id；文件尚未落盘（录制中或失败）一律
    404，不等待、不新建录制。响应不回显路径/会话 id/其它会议信息。
    """
    parsed, err = await _share_token_access(request)
    if err is not None:
        return err
    meeting_id = parsed["meeting_id"]
    path = None
    try:
        pid = await asyncio.to_thread(
            _share_program_session, request.app, meeting_id)
        if pid:
            path = await asyncio.to_thread(find_recording, pid)
    except OSError:
        path = None
    if path is None:
        return _share_error("recording_not_found", "本场录屏尚未生成或待接入", 404)
    return web.FileResponse(path, headers={
        **_MEDIA_HEADERS,
        "Content-Type": "video/mp4",
        "Content-Disposition": 'inline; filename="recording.mp4"',
    })


async def public_minutes_deck(request):
    """GET .../deck：本场 PPT 元信息 + token 作用域内的页图地址。"""
    parsed, err = await _share_token_access(request)
    if err is not None:
        return err
    meeting_id = parsed["meeting_id"]
    try:
        deck = await asyncio.to_thread(_share_deck_meta, meeting_id)
    except Exception:  # noqa: BLE001 - DB 暂不可用：受控 503，不回显异常
        logger.exception("[HOST] public deck read failed")
        return _share_error("unavailable", "会议资料暂时不可用", 503)
    if not deck:
        return _share_error("deck_not_found", "本场未提供演示资料", 404)
    token = request.match_info.get("token", "")
    prefix = f"/api/public/minutes/{quote(token, safe='')}/deck/"
    return web.json_response({"ok": True, "code": 0, "data": {
        "deck": {"title": deck["title"], "pages": deck["pages"]},
        "pages": [f"{prefix}{n}.jpg" for n in range(1, deck["pages"] + 1)],
    }}, headers=_SHARE_PAGE_HEADERS)


async def public_minutes_deck_page(request):
    """GET .../deck/<n>.jpg：按同一 token→deck 映射校验页码后服务页图。"""
    parsed, err = await _share_token_access(request)
    if err is not None:
        return err
    meeting_id = parsed["meeting_id"]
    page = request.match_info.get("page", "")
    if not _PAGE_RE.fullmatch(page):
        return _share_error("deck_page_not_found", "演示资料页不存在", 404)
    try:
        deck = await asyncio.to_thread(_share_deck_meta, meeting_id)
    except Exception:  # noqa: BLE001 - 同 deck：受控 503
        logger.exception("[HOST] public deck page read failed")
        return _share_error("unavailable", "会议资料暂时不可用", 503)
    if not deck or int(page) > deck["pages"]:
        return _share_error("deck_page_not_found", "演示资料页不存在", 404)
    path = deck_routes.ROOT / deck["deck_id"] / f"{page}.jpg"
    if not path.is_file():
        return _share_error("deck_page_not_found", "演示资料页不存在", 404)
    return web.FileResponse(path, headers={
        **_MEDIA_HEADERS,
        "Content-Type": "image/jpeg",
    })


async def public_bgm(request):
    """GET/HEAD /api/public/bgm：观众会前 BGM（默认占位曲，可配置本地文件）。"""
    raw = (os.getenv("KUNYU_BGM_PATH") or "").strip()
    path = Path(raw) if raw else BGM_DEFAULT_PATH
    content_type = _BGM_TYPES.get(path.suffix.lower())
    try:
        available = bool(content_type and path.is_file()
                         and path.stat().st_size > 0)
    except OSError:
        available = False
    if not available:
        # 路径/配置值不进错误体：只给固定文案。
        return _share_error("bgm_not_found", "背景音乐未配置", 404)
    return web.FileResponse(path, headers={
        **_MEDIA_HEADERS,
        "Content-Type": content_type,
        "Content-Disposition": f'inline; filename="bgm{path.suffix.lower()}"',
    })


async def minutes_share(request):
    """GET /api/host/minutes/share?meeting_id=...&expires_days=1|7。

    签发时登记进分享注册表（撤销/访问统计从此可用）；返回 share_url、
    expires_at 与 share_id（id 只用于管理接口，不是凭证）。
    """
    meeting_id = str(request.query.get("meeting_id") or "").strip()
    if not share_token.MEETING_ID_RE.fullmatch(meeting_id):
        return _share_error("invalid", "meeting_id 无效", 400)
    raw_days = request.query.get("expires_days")
    ttl_sec = None
    if raw_days is not None:
        presets = {str(day) for day in share_token.EXPIRY_PRESETS_DAYS}
        if raw_days not in presets:
            return _share_error(
                "invalid_expiry", "expires_days 只支持 1 / 7 天", 400)
        ttl_sec = int(raw_days) * 24 * 3600
    if not share_token.configured():
        return _share_error("share_unavailable", "分享链接未配置", 503)
    text = await asyncio.to_thread(lookup_markdown, meeting_id=meeting_id)
    if not text:
        return _share_error(
            "minutes_not_found", "纪要不存在或尚未生成", 404)
    # #253：分享链接必须基于显式配置的公网入口；绝不回退请求 Host，也不借用
    # 入口来源配置。在 mint/登记之前检查，避免列表里出现从未交付的“幽灵链接”。
    # #378：对终端用户只给稳定 code + 面向用户文案；变量名进服务端 WARNING，
    # 状态位让页面/管理员判断“是不是没配”。
    base, base_problem = share_token.public_base()
    if not base:
        share_token.warn_public_base_once(base_problem or "invalid")
        return _share_error(
            "share_base_unconfigured",
            "分享链接未开通：管理员需先配置公网入口",
            503,
            extra={"share_base_configured": False},
        )
    token = share_token.mint_share_token(meeting_id, ttl_sec=ttl_sec)
    parsed = share_token.parse_share_token(token) if token else None
    if not token or not parsed:
        return _share_error("share_unavailable", "分享链接未配置", 503)
    actor = _share_actor(request)
    try:
        record = await asyncio.to_thread(
            share_registry.register, token, meeting_id, parsed["exp_ms"],
            created_by=actor)
    except share_registry.ShareRegistryError as exc:
        # 登记失败就不交付链接：不能给出一张撤销不了的分享链接。
        logger.warning("[HOST] minutes share register failed: %s", exc)
        return _share_registry_unavailable("分享链接暂时不可用，未签发")
    # #182：签发是把纪要送出内网的动作，必须能追溯是谁签的；令牌本身不落日志。
    logger.warning(
        "[HOST] minutes share issued meeting_id=%s share_id=%s actor=%s "
        "peer=%s expires=%s", meeting_id, record["share_id"], actor,
        request.remote, _share_iso(parsed["exp_ms"]))
    return web.json_response({"ok": True, "code": 0, "data": {
        "share_url": f"{base}/after-meeting.html?t={quote(token, safe='')}",
        "expires_at": _share_iso(parsed["exp_ms"]),
        "id": record["share_id"],
    }}, headers={"Cache-Control": "no-store"})


_SHARE_LIST_LIMIT = 50


def _share_link_item(record: dict, now_ms: int) -> dict:
    """注册表行 → 管理接口字段（不回传 token_hash，页面拿不到凭证）。"""
    revoked_at = record.get("revoked_at_ms")
    expires_at = record.get("expires_at_ms")
    if revoked_at is not None:
        status = "revoked"
    elif expires_at is not None and expires_at <= now_ms:
        status = "expired"
    else:
        status = "active"
    last_visit = record.get("last_visit_at_ms")
    return {
        "id": record["share_id"],
        "meeting_id": record["meeting_id"],
        "created_at": _share_iso(record["created_at_ms"]),
        "expires_at": _share_iso(expires_at) if expires_at is not None else None,
        "created_by": record.get("created_by") or "",
        "origin": record.get("origin") or "issued",
        "revoked_at": _share_iso(revoked_at) if revoked_at is not None else None,
        "visits": int(record.get("visits") or 0),
        "last_visit_at": _share_iso(last_visit) if last_visit is not None else None,
        "status": status,
    }


async def minutes_share_list(request):
    """GET /api/host/minutes/share/list?meeting_id=...：本场链接与访问统计。"""
    meeting_id = str(request.query.get("meeting_id") or "").strip()
    if not share_token.MEETING_ID_RE.fullmatch(meeting_id):
        return _share_error("invalid", "meeting_id 无效", 400)
    try:
        rows = await asyncio.to_thread(
            share_registry.list_links, meeting_id, _SHARE_LIST_LIMIT)
    except share_registry.ShareRegistryError as exc:
        logger.warning("[HOST] minutes share list failed: %s", exc)
        return _share_registry_unavailable()
    now_ms = int(time.time() * 1000)
    return web.json_response({"ok": True, "code": 0, "data": {
        "meeting_id": meeting_id,
        "items": [_share_link_item(row, now_ms) for row in rows],
    }}, headers={"Cache-Control": "no-store"})


async def minutes_share_revoke(request):
    """POST /api/host/minutes/share/revoke {"meeting_id","id"}：立即失效。

    重复撤销幂等：第二次仍 200，already_revoked=true，revoked_at 保持第一次。
    """
    try:
        raw = await request.text()
        body = json.loads(raw) if raw.strip() else None
    except (ValueError, TypeError):
        body = None
    if not isinstance(body, dict):
        return _share_error("invalid", "请求体必须是 JSON 对象", 400)
    meeting_id = str(body.get("meeting_id") or "").strip()
    share_id = str(body.get("id") or "").strip()
    if not share_token.MEETING_ID_RE.fullmatch(meeting_id):
        return _share_error("invalid", "meeting_id 无效", 400)
    if not share_registry.SHARE_ID_RE.fullmatch(share_id):
        return _share_error("invalid", "分享链接 id 无效", 400)
    try:
        result = await asyncio.to_thread(
            share_registry.revoke, share_id, meeting_id)
    except share_registry.ShareRegistryError as exc:
        logger.warning("[HOST] minutes share revoke failed: %s", exc)
        return _share_registry_unavailable()
    if not result["found"]:
        return _share_error("share_not_found", "分享链接不存在", 404)
    record = result["record"]
    logger.warning(
        "[HOST] minutes share revoked meeting_id=%s share_id=%s actor=%s "
        "already=%s", meeting_id, share_id, _share_actor(request),
        result["already_revoked"])
    return web.json_response({"ok": True, "code": 0, "data": {
        "id": share_id,
        "meeting_id": meeting_id,
        "revoked_at": _share_iso(record["revoked_at_ms"]),
        "already_revoked": result["already_revoked"],
        "status": "revoked",
    }}, headers={"Cache-Control": "no-store"})


async def _to_16k_wav(src: Path, dst: Path) -> None:
    try:
        proc = await asyncio.create_subprocess_exec(
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", str(src),
            "-ac", "1", "-ar", "16000", "-f", "wav", str(dst),
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE,
        )
    except FileNotFoundError as exc:
        raise ValueError("系统缺少 ffmpeg，无法识别音频") from exc
    try:
        _, stderr = await asyncio.wait_for(proc.communicate(), timeout=30)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        raise ValueError("音频转换超时")
    if proc.returncode != 0:
        lines = (stderr or b"").decode("utf-8", "ignore").strip().splitlines()
        msg = lines[-1] if lines else "音频无法解码"
        if "Invalid data" in msg or "Error opening" in msg or "could not" in msg.lower():
            msg = "音频无法解码，请换 wav、mp3、flac 等常见格式"
        raise ValueError(msg)


async def transcribe(request):
    """上传音频 -> 150 本地 SenseVoice 识别（替代浏览器 SpeechRecognition）。"""
    try:
        form = await request.post()
    except Exception as e:
        return web.json_response({"code": "invalid", "message": f"invalid form: {e}"}, status=400)
    field = form.get("file") or form.get("audio_sample")
    if not field or not hasattr(field, "file"):
        return web.json_response({"code": "invalid", "message": "file is required"}, status=400)
    filename = getattr(field, "filename", "") or "audio"
    suffix = Path(filename).suffix.lower()
    if suffix not in {".wav", ".mp3", ".flac", ".ogg", ".opus", ".m4a", ".mp4", ".webm", ".aac"}:
        suffix = ".bin"
    raw = await asyncio.to_thread(field.file.read)
    if not raw:
        return web.json_response({"code": "invalid", "message": "empty file"}, status=400)
    if len(raw) > MAX_TRANSCRIBE_BYTES:
        return web.json_response({"code": "invalid", "message": "audio file exceeds 10MB"}, status=400)
    try:
        with tempfile.TemporaryDirectory(prefix="kunyu-asr-") as td:
            src = Path(td) / f"input{suffix}"
            dst = Path(td) / "16k.wav"
            await asyncio.to_thread(src.write_bytes, raw)
            await _to_16k_wav(src, dst)
            wav = await asyncio.to_thread(dst.read_bytes)
    except ValueError as e:
        return web.json_response({"code": "invalid", "message": str(e)}, status=400)
    except Exception as e:  # noqa: BLE001
        logger.exception("[ASR] local transcode failed")
        return web.json_response({"code": "internal", "message": str(e)}, status=500)

    payload = {}
    try:
        timeout = aiohttp.ClientTimeout(total=60)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            data = aiohttp.FormData()
            data.add_field("file", wav, filename="utterance.wav", content_type="audio/wav")
            async with session.post(f"{ASR_URL}/asr", data=data) as resp:
                payload = await resp.json(content_type=None)
                if resp.status != 200:
                    msg = payload.get("detail") or payload.get("message") if isinstance(payload, dict) else None
                    return web.json_response(
                        {"code": "internal", "message": f"ASR HTTP {resp.status}: {msg or ''}"},
                        status=502,
                    )
    except Exception as e:  # noqa: BLE001
        logger.warning("[ASR] local ASR failed: %s", e)
        return web.json_response({"code": "internal", "message": f"本地 ASR 不可用: {e}"}, status=502)

    if not isinstance(payload, dict):
        payload = {}
    return web.json_response({
        "code": 0,
        "data": {
            "text": str(payload.get("text") or "").strip(),
            "audio_sec": payload.get("audio_sec"),
            "infer_ms": payload.get("infer_ms"),
        },
    })


def _read_voice_ab_manifest() -> dict:
    path = VOICE_AB_DIR / "manifest.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except FileNotFoundError:
        return {}
    except Exception as e:  # noqa: BLE001
        logger.warning("[VOICE-AB] manifest read failed: %s", e)
        return {}


def _voice_ab_files(manifest: dict) -> set[str]:
    names = set()
    for sentence in manifest.get("sentences") or []:
        files = sentence.get("files") if isinstance(sentence, dict) else None
        if not isinstance(files, dict):
            continue
        for value in files.values():
            if value:
                names.add(str(value))
    return names


async def voice_ab_manifest(request):
    manifest = await asyncio.to_thread(_read_voice_ab_manifest)
    if not manifest:
        manifest = {"voices": {}, "sentences": [], "missing": True}
    return web.json_response(
        {"code": 0, "data": manifest},
        headers={"Cache-Control": "no-cache"},
    )


async def voice_ab_file(request):
    name = request.match_info.get("name") or ""
    if not name or "/" in name or "\\" in name or name in (".", ".."):
        return web.json_response({"code": "invalid", "message": "invalid file"}, status=404)
    manifest = await asyncio.to_thread(_read_voice_ab_manifest)
    if name not in _voice_ab_files(manifest):
        return web.json_response({"code": "invalid", "message": "file not found"}, status=404)
    path = (VOICE_AB_DIR / name)
    try:
        path.resolve().relative_to(VOICE_AB_DIR.resolve())
    except (ValueError, OSError):
        return web.json_response({"code": "invalid", "message": "invalid file"}, status=404)
    if not path.is_file():
        return web.json_response({"code": "invalid", "message": "file not found"}, status=404)
    return web.FileResponse(path, headers={"Cache-Control": "no-cache"})


async def tts_probe(request):
    """真合成一小段，确认 150 的 TTS 服务活着且能出声。

    端口通、/health 200 都不代表能出声；这里走真实合成路径并校验音频字节，
    失败时把可直接给人看的原因放在 message 里（含 HTTP 状态与毒化细节）。
    """
    opt = request.app.get("opt")
    base = (getattr(opt, "TTS_SERVER", "") or os.environ.get("TTS_SERVER", "")).rstrip("/")
    try:
        from server import programme_state
        voice = str(programme_state.programme_voice() or "").strip()
    except Exception:
        voice = ""
    voice = voice or str(getattr(opt, "REF_FILE", "") or "")
    if not base:
        return web.json_response(
            {"code": 0, "data": {"ok": False, "error": "TTS_SERVER 未配置"}, "message": "TTS_SERVER 未配置"},
            headers={"Cache-Control": "no-store"},
        )
    result = await asyncio.to_thread(probe_tts, base, voice)
    return web.json_response(
        {"code": 0 if result.get("ok") else 503, "data": result,
         "message": "" if result.get("ok") else (result.get("error") or "TTS 不可用")},
        status=200 if result.get("ok") else 503,
        headers={"Cache-Control": "no-store"},
    )


async def voices(request):
    """音色库：把 TTS 服务器的已注册音色暴露给主持页。

    主持页在打开画面前选择音色，/offer 会把 refaudio 传给 avatar session，
    该会话的 OmniTTS 就用这个音色（不重启、不改 config.yaml）。TTS 不可达时
    返回空列表 + message，页面回退到服务端默认音色。
    """
    opt = request.app.get("opt")
    base = (getattr(opt, "TTS_SERVER", "") or os.environ.get("TTS_SERVER", "")).rstrip("/")
    default = str(getattr(opt, "REF_FILE", "") or "")
    # available/reason 让调用方区分「音色库不可用」与「音色库正常但为空」；
    # 仍保持 code=0 + 200，兼容现有页面回退默认音色的约定（#922）。
    data = {"voices": [], "uploaded_voices": [], "default": default, "tts_server": base,
            "available": True, "reason": ""}

    if not base:
        data.update(available=False, reason="unconfigured")
        return web.json_response(
            {"code": 0, "data": data, "message": "TTS_SERVER 未配置"},
            headers={"Cache-Control": "no-store"},
        )

    try:
        timeout = aiohttp.ClientTimeout(total=5)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(f"{base}/v1/audio/voices") as resp:
                if resp.status != 200:
                    data.update(available=False, reason="http_error")
                    return web.json_response(
                        {"code": 0, "data": data, "message": f"TTS 返回 HTTP {resp.status}"},
                        headers={"Cache-Control": "no-store"},
                    )
                payload = await resp.json(content_type=None)
    except Exception as e:  # noqa: BLE001
        logger.warning("[HOST] list voices failed: %s", e)
        data.update(available=False, reason="unreachable")
        return web.json_response(
            {"code": 0, "data": data, "message": f"音色库不可用: {e}"},
            headers={"Cache-Control": "no-store"},
        )

    if not isinstance(payload, dict) or not isinstance(payload.get("voices"), list):
        logger.warning("[HOST] list voices failed: invalid response")
        data.update(available=False, reason="invalid_response")
        return web.json_response(
            {"code": 0, "data": data, "message": "音色库响应异常"},
            headers={"Cache-Control": "no-store"},
        )

    names = []
    for name in payload.get("voices") or []:
        name = str(name).strip()
        if name and name not in names:
            names.append(name)
    uploaded = []
    for item in payload.get("uploaded_voices") or []:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        if not name:
            continue
        if name not in names:
            names.append(name)
        uploaded.append(item)
    display_names = {}
    for item in uploaded:
        name = str(item.get("name") or "").strip()
        desc = str(item.get("speaker_description") or "").strip()
        if name and desc:
            display_names[name] = desc
    data["voices"] = names
    data["uploaded_voices"] = uploaded
    data["display_names"] = display_names
    return web.json_response(
        {"code": 0, "data": data},
        headers={"Cache-Control": "no-store"},
    )


def _clips_root() -> Path:
    raw = (os.environ.get("HOST_FIXED_CACHE_DIR") or "").strip()
    base = Path(raw) if raw else Path(__file__).resolve().parents[1] / "meeting_host" / "cache"
    return base / "clips"


async def cache_coverage(request):
    """固定话术缓存覆盖：某个形象下每个音色已缓存的条数。

    编导台用它提示「选了音色但固定句仍要走实时 TTS」，只读 meta.json，
    不触发构建、不碰渲染。
    """
    avatar = str(request.query.get("avatar") or "").strip()
    if not _AVATAR_RE.fullmatch(avatar) or avatar in (".", ".."):
        return web.json_response(
            {"code": "invalid", "message": "avatar required"}, status=400,
            headers={"Cache-Control": "no-store"},
        )
    root = _clips_root() / avatar

    def scan() -> dict[str, int]:
        counts: dict[str, int] = {}
        if not root.is_dir():
            return counts
        for meta in root.glob("*/meta.json"):
            try:
                data = json.loads(meta.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            name = str(data.get("voice") or "").strip()
            if name:
                counts[name] = counts.get(name, 0) + 1
        return counts

    counts = await asyncio.to_thread(scan)
    return web.json_response(
        {"code": 0, "data": {"avatar": avatar, "voices": counts,
                             "total": sum(counts.values())}},
        headers={"Cache-Control": "no-store"},
    )


def setup_host_routes(app):
    wav_rehearsal_routes.setup(app)
    app.setdefault(_lifecycle_lock, asyncio.Lock())
    app.router.add_get("/api/host/voices", voices)
    app.router.add_get("/api/host/tts-probe", tts_probe)
    app.router.add_get("/api/host/cache-coverage", cache_coverage)
    app.router.add_get("/api/tts/ab", voice_ab_manifest)
    app.router.add_get("/api/tts/ab/{name}", voice_ab_file)
    app.router.add_post("/api/tts/transcribe", transcribe)
    app.router.add_post("/api/host/start", start)
    app.router.add_post("/api/host/stop", stop)
    app.router.add_get("/api/host/status", status)
    app.router.add_get("/api/host/last-chat", last_chat)
    app.router.add_post("/api/host/tts-voice-switch", tts_voice_switch)
    app.router.add_post("/api/host/webrtc-stats", webrtc_stats)
    app.router.add_post("/api/host/rebind", rebind)
    app.router.add_post("/api/host/speak", speak)
    app.router.add_post("/api/host/interrupt", interrupt)
    app.router.add_post("/api/host/advance", advance)
    app.router.add_post("/api/host/close", close_meeting)
    app.router.add_post("/api/host/end-with-stage", end_with_stage)
    app.router.add_post("/api/host/agenda", agenda_update)
    app.router.add_get("/api/host/devices", list_devices)
    app.router.add_get("/api/host/audio", audio_ws)
    app.router.add_get("/api/host/feed", wav_rehearsal_routes.availability)
    app.router.add_post("/api/host/feed", feed)
    app.router.add_get("/api/host/minutes/list", minutes_list)
    app.router.add_get("/api/host/minutes/share", minutes_share)
    app.router.add_get("/api/host/minutes/share/list", minutes_share_list)
    app.router.add_post("/api/host/minutes/share/revoke", minutes_share_revoke)
    setup_minutes_actions_routes(app)
    app.router.add_get("/api/host/minutes", minutes)
    app.router.add_get("/api/public/minutes/{token}", public_minutes)
    app.router.add_get("/api/public/minutes/{token}/recording",
                       public_minutes_recording)
    app.router.add_get("/api/public/minutes/{token}/deck", public_minutes_deck)
    app.router.add_get("/api/public/minutes/{token}/deck/{page}.jpg",
                       public_minutes_deck_page)
    app.router.add_get("/api/public/bgm", public_bgm)
