"""会议实例生命周期 API（/api/meeting/*）。

一场会议 = 一个服务端权威 ``instance_id``，同时就是节目会话 id。这里只做会议实例
这一层：注册表留档、节目会话申请/回收、主持 runner 起停、状态聚合；前端/播控/舞台
不在此模块内。

错误响应统一 ``{"code": "invalid|unavailable|internal|unauthorized|not_found", "message": ...}``，
HTTP 400/401/404/409/500/502/503。
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import time
import uuid
from datetime import datetime
from typing import Any, Dict, Optional
from urllib.parse import quote

from aiohttp import web

from server.meeting_registry import (
    ACTIVE_STATES,
    HOST_MAX,
    MeetingRegistry,
    REASON_MAX,
    validate_instance_id,
)
from server import meeting_reconcile
from host.minutes.store import close_meeting_row_by_ref

logger = logging.getLogger(__name__)

LIFECYCLE_LOCK = web.AppKey("host_lifecycle_lock", asyncio.Lock)
REGISTRY_KEY = "meeting_registry"
AUTOSTART_KEY = "meeting_autostart"
TITLE_MAX = 300
STARTS_AT_GRACE_MS = 60_000
AUTOSTART_INTERVAL_SEC = 1.5
AUTOSTART_RETRY_SEC = 10.0
AUTOSTART_MAX_ATTEMPTS = 5
_SHARE_HTML = "/after-meeting.html"


# ── 公共辅助 ────────────────────────────────────────────────
def _env_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, "") or default)
    except (TypeError, ValueError):
        return default


def _env_int(name: str, default: int) -> int:
    try:
        return int(float(os.getenv(name, "") or default))
    except (TypeError, ValueError):
        return default


def _env_bool(name: str, default: bool) -> bool:
    value = (os.getenv(name) or "").strip().lower()
    if not value:
        return default
    return value not in ("0", "false", "no", "off")


def _error(code: str, message: str, status: int, *, field: Optional[str] = None,
           detail: Optional[str] = None) -> web.Response:
    # #600: API failures carry a machine field/detail alongside the legacy code/message.
    payload = {"code": code, "message": message, "error": code,
               "detail": detail or message, "field": field}
    return web.Response(status=status, content_type="application/json",
                        text=json.dumps(payload, ensure_ascii=False))


def _error_summary(exc: Any) -> str:
    """One-line error summary for responses and single-line logs (never a traceback)."""
    text = " ".join(str(exc or "").split()) or exc.__class__.__name__
    return text[:500]


async def _finalize_failed_start(instance_id: str, *, error: Any) -> None:
    """#600: a failed start must not leave a live history row behind."""
    reason = ("start_failed: " + _error_summary(error))[:REASON_MAX]
    try:
        await asyncio.to_thread(close_meeting_row_by_ref, instance_id,
                                ended_reason=reason)
    except Exception as exc:  # noqa: BLE001 — never hide the original start error
        logger.warning("[MEETING] close failed-start row failed: %s", exc)


def _ok(data: Any) -> web.Response:
    return web.json_response({"code": 0, "data": data})


def _authorized(request: web.Request) -> bool:
    """默认开放（与 host 路由一致）；配了控制 token 时复用 show 路由的校验。"""
    try:
        from server.show_routes import _authorized as checker  # noqa: PLC0415
    except Exception:  # 模块缺失不影响会议实例层
        return True
    return checker(request)


def _unauthorized() -> web.Response:
    return _error("invalid", "invalid control token", 401)


async def _json_object(request: web.Request) -> Dict[str, Any]:
    params = await request.json()
    if not isinstance(params, dict):
        raise ValueError("expected a JSON object")
    return params


def _parse_show_inputs(params: Dict[str, Any]):
    """event/agenda/event_id 的既有校验（start 与 prepare 共用，文案不变）。"""
    event = params.get("event")
    if event is not None and not isinstance(event, dict):
        raise ValueError("event must be an object")
    agenda = params.get("agenda")
    if agenda is not None and not isinstance(agenda, (dict, list)):
        raise ValueError("agenda must be an object or list")
    event_id = params.get("event_id") or params.get("meeting_id")
    if event_id is not None and not isinstance(event_id, str):
        raise ValueError("event_id/meeting_id must be a string")
    return event, agenda, event_id


def _parse_title(params: Dict[str, Any]) -> Optional[str]:
    title = params.get("title")
    if title is None:
        return None
    if not isinstance(title, str):
        raise ValueError("title must be a string")
    title = title.strip()
    if len(title) > TITLE_MAX:
        raise ValueError("title must be at most %d characters" % TITLE_MAX)
    return title or None


def _parse_host(params: Dict[str, Any]) -> Optional[str]:
    """操作员显示名：字符串 trim，空→None，超长截到 120（与 registry._text 风格一致）。"""
    host = params.get("host")
    if host is None:
        return None
    if not isinstance(host, str):
        raise ValueError("host must be a string")
    return host.strip()[:HOST_MAX] or None


def _parse_actor(params: Dict[str, Any]) -> Optional[str]:
    """改期/取消的操作员（actor，兼容 host 字段）：trim，空→None，超长截到 120。"""
    value = params.get("actor")
    if value is None:
        value = params.get("host")
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("actor must be a string")
    return value.strip()[:HOST_MAX] or None


def _parse_reason(params: Dict[str, Any]) -> Optional[str]:
    """改期/取消原因：字符串 trim，空→None，超长截到 300。"""
    value = params.get("reason")
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("reason must be a string")
    return value.strip()[:REASON_MAX] or None


def _audit_mutation(app: web.Application, action: str, record: Dict[str, Any], *,
                    actor: Optional[str], reason: Optional[str],
                    extra: Optional[Dict[str, Any]] = None) -> None:
    """把改期/取消写进 /api/show/audit（时间戳与 revision 由 ShowState 统一打点）。"""
    try:
        from server.show_routes import SHOW_STATE  # noqa: PLC0415
        show_state = app.get(SHOW_STATE)
        if show_state is None:
            return
        args: Dict[str, Any] = {"instance_id": record.get("instance_id")}
        if reason:
            args["reason"] = reason
        args.update(extra or {})
        show_state.record_event(action, actor=actor, args=args,
                                state=record.get("state"))
    except Exception:  # noqa: BLE001 — 审计写失败不能回滚已经落盘的会议动作
        logger.warning("[MEETING] audit append failed", exc_info=True)


def _parse_starts_at(value: Any, now_ms: int) -> Optional[int]:
    """starts_at：带时区的 ISO-8601 字符串或 epoch 毫秒整数；统一返回 epoch 毫秒。

    非法（含无时区 ISO、小数、bool、非字符串）或早于 ``now-60s`` → ValueError。
    注意：这里的墙钟时间与 /api/meeting/start 的 ``start_at``（议程项索引）无关。
    """
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError("starts_at must be a timezone-aware ISO-8601 string or epoch milliseconds")
    if isinstance(value, int):
        starts_at = value
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            raise ValueError("starts_at must be a timezone-aware ISO-8601 string or epoch milliseconds")
        try:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            raise ValueError("starts_at must be a timezone-aware ISO-8601 string or epoch milliseconds")
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            raise ValueError("starts_at ISO-8601 must include a timezone")
        starts_at = int(parsed.timestamp() * 1000)
    else:
        raise ValueError("starts_at must be a timezone-aware ISO-8601 string or epoch milliseconds")
    if starts_at < now_ms - STARTS_AT_GRACE_MS:
        raise ValueError("starts_at is too far in the past")
    return starts_at


def _share_url(instance_id: str) -> tuple[Optional[str], Optional[str]]:
    """会议纪要分享链接；签不出来时返回 ``(None, 原因)``（close 仍成功）。

    #253：只认显式配置的 ``KUNYU_PUBLIC_BASE_URL``（server.share_token.public_base_url），
    **绝不**回退到 ``request.scheme://request.host``——从内网/回环签发会把
    ``127.0.0.1:8010`` 发给客户，链接必然打不开。缺配置不签发并点名缺的配置。
    """
    try:
        from server.share_token import mint_share_token, public_base_url  # noqa: PLC0415
    except Exception:  # noqa: BLE001 — 模块缺失/损坏都降级：收尾不能因分享链接失败
        logger.warning("[MEETING] share_token module unavailable; share_url omitted",
                       exc_info=True)
        return None, "share_token 模块不可用"
    base = public_base_url()
    if not base:
        logger.warning("[MEETING] share_url omitted: KUNYU_PUBLIC_BASE_URL "
                       "未配置或不是 http(s) 绝对地址；不回退请求 Host")
        return None, "KUNYU_PUBLIC_BASE_URL 未配置"
    try:
        token = mint_share_token(instance_id)
    except Exception:  # noqa: BLE001
        logger.warning("[MEETING] mint share token failed: %s", instance_id, exc_info=True)
        return None, "分享 token 签发失败"
    if not token:
        return None, "KUNYU_MINUTES_SHARE_KEY 未配置"
    return base.rstrip("/") + _SHARE_HTML + "?t=" + quote(str(token), safe=""), None


def _registry(request: web.Request) -> MeetingRegistry:
    return request.app[REGISTRY_KEY]


async def _reconcile_orphan(request: web.Request, registry: MeetingRegistry):
    """#261：记录是 live/closing 但 runner 已经没了 → 先收盘，免得永久 409。"""
    from host.runner import runner  # noqa: PLC0415
    return await asyncio.to_thread(meeting_reconcile.reconcile, registry,
                                   brain=getattr(runner, "brain", None))


async def _rtc_close(app: web.Application, instance_id: str) -> None:
    rtc = app.get("rtc_manager")
    if rtc is None or not hasattr(rtc, "close_program_session"):
        return
    try:
        await rtc.close_program_session(instance_id)
    except Exception:
        logger.warning("[MEETING] close_program_session failed: %s", instance_id, exc_info=True)


# ── 自动开局调度器 ──────────────────────────────────────────
class MeetingAutoStarter:
    """``starts_at`` 到点自动开局：后台 ticker + registry CAS 领取。

    只处理 ``state=starting`` 且 ``starts_at <= now`` 的预约；领取成功后复用人工
    ``start`` 的启动序列（``ensure_program_session`` → ``runner.start`` → ``activate``），
    成功发布 ``running=true, state="discussing", phase=None``。失败保留预约（仍
    ``starting``）并按退避重试，到上限置 ``auto_start_paused``（人工 start 仍可用）。

    无媒体首帧也允许开局，用「仅播放（不听会）」等价参数：``mode=loopback``、
    ``capture=none``（不打开任何音频设备；150 无声卡），主持人照常播报；之后
    人工在 ``host.html`` 点「恢复听会」即可接管收音。

    生命周期由 ``setup_meeting_routes`` 挂到 app startup/cleanup；未装会议路由的
    ``scripts/rehearsal_server.py`` 不会创建本类，不受影响。
    """

    def __init__(self, app: web.Application, registry: Optional[MeetingRegistry] = None, *,
                 clock: Optional[Any] = None, interval: Optional[float] = None,
                 claim_ttl_ms: Optional[int] = None,
                 retry_sec: Optional[float] = None,
                 max_attempts: Optional[int] = None) -> None:
        self.app = app
        self.registry = registry if registry is not None else app[REGISTRY_KEY]
        registry_clock = getattr(self.registry, "clock", None)
        self.clock = clock or (registry_clock if callable(registry_clock) else time.time)
        self.interval = max(0.2, float(
            interval if interval is not None
            else _env_float("KUNYU_MEETING_AUTOSTART_INTERVAL_SEC", AUTOSTART_INTERVAL_SEC)))
        self.claim_ttl_ms = int(claim_ttl_ms if claim_ttl_ms is not None
                                else _env_float("KUNYU_MEETING_START_CLAIM_TTL_SEC", 60) * 1000)
        self.retry_sec = max(0.0, float(
            retry_sec if retry_sec is not None
            else _env_float("KUNYU_MEETING_AUTOSTART_RETRY_SEC", AUTOSTART_RETRY_SEC)))
        self.max_attempts = int(max_attempts if max_attempts is not None
                                else _env_int("KUNYU_MEETING_AUTOSTART_MAX_ATTEMPTS",
                                              AUTOSTART_MAX_ATTEMPTS))
        self._task: Optional[asyncio.Task] = None

    # ── 生命周期 ────────────────────────────────────────────
    async def on_startup(self, app: web.Application) -> None:
        if self._task is not None and not self._task.done():
            return
        self._task = asyncio.create_task(self._loop(), name="meeting-autostart")

    async def on_cleanup(self, app: web.Application) -> None:
        task, self._task = self._task, None
        if task is None:
            return
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

    async def _loop(self) -> None:
        logger.info("[MEETING] autostart ticker started interval=%.2fs ttl=%.0fs max_attempts=%s",
                    self.interval, self.claim_ttl_ms / 1000.0, self.max_attempts)
        while True:
            try:
                result = await self.tick()
                if result.get("action") in ("started", "failed", "canceled", "already-live"):
                    logger.info("[MEETING] autostart %s", result)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 — tick 自身异常不能停掉调度
                logger.exception("[MEETING] autostart tick failed")
            await asyncio.sleep(self.interval)

    # ── 单次 tick ───────────────────────────────────────────
    async def tick(self) -> Dict[str, Any]:
        """扫一场活动会议；到期、可领取则开局一次。返回动作摘要（测试/日志用）。"""
        record = await asyncio.to_thread(self.registry.active)
        if record is None or record.get("state") != "starting":
            return {"action": "idle"}
        instance_id = record.get("instance_id")
        starts_at = record.get("starts_at")
        if starts_at is None:
            return {"action": "idle"}
        now_ms = int(self.clock() * 1000)
        if int(starts_at) > now_ms:
            return {"action": "waiting", "instance_id": instance_id,
                    "starts_at": int(starts_at)}
        token = "auto-" + uuid.uuid4().hex
        claimed = self.registry.claim_start(instance_id, token=token,
                                            ttl_ms=self.claim_ttl_ms)
        if claimed is None:
            # 别的开局者在领取 / 人工已开局 / 失败退避中 / 记录已不是 starting。
            return {"action": "skipped", "instance_id": instance_id,
                    "reason": "claim-held-or-backoff"}
        return await self._start_claimed(claimed, token)

    async def _start_claimed(self, record: Dict[str, Any], token: str) -> Dict[str, Any]:
        instance_id = record["instance_id"]
        rtc = self.app.get("rtc_manager")
        if rtc is None or not hasattr(rtc, "ensure_program_session"):
            return self._fail(record, token, "programme session support missing")

        # 舞台/观众已连着的节目会话优先复用（与人工 start 一致）；没有才新建。
        current = None
        getter = getattr(rtc, "current_program_session", None)
        if callable(getter):
            try:
                current = getter()
            except Exception:  # noqa: BLE001
                current = None
        program_session_id = current or record.get("program_session_id") or instance_id
        created_program = not bool(current)
        try:
            await rtc.ensure_program_session(program_session_id)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[MEETING] autostart ensure_program_session failed: %s",
                           instance_id, exc_info=True)
            if created_program:
                await _rtc_close(self.app, program_session_id)
            return self._fail(record, token, exc)

        async with self.app[LIFECYCLE_LOCK]:
            return await self._activate_claimed(record, token, program_session_id, created_program)

    async def _activate_claimed(self, record, token, program_session_id, created_program):
        instance_id = record["instance_id"]
        # ensure 期间被 close/人工取消：绝不把已取消的预约起成 live。
        fresh = self.registry.get(instance_id)
        active = self.registry.active()
        if (fresh is None or fresh.get("state") != "starting"
                or (active and active["instance_id"] != instance_id)):
            if created_program and (active or {}).get("program_session_id") != program_session_id:
                await _rtc_close(self.app, program_session_id)
            self.registry.release_start_claim(instance_id, token=token)
            logger.info("[MEETING] autostart canceled before runner: %s", instance_id)
            return {"action": "canceled", "instance_id": instance_id}

        starts_at = fresh.get("starts_at")
        now_ms = int(self.clock() * 1000)
        if starts_at is not None and int(starts_at) > now_ms:
            # 领取后被改到未来（reschedule）：让位，别按旧时间开局；下一 tick 再按新时间。
            if created_program and (active or {}).get("program_session_id") != program_session_id:
                await _rtc_close(self.app, program_session_id)
            self.registry.release_start_claim(instance_id, token=token)
            logger.info("[MEETING] autostart rescheduled in flight: %s starts_at=%s",
                        instance_id, int(starts_at))
            return {"action": "waiting", "instance_id": instance_id,
                    "starts_at": int(starts_at)}

        from host.runner import runner  # noqa: PLC0415

        try:
            status = await asyncio.to_thread(
                runner.start,
                program_session_id,
                record.get("agenda"),
                "loopback",
                None,
                None,
                instance_id,
                capture="none",  # 仅播放：无音频设备也允许开局，主持人照常播报
                event=record.get("event") or {},
                start_at=0,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("[MEETING] autostart runner.start failed: %s", instance_id, exc_info=True)
            if created_program:
                await _rtc_close(self.app, program_session_id)
            return self._fail(record, token, exc)

        try:
            live = self.registry.activate(instance_id,
                                          program_session_id=program_session_id,
                                          agenda=record.get("agenda"),
                                          claim_token=token)
        except ValueError as exc:
            fresh = self.registry.get(instance_id)
            if fresh is not None and fresh.get("state") == "live":
                # 人工先到/上一轮已开局：runner.start 只是续跑，不能再 stop 误杀。
                self.registry.release_start_claim(instance_id, token=token)
                logger.info("[MEETING] autostart already live instance=%s", instance_id)
                return {"action": "already-live", "instance_id": instance_id}
            try:
                await asyncio.to_thread(runner.stop)
            except Exception:  # noqa: BLE001
                logger.warning("[MEETING] autostart runner.stop failed after activate conflict:",
                               exc_info=True)
            if created_program:
                await _rtc_close(self.app, program_session_id)
            self.registry.release_start_claim(instance_id, token=token)
            logger.warning("[MEETING] autostart canceled after runner: %s (%s)", instance_id, exc)
            return {"action": "canceled", "instance_id": instance_id}

        await _publish_meeting(self.app, live, running=True, state="discussing", phase=None)
        logger.info("[MEETING] autostart live instance=%s starts_at=%s program=%s",
                    instance_id, record.get("starts_at"), program_session_id)
        return {"action": "started", "instance_id": instance_id,
                "program_session_id": program_session_id, "status": status}

    def _fail(self, record: Dict[str, Any], token: str, error: Any) -> Dict[str, Any]:
        instance_id = record["instance_id"]
        attempts = int(record.get("auto_start_attempts") or 0) + 1
        delay = min(self.retry_sec * attempts, 60.0)
        now_ms = int(self.clock() * 1000)
        updated = self.registry.note_start_failure(
            instance_id, token=token, error=error,
            next_at=now_ms + int(delay * 1000), max_attempts=self.max_attempts)
        if updated is None:
            return {"action": "skipped", "instance_id": instance_id, "reason": "claim-lost"}
        paused = bool(updated.get("auto_start_paused"))
        logger.warning("[MEETING] autostart failed instance=%s attempt=%s paused=%s next=%s: %s",
                       instance_id, updated.get("auto_start_attempts"), paused,
                       updated.get("auto_start_next_at"), error)
        return {"action": "failed", "instance_id": instance_id,
                "attempt": updated.get("auto_start_attempts"), "paused": paused,
                "next_at": updated.get("auto_start_next_at"), "error": str(error)}


# ── 生命周期 ────────────────────────────────────────────────
async def prepare(request: web.Request) -> web.Response:
    """预约一场会议（state=starting）：只落状态/预约时间，不起 runner。

    无活动会议 → 新建 instance；已有 starting → 幂等更新（可反复点/改时间）；
    已有 live/closing → 409。starts_at 统一收/发 epoch 毫秒。
    """
    if not _authorized(request):
        return _unauthorized()
    try:
        params = await _json_object(request)
    except web.HTTPRequestEntityTooLarge:
        raise
    except Exception:
        return _error("invalid", "invalid JSON", 400)
    try:
        event, agenda, event_id = _parse_show_inputs(params)
    except ValueError as exc:
        return _error("invalid", str(exc), 400)
    try:
        title = _parse_title(params)
    except ValueError as exc:
        return _error("invalid", str(exc), 400)
    try:
        host = _parse_host(params)
    except ValueError as exc:
        return _error("invalid", str(exc), 400)
    try:
        starts_at = _parse_starts_at(params.get("starts_at"), int(time.time() * 1000))
    except ValueError as exc:
        return _error("invalid", str(exc), 400)

    registry = _registry(request)
    active = registry.active()
    if active is not None and active.get("state") != "starting":
        closed = await _reconcile_orphan(request, registry)
        if closed is not None:
            active = registry.active()
    if active is not None and active.get("state") != "starting":
        return _error("invalid", "meeting already live: " + active["instance_id"], 409)
    try:
        record = registry.prepare(
            instance_id=active["instance_id"] if active is not None else None,
            event_id=event_id,
            title=title,
            starts_at=starts_at,
            agenda=agenda,
            event=event,
            host=host,
        )
    except ValueError as exc:
        return _error("invalid", str(exc), 409)

    await _publish_meeting(request.app, record, running=False,
                           state="starting", phase="starting")
    logger.info("[MEETING] prepared instance=%s starts_at=%s title=%s host=%s",
                record["instance_id"], record.get("starts_at"), record.get("title"),
                record.get("host"))
    return _ok({"instance_id": record["instance_id"], "phase": "starting",
                "starts_at": record.get("starts_at"), "title": record.get("title"),
                "host": record.get("host"), "meeting": record})


async def reschedule(request: web.Request) -> web.Response:
    """改期：只改权威记录里的 ``starts_at``，观众倒计时与自动开局读同一条记录。

    同一张 ``instance_id`` 就地更新，不新建会议；已取消的会可改期恢复为计划中。
    自动开局 ticker 每次 tick 都读盘，所以旧时间立即作废、新时间到点生效；在途
    领取会在激活锁内复核 ``starts_at``，不会按旧时间提前开局。
    """
    if not _authorized(request):
        return _unauthorized()
    try:
        params = await _json_object(request)
    except web.HTTPRequestEntityTooLarge:
        raise
    except Exception:
        return _error("invalid", "invalid JSON", 400)
    try:
        instance_id = validate_instance_id(str(params.get("instance_id") or ""))
    except ValueError as exc:
        return _error("invalid", str(exc), 400)
    if params.get("starts_at") is None:
        return _error("invalid", "starts_at is required", 400)
    try:
        starts_at = _parse_starts_at(params.get("starts_at"), int(time.time() * 1000))
        actor = _parse_actor(params)
        reason = _parse_reason(params)
    except ValueError as exc:
        return _error("invalid", str(exc), 400)

    registry = _registry(request)
    async with request.app[LIFECYCLE_LOCK]:
        record = registry.get(instance_id)
        if record is None:
            return _error("not_found", "会议实例不存在", 404)
        state = record.get("state")
        if state in ("live", "closing"):
            return _error("invalid", "会议正在进行，请先结束会议再改期", 409)
        if state not in ("starting", "cancelled"):
            return _error("invalid", "会议已结束，不能改期", 409)
        previous_starts_at = record.get("starts_at")
        try:
            updated = registry.reschedule(instance_id, starts_at=starts_at,
                                          actor=actor, reason=reason)
        except ValueError as exc:
            return _error("invalid", str(exc), 409)
        await _publish_meeting(request.app, updated, running=False,
                               state="starting", phase="starting")
        _audit_mutation(request.app, "meeting_rescheduled", updated,
                        actor=updated.get("rescheduled_by") or actor,
                        reason=updated.get("rescheduled_reason") or reason,
                        extra={"previous_starts_at": previous_starts_at,
                               "starts_at": updated.get("starts_at")})
        logger.info("[MEETING] rescheduled instance=%s starts_at=%s previous=%s actor=%s",
                    instance_id, updated.get("starts_at"), previous_starts_at, actor)
        return _ok({"instance_id": instance_id, "state": updated.get("state"),
                    "starts_at": updated.get("starts_at"),
                    "previous_starts_at": previous_starts_at,
                    "meeting": updated})


async def cancel(request: web.Request) -> web.Response:
    """取消未开始的会：``starting`` → ``cancelled``，自动开局与倒计时同时失效。

    已 live/closing 的会拒绝（409，要求先 close）：不允许把正在进行的会标成取消。
    重复取消幂等返回原记录；取消后再 reschedule 可恢复为计划中。
    """
    if not _authorized(request):
        return _unauthorized()
    try:
        params = await _json_object(request)
    except web.HTTPRequestEntityTooLarge:
        raise
    except Exception:
        return _error("invalid", "invalid JSON", 400)
    try:
        instance_id = validate_instance_id(str(params.get("instance_id") or ""))
        actor = _parse_actor(params)
        reason = _parse_reason(params)
    except ValueError as exc:
        return _error("invalid", str(exc), 400)

    registry = _registry(request)
    async with request.app[LIFECYCLE_LOCK]:
        record = registry.get(instance_id)
        if record is None:
            return _error("not_found", "会议实例不存在", 404)
        state = record.get("state")
        if state == "cancelled":
            return _ok({"instance_id": instance_id, "state": "cancelled",
                        "meeting": record, "already_cancelled": True})
        if state in ("live", "closing"):
            return _error("invalid", "会议正在进行，请先结束会议再取消", 409)
        if state != "starting":
            return _error("invalid", "会议已结束，不能取消", 409)
        try:
            updated = registry.cancel(instance_id, actor=actor, reason=reason)
        except ValueError as exc:
            return _error("invalid", str(exc), 409)
        await _publish_meeting(request.app, updated, running=False,
                               state="cancelled", phase=None)
        _audit_mutation(request.app, "meeting_cancelled", updated,
                        actor=updated.get("cancelled_by") or actor,
                        reason=updated.get("cancelled_reason") or reason)
        logger.info("[MEETING] cancelled instance=%s starts_at=%s actor=%s reason=%s",
                    instance_id, updated.get("starts_at"), actor, reason)
        return _ok({"instance_id": instance_id, "state": "cancelled",
                    "meeting": updated})


async def start(request: web.Request) -> web.Response:
    if not _authorized(request):
        return _unauthorized()
    try:
        params = await _json_object(request)
    except web.HTTPRequestEntityTooLarge:
        raise
    except Exception:
        return _error("invalid", "invalid JSON", 400)

    try:
        event, agenda, event_id = _parse_show_inputs(params)
    except ValueError as exc:
        return _error("invalid", str(exc), 400)
    try:
        start_at = int(params.get("start_at") or 0)
    except (TypeError, ValueError):
        return _error("invalid", "start_at must be an integer", 400)
    try:
        host = _parse_host(params)
    except ValueError as exc:
        return _error("invalid", str(exc), 400)

    sessionid = params.get("sessionid")
    legacy = bool(sessionid)
    registry = _registry(request)
    rtc = request.app.get("rtc_manager")
    if rtc is None or not hasattr(rtc, "ensure_program_session"):
        return _error("unavailable", "programme session support missing", 503)
    record: Optional[Dict[str, Any]] = None
    program_session_id = ""
    created_program = False
    prepared = False
    if legacy:
        try:
            instance_id = validate_instance_id(str(sessionid))
        except ValueError as exc:
            return _error("invalid", str(exc), 400)
        program_session_id = instance_id
        async with request.app[LIFECYCLE_LOCK]:
            existing = registry.get(instance_id)
        if existing is not None:
            if existing.get("state") != "live":
                return _error("invalid", "meeting instance is not live", 409)
            record = existing
            program_session_id = existing.get("program_session_id") or instance_id
    else:
        async with request.app[LIFECYCLE_LOCK]:
            active = registry.active()
            if active is not None and active.get("state") != "starting":
                closed = await _reconcile_orphan(request, registry)
                if closed is not None:
                    active = registry.active()
        if active is not None and active.get("state") != "starting":
            return _error("invalid", "meeting already live: " + active["instance_id"], 409)
        if active is not None:
            # prepare 过的会议：复用同一 instance_id；观众屏/舞台页若已连节目，沿用那一路。
            instance_id = active["instance_id"]
            current = getattr(rtc, "current_program_session", lambda: None)()
            program_session_id = current or active.get("program_session_id") or instance_id
            created_program = not bool(current)
            prepared = True
        else:
            # 会议身份每场都是新的；节目会话可以复用舞台页已经连着的那一路。
            # 这样收场后舞台页/观众屏不黑屏，下一场也换新的 meeting UUID。
            instance_id = uuid.uuid4().hex
            current = getattr(rtc, "current_program_session", lambda: None)()
            program_session_id = current or instance_id
            created_program = not bool(current)

    if event_id and event_id != instance_id:
        try:
            from host.kb.pack_db import clone_pack  # noqa: PLC0415
            clone_pack(event_id, instance_id)
        except Exception:  # noqa: BLE001
            logger.warning("[MEETING] clone event KB pack failed: %s -> %s",
                           event_id, instance_id, exc_info=True)

    claim_token: Optional[str] = None
    if prepared:
        # 与自动开局调度器共用同一 CAS 领取：谁先领谁开局，另一方 409，不双启。
        claim_token = "manual-" + uuid.uuid4().hex
        if registry.claim_start(instance_id, token=claim_token, manual=True) is None:
            return _error("invalid", "meeting start already in progress: " + instance_id, 409)

    def _release_claim() -> None:
        if claim_token is not None:
            registry.release_start_claim(instance_id, token=claim_token)

    try:
        await rtc.ensure_program_session(program_session_id)
    except Exception as exc:
        logger.warning("[MEETING] ensure_program_session failed: %s error=%s",
                       program_session_id, _error_summary(exc))
        if created_program:
            await _rtc_close(request.app, program_session_id)
        if prepared or record is None:
            await _finalize_failed_start(instance_id, error=exc)
        _release_claim()
        return _error("internal", "failed to prepare programme session", 500)

    # Never hold the host lock during media preparation: cancellation of a
    # reservation, status reads and manual stop must stay available.
    async with request.app[LIFECYCLE_LOCK]:
        active = registry.active()
        if ((active and active["instance_id"] != instance_id)
                or (prepared and (not active or active["state"] != "starting"))
                or (record and not active)):
            _release_claim()
            if created_program and (active or {}).get("program_session_id") != program_session_id:
                await _rtc_close(request.app, program_session_id)
            return _error("invalid", "meeting changed during start", 409)

        from host.runner import runner  # noqa: PLC0415

        try:
            status = await asyncio.to_thread(
                runner.start,
                program_session_id,
                agenda,
                params.get("mode") or "loopback",
                params.get("wav_path"),
                params.get("device"),
                instance_id,  # 第 6 个位置参数 = meeting_id（会议身份，不等于节目会话）
                capture=params.get("capture") or "server",
                event=event or {},
                start_at=start_at,
            )
        except ValueError as exc:
            if created_program:
                await _rtc_close(request.app, program_session_id)
            if prepared or record is None:
                await _finalize_failed_start(instance_id, error=exc)
            _release_claim()
            logger.warning("[MEETING] start rejected instance=%s error=%s",
                           instance_id, _error_summary(exc))
            return _error("invalid", _error_summary(exc), 400)
        except (TimeoutError, asyncio.TimeoutError) as exc:
            if created_program:
                await _rtc_close(request.app, program_session_id)
            if prepared or record is None:
                await _finalize_failed_start(instance_id, error=exc)
            _release_claim()
            logger.warning("[MEETING] start timed out instance=%s error=%s",
                           instance_id, _error_summary(exc))
            return _error("unavailable", "meeting start timed out", 504,
                          detail=_error_summary(exc))
        except Exception as exc:
            detail = getattr(exc, "detail", None)
            if created_program:
                await _rtc_close(request.app, program_session_id)
            if prepared or record is None:
                await _finalize_failed_start(instance_id, error=detail or exc)
            _release_claim()
            if getattr(exc, "code", None) == "asr_unavailable":
                logger.warning("[MEETING] start failed instance=%s error=%s",
                               instance_id, detail or _error_summary(exc))
                return _error("asr_unavailable", str(exc), 502,
                              detail=detail or _error_summary(exc))
            logger.warning("[MEETING] start failed instance=%s error=%s",
                           instance_id, _error_summary(exc))
            return _error("internal", _error_summary(exc), 500)

        if prepared:
            try:
                record = registry.activate(instance_id, program_session_id=program_session_id,
                                           agenda=agenda, claim_token=claim_token,
                                           host=host)
            except ValueError:
                # 并发冲突：盘上已是 live 就沿用；否则不留半启动的会议。
                existing = registry.get(instance_id)
                if existing is None or existing.get("state") != "live":
                    try:
                        await asyncio.to_thread(runner.stop)
                    except Exception:
                        logger.warning("[MEETING] runner.stop failed after activate conflict:",
                                       exc_info=True)
                    if created_program:
                        await _rtc_close(request.app, program_session_id)
                    _release_claim()
                    return _error("invalid", "meeting instance is not starting", 409)
                record = existing
                _release_claim()
        elif record is None:
            try:
                record = registry.create(
                    event_id=event_id,
                    instance_id=instance_id,
                    program_session_id=program_session_id,
                    agenda=agenda,
                    host=host,
                )
            except ValueError:
                # 并发重复：以盘上记录为准；非 live 视作冲突，且不留半启动的会议。
                existing = registry.get(instance_id)
                if existing is None or existing.get("state") != "live":
                    try:
                        await asyncio.to_thread(runner.stop)
                    except Exception:
                        logger.warning("[MEETING] runner.stop failed after create conflict:",
                                       exc_info=True)
                    if created_program:
                        await _rtc_close(request.app, program_session_id)
                    return _error("invalid", "meeting instance already exists", 409)
                record = existing

        logger.info("[MEETING] started instance=%s event=%s legacy=%s prepared=%s",
                    instance_id, record.get("event_id"), legacy, prepared)
        await _publish_meeting(request.app, record, running=True, state="discussing", phase=None)
        return _ok({"instance_id": instance_id, "sessionid": program_session_id,
                    "meeting": record, "status": status})


async def _finalize_closed_meeting_metrics(app: web.Application,
                                           record: Dict[str, Any]) -> None:
    """#870：收尾即记 meeting_sli（权威起止），不等 60 秒采样轮询。"""
    try:
        from server import metrics_store  # noqa: PLC0415
        brain = None
        try:
            from host.runner import runner as host_runner  # noqa: PLC0415
            candidate = getattr(host_runner, "brain", None)
            if (candidate is not None
                    and getattr(candidate, "meeting_id", None) == record.get("instance_id")):
                brain = candidate
        except Exception:  # noqa: BLE001
            brain = None
        await asyncio.to_thread(metrics_store.finalize_from_record, record,
                                brain=brain, reason="publish_closed")
    except Exception:  # noqa: BLE001
        logger.debug("[MEETING] finalize closed meeting metrics failed", exc_info=True)


async def _publish_meeting(app: web.Application, record: Dict[str, Any],
                          *, running: bool, state: Optional[str] = None,
                          phase: Optional[str] = None,
                          share_url: Optional[str] = None) -> None:
    """把服务端会议实例同步到 ShowState / 所有 display；失败不影响会议。

    ``phase``：starting 时为 "starting"，开局/收尾清成 None（供观众屏判断预约态）。
    """
    if state == "closed":
        await _finalize_closed_meeting_metrics(app, record)
    try:
        from server.show_routes import ACK_TIMEOUT_SEC, SHOW_STATE, SHOW_STAGE  # noqa: PLC0415
        show_state = app.get(SHOW_STATE)
        if show_state is not None:
            if state == "closed":
                current = getattr(show_state, "meeting_instance_id", lambda: None)()
                if current and current != record.get("instance_id"):
                    return  # archive the old meeting, never overwrite a newer display
            payload = {
                "running": running,
                "state": state,
                "phase": phase,
                "share_url": share_url,
                "instance_id": record.get("instance_id"),
                "event_id": record.get("event_id"),
                "program_session_id": record.get("program_session_id"),
                "started_at": record.get("started_at"),
                "starts_at": record.get("starts_at"),
                "ended_at": record.get("ended_at"),
                "title": record.get("title"),
            }
            show_state.update_meeting(payload)
            bridge = app.get(SHOW_STAGE)
            if bridge is not None:
                await asyncio.wait_for(bridge.broadcast_state(), timeout=ACK_TIMEOUT_SEC)
    except Exception:  # noqa: BLE001
        logger.warning("[MEETING] publish to ShowState failed", exc_info=True)


async def close(request: web.Request) -> web.Response:
    if not _authorized(request):
        return _unauthorized()
    try:
        params = await _json_object(request)
    except web.HTTPRequestEntityTooLarge:
        raise
    except Exception:
        return _error("invalid", "invalid JSON", 400)
    try:
        instance_id = validate_instance_id(str(params.get("instance_id")
                                              or params.get("meeting_key") or ""))
    except ValueError as exc:
        return _error("invalid", str(exc), 400)

    async with request.app[LIFECYCLE_LOCK]:
        return await _close_instance(request, instance_id)


async def _close_instance(request: web.Request, instance_id: str) -> web.Response:
    registry = _registry(request)
    record = registry.get(instance_id)
    if record is None:
        return await _close_residual_row(request, instance_id)
    if record.get("state") not in ACTIVE_STATES:
        return _error("invalid", "meeting instance is already closed", 409)

    from host.runner import runner  # noqa: PLC0415

    status: Optional[Dict[str, Any]] = None
    if record.get("state") == "starting":
        # 取消准备：没起过 runner，直接关记录，避免 runner.stop 对空会报错。
        status = {"running": False}
    else:
        owner = getattr(runner, "brain", None)
        owner_id = getattr(owner, "meeting_id", None)
        if isinstance(owner_id, str) and owner_id and owner_id != instance_id:
            return _error("conflict", "会议已变化，请重新确认", 409)
        try:
            status = await asyncio.to_thread(runner.stop)
        except Exception as exc:
            logger.warning("[MEETING] runner.stop failed: %s", _error_summary(exc))
            return _error("internal", str(exc), 500)
        if (getattr(runner, "brain", None) is not owner
                or getattr(owner, "state", None) in ("discussing", "closing")):
            return _error("conflict", "会议已变化或尚未结束，请刷新确认", 409)
    # 会议结束不等于把大屏关掉：节目会话保留给舞台页 idle/预览，下一场会议
    # 会用新 instance_id 但复用同一路节目；平台/display 按 instance 停止订阅。
    record = registry.close(instance_id)
    share_url, share_omitted = _share_url(instance_id)
    logger.info("[MEETING] closed instance=%s state=%s share_url=%s",
                instance_id, record.get("state"),
                "issued" if share_url else "omitted:" + str(share_omitted))
    await _publish_meeting(request.app, record, running=False, state="closed",
                           phase=None, share_url=share_url)
    data = {"instance_id": instance_id, "meeting": record, "status": status,
            "share_url": share_url}
    if share_url is None:
        # 不静默省略：告诉调用方为什么没有链接（缺哪个配置），别让前端猜。
        data["share_url_omitted"] = share_omitted or "share_url 未签发"
    return _ok(data)


def _row_as_meeting(instance_id: str, row: Dict[str, Any]) -> Dict[str, Any]:
    try:
        meta = json.loads(row.get("meta_json") or "{}")
    except ValueError:
        meta = {}
    meeting = {
        "instance_id": str(row.get("meeting_id") or instance_id),
        "meeting_key": row.get("meeting_key"),
        "state": row.get("status") or "closed",
        "title": row.get("title") or None,
        "started_at": row.get("started_at"),
        "ended_at": row.get("ended_at"),
        "residual_row": True,
    }
    if isinstance(meta, dict) and meta.get("ended_reason"):
        meeting["ended_reason"] = meta["ended_reason"]
    return meeting


async def _close_residual_row(request: web.Request, instance_id: str) -> web.Response:
    """#600: a failed start can leave a meetings row with no registry instance."""
    result = await asyncio.to_thread(close_meeting_row_by_ref, instance_id,
                                     ended_reason="manual_close_residual")
    if result is None:
        return _error("not_found", "会议实例不存在", 404, field="instance_id",
                      detail="注册表与会议库都没有这一场")
    keys = result.get("ambiguous")
    if keys:
        return _error("conflict", "该 id 对应多场进行中的会议，请用 meeting_key 指定",
                      409, field="instance_id",
                      detail="candidates: " + ", ".join(keys))
    row = result.get("row") or {}
    closed = bool(result.get("closed"))
    meeting = _row_as_meeting(instance_id, row)
    if closed:
        logger.info("[MEETING] closed residual row instance=%s meeting_key=%s",
                    instance_id, row.get("meeting_key"))
        await _publish_meeting(request.app, meeting, running=False,
                               state="closed", phase=None)
    return _ok({"instance_id": instance_id, "meeting": meeting,
                "status": {"running": False}, "residual_row": True,
                "already_closed": not closed})


async def state(request: web.Request) -> web.Response:
    if not _authorized(request):
        return _unauthorized()
    try:
        instance_id = validate_instance_id(str(request.query.get("instance_id") or ""))
    except ValueError as exc:
        return _error("invalid", str(exc), 400)
    record = _registry(request).get(instance_id)
    if record is None:
        return _error("invalid", "会议实例不存在", 400)

    from host.runner import runner  # noqa: PLC0415

    try:
        status = await asyncio.to_thread(runner.status)
    except Exception:
        logger.warning("[MEETING] runner.status failed:", exc_info=True)
        status = {}
    brain = status.get("brain") if isinstance(status, dict) else None
    brain = brain if isinstance(brain, dict) else {}
    summary = {
        "running": bool((status or {}).get("running")),
        "brain_state": brain.get("state"),
        "sessionid": brain.get("sessionid"),
        "meeting_id": brain.get("meeting_id"),
    }
    return _ok({"instance_id": instance_id, "meeting": record, "runner": summary})


def _strip_scripts(value):
    """递归剥掉议程里的台词脚本字段（#182：未鉴权调用不返回 script）。"""
    if isinstance(value, dict):
        return {key: _strip_scripts(item) for key, item in value.items() if key != "script"}
    if isinstance(value, list):
        return [_strip_scripts(item) for item in value]
    return value


async def list_meetings(request: web.Request) -> web.Response:
    if not _authorized(request):
        return _unauthorized()
    meetings = await asyncio.to_thread(_registry(request).list, 50)
    # 未配置控制令牌时没有“已鉴权调用方”这一概念（内网即可调用），按 #182
    # 的要求剥离台词脚本；配置令牌后由中间件保证只有持令牌者能到这里。
    if not (os.getenv("KUNYU_CONTROL_TOKEN") or os.getenv("EVENT_CONTROL_TOKEN") or "").strip():
        meetings = [_strip_scripts(record) for record in meetings]
    return _ok({"meetings": meetings, "count": len(meetings)})


def setup_meeting_routes(app: web.Application, registry: Optional[MeetingRegistry] = None,
                         *, auto_live: Optional[bool] = None,
                         auto_live_clock: Optional[Any] = None,
                         auto_live_interval: Optional[float] = None) -> None:
    app.setdefault(LIFECYCLE_LOCK, asyncio.Lock())
    app[REGISTRY_KEY] = registry or MeetingRegistry()

    async def _reconcile_on_startup(app: web.Application) -> None:
        # #261：上一进程留下的 live/closing 记录不可能再有 runner（runner 是
        # 进程内的），启动就收盘，避免第一场会就被 409 卡死。
        try:
            closed = await asyncio.to_thread(meeting_reconcile.close_orphans,
                                             app[REGISTRY_KEY])
        except Exception:  # noqa: BLE001 - 对账失败不该拖垮启动
            logger.warning("[MEETING] 启动对账失败:", exc_info=True)
            return
        if closed:
            logger.warning("[MEETING] 启动对账收盘 %d 条 live 记录", len(closed))

    app.on_startup.append(_reconcile_on_startup)
    app.router.add_post("/api/meeting/prepare", prepare)
    app.router.add_post("/api/meeting/start", start)
    app.router.add_post("/api/meeting/close", close)
    app.router.add_post("/api/meeting/reschedule", reschedule)
    app.router.add_post("/api/meeting/cancel", cancel)
    app.router.add_get("/api/meeting/state", state)
    app.router.add_get("/api/meeting/list", list_meetings)
    if auto_live is None:
        auto_live = _env_bool("KUNYU_MEETING_AUTOSTART", True)
    if auto_live:
        starter = MeetingAutoStarter(app, app[REGISTRY_KEY], clock=auto_live_clock,
                                     interval=auto_live_interval)
        app[AUTOSTART_KEY] = starter
        app.on_startup.append(starter.on_startup)
        app.on_cleanup.append(starter.on_cleanup)
        logger.info("[MEETING] autostart enabled interval=%.2fs", starter.interval)
    logger.info("[MEETING] lifecycle routes enabled at /api/meeting/*")
