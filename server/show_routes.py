"""Show Control Plane v1 的 HTTP / WebSocket 路由。

由集成方在 ``server/routes.py`` 的 ``setup_routes(app)`` 里调用
``setup_show_routes(app)``（必须在 ``add_static('/')`` 之前）。

职责：
- ``GET  /api/show/state``      权威状态快照（no-store）
- ``GET  /api/show/preflight``  Go/No-Go 预检
- ``GET  /api/show/audit``      最近审计
- ``GET  /api/show/frame``      舞台最新 JPEG
- ``POST /api/show/command``    幂等命令（revision/租约校验）
- ``POST /api/show/audio``      multipart 音频上送（返回同 command 结果）
- ``GET  /api/show/ws``         舞台 WS（hello/state/command/ack/status/frame/audio）
- ``GET  /api/show/monitor``    编导台音频监看 WS（转发舞台 PCM）

约束：
- 舞台 WS 同一时间只保留一个；新页面接管旧页面（旧页关闭码 4009）。
- 舞台本地动作（avatar_start/stop/reconnect、record_*、captions_clear、
  display_set、audio_set）以 command 下发并等待 2 秒 ack；超时不回滚控制面。
- Program/captions/audio/display 变化通过全量 state 下发；舞台重连时 hello
  里带全量 state，舞台自行对账，不重放历史命令。
- say_text/interrupt 在服务端执行，只投向舞台声明的 sessionid，绝不兜底到
  其他活跃会议会话。
"""
from __future__ import annotations

import asyncio
import hmac
import json
import os
import secrets
import time
import uuid
from typing import Any, Dict, Optional

from aiohttp import web

from server.session_manager import session_manager
from server.show_materials import MaterialReader
from server.show_state import (
    MAX_FRAME_BYTES,
    ShowCommandError,
    ShowState,
)
from utils.logger import logger

ACK_TIMEOUT_SEC = 2.0
MAX_AUDIO_BYTES = 50 * 1024 * 1024
MAX_WS_MSG_BYTES = MAX_FRAME_BYTES * 3

SHOW_STATE = web.AppKey("show_state", ShowState)
SHOW_MATERIALS = web.AppKey("show_materials", MaterialReader)


def _env_token() -> str:
    return (os.getenv("KUNYU_CONTROL_TOKEN") or os.getenv("EVENT_CONTROL_TOKEN") or "").strip()


def _authorized(request: web.Request, ws: bool = False) -> bool:
    token = _env_token()
    if not token:
        return True
    if ws:
        provided = request.query.get("token") or request.headers.get("X-Control-Token", "")
    else:
        provided = request.headers.get("X-Control-Token", "")
    return hmac.compare_digest(str(provided), token)


def _no_store(payload: Dict[str, Any], status: int = 200) -> web.Response:
    return web.json_response(payload, status=status, headers={"Cache-Control": "no-store"})


def _unauthorized() -> web.Response:
    return _no_store({"code": "unauthorized", "message": "invalid control token"}, 401)


def _error_response(err: ShowCommandError) -> web.Response:
    body: Dict[str, Any] = {"code": err.code, "message": err.message}
    if err.data:
        body["data"] = err.data
    return _no_store(body, err.status)


def _int_header(request: web.Request, name: str) -> Optional[int]:
    raw = request.headers.get(name, "").strip()
    if not raw:
        return None
    try:
        return int(raw)
    except ValueError:
        return None


class StageBridge:
    """舞台 WS 注册表 + 命令 ack 等待 + 监看音频转发。"""

    def __init__(self, state: ShowState) -> None:
        self.state = state
        self.stage_ws: Optional[web.WebSocketResponse] = None
        self.media_key = ""
        self.media_viewer = None
        # 舞台页身份（浏览器标签页 sessionStorage 里的 owner_id）：同一个
        # 标签页刷新可接管自己，其他标签页在现役页面关闭前只能待命，避免
        # 随手打开一个 index.html 就把会场大屏踢成“离线”。
        self.stage_owner: Optional[str] = None
        self.pending: Dict[str, Dict[str, Any]] = {}
        self.monitors: set = set()

    # ─── 在线判定 / 下发 ────────────────────────────────────────────
    def online(self) -> bool:
        # “可下发”只要求 WS 连接在：页面被遮挡/冻结时心跳会停，但浏览器
        # 网络线程仍会回 pong。命令实际生效仍由 2 秒 ack 超时兜底。
        ws = self.stage_ws
        return bool(ws is not None and not ws.closed)

    async def attach(self, ws: web.WebSocketResponse, page: Optional[str] = None,
                     owner: Optional[str] = None) -> bool:
        """注册舞台页；返回是否成为主舞台。

        规则（同一时间只有一个可执行舞台）：
        - 没有现役页面：接受；
        - 同一 owner（标签页刷新）：接管自己，旧连接 4009；
        - 不同 owner：现役页面还连着就拒绝新页面（4008 待命），绝不踢会场大屏；
        - 没有 owner 的旧客户端：保持原来的“后到先得”行为。
        """
        owner = (owner or "").strip()[:64] or None
        old = self.stage_ws
        if old is not None and not old.closed and old is not ws:
            old_owner = self.stage_owner
            if owner and old_owner and owner != old_owner:
                logger.info("[SHOW] stage rejected owner=%s page=%s (incumbent owner=%s)",
                            owner, page, old_owner)
                return False
            if owner and not old_owner:
                # 新页面有身份、现役页没有：保护正在播的旧页面。
                logger.info("[SHOW] stage rejected owner=%s page=%s (legacy incumbent online)",
                            owner, page)
                return False
            if not owner and old_owner:
                # 无身份页面不允许挤掉有主舞台。
                logger.info("[SHOW] stage rejected anonymous page=%s (incumbent owner=%s)",
                            page, old_owner)
                return False
            self._fail_pending("舞台页被新页面接管")
            try:
                await old.close(code=4009, message=b"stage taken over")
            except Exception:  # noqa: BLE001
                logger.debug("[SHOW] close old stage ws failed", exc_info=True)
        if self.media_viewer is not None:
            await self.media_viewer.close()
        self.media_key = secrets.token_urlsafe(32)
        self.stage_ws = ws
        self.stage_owner = owner
        self.state.set_stage_online(True, page=page)
        return True

    async def detach(self, ws: web.WebSocketResponse) -> None:
        if self.stage_ws is ws:
            self.media_key = ""
            if self.media_viewer is not None:
                await self.media_viewer.close()
            self.stage_ws = None
            self.stage_owner = None
            self.state.set_stage_online(False)
            self._fail_pending("舞台页已断开")
            logger.info("[SHOW] stage websocket detached page=%s",
                        self.state.snapshot().get("stage", {}).get("page"))

    async def push_state(self, state: Optional[Dict[str, Any]] = None) -> bool:
        ws = self.stage_ws
        if not self.online() or ws is None:
            return False
        payload = state if state is not None else self.state.snapshot()
        try:
            await ws.send_json({"type": "state", "data": payload})
            return True
        except Exception as exc:  # noqa: BLE001
            logger.debug("[SHOW] push state failed: %s", exc)
            self.state.set_stage_online(False)
            self._fail_pending("舞台页发送失败")
            return False

    async def send_command(self, action: str, args: Dict[str, Any],
                           revision: int,
                           timeout: float = ACK_TIMEOUT_SEC) -> Dict[str, Any]:
        if not self.online() or self.stage_ws is None:
            return {"stage_online": False, "delivered": False, "acked": False,
                    "effect_ms": None, "error": None}
        command_id = "cmd-" + uuid.uuid4().hex[:16]
        loop = asyncio.get_running_loop()
        fut: asyncio.Future = loop.create_future()
        started = time.monotonic()
        self.pending[command_id] = {"future": fut, "start": started}
        try:
            await self.stage_ws.send_json({
                "type": "command", "id": command_id, "action": action,
                "args": args, "revision": revision,
            })
        except Exception as exc:  # noqa: BLE001
            self.pending.pop(command_id, None)
            self.state.set_stage_online(False)
            return {"stage_online": False, "delivered": False, "acked": False,
                    "effect_ms": None, "error": str(exc)[:300]}
        try:
            ack = await asyncio.wait_for(fut, timeout=timeout)
            return ack
        except asyncio.TimeoutError:
            return {
                "stage_online": self.state.stage_online(),
                "delivered": True, "acked": False,
                "effect_ms": int((time.monotonic() - started) * 1000),
                "error": "舞台 %d 秒内未确认" % max(1, int(timeout)),
            }
        finally:
            self.pending.pop(command_id, None)

    async def request_reconnect(self, *, reason: str = "",
                                timeout: float = 1.5) -> Dict[str, Any]:
        """让舞台页立刻重建媒体会话（编导台换形象后由服务端调用）。

        这是传输层刷新：不改节目状态、不占编导租约、不写审计。形象热切换后
        服务端会关掉旧 WebRTC 会话，隐藏的舞台标签页不一定会马上自己重连
        （帧看门狗只在可见时运行），现场就会一直停在旧形象，直到有人切到
        那个标签页。由服务端直接下发 avatar_reconnect，换完立即重建画面。
        """
        revision = self.state.snapshot().get("revision")
        revision = int(revision) if isinstance(revision, int) else 0
        return await self.send_command(
            "avatar_reconnect", {"reason": reason} if reason else {}, revision,
            timeout=timeout)

    def resolve_ack(self, msg: Dict[str, Any]) -> None:
        command_id = str(msg.get("id") or "")
        entry = self.pending.pop(command_id, None)
        if entry is None:
            return
        fut = entry["future"]
        if fut.done():
            return
        ok = msg.get("ok", True)
        ok = bool(ok) if ok is not None else True
        effect = msg.get("effect_ms")
        try:
            effect = None if effect is None else max(0, min(int(effect), 60000))
        except (TypeError, ValueError):
            effect = None
        if effect is None:
            effect = int((time.monotonic() - entry["start"]) * 1000)
        result = msg.get("result")
        fut.set_result({
            "stage_online": True,
            "delivered": True,
            "acked": True,
            "effect_ms": effect,
            "error": None if ok else str(msg.get("error") or "舞台执行失败")[:300],
            "result": result if isinstance(result, dict) else None,
        })

    def _fail_pending(self, message: str) -> None:
        for entry in list(self.pending.values()):
            fut = entry.get("future")
            if fut is not None and not fut.done():
                fut.set_result({
                    "stage_online": False, "delivered": True, "acked": False,
                    "effect_ms": None, "error": str(message)[:300],
                })
        self.pending.clear()

    # ─── 监看 ──────────────────────────────────────────────────────
    async def _reconcile_monitors(self) -> None:
        """Prune dead subscribers and publish the first/last monitor transition.

        monitor_active/monitor_seq are independent of the program revision: a
        state push here must be applied by the stage even when revision is
        unchanged (the stage applies monitor_seq separately).
        """
        for ws in list(self.monitors):
            if ws.closed:
                self.monitors.discard(ws)
        changed = self.state.set_monitor_active(bool(self.monitors))
        if changed:
            await self.push_state()

    async def add_monitor(self, ws: web.WebSocketResponse) -> None:
        self.monitors.add(ws)
        await self._reconcile_monitors()

    async def remove_monitor(self, ws: web.WebSocketResponse) -> None:
        self.monitors.discard(ws)
        await self._reconcile_monitors()

    async def broadcast_audio(self, data: Any) -> None:
        if not self.monitors or not isinstance(data, dict):
            return
        payload = {"type": "audio", "data": data}
        removed = False
        for ws in list(self.monitors):
            if ws.closed:
                self.monitors.discard(ws)
                removed = True
                continue
            try:
                await ws.send_json(payload)
            except Exception:  # noqa: BLE001
                self.monitors.discard(ws)
                removed = True
        # A failed/closed final subscriber must turn the tap off even before
        # the route's cleanup runs.
        if removed and not self.monitors:
            await self._reconcile_monitors()


SHOW_STAGE = web.AppKey("show_stage", StageBridge)


def get_show_state(app: web.Application) -> ShowState:
    """集成方/其它模块取权威状态机的唯一入口。"""
    state = app.get(SHOW_STATE)
    if state is None:
        raise RuntimeError("show routes are not initialized")
    return state


# ─── 服务端动作（say_text / interrupt） ───────────────────────────────
def _stage_avatar(request: web.Request) -> tuple:
    """只认舞台页声明的 session；不回退到其他活跃会话。"""
    state = get_show_state(request.app)
    sessionid = state.stage_session_id()
    if not sessionid:
        raise ShowCommandError("舞台页尚未声明会话：请先在舞台页开始连接",
                               409, "unavailable")
    avatar = session_manager.get_session(sessionid)
    if avatar is None:
        raise ShowCommandError("舞台会话不存在：请重新连接画面",
                               409, "unavailable")
    return sessionid, avatar


def _make_effect_executor(request: web.Request):
    app = request.app

    def executor(action: str, args: Dict[str, Any]) -> Dict[str, Any]:
        if action == "interrupt":
            sessionid, avatar = _stage_avatar(request)
            avatar.flush_talk()
            return {"sessionid": sessionid, "type": "interrupt"}
        if action == "say_text":
            sessionid, avatar = _stage_avatar(request)
            text = str(args.get("text") or "").strip()
            kind = str(args.get("type") or "echo").strip().lower()
            if args.get("interrupt"):
                avatar.flush_talk()
            datainfo: Dict[str, Any] = {"kind": "manual"}
            if kind == "echo":
                # 整段 echo 的 text 就是操作者原稿，可以进入舞台资料层；
                # chat 会被 LLM 拆成多个 TTS 片段，片段文本不能当完整原稿。
                datainfo["_display_full"] = True
                avatar.put_msg_txt(text, datainfo)
            else:
                # chat 的 _display_text 是 LLM 流式口播片段（一句一改），不是
                # 整段原稿：标成 _display_partial，舞台资料层据此拒收，避免半段
                # Markdown（标题/列表）一闪而过。字幕仍用 _display_text 原文。
                datainfo["_display_partial"] = True
                llm = app.get("llm_response")
                if llm is None:
                    raise ShowCommandError("LLM 未初始化", 503, "unavailable")
                asyncio.get_running_loop().run_in_executor(
                    None, llm, text, avatar, datainfo
                )
            return {"sessionid": sessionid, "type": kind, "queued": True}
        raise ShowCommandError("不支持的服务端动作：%s" % action, 400, "invalid")

    return executor


# ─── HTTP handlers ──────────────────────────────────────────────────
async def show_state_get(request: web.Request) -> web.Response:
    state = get_show_state(request.app)
    return _no_store({"code": 0, "data": state.snapshot()})


async def show_preflight_get(request: web.Request) -> web.Response:
    state = get_show_state(request.app)
    return _no_store({"code": 0, "data": state.preflight()})


async def show_audit_get(request: web.Request) -> web.Response:
    state = get_show_state(request.app)
    try:
        limit = int(request.query.get("limit") or 100)
    except (TypeError, ValueError):
        limit = 100
    return _no_store({"code": 0, "data": {"items": state.audit_items(limit)}})


async def show_frame_get(request: web.Request) -> web.Response:
    state = get_show_state(request.app)
    blob, ts, size = state.frame()
    if not blob:
        return web.Response(status=404, text="no frame yet",
                            headers={"Cache-Control": "no-store"})
    return web.Response(
        body=blob, content_type="image/jpeg",
        headers={
            "Cache-Control": "no-store",
            "X-Frame-Ts": str(ts or 0),
            "X-Frame-Width": str(size[0]),
            "X-Frame-Height": str(size[1]),
        },
    )


async def show_materials(request: web.Request) -> web.Response:
    """Private desk lookup. No lease, revision, audit entry or stage command."""
    if not _authorized(request):
        return _unauthorized()
    question = None
    if request.method == "POST":
        try:
            payload = await request.json()
        except web.HTTPRequestEntityTooLarge:
            raise
        except ValueError:
            payload = None
        question = payload.get("question") if isinstance(payload, dict) else None
        if not isinstance(question, str) or not 1 <= len(question.strip()) <= 200:
            return _no_store({"code": "invalid", "message": "请输入 1 到 200 字的问题。"}, 400)
        question = question.strip()
    data = await request.app[SHOW_MATERIALS].read(
        question, request.query.get("pack", ""), request.query.get("scope", ""))
    return _no_store({"code": 0, "data": data})


async def show_command_post(request: web.Request) -> web.Response:
    if not _authorized(request):
        return _unauthorized()
    try:
        payload = await request.json()
    except web.HTTPRequestEntityTooLarge:
        raise
    except Exception:  # noqa: BLE001
        return _no_store({"code": "invalid", "message": "invalid JSON"}, 400)
    if not isinstance(payload, dict):
        return _no_store({"code": "invalid", "message": "expected a JSON object"}, 400)
    state = get_show_state(request.app)
    bridge: StageBridge = request.app[SHOW_STAGE]
    try:
        result = await state.execute(payload, deliver=bridge,
                                     executor=_make_effect_executor(request))
    except ShowCommandError as exc:
        return _error_response(exc)
    except Exception as exc:  # noqa: BLE001
        logger.exception("[SHOW] command failed:")
        return _no_store({"code": "internal", "message": str(exc)}, 500)
    return _no_store({"code": 0, "data": result})


async def show_audio_post(request: web.Request) -> web.Response:
    if not _authorized(request):
        return _unauthorized()
    state = get_show_state(request.app)
    bridge: StageBridge = request.app[SHOW_STAGE]
    try:
        revision = _int_header(request, "X-Show-Revision")
        if revision is None:
            raise ShowCommandError("X-Show-Revision header is required",
                                   400, "invalid")
        lease_id = (request.headers.get("X-Show-Lease") or "").strip()
        actor = (request.headers.get("X-Show-Actor") or "").strip() or "anonymous"
        command_id = (request.headers.get("X-Show-Command-Id") or "").strip()
        if not command_id:
            command_id = "audio-" + uuid.uuid4().hex[:16]
        elif len(command_id) > 64:
            raise ShowCommandError("X-Show-Command-Id exceeds 64 chars",
                                   400, "invalid")

        form = await request.post()
        field = form.get("file")
        if field is None or not hasattr(field, "file"):
            for value in form.values():
                if hasattr(value, "file"):
                    field = value
                    break
        if field is None or not hasattr(field, "file"):
            raise ShowCommandError("file is required", 400, "invalid")
        raw = await asyncio.to_thread(field.file.read)
        if not raw:
            raise ShowCommandError("empty file", 400, "invalid")
        if len(raw) > MAX_AUDIO_BYTES:
            raise ShowCommandError("audio file exceeds 50MB", 400, "invalid")

        async def executor(action: str, args: Dict[str, Any]) -> Dict[str, Any]:
            sessionid, avatar = _stage_avatar(request)
            datainfo: Dict[str, Any] = {}
            if hasattr(avatar, "capture_audio_context"):
                datainfo.update(avatar.capture_audio_context())
            # 与 /humanaudio 共用会话锁，保证分块入队不交错；导入放在函数内，
            # 避免 show_routes 在模块导入时反向依赖 server.routes。
            from server.routes import _put_audio_file_serialized
            await asyncio.to_thread(_put_audio_file_serialized, avatar, raw, datainfo)
            return {"sessionid": sessionid, "queued": True, "bytes": len(raw)}

        result = await state.execute({
            "command_id": command_id,
            "expected_revision": revision,
            "actor": actor,
            "lease_id": lease_id,
            "action": "audio_upload",
            "args": {"bytes": len(raw), "filename": getattr(field, "filename", "") or ""},
        }, deliver=bridge, executor=executor, internal=True)
        return _no_store({"code": 0, "data": result})
    except ShowCommandError as exc:
        return _error_response(exc)
    except Exception as exc:  # noqa: BLE001
        logger.exception("[SHOW] audio upload failed:")
        return _no_store({"code": "invalid", "message": str(exc)}, 400)


# ─── WebSocket handlers ─────────────────────────────────────────────
async def show_ws(request: web.Request) -> web.WebSocketResponse:
    role = str(request.query.get("role") or "stage").strip().lower()
    if role != "stage":
        ws = web.WebSocketResponse(heartbeat=20)
        await ws.prepare(request)
        await ws.send_json({"type": "error", "message": "only role=stage is accepted"})
        await ws.close(code=4400, message=b"unexpected role")
        return ws
    if not _authorized(request, ws=True):
        ws = web.WebSocketResponse(heartbeat=20)
        await ws.prepare(request)
        await ws.send_json({"type": "error", "message": "invalid control token"})
        await ws.close(code=4401, message=b"unauthorized")
        return ws

    state = get_show_state(request.app)
    bridge: StageBridge = request.app[SHOW_STAGE]
    ws = web.WebSocketResponse(heartbeat=20, max_msg_size=MAX_WS_MSG_BYTES)
    await ws.prepare(request)
    page = request.query.get("page")
    owner = request.query.get("owner")
    if not await bridge.attach(ws, page=page, owner=owner):
        await ws.send_json({"type": "error",
                            "message": "另一个舞台页正在控制；本页进入待命"})
        await ws.close(code=4008, message=b"stage busy")
        return ws
    hello = {"state": state.snapshot()}
    if owner and request.app.get("rtc_manager") is not None:
        from server.stage_media import enabled
        if enabled():
            hello["media_key"] = bridge.media_key
    await ws.send_json({"type": "hello", "data": hello})
    logger.info("[SHOW] stage websocket connected from %s page=%s owner=%s",
                request.remote, page, owner or "-")

    try:
        async for msg in ws:
            if msg.type != web.WSMsgType.TEXT:
                continue
            try:
                payload = json.loads(msg.data)
            except Exception:  # noqa: BLE001
                continue
            if not isinstance(payload, dict):
                continue
            kind = str(payload.get("type") or "").strip()
            data = payload.get("data")
            if kind == "hello":
                state.update_stage_hello(data if isinstance(data, dict) else {},
                                         page=page)
            elif kind == "status":
                state.update_stage_status(data if isinstance(data, dict) else {})
            elif kind == "caption":
                state.add_caption(data if isinstance(data, dict) else {})
            elif kind == "frame":
                state.set_frame(data if isinstance(data, dict) else {})
            elif kind == "audio":
                await bridge.broadcast_audio(data)
            elif kind == "ack":
                bridge.resolve_ack(payload)
            elif kind == "error":
                logger.warning("[SHOW] stage reported: %s",
                               str(payload.get("message") or "")[:300])
    except (asyncio.CancelledError, ConnectionResetError):
        pass
    finally:
        await bridge.detach(ws)
        logger.info("[SHOW] stage websocket closed")
    return ws


async def show_monitor(request: web.Request) -> web.WebSocketResponse:
    if not _authorized(request, ws=True):
        ws = web.WebSocketResponse(heartbeat=20)
        await ws.prepare(request)
        await ws.send_json({"type": "error", "message": "invalid control token"})
        await ws.close(code=4401, message=b"unauthorized")
        return ws
    bridge: StageBridge = request.app[SHOW_STAGE]
    ws = web.WebSocketResponse(heartbeat=20)
    await ws.prepare(request)
    try:
        # Registration is inside try/finally so cancellation during the first
        # state push cannot leave a phantom monitor behind.
        await bridge.add_monitor(ws)
        async for _msg in ws:
            pass
    except (asyncio.CancelledError, ConnectionResetError):
        pass
    finally:
        await bridge.remove_monitor(ws)
    return ws


def setup_show_routes(app: web.Application, *, state: Optional[ShowState] = None,
                      state_path: Optional[str] = None,
                      audit_path: Optional[str] = None) -> ShowState:
    """注册 Show Control Plane 路由；返回权威状态机。"""
    if state is None:
        state = ShowState(state_path=state_path, audit_path=audit_path)
    app[SHOW_STATE] = state
    app[SHOW_STAGE] = StageBridge(state)
    app[SHOW_MATERIALS] = MaterialReader()
    app.on_cleanup.append(app[SHOW_MATERIALS].close)
    app.router.add_get("/api/show/state", show_state_get)
    app.router.add_get("/api/show/preflight", show_preflight_get)
    app.router.add_get("/api/show/audit", show_audit_get)
    app.router.add_get("/api/show/frame", show_frame_get)
    app.router.add_get("/api/show/materials", show_materials)
    app.router.add_post("/api/show/materials", show_materials)
    app.router.add_post("/api/show/command", show_command_post)
    app.router.add_post("/api/show/audio", show_audio_post)
    app.router.add_get("/api/show/ws", show_ws)
    app.router.add_get("/api/show/monitor", show_monitor)
    if app.get("rtc_manager") is not None:
        from server.stage_media import GATE, StageMediaGate, media_ticket, media_ws
        app[GATE] = StageMediaGate()
        app.router.add_post("/api/show/media-ticket", media_ticket)
        app.router.add_get("/api/show/media", media_ws)
    logger.info("[SHOW] show control routes enabled at /api/show/* "
                "(state=%s audit=%s)",
                getattr(state, "_state_path", None), getattr(state, "_audit_path", None))
    return state
