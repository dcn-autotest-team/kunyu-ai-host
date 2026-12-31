"""Show Control Plane v1 的 HTTP / WebSocket 路由。

由集成方在 ``server/routes.py`` 的 ``setup_routes(app)`` 里调用
``setup_show_routes(app)``（必须在 ``add_static('/')`` 之前）。

职责：
- ``GET  /api/show/state``      权威状态快照（no-store）
- ``GET  /api/show/preflight``  Go/No-Go 预检
- ``GET  /api/show/audit``      最近审计（内存 + JSONL 尾部回填；``limit`` ≤ 500，``before``=ts 毫秒）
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
import functools
import hashlib
import hmac
import inspect
import json
import os
import re
import secrets
import time
import uuid
from typing import Any, Callable, Dict, Optional
from urllib.parse import urlsplit

from aiohttp import web

from server import (director_resume_routes, frame_source, meeting_session,
                    show_audio, stage_client_header)
from server.session_manager import session_manager
from server.stage_audio import StageAudio, setup as setup_stage_audio
from server.show_materials import MaterialReader, index_blocks, index_check, probe_index
from server.show_state import (
    MAX_FRAME_BYTES,
    ShowCommandError,
    ShowState,
    onair_output_signature,
)
from server.render_health import current_render_health
from server.speech_health import current_speech_health
from utils.logger import logger

ACK_TIMEOUT_SEC = 2.0
MAX_AUDIO_BYTES = 50 * 1024 * 1024
MAX_AUDIO_HEADER_SLACK = 64 * 1024
AUDIO_CHUNK_BYTES = 64 * 1024
# Bounded per-client send for state/audio fan-out: one slow viewer/monitor
# must never freeze the primary stage or an emergency PANIC push.
BROADCAST_SEND_TIMEOUT_SEC = 1.0
MAX_WS_MSG_BYTES = MAX_FRAME_BYTES * 3
# 舞台页离开后先等一个刷新周期，再把“接管舞台位”的通知发给观众屏。
VIEWER_PROMOTE_DELAY_SEC = 5.0
# 舞台位看护间隔：只读 ShowState（心跳/视口）与观众屏集合，不碰节目内容。
STAGE_PRESENCE_WATCH_SEC = 5.0
# 零尺寸/后台态的宽限期。切窗口、最小化恢复、投屏软件瞬断都有一两拍视口
# 抖动，抖动不该把人赶下舞台位；但宽限期必须短于 ShowState 的
# STAGE_STALE_SEC（12s）：页面切到后台后浏览器把心跳定时器降到 ~1/min，
# 只有“宽限期内、心跳仍新鲜”时看护器才能以“不可呈现”收回舞台位，超过
# 12s 就该走 attach 的 stale 接管路径，而不是在这里重复处理。
STAGE_UNPRESENTABLE_GRACE_SEC = 10.0
# Below viewer promotion; no extension by polling or repeated hellos.
MEDIA_CONTROL_GRACE_SEC = 4.0

SHOW_STATE = web.AppKey("show_state", ShowState)
SHOW_MATERIALS = web.AppKey("show_materials", MaterialReader)
SHOW_INDEX = web.AppKey("show_index", MaterialReader)


def _env_token() -> str:
    return (os.getenv("KUNYU_CONTROL_TOKEN") or os.getenv("EVENT_CONTROL_TOKEN") or "").strip()


def _authorized(request: web.Request, ws: bool = False) -> bool:
    from server.auth_middleware import token_matches
    return token_matches(request, _env_token())


_LOOPBACK_PEERS = frozenset({"127.0.0.1", "::1"})
# 受信分支只接受 http(s)/ws(s) Origin；默认端口按 scheme 对齐。
_DEFAULT_ORIGIN_PORTS = {"http": 80, "https": 443, "ws": 80, "wss": 443}
_AUTHORITY_RE = re.compile(r"^(?:\[([0-9A-Fa-f:.]+)\]|([A-Za-z0-9._-]+))(?::([0-9]{1,5}))?$")


def _loopback_peer(request: web.Request) -> bool:
    """直连 TCP 对端是否为回环地址（公网路径中继到 8010 的唯一受信连接）。"""
    transport = request.transport
    if transport is None:
        return False
    try:
        peer = transport.get_extra_info("peername")
    except Exception:  # noqa: BLE001 - 已关闭/不可读的传输一律不采信
        return False
    if isinstance(peer, (tuple, list)):
        peer = peer[0] if peer else None
    return isinstance(peer, str) and peer in _LOOPBACK_PEERS


def _parse_authority(value: str):
    """``host[:port]`` → ``(小写 host, port|None)``；userinfo/空值/坏端口返回 None。"""
    match = _AUTHORITY_RE.fullmatch((value or "").strip())
    if match is None:
        return None
    host = (match.group(1) or match.group(2) or "").lower()
    if not host:
        return None
    raw_port = match.group(3)
    if raw_port is None:
        return host, None
    port = int(raw_port)
    return (host, port) if 0 < port <= 65535 else None


def _trusted_forwarded_host(request: web.Request) -> Optional[str]:
    """仅当 peer 是回环、且恰好一条格式合法的 X-Forwarded-Host 时采信它。

    8010 同时监听内网网卡；内网客户端直连时 peer 不是回环，带的同名头一律
    忽略，退回原判据。
    """
    if not _loopback_peer(request):
        return None
    values = request.headers.getall("X-Forwarded-Host", [])
    if len(values) != 1 or _parse_authority(values[0]) is None:
        return None
    return values[0].strip()


def _forwarded_origin_matches(origin: str, forwarded_host: str) -> bool:
    """Origin 与受信 X-Forwarded-Host 同源；忽略大小写，默认端口 80/443 等价。"""
    parsed = urlsplit(origin)
    if parsed.username is not None or parsed.password is not None or not parsed.netloc:
        return False
    scheme = parsed.scheme.lower()
    default_port = _DEFAULT_ORIGIN_PORTS.get(scheme)
    expected = _parse_authority(forwarded_host)
    actual = _parse_authority(parsed.netloc)
    if default_port is None or expected is None or actual is None:
        return False
    expected_port = expected[1] if expected[1] is not None else default_port
    actual_port = actual[1] if actual[1] is not None else default_port
    return actual[0] == expected[0] and actual_port == expected_port


def _same_origin(request: web.Request) -> bool:
    """WS 通道的来源判据：浏览器带 Origin，脚本客户端须显式声明身份。

    无令牌的内网演示部署（#177 尚未切换默认鉴权）不能靠 token 区分匿名连接，
    但浏览器跨站脚本一定会带 Origin，这条挡掉"任意网页借访客浏览器点亮舞台"。
    带 token 的合法跨源控制不在此限制内。

    没有 Origin 的请求不再无条件放行（#428）：脚本/运维客户端须带
    ``X-Kunyu-Stage: 1``，否则拒绝。Origin 优先——带了 Origin 但不同源时，
    声明头也救不回来。

    公网 ``/kunyu`` 路径中继把 Host 改写成回环上游，舞台页的 document origin
    是中继的公网地址。中继只在 WS 握手写入自己的 ``X-Forwarded-Host``（来源
    是它配置的公网 origin）；这里只在 peer 是回环、且该头格式合法时改用它，
    其余情况退回「Origin netloc == request.host」原判据（#358）。

    #900：所有 WS 通道（舞台/观众/监看/音频/帧流/旧控制通道）在无令牌部署下
    统一复用这一判据，不能只保护 role=stage。
    """
    origin = (request.headers.get("Origin") or "").strip()
    if not origin:
        return stage_client_header.declared(
            request.headers.getall(stage_client_header.HEADER, []))
    if origin.lower() == "null":
        return False
    try:
        forwarded = _trusted_forwarded_host(request)
        if forwarded is not None:
            return _forwarded_origin_matches(origin, forwarded)
        return (urlsplit(origin).netloc or "").lower() == request.host.lower()
    except ValueError:
        return False


_ORIGIN_REQUIRED_MESSAGE = "same-origin Origin or X-Kunyu-Stage: 1 required"
_STAGE_ORIGIN_REQUIRED_MESSAGE = (
    "stage role requires a same-origin Origin or X-Kunyu-Stage: 1")


def _origin_required(request: web.Request) -> bool:
    """无令牌部署下 WS 连接必须通过来源准入；配置令牌后由凭据判定（#900）。"""
    return not _env_token() and not _same_origin(request)


async def _reject_origin(
        request: web.Request,
        message: str = _ORIGIN_REQUIRED_MESSAGE) -> web.WebSocketResponse:
    ws = web.WebSocketResponse(heartbeat=20)
    await ws.prepare(request)
    await ws.send_json({"type": "error", "message": message})
    await ws.close(code=4403, message=b"origin rejected")
    return ws


def _no_store(payload: Dict[str, Any], status: int = 200) -> web.Response:
    # Lease expiry uses the origin server's clock, not the operator workstation's.
    # Stamp delivery (not snapshot creation): cached duplicate command results retain their old expiry.
    return web.json_response(payload, status=status, headers={"Cache-Control": "no-store",
        "X-Kunyu-Server-Time-Ms": str(time.time_ns() // 1_000_000)})


def _unauthorized() -> web.Response:
    return _no_store({"code": "unauthorized", "message": "invalid control token"}, 401)


def _error_response(err: ShowCommandError) -> web.Response:
    body: Dict[str, Any] = {"code": err.code, "message": err.message}
    if err.data:
        body["data"] = err.data
    return _no_store(body, err.status)


async def _send_json_bounded(ws: Any, payload: Dict[str, Any]) -> None:
    """Send one JSON message with a deadline; a slow peer is pruned by caller."""
    await asyncio.wait_for(ws.send_json(payload), timeout=BROADCAST_SEND_TIMEOUT_SEC)


def _int_header(request: web.Request, name: str) -> Optional[int]:
    raw = request.headers.get(name, "").strip()
    if not raw:
        return None
    try:
        return int(raw)
    except ValueError:
        return None


class StageAttachment:
    """Successful ``StageBridge.attach``: truthy plus keys bound to this socket.

    ``show_ws`` must build ``hello`` from this snapshot (captured under the
    attach lock) instead of re-reading ``bridge.media_key`` / ``stage_audio.key``
    after ``attach()`` returns; a later concurrent attach rotates them.
    """

    __slots__ = ("media_key", "stage_audio_key", "ws")

    def __init__(self, media_key: str, stage_audio_key: str, ws: Any) -> None:
        self.media_key = media_key
        self.stage_audio_key = stage_audio_key
        self.ws = ws

    def __bool__(self) -> bool:
        return True

    def __iter__(self):
        yield self.media_key
        yield self.stage_audio_key


class StageBridge:
    """舞台 WS 注册表 + 命令 ack 等待 + 监看音频转发。"""

    def __init__(self, state: ShowState) -> None:
        self.state = state
        self.stage_ws: Optional[web.WebSocketResponse] = None
        # Serializes attach/detach state transitions: attach awaits old.close()
        # and media viewer closes, during which another connection must not
        # observe the old snapshot and overwrite the primary stage.
        self._attach_lock = asyncio.Lock()
        self.media_key = ""
        self.opening_ack = None
        self.background_opening_ack = None
        self.stage_audio = StageAudio(self)
        self.media_viewer = None
        self._media_hold = None
        # 舞台页身份（浏览器标签页 sessionStorage 里的 owner_id）：同一个
        # 标签页刷新可接管自己，其他标签页在现役页面关闭前只能待命，避免
        # 随手打开一个 index.html 就把会场大屏踢成“离线”。
        self.stage_owner: Optional[str] = None
        # Director-Session binding: a stage page announces its rundown_id on the
        # WS query. With an active director lease, only that plan may own the
        # single stage slot; stale tabs from other sessions are rejected or
        # evicted instead of competing with the current meeting.
        self.stage_plan: Optional[str] = None
        self.pending: Dict[str, Dict[str, Any]] = {}
        self._output_receipts = {}  # revision -> (primary socket, future, protected commit or None, rundown)
        self._graphic_probe = None  # (primary socket, exact revision, nonce, future)
        self.monitors: set = set()
        # 待命页会按退避策略反复重连，同一页面 30 秒内只记一条 info。
        self._reject_log: Dict[str, float] = {}
        # 只读观众屏：接收同一份 ShowState，不执行命令、不报帧、不占舞台位。
        self.viewers: set = set()
        # 观众屏是否真的在屏幕前（浏览器 visibilityState）。后台/最小化页
        # 不能作为“把现役舞台页让出去”的理由，否则两个后台页会互相顶成
        # 10s 一次的乒乓。缺省 None 视为未知（旧客户端按可见处理）。
        self.viewer_visible: Dict[Any, Optional[bool]] = {}
        # 只有因 4008/4009 待命的舞台页会接回舞台位；显式观众页/编导台
        # 监视器永远是只读，不能作为“有人接班”而赶走现役舞台页。
        # 缺省 None 视为旧客户端（仍按候选处理，保持向后兼容）。
        self.viewer_standby: Dict[Any, Optional[bool]] = {}
        self.viewer_monitor: set = set()
        self._promote_task: Optional[asyncio.Task] = None
        # 现役页“连得上但上不了屏”（零尺寸/后台）的起点（monotonic）。只在
        # 现役页身份下有效：attach 换人、页面离开、视口恢复可呈现都清零。
        self._unpresentable_since: Optional[float] = None
        self._presence_decoded = None
        self._sent_blackout = None

    # ─── 在线判定 / 下发 ────────────────────────────────────────────
    def online(self) -> bool:
        # “可下发”只要求 WS 连接在：页面被遮挡/冻结时心跳会停，但浏览器
        # 网络线程仍会回 pong。命令实际生效仍由 2 秒 ack 超时兜底。
        ws = self.stage_ws
        return bool(ws is not None and not ws.closed)

    def _log_reject(self, fmt: str, *args: Any) -> None:
        """待命页按退避策略反复重连，同一 owner 30 秒内只记一条 info。

        2026-12-10 生产上多个后台大屏页重试，一天刷了 10 万条 4008 日志。
        """
        key = str(args[0] if args else "")
        now = time.monotonic()
        last = self._reject_log.get(key, 0.0)
        if now - last < 30.0:
            logger.debug("[SHOW] " + fmt, *args)
            return
        if len(self._reject_log) > 200:
            self._reject_log.clear()
        self._reject_log[key] = now
        logger.info("[SHOW] " + fmt, *args)

    def _media_output(self):
        state = self.state.snapshot()
        return (self.state.avatar_intent_revision, state["program"]["scene"], state["program"]["data"], state["program"]["since"],
                state["graphic"]["program"], state["audio"]["muted"])

    def _hold_current_media(self, ws, owner, key):
        peer = self.media_viewer
        sid = self.state.presented_stage_sid()
        if (self._media_hold or not owner or not key or not sid or
                getattr(peer, "control_ws", None) is not ws or not peer.recent_video_for(sid)):
            return False
        hold = dict(peer=peer, owner=owner, key=key, sid=sid, output=self._media_output())
        loop = asyncio.get_running_loop()
        hold["until"] = loop.time() + MEDIA_CONTROL_GRACE_SEC
        self._media_hold = hold
        hold["timer"] = loop.call_at(hold["until"],
            lambda: loop.create_task(self._release_media_hold(hold)))
        return True

    async def _release_media_hold(self, hold, *, intentional=False):
        if hold is None or self._media_hold is not hold:
            return
        self._media_hold = None
        hold["timer"].cancel()
        peer = hold["peer"]
        if self.media_viewer is peer:
            if intentional:
                peer.control_gap_stopped = True
            await peer.close()

    async def _return_media(self, ws, proof):
        hold = self._media_hold
        if hold is None or self.stage_ws is not ws:
            return
        # A new grant is not evidence that the old authenticated media receiver
        # lives in this document. The previous private key is RAM-only; it is
        # neither a lease nor authority to open a new stream.
        if (self.media_viewer is hold["peer"] and self.stage_owner == hold["owner"]
                and isinstance(proof, str) and proof.isascii() and len(proof) == len(hold["key"])
                and hmac.compare_digest(proof, hold["key"]) and hold["output"] == self._media_output()
                and asyncio.get_running_loop().time() < hold["until"]
                and hold["peer"].recent_video_for(hold["sid"])):
            hold["timer"].cancel()
            self._media_hold = None
            hold["peer"].control_ws = ws
            return
        await self._release_media_hold(hold)

    async def attach(self, ws: web.WebSocketResponse, page: Optional[str] = None,
                     owner: Optional[str] = None, visible: Optional[bool] = None,
                     plan: Optional[str] = None) -> Any:
        """注册舞台页；返回是否成为主舞台（成功为带密钥快照的 StageAttachment）。"""
        async with self._attach_lock:
            return await self._attach_locked(ws, page=page, owner=owner, visible=visible, plan=plan)

    async def reconcile_stage_plan(self) -> None:
        """Evict a stage whose plan no longer matches the active director lease."""
        lease = self.state.active_lease() or {}
        wanted = str(lease.get("rundown_id") or "").strip()[:128] or None
        if not wanted:
            return
        async with self._attach_lock:
            ws = self.stage_ws
            if ws is None or ws.closed or self.stage_plan == wanted:
                return
            self._fail_pending("舞台场次已切换")
            logger.info("[SHOW] stage evicted by director plan=%s (previous plan=%s owner=%s)",
                        wanted, self.stage_plan or "-", self.stage_owner or "-")
            try:
                await ws.close(code=4009, message=b"stage session changed")
            except Exception:  # noqa: BLE001
                logger.debug("[SHOW] close stale-plan stage ws failed", exc_info=True)
            await self._detach_locked(ws, broadcast=True)

    async def _attach_locked(self, ws: web.WebSocketResponse, page: Optional[str] = None,
                             owner: Optional[str] = None, visible: Optional[bool] = None,
                             plan: Optional[str] = None) -> Any:
        """注册舞台页；返回是否成为主舞台。

        规则（同一时间只有一个可执行舞台）：
        - 没有现役页面：接受；
        - 同一 owner（标签页刷新）：接管自己，旧连接 4009；
        - 当前节目已出画且心跳或同节目 HTTPS 视频仍在更新：其它页面待命，
          只有明确可见的新页可以接替后台/零尺寸页，具名主舞台须由具名页接替；
        - 现役页心跳已停且无当前节目输出证据：允许接管，旧连接 4009；
        - 尚未出画或已经停播的零尺寸舞台页：允许接管，旧连接 4009；
        - 尚未出画或已停播的舞台页在后台，新页明确可见：允许接管，旧连接 4009
          （后台页不在任何屏幕上，不能永久占住唯一舞台位）；
        - 不同 owner：现役页面还在正常心跳就拒绝新页面（4008 待命），绝不踢会场大屏；
        - 没有 owner 的旧客户端：保持原来的“后到先得”行为。
        """
        owner = (owner or "").strip()[:64] or None
        plan = (str(plan).strip()[:128] or None) if plan is not None else None
        lease = self.state.active_lease() or {}
        lease_plan = str(lease.get("rundown_id") or "").strip()[:128] or None
        if lease_plan and plan != lease_plan:
            # A stale screen from an older/other session must never own or
            # steal the stage slot while a director is bound to this plan.
            self._log_reject("stage rejected owner=%s page=%s plan=%s (director plan=%s)",
                             owner, page, plan or "-", lease_plan)
            return False
        old = self.stage_ws
        hold = self._media_hold
        if (hold and owner != hold["owner"] and self.media_viewer is hold["peer"]
                and asyncio.get_running_loop().time() < hold["until"]
                and hold["output"] == self._media_output()
                and hold["peer"].recent_video_for(hold["sid"])):
            # An accidental second tab is not an authorized programme change.
            # Expiry precedes normal viewer promotion; stop/end revoke at once.
            return False
        if old is not None and not old.closed and old is not ws:
            old_owner = self.stage_owner
            stale = self.state.stage_heartbeat_stale()
            # A viewport describes layout, not ownership or playback. Silence
            # of JS heartbeats alone is likewise inconclusive while the same
            # proven programme is still delivering fresh HTTPS video bytes.
            lease_stage_change = bool(lease_plan and plan == lease_plan and
                                      self.stage_plan and self.stage_plan != lease_plan)
            if not owner or owner != old_owner:
                sid = self.state.presented_stage_sid()
                peer = self.media_viewer
                # “节目还在出画”不等于“这块屏能看见”。现役页如果是零尺寸
                # 容器，或者新页明确可见而现役页明确在后台，它就不在任何
                # 屏幕上；此时再拿“current programme active”挡住接管，真正
                # 的大屏会被永久 4008 挡在待命（2026-12-10/12-11 生产实测）。
                # 必须由**明确可见**的新页接管，否则两个后台页会 10s 一次互顶。
                # 无 owner 的旧页拿不到媒体 key，不能用可见性例外挤掉仍在出画的具名页。
                can_replace_blind = (visible is True and (owner is not None or old_owner is None)
                                     and (self.state.stage_viewport_zero() or self.state.stage_viewport_hidden()))
                can_replace_plan = bool(lease_stage_change and visible is True)
                if (sid and not can_replace_blind and not can_replace_plan
                        and (not stale or (peer is not None and peer.recent_video_for(sid)))):
                    self._log_reject("stage rejected owner=%s page=%s (current programme active)",
                                     owner, page)
                    return False
            if lease_stage_change and visible is True:
                logger.info("[SHOW] stage takeover from stale plan owner=%s page=%s "
                            "(incumbent owner=%s stage plan=%s director plan=%s)",
                            owner, page, old_owner, self.stage_plan, plan)
            elif stale:
                # 现役页只剩一条 WS、心跳早停了：再留着它，其他页面永远只能
                # 待命（2026-12-10 大屏机器掉线，WS 半开不关）。接管它。
                logger.info("[SHOW] stage takeover from stale incumbent owner=%s page=%s "
                            "(incumbent owner=%s, heartbeat stopped)",
                            owner, page, old_owner)
            elif visible is True and self.state.stage_viewport_zero():
                # 没有真实窗口的页面（无头浏览器/零尺寸容器）心跳和帧回传
                # 都正常，却永远上不了任何屏幕；它不能占住唯一舞台位，
                # 否则会场大屏只能一直待命（2026-12-10 生产实测）。
                # 只有明确可见的新页才接管：后台页接管只会换一个看不见的页。
                logger.info("[SHOW] stage takeover from invisible incumbent owner=%s page=%s "
                            "(incumbent owner=%s, viewport width=0)",
                            owner, page, old_owner)
            elif visible is True and self.state.stage_viewport_hidden():
                # 现役页切到后台/最小化后仍占着舞台位，新的可见大屏页只能
                # 一直 4008 待命（2026-12-10 实测）；后台页不在任何屏幕上，
                # 让可见页接管。只认新页明确上报 visible=true，避免两个后台
                # 页互相顶掉。
                logger.info("[SHOW] stage takeover from hidden incumbent owner=%s page=%s "
                            "(incumbent owner=%s, viewport hidden)",
                            owner, page, old_owner)
            elif owner and old_owner and owner != old_owner:
                self._log_reject("stage rejected owner=%s page=%s (incumbent owner=%s)",
                                 owner, page, old_owner)
                return False
            elif owner and not old_owner:
                # 新页面有身份、现役页没有：保护正在播的旧页面。
                self._log_reject("stage rejected owner=%s page=%s (legacy incumbent online)",
                                 owner, page)
                return False
            elif not owner and old_owner:
                # 无身份页面不允许挤掉有主舞台。
                self._log_reject("stage rejected anonymous page=%s (incumbent owner=%s)",
                                 page, old_owner)
                return False
            self.stage_audio.rotate()
            self._fail_pending("舞台页被新页面接管")
            try:
                await old.close(code=4009, message=b"stage taken over")
            except Exception:  # noqa: BLE001
                logger.debug("[SHOW] close old stage ws failed", exc_info=True)
        hold = self._media_hold
        if hold and (hold["owner"] != owner or self.media_viewer is not hold["peer"]):
            await self._release_media_hold(hold, intentional=True)
        if self._media_hold is None and self.media_viewer is not None:
            await self.media_viewer.close()
        self.media_key = secrets.token_urlsafe(32)
        self.opening_ack = None
        self.background_opening_ack = None
        self.stage_ws = ws
        self.stage_audio.rotate(online=True)
        self.stage_owner = owner
        self.stage_plan = plan
        # 换了现役页就换了视口上报来源：旧页的不可呈现计时必须清，否则新页
        # 一上来就继承上一页的超时，会在宽限期外被误判（2026-12-10 生产里
        # 零尺寸页被 4009 后同一页面重连，计时若不清会来回踢）。
        self._unpresentable_since = None
        if self.state.clear_live_caption_current():
            await self.broadcast_viewer_state()
        self.state.set_stage_online(True, page=page)
        return StageAttachment(self.media_key, self.stage_audio.key, ws)

    async def detach(self, ws: web.WebSocketResponse, *,
                     broadcast: bool = True) -> None:
        async with self._attach_lock:
            await self._detach_locked(ws, broadcast=broadcast)

    async def _detach_locked(self, ws: web.WebSocketResponse, *,
                             broadcast: bool = True) -> None:
        if self.stage_ws is ws:
            self._unpresentable_since = None
            self.stage_audio.rotate()
            held = self._hold_current_media(ws, self.stage_owner, self.media_key)
            self.media_key = ""
            old_peer = self.media_viewer
            old_hold = self._media_hold
            self.stage_ws = None
            self.stage_owner = None
            self.stage_plan = None
            self.state.clear_live_caption_current()
            self.state.set_stage_online(False)
            self._fail_pending("舞台页已断开")
            if not held and old_peer is not None:
                if old_hold is not None:
                    await self._release_media_hold(old_hold)
                else:
                    await old_peer.close()
            logger.info("[SHOW] stage websocket detached page=%s",
                        self.state.snapshot().get("stage", {}).get("page"))
            # 给刷新/重连留几秒；仍没有舞台页就让观众屏之一上位（只读广播不断）。
            if self.viewers:
                self._schedule_promote()
            if broadcast:
                await self.broadcast_state()

    async def _drop_broken_stage(self, ws: web.WebSocketResponse, reason: str) -> None:
        """写失败后清掉坏连接的舞台位，再关闭它，避免控制面/传输层分裂。"""
        await self.detach(ws, broadcast=False)
        close = getattr(ws, "close", None)
        if callable(close):
            try:
                await close(code=1011, message=b"stage send failed")
            except Exception:  # noqa: BLE001
                logger.debug("[SHOW] close broken stage ws failed (%s)", reason,
                             exc_info=True)

    # ─── 观众屏（只读广播）──────────────────────────────────────────
    async def add_viewer(self, ws: web.WebSocketResponse,
                         visible: Optional[bool] = None,
                         standby: Optional[bool] = None,
                         monitor: bool = False) -> None:
        self.viewers.add(ws)
        self.viewer_visible[ws] = visible
        self.viewer_standby[ws] = standby
        if monitor:
            self.viewer_monitor.add(ws)
        else:
            self.viewer_monitor.discard(ws)

    def _forget_viewer(self, ws) -> None:
        self.viewer_visible.pop(ws, None)
        self.viewer_standby.pop(ws, None)
        self.viewer_monitor.discard(ws)

    async def remove_viewer(self, ws: web.WebSocketResponse) -> None:
        self.viewers.discard(ws)
        self._forget_viewer(ws)

    def _drop_viewers(self, viewers) -> None:
        for viewer in viewers:
            self.viewers.discard(viewer)
            self._forget_viewer(viewer)

    def _stage_candidates(self, *, require_standby: bool = False):
        """观众屏里真正能在舞台让位后接班的页面。

        显式观众页（role=viewer/display、viewer=1）和编导台内嵌监视器只读，
        收到 promote 也不会抢舞台位；把它们算成“有人接班”会在舞台页切到
        后台/被编导台窗口遮挡时每 12s 被 4009 踢一次，白白打断 RTC 音视频。
        看护器（require_standby=True）只接受明确声明 standby=1 的待命舞台页：
        旧客户端/旧缓存页缺字段时不推断能力，宁可不赶走正在播的舞台页。
        promote 广播仍兼容缺字段的旧待命页，只排除明确 standby=0/监视器。
        """
        candidates = []
        for v in self.viewers:
            if v.closed or self.viewer_visible.get(v) is False or v in self.viewer_monitor:
                continue
            standby = self.viewer_standby.get(v)
            if require_standby:
                if standby is not True:
                    continue
            elif standby is False:
                continue
            candidates.append(v)
        return candidates

    async def broadcast_state(self, payload: Optional[Dict[str, Any]] = None) -> int:
        """把同一份 ShowState 发给所有观众屏：多屏显示一致，但都不执行命令。

        观众屏不参与 attach/takeover，不上报监视帧，也不 ack 命令；编导台的
        监视画面、输出开关和命令执行仍然只认唯一的舞台页。
        """
        if not self.viewers:
            return 0
        snapshot = payload if payload is not None else self.state.snapshot()
        message = {"type": "state", "data": snapshot}
        sent = 0
        dead = []
        for viewer in list(self.viewers):
            if viewer.closed:
                dead.append(viewer)
                continue
            try:
                await _send_json_bounded(viewer, message)
                sent += 1
            except Exception as exc:  # noqa: BLE001
                logger.debug("[SHOW] viewer state push failed: %s", exc)
                dead.append(viewer)
        self._drop_viewers(dead)
        return sent

    async def broadcast_viewer_state(self) -> int:
        """Fan a fresh snapshot to read-only viewers without setting stage receipts.

        Used for same-revision projection changes (live caption lifecycle, stage
        bigscreen/visibility/applied revision, spoken state). Viewers include the
        console program monitor; the stage socket is never re-messaged here.
        """
        if not self.viewers:
            return 0
        return await self.broadcast_state(self.state.snapshot())

    def _schedule_promote(self) -> None:
        if self._promote_task is not None and not self._promote_task.done():
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._promote_task = loop.create_task(
            self._promote_viewers(VIEWER_PROMOTE_DELAY_SEC))

    async def _promote_viewers(self, delay: float) -> None:
        """舞台页离开一段时间后，通知观众屏去抢舞台位（可见页优先，客户端判断）。"""
        try:
            await asyncio.sleep(delay)
            if self.stage_ws is not None and not self.stage_ws.closed:
                return
            payload = self.state.snapshot()
            message = {"type": "promote",
                       "data": {"reason": "stage offline", "state": payload}}
            candidates = self._stage_candidates()
            dead = []
            for viewer in candidates:
                try:
                    await _send_json_bounded(viewer, message)
                except Exception:  # noqa: BLE001
                    dead.append(viewer)
            self._drop_viewers(dead)
            if candidates:
                logger.info("[SHOW] stage offline: asked %d viewer page(s) to take over",
                            len(candidates))
        except asyncio.CancelledError:
            pass

    # ─── 舞台位看护（不可呈现的现役页主动让位）──────────────────────
    def stage_unpresentable(self) -> bool:
        """现役页是否“连得上但上不了屏”：零尺寸，或明确在后台/最小化。

        ``attach`` 只在**新页来到的那一刻**判断现役页 stale/零尺寸/后台；
        现役页 WS 只要还活着就永久占住唯一舞台位。所以当真正的大屏页是以
        ``role=viewer`` 连进来（不触发 attach）、或者根本没有新页来抢时，
        “零尺寸页占位 + 可见页只能看”就永远解不开（2026-12-10 生产：
        stage.online=true viewport=0×0，12 万条 4008）。这里给看护器一个
        独立的判据。

        心跳已停（冻结/掉线但 WS 半开）的僵尸页**不算**在这里：那条路径由
        ``attach`` 的 ``stage_heartbeat_stale`` 接管规则处理，看护器不再重复
        抢，也避免拿一份过期视口上报判人“不可呈现”。
        """
        if not self.online():
            return False
        if self.state.stage_heartbeat_stale():
            return False
        return bool(self.state.stage_viewport_zero()
                    or self.state.stage_viewport_hidden())

    def note_opening_ack(self, ws, data):
        """Do not infer an opening from a prior primary's sticky revision."""
        if ws is not self.stage_ws:
            return
        self.opening_ack = None
        self.background_opening_ack = None
        if not (isinstance(data, dict)
                and data.get("muted") is False and data.get("output_local_muted") is False
                and type(data.get("applied_revision")) is int and data.get("sessionid")
                and isinstance(data.get("viewport"), dict)):
            return
        snap = self.state.snapshot()
        scene = data.get("program_scene")
        pre_meeting_leftover = (snap["meeting"].get("running") is not True
                                and scene == "lower_third"
                                and snap["program"].get("scene") == "lower_third")
        if scene != "avatar_live" and not pre_meeting_leftover:
            return
        key = (self.media_key, data["sessionid"], data["applied_revision"])
        vp, video = data["viewport"], data.get("video")
        if (scene == "avatar_live" and vp.get("visible") is True and isinstance(video, dict) and video.get("presented") is True
                and all(type(video.get(name)) is int for name in ("width", "height", "frames", "last_frame_age_ms"))):
            self.opening_ack = key
        b = data.get("opening_background")
        if (vp.get("visible") is False and data.get("conn") == "connected" and isinstance(b, dict)
                and isinstance(b.get("receiver"), str) and len(b["receiver"]) == 32
                and all(c in "0123456789abcdef" for c in b["receiver"])
                and all(type(b.get(name)) is int for name in
                        ("width", "height", "frames", "frame_age_ms", "audio_age_ms"))
                and b["width"] > 2 and b["height"] > 2 and b["frames"] > 0
                and 0 <= b["frame_age_ms"] <= 1800 and 0 <= b["audio_age_ms"] <= 1600):
            # Age the last genuine frame/clock sample, not the next HTTP poll.
            self.background_opening_ack = (key, b["receiver"], time.monotonic(),
                                           b["frame_age_ms"], b["audio_age_ms"])

    def note_stage_status(self, ws: web.WebSocketResponse) -> None:
        """收到现役页的 hello/status 后校准不可呈现计时（只认现役 ws）。"""
        if ws is not self.stage_ws:
            return
        if self.stage_unpresentable():
            if self._unpresentable_since is None:
                self._unpresentable_since = time.monotonic()
        else:
            # 视口恢复成可呈现：计时清零，别让早先几拍的零尺寸状态在恢复
            # 之后再把页面踢一次。
            self._unpresentable_since = None

    async def check_stage_presence(self, now: Optional[float] = None) -> bool:
        """一次看护：不可呈现超过宽限期就收回舞台位并让观众屏上位。

        返回是否真的收回了现役舞台位。看护循环每 ``STAGE_PRESENCE_WATCH_SEC``
        调一次；只读 ShowState 与观众屏集合，不写节目、不下发命令。
        """
        now = time.monotonic() if now is None else now
        ws = self.stage_ws
        if ws is None or ws.closed or not self.stage_unpresentable():
            self._unpresentable_since = None
            self._presence_decoded = None
            return False
        # Layout and programme transport are independent. A standby viewer is
        # not a reason to cut an established receiver while it still has media.
        sid = self.state.presented_stage_sid()
        if sid:
            peer = self.media_viewer
            if peer is not None and peer.control_ws is ws and peer.recent_video_for(sid):
                self._unpresentable_since = None
                return False
            if peer is None and self.state.stage_session_id() == sid:
                video_state = self.state.snapshot()["avatar"]
                count = video_state["video"]["frames"]
                key = (ws, sid, count)
                previous = self._presence_decoded
                self._presence_decoded = key
                if (video_state["conn"] == "connected" and not video_state["stalled"] and count > 0
                        and (previous is None or previous[:2] != key[:2] or count > previous[2])):
                    self._unpresentable_since = None
                    return False
        if self._unpresentable_since is None:
            self._unpresentable_since = now
            return False
        held = now - self._unpresentable_since
        if held < STAGE_UNPRESENTABLE_GRACE_SEC:
            return False
        # 没有“真正在屏幕前”的接班页就不赶人：后台/最小化的观众屏不会去
        # 接舞台位，把它们算进来只会让两个后台页每 10s 互顶一次。
        # 缺省 None（旧客户端不报 visibility）按可见处理，保持旧行为。
        viewers = self._stage_candidates(require_standby=True)
        if not viewers:
            return False
        owner = self.stage_owner
        page = self.state.snapshot().get("stage", {}).get("page")
        reason = ("viewport width=0" if self.state.stage_viewport_zero()
                  else "viewport hidden")
        logger.info("[SHOW] stage yielded: owner=%s page=%s reason=%s "
                    "unpresentable=%.1fs viewers=%d",
                    owner or "-", page or "-", reason, held, len(viewers))
        # 先按正常离场撤舞台位（清 media key、登记 promote、广播离线状态），
        # 再用 4009 关闭连接；页面侧与“被接管”看到同一个关闭码，会走重连/
        # 待命流程而不是悄悄消失。
        await self.detach(ws)
        try:
            await asyncio.wait_for(
                ws.close(code=4009, message=b"stage unpresentable"),
                timeout=ACK_TIMEOUT_SEC)
        except Exception:  # noqa: BLE001
            logger.debug("[SHOW] close unpresentable stage ws failed", exc_info=True)
        return True

    async def watch_stage_presence(
            self, interval: float = STAGE_PRESENCE_WATCH_SEC) -> None:
        """常驻看护任务（由 ``setup_show_routes`` 在 startup 里拉起）。"""
        while True:
            await asyncio.sleep(interval)
            try:
                await self.check_stage_presence()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                logger.exception("[SHOW] stage presence watch failed")

    def note_blackout_snapshot(self, snapshot: Dict[str, Any]) -> None:
        self._sent_blackout = self.state.blackout_boundary(snapshot)

    async def reconcile_blackout(self, ws: web.WebSocketResponse) -> None:
        # 租约自然过期、会况变化可能没有节目推送。仅在现役主台原有心跳
        # 上补一次等版本快照；不重放命令、不请求回执、不广播给观众。
        if ws is not self.stage_ws or ws.closed or self._sent_blackout is None:
            return
        boundary = self.state.blackout_boundary()
        if boundary is None or boundary == self._sent_blackout:
            return
        revision = self._sent_blackout[0]
        if boundary[0] != revision or revision in self._output_receipts:
            return
        snapshot = self.state.snapshot()
        if snapshot["revision"] != revision or snapshot["program"]["scene"] != "blackout":
            return
        self.note_blackout_snapshot(snapshot)
        await ws.send_json({"type": "state", "data": snapshot})

    async def push_state(self, state: Optional[Dict[str, Any]] = None) -> bool:
        payload = state if state is not None else self.state.snapshot()
        hold = self._media_hold
        if hold and hold["output"] != self._media_output():
            # No acknowledged control path to apply STOP, mute, panic or a new
            # live selection. Fail closed instead of playing the old decision.
            await self._release_media_hold(hold, intentional=True)
        delivered = False
        ws = self.stage_ws
        if self.online() and ws is not None:
            try:
                message = {"type": "state", "data": payload}
                waiting = self._output_receipts.get(payload.get("revision"))
                # Monitor joins/leaves also publish this revision. They must not
                # start a second, ordinary receipt while we await a fresh host frame.
                if (waiting and waiting[0] is ws and not waiting[1].done()
                        and (waiting[2] is None or waiting[2] is payload)):
                    message["confirm_output"] = True
                    if waiting[3]:
                        message["confirm_rundown"] = True
                self.note_blackout_snapshot(payload)
                await ws.send_json(message)
                delivered = True
            except Exception as exc:  # noqa: BLE001
                logger.debug("[SHOW] push state failed: %s", exc)
                await self._drop_broken_stage(ws, "push_state")
        # 舞台页不在线时观众屏照样要收到状态（例如 PANIC/黑场必须所有屏幕一致）。
        if self.viewers:
            await self.broadcast_state(payload)
        return delivered

    async def sync_stage_state(self, state: Optional[Dict[str, Any]] = None) -> bool:
        """Publish a state snapshot without arming a receipt.

        Lease acquire/takeover/renew/release do not bump the programme revision,
        but the stage page must still learn the current lease id, plan and
        expiry (for background receipts and stage voice reminders). This is a
        plain state update, never an output confirmation request.
        """
        payload = state if state is not None else self.state.snapshot()
        delivered = False
        lease = self.state.active_lease() or {}
        lease_plan = str(lease.get("rundown_id") or "").strip()[:128] or None
        if lease_plan and self.stage_plan != lease_plan:
            # Do not hand the new lease to a screen from the previous plan;
            # evict it first (the generic route reconciliation is idempotent).
            await self.reconcile_stage_plan()
            return False
        ws = self.stage_ws
        if self.online() and ws is not None:
            try:
                await ws.send_json({"type": "state", "data": payload})
                delivered = True
            except Exception as exc:  # noqa: BLE001
                logger.debug("[SHOW] sync stage state failed: %s", exc)
                await self._drop_broken_stage(ws, "sync_stage_state")
        if self.viewers:
            await self.broadcast_state(payload)
        return delivered

    async def push_confirmed_rundown(self, state):
        # Only the internal meeting transition accepts a background receipt.
        return await self.push_confirmed_output(state, rundown=True)

    async def push_confirmed_output(self, state, *, rundown=False):
        """A committed programme is not necessarily visible on the primary index.html."""
        ws = self.stage_ws
        revision = state["revision"]
        future = asyncio.get_running_loop().create_future()
        protected = state if state.get("confirm_presenter") is True else None
        receipt = (ws, future, protected, rundown, onair_output_signature(state))
        if ws and self.online():
            self._output_receipts[revision] = receipt
        started = time.monotonic()
        try:
            pushed = await self.push_state(state)  # viewers are always updated, even with no primary
            confirmed = False
            if pushed and self.stage_ws is ws and not ws.closed:
                try:
                    confirmed = await asyncio.wait_for(future, ACK_TIMEOUT_SEC)
                except asyncio.TimeoutError:
                    if rundown:
                        snap = self.state.snapshot()
                        stage = snap.get("stage") or {}
                        logger.warning(
                            "[SHOW] rundown receipt timeout revision=%s online=%s stale=%s "
                            "hidden=%s applied=%s local_muted=%s audio_muted=%s",
                            revision, stage.get("online"), stage.get("stale"),
                            self.state.stage_viewport_hidden(), stage.get("applied_revision"),
                            stage.get("output_local_muted"), (snap.get("audio") or {}).get("muted"))
            return {"stage_online": self.online(), "delivered": bool(pushed), "acked": bool(confirmed),
                    **({"background": True} if confirmed == "background" else {}),
                    "effect_ms": int((time.monotonic() - started) * 1000) if pushed else None,
                    "error": None if confirmed or not pushed else "主舞台未确认当前画面"}
        finally:
            if self._output_receipts.get(revision) is receipt:
                self._output_receipts.pop(revision, None)
            if not future.done():
                future.cancel()

    def awaiting_presenter_output(self, revision):
        receipt = self._output_receipts.get(revision)
        return bool(receipt and receipt[0] is self.stage_ws and receipt[2] is not None
                    and not receipt[1].done())

    def confirm_output(self, ws, revision, *, background=False):
        if type(revision) is not int or ws is not self.stage_ws:
            return
        receipt = self._output_receipts.get(revision)
        if not receipt or receipt[0] is not ws or receipt[1].done():
            return
        snap = self.state.snapshot()
        if background:
            if not receipt[3] or not self.state.stage_background_ack_ready():
                return
        matched = snap["revision"] == revision
        if not matched and receipt[2] is None and receipt[4] == onair_output_signature(snap):
            # A private preview edit advanced the global revision; the stage is
            # still confirming the same live programme that was pushed.
            matched = True
        if matched:
            receipt[1].set_result("background" if background else True)
        else:
            receipt[1].set_result(False)

    async def verify_graphic_output(self, revision):
        """Ask only the current primary for fresh visual proof. Never resend state."""
        ws = self.stage_ws
        if not self.online() or ws is None:
            return "stage_disconnected"
        if self._graphic_probe is not None:
            return "probe_pending"
        future = asyncio.get_running_loop().create_future()
        probe = (ws, revision, uuid.uuid4().hex, future)
        self._graphic_probe = probe
        try:
            await ws.send_json({"type": "verify_graphic_output", "revision": revision, "nonce": probe[2]})
            confirmed = await asyncio.wait_for(future, timeout=ACK_TIMEOUT_SEC)
            return "confirmed" if confirmed and self.stage_ws is ws and not ws.closed else "unconfirmed"
        except (asyncio.TimeoutError, ConnectionError, RuntimeError):
            return "unconfirmed"
        finally:
            if self._graphic_probe is probe:
                self._graphic_probe = None
            if not future.done():
                future.cancel()

    def verify_graphic_output_ack(self, ws, revision, nonce):
        probe = self._graphic_probe
        if (probe is not None and ws is self.stage_ws and ws is probe[0] and type(revision) is int
                and revision == probe[1] and nonce == probe[2] and not probe[3].done()):
            probe[3].set_result(self.state.snapshot()["revision"] == revision)

    async def send_command(self, action: str, args: Dict[str, Any],
                           revision: int,
                           timeout: float = ACK_TIMEOUT_SEC) -> Dict[str, Any]:
        ws = self.stage_ws
        if not self.online() or ws is None:
            return {"stage_online": False, "delivered": False, "acked": False,
                    "effect_ms": None, "error": None}
        command_id = "cmd-" + uuid.uuid4().hex[:16]
        loop = asyncio.get_running_loop()
        fut: asyncio.Future = loop.create_future()
        started = time.monotonic()
        self.pending[command_id] = {"future": fut, "start": started}
        try:
            await ws.send_json({
                "type": "command", "id": command_id, "action": action,
                "args": args, "revision": revision,
            })
        except Exception as exc:  # noqa: BLE001
            self.pending.pop(command_id, None)
            await self._drop_broken_stage(ws, "send_command")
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
        for receipt in self._output_receipts.values():
            future = receipt[1]
            if not future.done():
                future.set_result(False)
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
                await _send_json_bounded(ws, payload)
            except Exception:  # noqa: BLE001
                self.monitors.discard(ws)
                removed = True
        # A failed/closed final subscriber must turn the tap off even before
        # the route's cleanup runs.
        if removed and not self.monitors:
            await self._reconcile_monitors()


SHOW_STAGE = web.AppKey("show_stage", StageBridge)
SHOW_MEETING_WATCH = web.AppKey("show_meeting_watch", asyncio.Task)
SHOW_STAGE_WATCH = web.AppKey("show_stage_watch", asyncio.Task)

# 会议收尾与会话切换的兜底观察间隔；只读 runner.brain.state，不参与主持链路。
MEETING_WATCH_SEC = 2.0


def _brain_meeting_scope(brain) -> tuple:
    """会议身份 ``(instance_id, program_session_id)``；缺字段为 None。

    同一会议的节目会话可以复用/重绑，但会议实例 id（brain.meeting_id）不会
    随换场改变，所以优先用它识别被结束的那一场。
    """
    if brain is None:
        return None, None
    instance_id = getattr(brain, "meeting_id", None)
    session_id = getattr(brain, "sessionid", None)
    instance_id = instance_id.strip() if isinstance(instance_id, str) else None
    session_id = session_id.strip() if isinstance(session_id, str) else None
    return instance_id or None, session_id or None


def _same_meeting_instance(left, right) -> bool:
    """两个 brain 是否属于同一场会议；复用节目会话不算同一场。"""
    if not left or not right:
        return False
    left_instance, left_session = left
    right_instance, right_session = right
    if left_instance or right_instance:
        return bool(left_instance and right_instance and left_instance == right_instance)
    return bool(left_session and right_session and left_session == right_session)


def _watch_live_brain(host_runner, live_states):
    brain = getattr(host_runner, "brain", None)
    if brain is not None and getattr(brain, "state", None) in (live_states or ()):
        return brain
    return None


class MeetingEndWatcher:
    """把“主持会议结束 / 换场”转成一次舞台内容复位。

    舞台页刷新和多观众页面都从同一份 ShowState 恢复节目与资料；如果会议
    结束后不清理，上一场的名牌/屏幕资料会跟着刷新重新上大屏（2026-12-10
    现场：会议已收尾，刷新仍看到“联调验收…”资料和“正式开场”名牌）。
    会议进行中（含 closing 收尾语）不动任何状态，brain 变 closed 之后才清。
    换会（runner 换成新的 brain）同样按上一场结束处理：新会议不能继承
    还没撤下的内容。
    """

    def __init__(self, live_states) -> None:
        self._live_states = tuple(live_states or ())
        self._brain = None
        self._live = False

    def observe(self, brain):
        """返回刚结束那场的身份 ``(instance_id, session_id)``，未结束返回 None。"""
        live = bool(brain is not None
                    and getattr(brain, "state", None) in self._live_states)
        if brain is not self._brain:
            previous = self._brain
            ended = previous is not None and self._live
            self._brain = brain
            self._live = live
            return _brain_meeting_scope(previous) if ended else None
        ended = self._live and not live
        self._live = live
        return _brain_meeting_scope(brain) if ended else None


def _ended_meeting_record(registry, ended_scope, current_live):
    """只按被结束那场的身份找档案；绝不拿当前活跃会议当兜底。"""
    instance_id, session_id = ended_scope or (None, None)
    if instance_id:
        record = registry.get(instance_id)
        if record is not None:
            return record
    if not session_id:
        if instance_id:
            return None
        # 旧 brain 完全没有身份字段时才保留原行为，且当前不能有别的活跃场。
        return registry.active() if current_live is None else None
    live_id = getattr(current_live, "meeting_id", None) if current_live is not None else None
    matches = []
    for record in registry.list(limit=1000):
        if live_id and record.get("instance_id") == live_id:
            continue
        if (record.get("instance_id") == session_id
                or record.get("program_session_id") == session_id):
            matches.append(record)
    if not matches:
        return None
    active = [r for r in matches if r.get("state") in ("live", "closing")]
    pool = active or matches
    pool.sort(key=lambda r: (int(r.get("started_at") or 0), r.get("instance_id") or ""))
    return pool[0]


async def _settle_ended_meeting(app: web.Application, state: ShowState,
                                bridge: StageBridge, *,
                                ended_scope, host_runner, live_states) -> None:
    """收尾刚结束的一场：只处理观察到的原身份，异步边界后重新核对作用域。"""
    current = _watch_live_brain(host_runner, live_states)
    if current is not None and _same_meeting_instance(
            ended_scope, _brain_meeting_scope(current)):
        # 同一会议实例恢复/接管到新 brain：会议仍在进行，保留现场与媒体授权。
        return

    closed_record = None
    registry = app.get("meeting_registry")
    if registry is not None:
        record = _ended_meeting_record(registry, ended_scope, current)
        if record is not None and record.get("state") in ("live", "closing"):
            record = registry.close(record["instance_id"])
            closed_record = record
            logger.info("[MEETING] watcher archived ended instance=%s",
                        record.get("instance_id"))

    # 新一场 B 已在运行：只归档旧场，不撤 B 的音频/字幕/画面，也不发迟到的旧关闭快照。
    if _watch_live_brain(host_runner, live_states) is not None:
        return

    if closed_record is not None:
        from server.meeting_routes import _publish_meeting  # noqa: PLC0415
        await _publish_meeting(app, closed_record, running=False, state="closed")

    # _publish_meeting 会等广播；期间可能已经换到下一场 B。
    if _watch_live_brain(host_runner, live_states) is not None:
        return

    bridge.stage_audio.revoke()

    def still_current() -> bool:
        return _watch_live_brain(host_runner, live_states) is None

    ended_instance = (ended_scope or (None, None))[0]
    await _clear_meeting_show(
        state, bridge, still_current=still_current,
        meeting_instance=str(ended_instance) if ended_instance else None)


async def _clear_meeting_show(state: ShowState, bridge: StageBridge, *,
                             still_current: Optional[Callable[[], bool]] = None,
                             meeting_instance: Optional[str] = None) -> bool:
    def allowed() -> bool:
        return still_current is None or bool(still_current())

    if not allowed():
        return False
    hold = getattr(bridge, "_media_hold", None)
    if hold is not None:
        await bridge._release_media_hold(hold, intentional=True)
    # 释放旧媒体等异步步骤期间可能已换到新场；不能再清掉新场的名牌/资料。
    if not allowed():
        return False
    if not state.reset_after_meeting(meeting_instance=meeting_instance):
        return False
    logger.info("[SHOW] meeting ended: cleared stage material / name card")
    await bridge.push_state()
    return True


async def _meeting_watch_loop(app: web.Application) -> None:
    state = app[SHOW_STATE]
    bridge = app[SHOW_STAGE]
    host_runner = None
    live_states = None
    watcher = None
    import_failed_logged = False
    last_phase = None
    while True:
        await asyncio.sleep(MEETING_WATCH_SEC)
        # 每轮都尝试解析 host runner：生产实例在 setup_routes 时已导入过 host.runner，
        # 这里必然成功；隔离彩排/精简实例永远没有主持链路，维持“不需要清理”的语义。
        # 之前首次导入失败就 return 会让生产实例一旦遇到瞬时导入异常（依赖/循环导入/
        # 环境未就绪）就永久停止会议收尾清场，舞台刷新会复活上一场内容。
        if host_runner is None:
            try:
                from host.runner import LIVE_STATES, runner as host_runner  # noqa: F811
                live_states = LIVE_STATES
                watcher = MeetingEndWatcher(live_states)
                watcher.observe(host_runner.brain)
            except Exception as exc:  # noqa: BLE001
                # 隔离实例没装主持链路是预期内的；生产实例则会每个间隔重试直到成功。
                if not import_failed_logged:
                    logger.info("[SHOW] host runner unavailable; meeting watch will retry: %s", exc)
                    import_failed_logged = True
                host_runner = None
                continue
            import_failed_logged = False
        previous_brain = getattr(watcher, "_brain", None)
        try:
            ended = watcher.observe(host_runner.brain)
        except Exception:  # noqa: BLE001
            logger.debug("[SHOW] meeting watch failed", exc_info=True)
            continue
        try:
            last_phase = await meeting_session.capture_phase(last_phase)
        except Exception:
            logger.warning("[SHOW] meeting phase checkpoint unavailable", exc_info=True)
        if not ended:
            continue
        try:
            # 自然散会（语音/主持人自己收尾）也必须把会议实例置 closed；
            # 节目会话保留给舞台页 idle/预览，不在这里 close。
            await _settle_ended_meeting(
                app, state, bridge,
                ended_scope=ended,
                host_runner=host_runner,
                live_states=live_states,
            )
        except Exception:  # noqa: BLE001
            logger.exception("[SHOW] clearing stage after meeting failed")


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


def _llm_accepts_guard(llm: Any) -> bool:
    try:
        params = inspect.signature(llm).parameters
    except (TypeError, ValueError):
        return False
    if "should_speak" in params:
        return True
    return any(param.kind is inspect.Parameter.VAR_KEYWORD
               for param in params.values())


def _make_effect_executor(request: web.Request):
    app = request.app

    def executor(action: str, args: Dict[str, Any]) -> Dict[str, Any]:
        if action == "panic":
            # Best effort: the safety state is already committed before this runs.
            try:
                sessionid, avatar = _stage_avatar(request)
                flush = getattr(avatar, "flush_talk", None)
                if callable(flush):
                    flush()
            except Exception:  # noqa: BLE001
                logger.debug("[SHOW] panic flush_talk skipped", exc_info=True)
                return {}
            return {"sessionid": sessionid, "type": "panic"}
        if action == "interrupt":
            sessionid, avatar = _stage_avatar(request)
            avatar.flush_talk()
            return {"sessionid": sessionid, "type": "interrupt"}
        if action == "say_text":
            state = get_show_state(app)
            if state._audio.get("muted") or state.safety_hold_active():
                raise ShowCommandError("现场已静音，不能发起播报", 409, "safety_hold")
            sessionid, avatar = _stage_avatar(request)
            text = str(args.get("text") or "").strip()
            kind = str(args.get("type") or "echo").strip().lower()
            if args.get("interrupt"):
                avatar.flush_talk()
            datainfo: Dict[str, Any] = {"kind": "manual"}
            try:
                presenter = str(((state.snapshot().get("display") or {})
                                 .get("presenter") or "")).strip()
                if presenter:
                    datainfo["_stage_presenter"] = presenter
            except Exception:
                pass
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
                epoch = state._cue_epoch

                def should_speak() -> bool:
                    return (state._cue_epoch == epoch
                            and not state._audio.get("muted"))

                runner = functools.partial(llm, text, avatar, datainfo)
                if _llm_accepts_guard(llm):
                    runner = functools.partial(
                        llm, text, avatar, datainfo, should_speak=should_speak)
                asyncio.get_running_loop().run_in_executor(None, runner)
            return {"sessionid": sessionid, "type": kind, "queued": True}
        raise ShowCommandError("不支持的服务端动作：%s" % action, 400, "invalid")

    return executor


# ─── HTTP handlers ──────────────────────────────────────────────────
def _mirror_state_response(request, body: bytes) -> web.Response:
    # Only a client holding the last successfully applied representation sends its tag.
    # Heartbeats and subtitles can change independently of the show revision.
    digest = hashlib.sha256(body).hexdigest()
    headers = {
        "Cache-Control": "no-store",
        "X-Kunyu-Server-Time-Ms": str(time.time_ns() // 1_000_000),
        "ETag": f'"{digest}"',
    }
    if any(tag.value in (digest, "*") for tag in request.if_none_match or ()):
        return web.Response(status=304, headers=headers)
    return web.Response(body=body, content_type="application/json", headers=headers)


async def show_state_get(request: web.Request) -> web.Response:
    state = get_show_state(request.app)
    if request.query.get("view") == "mirror":
        payload = {"code": 0, "data": state.snapshot(mirror=True)}
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        return _mirror_state_response(request, body)
    return _no_store({"code": 0, "data": state.snapshot()})


def _material_meeting(app):
    registry = app.get("meeting_registry")
    if registry is None:
        return None
    state = get_show_state(app)

    def current():
        # Never trust a client-supplied event_id. Resolve this single record
        # on the material worker; don't scan every past meeting on each poll.
        instance = state.meeting_instance_id()
        record = registry.get(instance) if instance else None
        if (record and record.get("instance_id") == instance
                and record.get("state") in ("starting", "live", "closing")):
            return record
        return None

    return current


# ProbeManager only checks health, voices and model-list URLs. Keep this
# separate from ShowState: neither the audience nor stage GO depends on it.
_ENGINE_LINKS = {
    "asr": ("语音识别", "转写"),
    "tts": ("语音合成", "出声"),
    "llm": ("AI 问答", "回答"),
    "render": ("画面渲染", "出画"),
}

# #329：诊断不能只说哪里不行。每项检查带一个静态动作入口，前端逐条渲染。
# 只放真实页面/面板；未知检查与引擎探活默认「重新预检」，避免出现死链。
_PREFLIGHT_ACTIONS = {
    "stage": {"kind": "open", "label": "打开观众大屏", "href": "/index.html"},
    "avatar": {"kind": "open", "label": "接通数字人画面",
               "href": "/console.html?panel=avatar&host_library=1"},
    "frame": {"kind": "open", "label": "查看画面回传", "href": "/event/stage-preview.html"},
    "lease": {"kind": "open", "label": "接管播控", "href": "/console.html"},
    "audio": {"kind": "open", "label": "检查声音开关", "href": "/console.html"},
    "captions": {"kind": "open", "label": "检查字幕设置", "href": "/console.html"},
    "meeting": {"kind": "open", "label": "打开会议主持", "href": "/host.html"},
    "kb": {"kind": "open", "label": "选择资料包",
           "href": "/console.html?panel=materials"},
}
_PREFLIGHT_ACTION_RETRY = {"kind": "retry", "label": "重新预检"}
_PREFLIGHT_ACTION_ENGINE = {"kind": "open", "label": "打开服务监控", "href": "/admin.html"}


def annotate_preflight_actions(checks):
    """Attach a copy of the static action hint to each check (never mutates the map)."""
    for check in checks:
        if not isinstance(check, dict):
            continue
        action = _PREFLIGHT_ACTIONS.get(check.get("id"))
        if action is None:
            action = (_PREFLIGHT_ACTION_ENGINE if check.get("scope") == "engine_link"
                      else _PREFLIGHT_ACTION_RETRY)
        check["action"] = dict(action)
    return checks


def _engine_link_state(item, max_age):
    age = item.get("age_sec")
    if type(age) not in (int, float) or not 0 <= age <= max_age:
        return "unknown", "近期状态未确认"
    status = item.get("status")
    if status == "down":
        return "down", "接口检查失败，请先排查"
    if status == "degraded":
        return "degraded", "接口返回异常，请先排查"
    http, latency = item.get("http_status"), item.get("latency_ms")
    if (status != "up" or type(http) is not int or not 200 <= http < 300
            or type(latency) not in (int, float) or not 0 <= latency < float("inf")):
        return "unknown", "近期状态未确认"
    # Half of the existing two-second HTTP probe budget, not an inference SLA.
    if latency >= 1000:
        return "slow", "接口响应慢"
    return "reachable", "接口可达"


def _engine_checks(probes):
    # Never refresh on demand (including a cold cache) or expose raw URLs,
    # upstream names/errors or credentials to the desk.
    try:
        links = probes.snapshot() if probes is not None else []
        interval = getattr(probes, "interval", 15)
    except Exception:
        links, interval = [], 15
    # At most two polls old, capped even if an operator extended the interval.
    if (not isinstance(links, list) or type(interval) not in (int, float)
            or not 0 < interval < float("inf")):
        links, interval = [], 15
    max_age = min(2 * interval, 60)
    for key, (label, action) in _ENGINE_LINKS.items():
        matches = [v for v in links if isinstance(v, dict) and v.get("key") == key]
        item = matches[0] if len(matches) == 1 else {}
        state, detail = _engine_link_state(item, max_age)
        if state in ("reachable", "slow"):
            detail += "，未验证" + action
        # No model invocation or physical media check: never mark capability OK.
        yield {"id": key, "label": label, "scope": "engine_link", "state": state,
               "detail": detail, "critical": False, "ok": False}


async def show_preflight_get(request: web.Request) -> web.Response:
    state = get_show_state(request.app)
    # Only the director may inspect a pack. Keep the public stage preflight
    # available, and never add private KB information to WS state broadcasts.
    pack = request.query.get("pack", "")
    if not _authorized(request):
        if pack:
            return _unauthorized()
        status = "private"
    else:
        result = await request.app[SHOW_INDEX].read(pack, _material_meeting(request.app))
        status = result["status"]
    data = state.preflight()
    kb = index_check(status)
    data["checks"].append(kb)
    # #159：kb 保持 critical=false（普通会议不因未选资料被拦），但本场选了
    # 资料而索引不可用时，整体 GO/NO-GO 必须反映“资料问答不可用”。
    if index_blocks(status):
        data["status"] = "NO-GO"
    # This endpoint also serves the public stage. No additional diagnostics
    # for anonymous traffic, including installations without a control token.
    if _env_token() and _authorized(request):
        data["checks"].extend(_engine_checks(request.app.get("probe_manager")))
    # #329：逐项修复入口。动作只是页面/面板跳转，不携带任何私密数据。
    data["checks"] = annotate_preflight_actions(data["checks"])
    return _no_store({"code": 0, "data": data})


async def show_audit_get(request: web.Request) -> web.Response:
    state = get_show_state(request.app)
    raw_limit = request.query.get("limit")
    try:
        limit = 100 if raw_limit is None else int(raw_limit)
    except (TypeError, ValueError):
        return _no_store({"code": "invalid",
                          "message": "limit must be an integer"}, 400)
    if limit < 0:
        return _no_store({"code": "invalid",
                          "message": "limit must be >= 0"}, 400)
    raw_before = request.query.get("before")
    before: Optional[int] = None
    if raw_before is not None:
        try:
            before = int(raw_before)
        except (TypeError, ValueError):
            return _no_store({"code": "invalid",
                              "message": "before must be an integer (audit ts in ms)"}, 400)
        if before < 0:
            return _no_store({"code": "invalid",
                              "message": "before must be >= 0"}, 400)
    raw_exclude = (request.query.get("exclude") or "").strip()
    excluded = {x.strip() for x in raw_exclude.split(",") if x.strip()}
    if not excluded:
        page = await asyncio.to_thread(state.audit_page, limit, before)
    else:
        fetch_limit = min(500, max(limit * 5, 100)) if limit > 0 else 0
        page = await asyncio.to_thread(state.audit_page, fetch_limit, before)
        items = [r for r in (page.get("items") or []) if r.get("action") not in excluded]
        page = {**page, "items": items[:limit] if limit > 0 else []}
    return _no_store({"code": 0, "data": page})


# WS 推流用 stage/render/still；HTTP 头的 live/avatar-still 保持不变。
_FRAME_SOURCE = {"live": "render", "avatar-still": "still"}
_FRAME_KIND = {value: key for key, value in _FRAME_SOURCE.items()}


STAGE_FRAME_MAX_AGE_MS = 6000


def pick_frame(app: web.Application):
    """与 ``GET /api/show/frame`` 同优先级：舞台帧 → 渲染旁路 → 形象待机静帧。

    舞台页在后台/最小化时浏览器可能回传黑帧或停止回传：此时（或舞台帧超过
    6 秒）跳过舞台帧，改用渲染线程旁路的最新真实画面；不再把陈旧/黑帧当
    作预览画面。
    """
    state = get_show_state(app)

    def stable(blob, ts, size, source):
        value = int(ts or 0)
        identity = (source, value, _frame_hash(blob), int(size[0]), int(size[1]))
        return blob, state.frame_ts_for_identity(identity, value), size, source

    blob, ts, size = state.frame()
    fresh = bool(blob and ts and state.frame_is_fresh(STAGE_FRAME_MAX_AGE_MS))
    if fresh and not state.stage_viewport_hidden():
        return stable(blob, ts, size, "stage")
    opt = app.get("opt")
    picked = frame_source.SOURCE.fallback(getattr(opt, "avatar_id", "") or "")
    if picked is None:
        return None
    blob, ts, size, kind = picked
    return stable(blob, ts, size, _FRAME_SOURCE.get(kind, kind))


_LAST_FRAME_HASH_BLOB: bytes | None = None
_LAST_FRAME_HASH_VAL: str = ""


def _frame_hash(blob: bytes) -> str:
    """Fast 64-bit content digest for frame dedupe (cached on latest bytes obj)."""
    global _LAST_FRAME_HASH_BLOB, _LAST_FRAME_HASH_VAL
    if blob is _LAST_FRAME_HASH_BLOB and _LAST_FRAME_HASH_VAL:
        return _LAST_FRAME_HASH_VAL
    digest = hashlib.blake2b(blob, digest_size=8).hexdigest()
    _LAST_FRAME_HASH_BLOB = blob
    _LAST_FRAME_HASH_VAL = digest
    return digest


async def show_frame_get(request: web.Request) -> web.Response:
    picked = pick_frame(request.app)
    if picked is None:
        return web.Response(status=404, text="no frame yet",
                            headers={"Cache-Control": "no-store",
                                     "X-Frame-Source": "none"})
    blob, ts, size, source = picked
    frame_hash = _frame_hash(blob)
    identity = f"{source}:{int(ts or 0)}:{frame_hash}:{int(size[0])}x{int(size[1])}"
    etag_value = hashlib.blake2b(identity.encode("ascii", "ignore"),
                                 digest_size=12).hexdigest()
    headers = {
        "Cache-Control": "no-store",
        "ETag": f'"{etag_value}"',
        "X-Frame-Ts": str(ts or 0),
        "X-Frame-Width": str(size[0]),
        "X-Frame-Height": str(size[1]),
        "X-Frame-Hash": frame_hash,
    }
    if source != "stage":
        headers["X-Frame-Source"] = _FRAME_KIND.get(source, source)
    if any(tag.value in (etag_value, "*") for tag in request.if_none_match or ()):
        return web.Response(status=304, headers=headers)
    since_raw = (request.query.get("since_ts") or "").strip()
    if since_raw and ts:
        try:
            if int(since_raw) == int(ts):
                return web.Response(status=204, headers=headers)
        except ValueError:
            pass
    since_hash = (request.query.get("since_hash") or "").strip()
    if since_hash and since_hash == frame_hash:
        return web.Response(status=204, headers=headers)
    return web.Response(body=blob, content_type="image/jpeg", headers=headers)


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
        question, request.query.get("pack", ""), request.query.get("scope", ""),
        _material_meeting(request.app))
    return _no_store({"code": 0, "data": data})


_DECK_MISSING_MESSAGE = "找不到演示文稿，请重新添加。"


def _read_deck_pages(deck_id: str) -> int:
    from server.deck_routes import ROOT
    meta_path = ROOT / deck_id / "meta.json"
    if not meta_path.is_file():
        raise ShowCommandError(_DECK_MISSING_MESSAGE, 400, "invalid")
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise ShowCommandError(_DECK_MISSING_MESSAGE, 400, "invalid") from None
    pages = meta.get("pages") if isinstance(meta, dict) else None
    if isinstance(pages, bool) or not isinstance(pages, int) or pages < 1:
        raise ShowCommandError(_DECK_MISSING_MESSAGE, 400, "invalid")
    return pages


async def _prepare_deck_preview(payload: Dict[str, Any], action: str) -> None:
    if action != "graphic_preview":
        return
    args = payload.get("args")
    if not isinstance(args, dict):
        return
    graphic = args.get("graphic", args)
    if not isinstance(graphic, dict) or graphic.get("kind") != "deck":
        return
    key = graphic.get("id")
    from server.deck_routes import DECK_ID
    if not isinstance(key, str) or not DECK_ID.fullmatch(key):
        raise ShowCommandError(_DECK_MISSING_MESSAGE, 400, "invalid")
    graphic["pages"] = await asyncio.to_thread(_read_deck_pages, key)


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
    action = payload.get("action")
    session = meeting_session.live_context() if isinstance(action, str) and action in meeting_session.PROGRAM else None
    prior = ((meeting_session.live_context(), state.snapshot().get("lease"))
             if action in ("lease_acquire", "lease_release", "lease_takeover") else None)
    try:
        result = await state.execute(payload, deliver=bridge,
                                     executor=_make_effect_executor(request),
                                     prepare=_prepare_deck_preview)
    except ShowCommandError as exc:
        return _error_response(exc)
    except Exception as exc:  # noqa: BLE001
        logger.exception("[SHOW] command failed:")
        return _no_store({"code": "internal", "message": str(exc)}, 500)
    if session:
        await meeting_session.capture_program(session, result)
    response = _no_store({"code": 0, "data": result})
    if action in ("lease_acquire", "lease_takeover", "lease_renew", "lease_release"):
        await bridge.reconcile_stage_plan()
    if prior is not None:
        director_resume_routes.observe(request, response, state, prior, payload, result, configured=_env_token)
    return response


async def show_graphic_output_verify(request: web.Request) -> web.Response:
    # Same token contract as TAKE, plus a live lease and exact committed graphic.
    if not _authorized(request):
        return _unauthorized()
    if request.headers.get("Sec-Fetch-Site", "same-origin") != "same-origin":
        return _unauthorized()
    if request.content_type != "application/json":
        return _no_store({"code": "invalid", "message": "JSON required"}, 415)
    try:
        payload = await request.json()
    except web.HTTPRequestEntityTooLarge:
        raise
    except (ValueError, TypeError):
        payload = None
    entry = payload.get("graphic") if isinstance(payload, dict) else None
    if (not isinstance(entry, dict) or type(payload.get("revision")) is not int
            or not all(isinstance(payload.get(k), str) and payload[k]
                       for k in ("actor", "lease_id", "control_run"))):
        return _no_store({"code": "invalid", "message": "invalid graphic proof request"}, 400)
    state = get_show_state(request.app)
    revision = payload["revision"]
    fields = ("id", "kind", "page", "rundown_id", "cue_id", "taken_at")

    def still_exact():
        snapshot = state.snapshot()
        lease = state.active_lease()
        graphic = snapshot.get("graphic", {}).get("program") or {}
        return (lease and lease.get("id") == payload["lease_id"] and lease.get("actor") == payload["actor"]
                and (snapshot.get("lease") or {}).get("control_run") == payload["control_run"]
                and (snapshot.get("meeting") or {}).get("instance_id") == payload.get("meeting_instance")
                and snapshot["revision"] == revision and graphic.get("kind") in ("deck", "material")
                and all(graphic.get(k) == entry.get(k) for k in fields))

    if not still_exact():
        return _no_store({"code": "scope_changed", "message": "节目、资料或播控已变化，请重新核对。"}, 409)
    reason = await request.app[SHOW_STAGE].verify_graphic_output(revision)
    if not still_exact():
        return _no_store({"code": "scope_changed", "message": "节目、资料或播控已变化，请重新核对。"}, 409)
    return _no_store({"code": 0, "data": {"confirmed": reason == "confirmed", "reason": reason,
                                           "revision": revision}})


async def _read_show_audio_upload(request: web.Request):
    """Read one multipart file part in bounded chunks (never request.post())."""
    limit = MAX_AUDIO_BYTES
    if request.content_type != "multipart/form-data":
        raise ShowCommandError("invalid multipart form", 400, "invalid")
    if (request.content_length is not None
            and request.content_length > limit + MAX_AUDIO_HEADER_SLACK):
        raise ShowCommandError("audio file exceeds 50MB", 413, "invalid")
    part = None
    try:
        reader = await request.multipart()
        while True:
            item = await reader.next()
            if item is None:
                break
            # Match the old request.post() fallback: any uploaded file field.
            if getattr(item, "filename", None):
                part = item
                break
            await item.release()
        if part is None:
            raise ShowCommandError("file is required", 400, "invalid")
        data = bytearray()
        while True:
            chunk = await part.read_chunk(AUDIO_CHUNK_BYTES)
            if not chunk:
                break
            if len(data) + len(chunk) > limit:
                raise ShowCommandError("audio file exceeds 50MB", 413, "invalid")
            data.extend(chunk)
    except ShowCommandError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise ShowCommandError("invalid multipart form", 400, "invalid") from exc
    if not data:
        raise ShowCommandError("empty file", 400, "invalid")
    return bytes(data), (getattr(part, "filename", "") or "")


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

        def preflight():
            snap = state.snapshot()
            lease = state.active_lease()
            if not lease or not lease_id or lease_id != lease.get("id"):
                raise ShowCommandError("需要有效的编导租约：请先 lease_acquire", 403,
                                       "lease_required",
                                       data={"revision": snap["revision"], "state": snap})
            if snap["revision"] != revision:
                raise ShowCommandError("revision 已变化（当前 %d）" % snap["revision"],
                                       409, "conflict",
                                       data={"revision": snap["revision"], "state": snap})
            return _stage_avatar(request)

        # Unknown commands validate authority and target before unpacking the body;
        # cached/in-flight command_ids still read the body to fingerprint its
        # content exactly like state.execute() duplicate detection.
        known = state.command_known(command_id)
        target = None if known else preflight()
        raw, filename = await _read_show_audio_upload(request)
        digest = hashlib.sha256()
        digest.update(filename.encode("utf-8", "replace"))
        digest.update(b"\0")
        digest.update(raw)

        async def executor(action: str, args: Dict[str, Any]) -> Dict[str, Any]:
            sessionid, avatar = _stage_avatar(request)
            if target is not None and (sessionid != target[0] or avatar is not target[1]):
                raise ShowCommandError("舞台画面已切换，音频未入队", 409, "conflict")
            # The upload may take a while: revalidate the authority captured
            # before reading so a mid-upload switch cannot misdeliver.
            lease_now = state.active_lease()
            if not lease_now or lease_now.get("id") != lease_id:
                raise ShowCommandError("编导租约已变化，音频未入队", 409, "lease_required")
            if state.snapshot().get("revision") != revision:
                raise ShowCommandError("节目已变化，音频未入队", 409, "conflict")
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
            "args": {"bytes": len(raw), "filename": filename},
            "request_digest": digest.hexdigest(),
        }, deliver=bridge, executor=executor, internal=True)
        return _no_store({"code": 0, "data": result})
    except ShowCommandError as exc:
        return _error_response(exc)
    except Exception as exc:  # noqa: BLE001
        logger.exception("[SHOW] audio upload failed:")
        return _no_store({"code": "invalid", "message": str(exc)}, 400)


# ─── WebSocket handlers ─────────────────────────────────────────────
async def show_ws(request: web.Request) -> web.WebSocketResponse:
    role = str(request.query.get("role") or "").strip().lower()
    # operator/display 是控制面/媒体面的新名字；旧 stage/viewer 继续可用。
    display = role == "display"
    role = {"operator": "stage", "display": "viewer"}.get(role, role)
    if not role or role not in {"stage", "viewer"}:
        ws = web.WebSocketResponse(heartbeat=20)
        await ws.prepare(request)
        await ws.send_json({"type": "error",
                            "message": "role is required (operator|display, stage|viewer aliases)"})
        await ws.close(code=4400, message=b"role required or unexpected")
        return ws
    if not _authorized(request, ws=True):
        ws = web.WebSocketResponse(heartbeat=20)
        await ws.prepare(request)
        await ws.send_json({"type": "error", "message": "invalid control token"})
        await ws.close(code=4401, message=b"unauthorized")
        return ws
    if role == "stage" and _origin_required(request):
        return await _reject_origin(request, _STAGE_ORIGIN_REQUIRED_MESSAGE)

    if role == "viewer":
        return await show_viewer_ws(request, display=display)

    state = get_show_state(request.app)
    bridge: StageBridge = request.app[SHOW_STAGE]
    ws = web.WebSocketResponse(heartbeat=20, max_msg_size=MAX_WS_MSG_BYTES)
    await ws.prepare(request)
    page = request.query.get("page")
    owner = request.query.get("owner")
    # 新页自己声明“可见”：只有明确 visible=1 才允许顶掉在后台的现役页。
    visible_param = str(request.query.get("visible") or "").strip().lower()
    visible = True if visible_param in {"1", "true", "yes"} else (
        False if visible_param in {"0", "false", "no"} else None)
    plan = str(request.query.get("plan") or "").strip()[:128] or None
    attached = await bridge.attach(ws, page=page, owner=owner, visible=visible, plan=plan)
    if not attached:
        await ws.send_json({"type": "error",
                            "message": "另一个舞台页正在控制；本页进入待命"})
        await ws.close(code=4008, message=b"stage busy")
        return ws
    # Keys are snapshotted inside attach under the lock: a later concurrent
    # attach may rotate bridge.media_key/stage_audio.key before this hello is sent.
    hello = {"state": state.snapshot(), "stage_audio_key": attached.stage_audio_key}
    if owner and request.app.get("rtc_manager") is not None:
        from server.stage_media import enabled
        if enabled():
            hello["media_key"] = attached.media_key
    bridge.note_blackout_snapshot(hello["state"])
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
            if kind == "hello" and ws is bridge.stage_ws:
                await bridge._return_media(ws, data.pop("return_media", None) if isinstance(data, dict) else None)
                # _return_media may await a failing media hold; re-check identity
                # after the await so a just-replaced socket cannot mutate state.
                if ws is bridge.stage_ws:
                    state.update_stage_hello(data if isinstance(data, dict) else {},
                                             page=page)
                    # hello/status 都带 viewport：现役页一上报就校准“不可呈现”
                    # 计时（进宽限期或恢复可呈现时清零），比 5s 轮询更跟手。
                    bridge.note_stage_status(ws)
                    await bridge.broadcast_viewer_state()
            elif kind == "status" and ws is bridge.stage_ws:
                changed = state.update_stage_status(
                    data if isinstance(data, dict) else {})
                bridge.note_opening_ack(ws, data)
                bridge.note_stage_status(ws)
                await bridge.reconcile_blackout(ws)
                if changed:
                    await bridge.broadcast_viewer_state()
            elif kind == "caption" and ws is bridge.stage_ws:
                if state.add_caption(data if isinstance(data, dict) else {}):
                    await bridge.broadcast_viewer_state()
            elif kind == "caption_live" and ws is bridge.stage_ws:
                if state.set_caption_live(data if isinstance(data, dict) else {}):
                    await bridge.broadcast_viewer_state()
            elif kind == "frame" and ws is bridge.stage_ws:
                state.set_frame(data if isinstance(data, dict) else {})
            elif kind == "audio" and ws is bridge.stage_ws:
                await bridge.broadcast_audio(data)
            elif kind == "output_applied":
                bridge.confirm_output(ws, payload.get("revision"))
            elif kind == "rundown_applied":
                bridge.confirm_output(ws, payload.get("revision"), background=True)
            elif kind == "graphic_output_verified":
                bridge.verify_graphic_output_ack(ws, payload.get("revision"), payload.get("nonce"))
            elif kind == "ack" and ws is bridge.stage_ws:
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


async def show_viewer_ws(request: web.Request, *, display: bool = False) -> web.WebSocketResponse:
    """只读观众屏：接收同一份 ShowState，不执行命令、不报帧、不占舞台位。

    多屏（大屏 + 监视器/副屏）都显示名牌、资料、字幕与安全画面；编导台的
    命令执行、监视画面和输出开关仍然只认唯一的舞台页。role=display 是
    role=viewer 的别名，hello 里额外标记 display=True；媒体走 RTC /offer。
    无令牌部署下同样要求同源/显式声明（#900）。
    """
    if _origin_required(request):
        return await _reject_origin(request)
    state = get_show_state(request.app)
    bridge: StageBridge = request.app[SHOW_STAGE]
    ws = web.WebSocketResponse(heartbeat=20)
    await ws.prepare(request)
    visible_param = str(request.query.get("visible") or "").strip().lower()
    visible = True if visible_param in {"1", "true", "yes"} else (
        False if visible_param in {"0", "false", "no"} else None)
    standby_param = str(request.query.get("standby") or "").strip().lower()
    standby = True if standby_param in {"1", "true", "yes"} else (
        False if standby_param in {"0", "false", "no"} else None)
    monitor = str(request.query.get("monitor") or "").strip().lower() in {"1", "true", "yes"}
    try:
        await bridge.add_viewer(ws, visible=visible, standby=standby, monitor=monitor)
        hello = {"state": state.snapshot(), "viewer": True}
        if display:
            hello["display"] = True
        await ws.send_json({"type": "hello", "data": hello})
        async for msg in ws:
            if msg.type != web.WSMsgType.TEXT:
                continue
            try:
                payload = json.loads(msg.data)
            except Exception:  # noqa: BLE001
                continue
            if isinstance(payload, dict) and str(payload.get("type") or "") == "ping":
                if isinstance(payload.get("visible"), bool):
                    bridge.viewer_visible[ws] = payload["visible"]
                await ws.send_json({"type": "pong"})
    except (asyncio.CancelledError, ConnectionResetError):
        pass
    finally:
        await bridge.remove_viewer(ws)
        logger.info("[SHOW] viewer websocket closed")
    return ws


async def show_monitor(request: web.Request) -> web.WebSocketResponse:
    if not _authorized(request, ws=True):
        ws = web.WebSocketResponse(heartbeat=20)
        await ws.prepare(request)
        await ws.send_json({"type": "error", "message": "invalid control token"})
        await ws.close(code=4401, message=b"unauthorized")
        return ws
    if _origin_required(request):
        return await _reject_origin(request)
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


def _stage_hold_marker(state, bridge, sid):
    """Retain a render resource only, never issue a control lease or a media grant.

    A live stage page is itself the intent to keep broadcasting: the operator
    may just be on another tab, or the media leg may be briefly broken while
    the page is still connected. That intent no longer waits for a meeting in
    progress. Unbounded retention is capped by rtc_manager's recheck count /
    total-time limits, which reclaim zombie sessions on their own.
    """
    if not bridge.online() or not bridge.media_key or not bridge.stage_owner:
        return None
    intent = state.held_stage_intent(sid)
    if not intent:
        return None
    # Identity binding to the current stage socket and its primary grant keeps
    # retention from leaking onto a replacement show or a different screen.
    return (id(bridge.stage_ws), intent, bridge.stage_ws)



def _deck_live_reasons(state, deck_id):
    """Memory-only deck references (#301); runs on the event loop, never disk.

    Live graphic (on air / preview / rollback copy) is ShowState memory. Disk
    checks (saved rundown SQLite) stay in the deck worker thread.
    """
    out = []
    graphic = state.snapshot().get("graphic") or {}
    for key, label in (("program", "已上屏"), ("preview", "待播"),
                       ("previous_deck", "可回切的上一份")):
        item = graphic.get(key)
        if (isinstance(item, dict) and item.get("kind") == "deck"
                and item.get("id") == deck_id):
            out.append(label)
    return out


def _deck_plan_reasons(deck_id):
    """Disk-only deck reference (#301): current meeting's saved rundown binds it."""
    live = meeting_session.live_context()
    if not live:
        return []
    from server.rundown_advance import deck_in_plan
    _brain, path, key = live
    return ["本场节目单"] if deck_in_plan(path, key, deck_id) else []


def _deck_in_use(state):
    """deck_id -> why the library must not delete it right now (#301).

    Combined helper kept for direct callers/tests; production DELETE samples
    ``_deck_live_reasons`` on the event loop and runs ``_deck_plan_reasons``
    in the worker thread via ``setup_deck_routes``.
    """
    def reasons(deck_id):
        return _deck_live_reasons(state, deck_id) + _deck_plan_reasons(deck_id)
    return reasons


def setup_show_routes(app: web.Application, *, state: Optional[ShowState] = None,
                      state_path: Optional[str] = None,
                      audit_path: Optional[str] = None) -> ShowState:
    """注册 Show Control Plane 路由；返回权威状态机。"""
    if state is None:
        state = ShowState(state_path=state_path, audit_path=audit_path)
    app[SHOW_STATE] = state
    # 进程启动恢复的上一场标题卡/问答卡/资料不跨场（例如强更重启残留 lower_third），
    # 回到默认小泰主持画面；运行中会议收尾仍走 _meeting_watch_loop。
    if state.snapshot()["meeting"].get("running") is not True:
        state.reset_after_meeting()
    app[SHOW_STAGE] = bridge = StageBridge(state)
    # stage.mode 与开场判定共用同一传输判据（show_routes 注入，rundown_start 实现）。
    from server.rundown_start import stage_mode
    state.stage_mode_provider = lambda snapshot: stage_mode(app, snapshot)
    # 渲染健康与舞台传输分开判据：#924 预检/快照必须如实说明人物画面降级。
    state.render_health_provider = lambda: current_render_health(app)
    # 语音合成健康与渲染分开判据：#923 编导台/大屏必须如实说明本句未播。
    state.speech_health_provider = lambda: current_speech_health()
    from tts import status as _tts_status
    _tts_status.set_audit_sink(state.record_runtime_event)
    rtc = app.get("rtc_manager")
    if rtc is not None:
        rtc.stage_hold_marker = lambda sid: _stage_hold_marker(state, bridge, sid)

    opt = app.get("opt")
    if rtc is not None and opt is not None:
        from server.program_supervisor import ProgramSupervisor
        render_url = getattr(opt, "render_url", "") or os.getenv(
            "RENDER_URL", "http://127.0.0.1:18830")
        supervisor = ProgramSupervisor(bridge, state, rtc, render_url)
        app["program_supervisor"] = supervisor

        async def _start_program_supervisor(app: web.Application) -> None:
            app["program_supervisor_task"] = asyncio.create_task(supervisor.run())

        async def _stop_program_supervisor(app: web.Application) -> None:
            task = app.get("program_supervisor_task")
            if task is None:
                return
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

        app.on_startup.append(_start_program_supervisor)
        app.on_cleanup.append(_stop_program_supervisor)

    app[SHOW_MATERIALS] = MaterialReader()
    app.on_cleanup.append(app[SHOW_MATERIALS].close)
    # Diagnostics must never take the interactive material search slot.
    app[SHOW_INDEX] = MaterialReader(probe_index)
    app.on_cleanup.append(app[SHOW_INDEX].close)

    async def _start_meeting_watch(app: web.Application) -> None:
        app[SHOW_MEETING_WATCH] = asyncio.create_task(_meeting_watch_loop(app))

    async def _stop_meeting_watch(app: web.Application) -> None:
        await bridge._release_media_hold(bridge._media_hold, intentional=True)
        task = app.get(SHOW_MEETING_WATCH)
        if task is None:
            return
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        except Exception:  # noqa: BLE001
            logger.debug("[SHOW] meeting watch stop failed", exc_info=True)

    app.on_startup.append(_start_meeting_watch)
    app.on_cleanup.append(_stop_meeting_watch)

    async def _start_stage_watch(app: web.Application) -> None:
        app[SHOW_STAGE_WATCH] = asyncio.create_task(bridge.watch_stage_presence())

    async def _stop_stage_watch(app: web.Application) -> None:
        task = app.get(SHOW_STAGE_WATCH)
        if task is None:
            return
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        except Exception:  # noqa: BLE001
            logger.debug("[SHOW] stage watch stop failed", exc_info=True)

    app.on_startup.append(_start_stage_watch)
    app.on_cleanup.append(_stop_stage_watch)
    from server.deck_routes import setup_deck_routes
    setup_deck_routes(app, _authorized,
                      deck_in_use=_deck_plan_reasons,
                      deck_live_in_use=lambda deck_id: _deck_live_reasons(state, deck_id))
    from server.rundown_advance import setup as setup_rundown_advance
    setup_rundown_advance(app)
    meeting_session.setup(app, authorized=_authorized, configured=_env_token, show_state=get_show_state)
    director_resume_routes.setup(app, authorized=_authorized, configured=_env_token, get_state=get_show_state)
    setup_stage_audio(app, app[SHOW_STAGE], _authorized)
    from server.rehearsal_plan import setup_rehearsal_plan_routes
    setup_rehearsal_plan_routes(app, _authorized)
    from server.rundown_start import setup as setup_rundown_start
    setup_rundown_start(app)
    app.router.add_get("/api/show/state", show_state_get)
    app.router.add_get("/api/show/preflight", show_preflight_get)
    app.router.add_get("/api/show/audit", show_audit_get)
    app.router.add_get("/api/show/frame", show_frame_get)
    from server import frame_ws
    frame_ws.setup(app, _authorized, lambda: pick_frame(app),
                   on_client=lambda on: frame_source.SOURCE.stream(on))
    show_audio.setup(app, _authorized)
    app.router.add_get("/api/show/materials", show_materials)
    app.router.add_post("/api/show/materials", show_materials)
    app.router.add_post("/api/show/command", show_command_post)
    app.router.add_post("/api/show/verify-graphic-output", show_graphic_output_verify)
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
