"""远程编导台（/console.html）的服务端控制通道。

设计目标：投屏/舞台页只负责渲染与媒体连接，工作人员在另一台手机/平板上打开
`/console.html`，通过本模块：

- 查看舞台状态、最近字幕、舞台缩略图（舞台页每 2~3 秒推一张 JPEG，
  不额外建立 WebRTC 会话，不违反“同一时间一路渲染会话”的约束）；
- 向舞台页下发播控动作（大屏、字幕、静音、客屏待机、重连、录制）；
- 直接向舞台会话发播报文本/音频/打断，不需要第二路 WebRTC。

约束：
- 同一时间只允许一个舞台 WebSocket；后连的舞台页接管旧的（关闭码 4009），
  旧页停止重连，避免两个投屏页互相抢控制。
- 控制动作只允许白名单；文本/音频长度有上限。
- 未设置 KUNYU_CONTROL_TOKEN / EVENT_CONTROL_TOKEN 时沿用内网无鉴权行为，
  但 `/api/control/state` 只返回脱敏后的业务状态（不含 sessionid / host 明细）；
  设置后，写接口要求 X-Control-Token，舞台 WS 要求 ?token=。
"""
from __future__ import annotations

import asyncio
import base64
import binascii
import hmac
import json
import os
import re
import time
import uuid
from typing import Any, Dict, Optional

from aiohttp import web

from server.session_manager import session_manager
from utils.logger import logger
from utils.presenter_identity import caption_speaker

CONTROL_HUB = web.AppKey("control_hub", "StageHub")
MAX_TEXT = 6000
MAX_CAPTIONS = 80
MAX_FRAME_BYTES = 512 * 1024
MAX_AUDIO_BYTES = 50 * 1024 * 1024
MAX_AUDIO_HEADER_SLACK = 64 * 1024
AUDIO_CHUNK_BYTES = 64 * 1024
STAGE_STALE_SEC = 12.0
COMMAND_TIMEOUT_SEC = 5.0
_SESSION_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

# 只允许舞台页执行的本地动作；服务端不在这里处理文本/音频（另有专用接口）。
STAGE_ACTIONS = {
    "start_media",
    "stop_media",
    "reconnect_media",
    "record_start",
    "record_stop",
    "bigscreen_enter",
    "bigscreen_exit",
    "captions_set",
    "captions_clear",
    "audio_mute_set",
    "enable_audio",
    "standby_show",
    "standby_hide",
    "ping",
}


class ControlError(Exception):
    """业务错误：由 HTTP 处理函数翻译成 4xx/5xx。"""

    def __init__(self, message: str, status: int = 409):
        super().__init__(message)
        self.status = status


def _env_token() -> str:
    return (os.getenv("KUNYU_CONTROL_TOKEN") or os.getenv("EVENT_CONTROL_TOKEN") or "").strip()


def _authorized(request: web.Request, ws: bool = False) -> bool:
    from server.auth_middleware import token_matches
    return token_matches(request, _env_token())


def _no_store(payload: dict, status: int = 200) -> web.Response:
    return web.json_response(payload, status=status, headers={"Cache-Control": "no-store"})


def _invalid(message: str, status: int = 400) -> web.Response:
    return _no_store({"code": "invalid", "message": str(message)}, status=status)


def _clean(value: Any, depth: int = 0) -> Any:
    """把舞台页上报的任意 JSON 收敛成有界、可序列化的值。"""
    if isinstance(value, bool) or isinstance(value, int):
        return value
    if isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")):
            return None
        return round(value, 4)
    if isinstance(value, str):
        return value[:400]
    if depth >= 2:
        return None
    if isinstance(value, list):
        return [_clean(item, depth + 1) for item in value[:20]]
    if isinstance(value, dict):
        out = {}
        for key, item in list(value.items())[:30]:
            if not isinstance(key, str):
                continue
            cleaned = _clean(item, depth + 1)
            out[key[:80]] = cleaned
        return out
    return None


def _clean_sessionid(value: Any) -> Optional[str]:
    text = str(value or "").strip()
    return text if _SESSION_RE.fullmatch(text) else None


class StageHub:
    def __init__(self) -> None:
        self.stage_ws: Optional[web.WebSocketResponse] = None
        self.stage: Dict[str, Any] = {}
        self.last_seen_mono = 0.0
        self.connected_at: Optional[float] = None
        self.captions: list[Dict[str, Any]] = []
        self.frame_bytes: Optional[bytes] = None
        self.frame_ts: Optional[float] = None
        self.frame_size: tuple[int, int] = (0, 0)
        self.commands: list[Dict[str, Any]] = []
        self.pending: Dict[str, asyncio.Future] = {}
        self.lock = asyncio.Lock()

    # ─── 状态 ───────────────────────────────────────────────
    def _now(self) -> float:
        return time.monotonic()

    def is_online(self) -> bool:
        ws = self.stage_ws
        return bool(ws is not None and not ws.closed
                    and self.last_seen_mono
                    and self._now() - self.last_seen_mono <= STAGE_STALE_SEC)

    def snapshot(self) -> Dict[str, Any]:
        age = None
        if self.last_seen_mono:
            age = round(self._now() - self.last_seen_mono, 2)
        frame_age = None
        if self.frame_ts:
            frame_age = round(max(0.0, time.time() - self.frame_ts), 2)
        return {
            "online": self.is_online(),
            "age_sec": age,
            "connected_at": self.connected_at,
            "state": _clean(self.stage) or {},
            "frame": {
                "available": self.frame_bytes is not None,
                "ts": self.frame_ts,
                "age_sec": frame_age,
                "width": self.frame_size[0],
                "height": self.frame_size[1],
            },
            "captions": [dict(item) for item in self.captions[-40:]],
            "commands": [dict(item) for item in self.commands[-10:]],
        }

    async def attach(self, ws: web.WebSocketResponse, hello: Dict[str, Any]) -> tuple[bool, Dict[str, Any]]:
        """注册舞台页。

        - 旧舞台页在线且已经绑定会议/画面时，空闲页不能把它顶掉（防止误开
          第二个标签页后编导台控制到没有画面的页面）；
        - 新页已经绑定 sessionid，或旧页已离线/无会话时，允许接管。
        """
        async with self.lock:
            old = self.stage_ws
            old_online = self.is_online()
            old_sid = _clean_sessionid(self.stage.get("sessionid"))
            new_sid = _clean_sessionid(hello.get("sessionid"))
            if (old is not None and old is not ws and not old.closed
                    and old_online and old_sid and not new_sid):
                return False, {"reason": "另一个舞台页正在投屏，本页暂不接管编导台"}
            self.stage_ws = ws
            self.stage = _clean(hello) or {}
            sid = _clean_sessionid(hello.get("sessionid"))
            if sid:
                self.stage["sessionid"] = sid
            else:
                self.stage.pop("sessionid", None)
            self.last_seen_mono = self._now()
            self.connected_at = time.time()
            self._fail_pending("舞台页重新注册，旧命令已作废")
        if old is not None and old is not ws and not old.closed:
            try:
                await old.close(code=4009, message=b"stage taken over")
            except Exception:
                logger.debug("[CONTROL] close old stage ws failed", exc_info=True)
        logger.info("[CONTROL] stage attached page=%s session=%s",
                    self.stage.get("page"), self.stage.get("sessionid"))
        return True, self.snapshot()

    async def detach(self, ws: web.WebSocketResponse) -> None:
        async with self.lock:
            if self.stage_ws is ws:
                self.stage_ws = None
                self.last_seen_mono = self._now()
                self._fail_pending("舞台页已断开")
                logger.info("[CONTROL] stage detached page=%s", self.stage.get("page"))

    async def update_status(self, data: Dict[str, Any]) -> None:
        async with self.lock:
            if not isinstance(data, dict):
                return
            cleaned = _clean(data) or {}
            sid = _clean_sessionid(cleaned.get("sessionid"))
            if sid:
                cleaned["sessionid"] = sid
            else:
                cleaned.pop("sessionid", None)
            for key, value in cleaned.items():
                if value is not None:
                    self.stage[key] = value
            self.last_seen_mono = self._now()

    async def add_caption(self, data: Dict[str, Any]) -> None:
        if not isinstance(data, dict):
            return
        text = str(data.get("text") or "").strip()
        if not text:
            return
        try:
            stamp = float(data.get("t") or time.time() * 1000)
        except (TypeError, ValueError):
            stamp = time.time() * 1000
        item = {
            "t": stamp,
            "speaker": caption_speaker(str(data.get("speaker") or "")[:40]),
            "text": text[:1200],
            "final": bool(data.get("final", True)),
        }
        async with self.lock:
            last = self.captions[-1] if self.captions else None
            if (last and last.get("text") == item["text"]
                    and last.get("speaker") == item["speaker"]
                    and abs(last.get("t", 0) - item["t"]) < 5000):
                last["t"] = item["t"]
            else:
                self.captions.append(item)
                if len(self.captions) > MAX_CAPTIONS:
                    del self.captions[:len(self.captions) - MAX_CAPTIONS]

    async def set_frame(self, data: Dict[str, Any]) -> None:
        raw = data.get("jpeg") if isinstance(data, dict) else None
        if not isinstance(raw, str) or not raw:
            return
        if len(raw) > MAX_FRAME_BYTES * 2:
            return
        try:
            blob = base64.b64decode(raw, validate=True)
        except (binascii.Error, ValueError):
            return
        if not blob or len(blob) > MAX_FRAME_BYTES or not blob.startswith(b"\xff\xd8"):
            return
        try:
            width = int(data.get("w") or 0)
            height = int(data.get("h") or 0)
        except (TypeError, ValueError):
            width = height = 0
        if width < 0 or height < 0 or width > 4096 or height > 4096:
            width = height = 0
        async with self.lock:
            self.frame_bytes = blob
            self.frame_ts = time.time()
            self.frame_size = (width, height)

    async def resolve_ack(self, msg: Dict[str, Any]) -> None:
        cid = str(msg.get("id") or "")
        fut = self.pending.pop(cid, None)
        if fut is None or fut.done():
            return
        if msg.get("ok") is False:
            fut.set_exception(ControlError(str(msg.get("error") or "舞台页执行失败"), 409))
        else:
            result = msg.get("result")
            fut.set_result(result if isinstance(result, dict) else {"result": _clean(result)})

    def _fail_pending(self, message: str) -> None:
        for fut in list(self.pending.values()):
            if not fut.done():
                try:
                    fut.set_exception(ControlError(message, 409))
                    # 没有调用方等待的异常也先取回，避免 "never retrieved" 告警
                    fut.add_done_callback(
                        lambda f: None if f.cancelled() else f.exception()
                    )
                except Exception:
                    pass
        self.pending.clear()

    async def dispatch(self, action: str, args: Dict[str, Any]) -> Dict[str, Any]:
        if action not in STAGE_ACTIONS:
            raise ControlError(f"不支持的动作：{action}", 400)
        cleaned = _clean(args or {}) or {}
        if not isinstance(cleaned, dict):
            raise ControlError("args 必须是对象", 400)
        cid = "c-" + uuid.uuid4().hex[:12]
        fut = asyncio.get_running_loop().create_future()
        # Pick the socket and register pending under the same lock as attach/detach:
        # a reconnect cannot slip between the online check and the pending entry.
        async with self.lock:
            ws = self.stage_ws
            if not self.is_online() or ws is None:
                raise ControlError("舞台页没有连上编导台：请先打开 /index.html 并保持页面在线", 409)
            self.pending[cid] = fut
        cmd = {"type": "command", "id": cid, "action": action, "args": cleaned}
        try:
            await ws.send_json(cmd)
        except Exception as exc:  # noqa: BLE001
            self.pending.pop(cid, None)
            raise ControlError(f"向舞台页下发失败：{exc}", 409) from exc
        ok = False
        try:
            result = await asyncio.wait_for(fut, timeout=COMMAND_TIMEOUT_SEC)
            ok = True
            return result or {}
        except asyncio.TimeoutError as exc:
            raise ControlError("舞台页 5 秒内没有响应，请检查舞台页是否卡住", 504) from exc
        finally:
            self.pending.pop(cid, None)
            self.commands.append({
                "t": time.time(),
                "action": action,
                "ok": ok,
                "args": cleaned,
            })
            if len(self.commands) > 30:
                del self.commands[:len(self.commands) - 30]

    def note_command(self, action: str, ok: bool, message: str = "") -> None:
        self.commands.append({
            "t": time.time(),
            "action": action,
            "ok": bool(ok),
            "message": str(message)[:200],
        })
        if len(self.commands) > 30:
            del self.commands[:len(self.commands) - 30]


# ─── 会话 / 会议状态 ──────────────────────────────────────
def _stage_session(hub: StageHub) -> tuple[Optional[str], Any]:
    """只认舞台页声明的会话。

    不做“唯一活跃会话”兜底：舞台页在线但没连接画面时，另一个会议/压测会话
    仍然存在；兜底会把编导台的播报误投到那一路会话。
    """
    sid = _clean_sessionid(hub.stage.get("sessionid"))
    if not sid:
        return None, None
    return sid, session_manager.get_session(sid)


def _session_connected(request: web.Request, sid: str) -> bool:
    rtc = request.app.get("rtc_manager")
    if rtc is None:
        return False
    for pc in getattr(rtc, "pcs_by_session", {}).get(sid, ()):
        if getattr(pc, "connectionState", "") == "connected":
            return True
    return False


def _safe_speaking(avatar: Any) -> bool:
    try:
        return bool(avatar.is_speaking())
    except Exception:
        return False


def _media_snapshot(request: web.Request, hub: StageHub) -> Optional[Dict[str, Any]]:
    sid, avatar = _stage_session(hub)
    if not sid or avatar is None:
        return None
    opt = getattr(avatar, "opt", None)
    stage_state = hub.stage or {}
    recording = stage_state.get("recording")
    if recording is None:
        recording = bool(getattr(avatar, "recording", False))
    return {
        "sessionid": sid,
        "connected": _session_connected(request, sid),
        "speaking": _safe_speaking(avatar),
        "recording": bool(recording),
        "avatar_id": str(getattr(opt, "avatar_id", "") or ""),
        "ref_file": str(getattr(opt, "REF_FILE", "") or ""),
    }


def _sessions_snapshot(request: web.Request) -> list[Dict[str, Any]]:
    items = []
    for sid, avatar in list(session_manager.sessions.items()):
        if avatar is None:
            continue
        opt = getattr(avatar, "opt", None)
        items.append({
            "sessionid": sid,
            "connected": _session_connected(request, sid),
            "speaking": _safe_speaking(avatar),
            "recording": bool(getattr(avatar, "recording", False)),
            "avatar_id": str(getattr(opt, "avatar_id", "") or ""),
            "ref_file": str(getattr(opt, "REF_FILE", "") or ""),
        })
    return items


def _host_snapshot() -> Optional[Dict[str, Any]]:
    """runner.status() 的精简版：只给编导台需要的字段，不塞完整转写。"""
    try:
        from host.runner import runner
        status = runner.status()
    except Exception as exc:  # noqa: BLE001
        logger.debug("[CONTROL] host status unavailable: %s", exc)
        return None
    if not isinstance(status, dict):
        return None
    brain = status.get("brain") if isinstance(status.get("brain"), dict) else {}
    agenda = brain.get("agenda") if isinstance(brain.get("agenda"), list) else []
    current = brain.get("current")
    item_title = ""
    if isinstance(current, int) and 0 <= current < len(agenda) and isinstance(agenda[current], dict):
        item_title = str(agenda[current].get("title") or "")
    transcript = brain.get("transcript") if isinstance(brain.get("transcript"), list) else []
    tail = []
    for entry in transcript[-8:]:
        if isinstance(entry, dict):
            text = str(entry.get("text") or "").strip()
            if text:
                tail.append({
                    "speaker": str(entry.get("speaker") or entry.get("role") or "")[:40],
                    "text": text[:600],
                })
        elif isinstance(entry, str) and entry.strip():
            tail.append({"speaker": "", "text": entry.strip()[:600]})
    return {
        "running": bool(status.get("running")),
        "mode": status.get("mode"),
        "capture": status.get("capture"),
        "started_at": status.get("started_at"),
        "sessionid": status.get("sessionid"),
        "meeting_id": status.get("meeting_id"),
        "asr_connected": bool(status.get("asr_connected")),
        "asr_backend": status.get("asr_backend"),
        "tts_backend": status.get("tts_backend"),
        "source_error": status.get("source_error"),
        "error": status.get("error"),
        "tts_error": status.get("tts_error"),
        "render_audio_only": bool(status.get("render_audio_only")),
        "render_error": status.get("render_error"),
        "state": brain.get("state"),
        "current": current,
        "item_title": item_title,
        "agenda": [_clean(item) for item in agenda[:40]],
        "item_remaining_sec": brain.get("item_remaining_sec"),
        "muted": brain.get("muted"),
        "standby": brain.get("standby"),
        "speaking": brain.get("speaking"),
        "next_title": brain.get("next_title"),
        "partial": brain.get("partial"),
        "transcript_tail": tail,
        "minutes_path": status.get("last_minutes_path"),
    }


def _target_session(request: web.Request) -> tuple[str, Any]:
    hub: StageHub = request.app[CONTROL_HUB]
    sid, avatar = _stage_session(hub)
    if sid and avatar is not None:
        return sid, avatar
    raise ControlError("舞台画面尚未连接：先在舞台页点「开始连接」", 409)


def _without_sessionid(value: Any) -> Any:
    """去掉任意层级里的 sessionid（真实 UUID，可继续撞 /human、/api/rtc/*）。"""
    if isinstance(value, dict):
        return {key: _without_sessionid(item)
                for key, item in value.items() if key != "sessionid"}
    if isinstance(value, list):
        return [_without_sessionid(item) for item in value]
    return value


def _anonymous_view(data: Dict[str, Any]) -> Dict[str, Any]:
    """未配置令牌时的只读投影：保留业务状态，去掉可定位客户端/会议的明细。

    - sessionid（所有层级）：真实 UUID，拿到后可继续撞 /human、/api/rtc/*；
    - host：会议快照，含 meeting_id、纪要路径、转写尾句与内部错误；
    - commands[].message/args：失败原因与下发参数（args 可能含播报原文）。
    """
    out = _without_sessionid(data)
    out.pop("host", None)
    stage = out.get("stage")
    if isinstance(stage, dict):
        commands = stage.get("commands")
        if isinstance(commands, list):
            stage["commands"] = [
                {key: item for key, item in cmd.items() if key not in ("message", "args")}
                if isinstance(cmd, dict) else cmd
                for cmd in commands
            ]
    return out


def _stage_snapshot(app: web.Application) -> Dict[str, Any]:
    """只投影主屏在场状态，不让旧动作、截图或会话跨通道。"""
    from server.show_routes import SHOW_STAGE

    hub: StageHub = app[CONTROL_HUB]
    bridge = app.get(SHOW_STAGE)
    legacy_connected = hub.stage_ws is not None and not hub.stage_ws.closed
    # 新主屏在场时优先，即使它的心跳已过期；只读副屏不占主屏位。
    # 仅在真正有旧通道连接（?show_control=0）或旧版独立部署时回退。
    if bridge is not None and (bridge.stage_ws is not None or not legacy_connected):
        connected = bridge.online()
        online, age = bridge.state.stage_heartbeat() if connected else (False, None)
        stage = {
            "source": "show", "online": online, "age_sec": age, "connected_at": None,
            "state": {}, "captions": [], "commands": [],
            "frame": {"available": False, "ts": None, "age_sec": None, "width": 0, "height": 0},
            "legacy_online": hub.is_online(),
        }
    else:
        connected = legacy_connected
        stage = hub.snapshot()
        stage.update(source="control", legacy_online=stage["online"])

    stale = connected and not stage["online"] and stage["age_sec"] is not None
    stage.update(
        deprecated=True, replacement="/api/show/state", connected=connected, stale=stale,
        status=("disconnected" if not connected else "online" if stage["online"]
                else "stale" if stale else "unknown"),
    )
    return stage


# ─── HTTP handlers ────────────────────────────────────────
async def control_state(request: web.Request) -> web.Response:
    # 旧控制面是 #177 的漏网组（#232）：状态含 sessionid、音色与历史指令失败
    # 原因，必须与控制动作同一套令牌校验；未配令牌时只给脱敏后的业务状态。
    if not _authorized(request):
        return _invalid("invalid control token", 401)
    hub: StageHub = request.app[CONTROL_HUB]
    host = await asyncio.to_thread(_host_snapshot)
    snapshot = _stage_snapshot(request.app)
    data = {
        "time": time.time(),
        "stage": snapshot,
        "media": _media_snapshot(request, hub) if snapshot["source"] == "control" else None,
        "sessions": _sessions_snapshot(request),
        "host": host,
    }
    if not _env_token():
        data = _anonymous_view(data)
    return _no_store({"code": 0, "data": data})


async def control_frame(request: web.Request) -> web.Response:
    if not _authorized(request):
        return _invalid("invalid control token", 401)
    hub: StageHub = request.app[CONTROL_HUB]
    blob = hub.frame_bytes
    if not blob:
        return web.Response(status=404, text="no frame yet",
                            headers={"Cache-Control": "no-store"})
    headers = {
        "Cache-Control": "no-store",
        "X-Frame-Ts": str(hub.frame_ts or 0),
        "X-Frame-Width": str(hub.frame_size[0]),
        "X-Frame-Height": str(hub.frame_size[1]),
    }
    return web.Response(body=blob, content_type="image/jpeg", headers=headers)


async def _read_json(request: web.Request) -> Dict[str, Any]:
    try:
        payload = await request.json()
    except web.HTTPRequestEntityTooLarge:
        raise
    except Exception as exc:  # noqa: BLE001
        raise ControlError("invalid JSON", 400) from exc
    if not isinstance(payload, dict):
        raise ControlError("expected a JSON object", 400)
    return payload


async def control_send(request: web.Request) -> web.Response:
    if not _authorized(request):
        return _invalid("invalid control token", 401)
    try:
        payload = await _read_json(request)
        text = str(payload.get("text") or "").strip()
        kind = str(payload.get("type") or "echo").strip().lower()
        if not text:
            raise ControlError("text is required", 400)
        if len(text) > MAX_TEXT:
            raise ControlError(f"text exceeds {MAX_TEXT} characters", 400)
        if kind not in ("echo", "chat"):
            raise ControlError("type must be echo or chat", 400)
        sessionid, avatar = _target_session(request)
        interrupt = bool(payload.get("interrupt"))
        if interrupt:
            avatar.flush_talk()
        datainfo = {"kind": "manual"}
        if hasattr(avatar, "_fixed_cache"):
            try:
                from server.fixed_cache_routes import _fixed_cache_presenter
                presenter = _fixed_cache_presenter(request)
                if presenter:
                    datainfo["_stage_presenter"] = presenter
            except Exception:
                pass
        if kind == "echo":
            # 与 show v1 的 say_text 保持一致：整段 echo 才允许上舞台资料层。
            datainfo["_display_full"] = True
            avatar.put_msg_txt(text, datainfo)
        else:
            # chat 的 _display_text 是 LLM 流式口播片段，不是整段原稿。
            datainfo["_display_partial"] = True
            llm = request.app.get("llm_response")
            if llm is None:
                raise ControlError("LLM 未初始化", 503)
            asyncio.get_running_loop().run_in_executor(None, llm, text, avatar, datainfo)
        request.app[CONTROL_HUB].note_command("send_text", True)
        return _no_store({
            "code": 0,
            "data": {"sessionid": sessionid, "type": kind, "queued": True},
        })
    except ControlError as exc:
        request.app[CONTROL_HUB].note_command("send_text", False, str(exc))
        return _no_store({"code": "invalid", "message": str(exc)}, exc.status)
    except Exception as exc:  # noqa: BLE001
        logger.exception("[CONTROL] send text failed:")
        return _no_store({"code": "internal", "message": str(exc)}, 500)


async def _read_audio_upload(request: web.Request) -> bytes:
    """Stream the multipart file part with a hard cap; never request.post() the body."""
    limit = MAX_AUDIO_BYTES
    if request.content_type != "multipart/form-data":
        raise ControlError("invalid multipart form", 400)
    if (request.content_length is not None
            and request.content_length > limit + MAX_AUDIO_HEADER_SLACK):
        raise ControlError("audio file exceeds 50MB", 413)
    try:
        reader = await request.multipart()
        part = None
        while True:
            item = await reader.next()
            if item is None:
                break
            if (getattr(item, "name", None) == "file"
                    and getattr(item, "filename", None)):
                part = item
                break
            await item.release()
        if part is None:
            raise ControlError("file is required", 400)
        data = bytearray()
        while True:
            chunk = await part.read_chunk(AUDIO_CHUNK_BYTES)
            if not chunk:
                break
            if len(data) + len(chunk) > limit:
                raise ControlError("audio file exceeds 50MB", 413)
            data.extend(chunk)
    except ControlError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise ControlError("invalid multipart form", 400) from exc
    if not data:
        raise ControlError("empty file", 400)
    return bytes(data)


async def control_audio(request: web.Request) -> web.Response:
    if not _authorized(request):
        return _invalid("invalid control token", 401)
    try:
        # Resolve the target before unpacking: missing stage/session must fail
        # without buffering a large (or malformed) upload body.
        sessionid, avatar = _target_session(request)
        raw = await _read_audio_upload(request)
        current_sid, current_avatar = _target_session(request)
        if current_sid != sessionid or current_avatar is not avatar:
            raise ControlError("舞台画面已切换，音频未入队", 409)
        datainfo: Dict[str, Any] = {}
        if hasattr(avatar, "capture_audio_context"):
            datainfo.update(avatar.capture_audio_context())
        # 与 /humanaudio 共用同一会话锁，保证分块入队不交错
        from server.routes import _put_audio_file_serialized
        await asyncio.to_thread(_put_audio_file_serialized, avatar, raw, datainfo)
        request.app[CONTROL_HUB].note_command("send_audio", True)
        return _no_store({"code": 0, "data": {"sessionid": sessionid, "queued": True}})
    except ControlError as exc:
        request.app[CONTROL_HUB].note_command("send_audio", False, str(exc))
        return _no_store({"code": "invalid", "message": str(exc)}, exc.status)
    except Exception as exc:  # noqa: BLE001
        logger.exception("[CONTROL] send audio failed:")
        return _no_store({"code": "internal", "message": str(exc)}, 500)


async def control_interrupt(request: web.Request) -> web.Response:
    if not _authorized(request):
        return _invalid("invalid control token", 401)
    try:
        _sessionid, avatar = _target_session(request)
        avatar.flush_talk()
        request.app[CONTROL_HUB].note_command("interrupt", True)
        return _no_store({"code": 0})
    except ControlError as exc:
        request.app[CONTROL_HUB].note_command("interrupt", False, str(exc))
        return _no_store({"code": "invalid", "message": str(exc)}, exc.status)
    except Exception as exc:  # noqa: BLE001
        logger.exception("[CONTROL] interrupt failed:")
        return _no_store({"code": "internal", "message": str(exc)}, 500)


async def control_command(request: web.Request) -> web.Response:
    if not _authorized(request):
        return _invalid("invalid control token", 401)
    hub: StageHub = request.app[CONTROL_HUB]
    payload: Dict[str, Any] = {}
    try:
        payload = await _read_json(request)
        action = str(payload.get("action") or "").strip()
        if not action:
            raise ControlError("action is required", 400)
        args = payload.get("args")
        result = await hub.dispatch(action, args if isinstance(args, dict) else {})
        return _no_store({"code": 0, "data": {"action": action, "result": result}})
    except ControlError as exc:
        hub.note_command(str(payload.get("action") or "command"), False, str(exc))
        return _no_store({"code": "invalid" if exc.status == 400 else "unavailable",
                          "message": str(exc)}, exc.status)
    except Exception as exc:  # noqa: BLE001
        logger.exception("[CONTROL] command failed:")
        return _no_store({"code": "internal", "message": str(exc)}, 500)


# ─── Stage WebSocket ──────────────────────────────────────
async def control_ws(request: web.Request) -> web.WebSocketResponse:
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
    from server.show_routes import _origin_required, _reject_origin
    if _origin_required(request):
        return await _reject_origin(request)

    hub: StageHub = request.app[CONTROL_HUB]
    ws = web.WebSocketResponse(heartbeat=20, max_msg_size=MAX_FRAME_BYTES * 3)
    await ws.prepare(request)
    await ws.send_json({"type": "hello", "data": hub.snapshot()})
    logger.info("[CONTROL] stage websocket connected from %s", request.remote)

    try:
        async for msg in ws:
            if msg.type != web.WSMsgType.TEXT:
                continue
            try:
                payload = json.loads(msg.data)
            except Exception:
                continue
            if not isinstance(payload, dict):
                continue
            kind = str(payload.get("type") or "").strip()
            data = payload.get("data")
            if kind == "hello":
                accepted, state = await hub.attach(ws, data if isinstance(data, dict) else {})
                if not accepted:
                    await ws.send_json({"type": "error", "message": state.get("reason")})
                    await ws.close(code=4008, message=b"stage busy")
                    break
                await ws.send_json({"type": "registered", "data": state})
            elif kind == "status" and ws is hub.stage_ws:
                await hub.update_status(data if isinstance(data, dict) else {})
            elif kind == "caption" and ws is hub.stage_ws:
                await hub.add_caption(data if isinstance(data, dict) else {})
            elif kind == "frame" and ws is hub.stage_ws:
                await hub.set_frame(data if isinstance(data, dict) else {})
            elif kind == "ack" and ws is hub.stage_ws:
                await hub.resolve_ack(payload)
            elif kind == "error":
                logger.warning("[CONTROL] stage reported: %s", str(payload.get("message") or "")[:300])
    except (asyncio.CancelledError, ConnectionResetError):
        pass
    finally:
        await hub.detach(ws)
        logger.info("[CONTROL] stage websocket closed")
    return ws


def setup_control_routes(app: web.Application) -> None:
    app[CONTROL_HUB] = StageHub()
    app.router.add_get("/api/control/state", control_state)
    app.router.add_get("/api/control/frame", control_frame)
    app.router.add_get("/api/control/ws", control_ws)
    app.router.add_post("/api/control/send", control_send)
    app.router.add_post("/api/control/audio", control_audio)
    app.router.add_post("/api/control/interrupt", control_interrupt)
    app.router.add_post("/api/control/command", control_command)
    logger.info("[CONTROL] director console enabled at /api/control/*")
