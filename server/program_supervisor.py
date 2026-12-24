"""节目渲染健康巡检：渲染服务恢复时让舞台重建媒体会话。

只负责一件产品事实：舞台页还在线、节目还有播出意图，但媒体链路因为渲染
服务短暂不可用而断了——渲染恢复后主动让舞台页重连媒体，现场不用冷加载。
它不写 ShowState、不占编导租约、不发节目命令，只是传输层刷新。
"""
from __future__ import annotations

import asyncio
import os
import time
from typing import Any, Awaitable, Callable, Dict, Optional

import aiohttp

from utils.logger import logger

HEALTH_TIMEOUT_SEC = 2.0
DEFAULT_INTERVAL_SEC = 5.0
# 8010 重启后 ShowState 的 desired 会回到 disconnected；舞台页本身要 1-2s
# 才重连回控制面。给页面一个重连窗口，再在“有媒体授权但没有任何媒体连接”
# 时补发一次 avatar_reconnect（老客户端也认这个命令）。
STARTUP_MEDIA_GRACE_SEC = 8.0

HealthProbe = Callable[[], Awaitable[bool]]
ReconnectRequest = Callable[..., Awaitable[dict]]


class ProgramSupervisor:
    """周期探测渲染服务；仅在一次 unhealthy → healthy 后触发一次媒体重建。

    另外在 8010 启动后的宽限期做一次“启动媒体恢复”：舞台页还在、拿到了
    媒体授权、但一条媒体连接都没有时，让页面重建画面。这样重启 8010 后
    大屏不需要人工点「重新连接」（老页面也兼容）。
    """

    def __init__(self, bridge, state, rtc_manager, render_url: str, *,
                 health_probe: Optional[HealthProbe] = None,
                 interval: Optional[float] = None,
                 request_reconnect: Optional[Callable[..., Awaitable[dict]]] = None) -> None:
        self.bridge = bridge
        self.state = state
        self.rtc_manager = rtc_manager
        self.render_url = str(render_url or "").rstrip("/")
        self.healthy: Optional[bool] = None
        self.last_error: str = ""
        self._health_probe: HealthProbe = health_probe or self._default_health_probe
        self._request_reconnect = request_reconnect or bridge.request_reconnect
        self._started_at = time.monotonic()
        self._startup_media_done = False
        raw = os.getenv("KUNYU_PROGRAM_SUPERVISOR_SEC", str(DEFAULT_INTERVAL_SEC)) \
            if interval is None else interval
        try:
            self.interval = float(raw)
        except (TypeError, ValueError):
            self.interval = DEFAULT_INTERVAL_SEC

    def snapshot(self) -> Dict[str, Any]:
        """只读健康快照，供 ShowState 预检/快照与 host status 使用（#924）。

        ``healthy=None`` 表示还没有完成第一次探测，不能当成已失败。
        """
        return {"healthy": self.healthy, "error": self.last_error or ""}

    async def _default_health_probe(self) -> bool:
        if not self.render_url:
            return False
        timeout = aiohttp.ClientTimeout(total=HEALTH_TIMEOUT_SEC)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(self.render_url + "/health") as resp:
                if resp.status != 200:
                    return False
                try:
                    data = await resp.json(content_type=None)
                except Exception:  # noqa: BLE001
                    return False
                return isinstance(data, dict) and data.get("ok") is True

    async def check_once(self) -> bool:
        previous = self.healthy
        try:
            healthy = bool(await self._health_probe())
            self.last_error = ""
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            healthy = False
            self.last_error = str(exc)[:200] or exc.__class__.__name__
        self.healthy = healthy

        if previous is False and healthy:
            logger.info("[PROGRAM] render recovered url=%s", self.render_url)
            await self._recover()
        elif previous is not False and not healthy:
            logger.warning("[PROGRAM] render unhealthy url=%s error=%s",
                           self.render_url, self.last_error or "probe not ok")
        if healthy and not self._startup_media_done:
            await self._ensure_startup_media()
        return healthy

    def _active_media(self) -> bool:
        if self.bridge.media_viewer is not None:
            return True
        sid = None
        getter = getattr(self.state, "stage_session_id", None)
        if callable(getter):
            sid = getter()
        if not sid:
            sid = self.state.presented_stage_sid()
        if not sid:
            return False
        pcs = getattr(self.rtc_manager, "pcs_by_session", {}).get(sid) or ()
        return any(getattr(pc, "connectionState", "") == "connected" for pc in pcs)

    def _media_intended(self) -> Optional[bool]:
        """Whether ShowState still has a media intent (None for light test doubles)."""
        snapshot = getattr(self.state, "snapshot", None)
        if not callable(snapshot):
            return None
        try:
            snap = snapshot() or {}
        except Exception:  # noqa: BLE001
            return None
        avatar = snap.get("avatar") or {}
        stage = snap.get("stage") or {}
        if avatar.get("desired") == "connected":
            return True
        return bool(stage.get("online") and avatar.get("sessionid")
                    and avatar.get("conn") in ("connected", "connecting"))

    async def _ensure_startup_media(self) -> None:
        """8010 启动宽限期后补一次媒体恢复（老页面也认 avatar_reconnect）。"""
        if time.monotonic() - self._started_at < STARTUP_MEDIA_GRACE_SEC:
            return
        stage_ws = getattr(self.bridge, "stage_ws", None)
        if not (self.bridge.online() and stage_ws is not None and not stage_ws.closed
                and getattr(self.bridge, "media_key", "")):
            return
        self._startup_media_done = True
        if self._active_media():
            return
        # 8010 重启后 desired 默认 disconnected；补媒体前先恢复连接意图并推送，
        # 否则舞台媒体连上后 stage.mode 仍停在 lowband、大屏继续被待机层遮盖。
        restore = getattr(self.state, "restore_avatar_intent", None)
        if callable(restore):
            try:
                restored = bool(restore(reason="stage-media-recover"))
            except Exception:  # noqa: BLE001
                restored = False
                logger.warning("[PROGRAM] restore media intent failed", exc_info=True)
            if restored:
                push = getattr(self.bridge, "push_state", None)
                if callable(push):
                    try:
                        await push()
                    except Exception:  # noqa: BLE001
                        logger.warning("[PROGRAM] push recovered media intent failed",
                                       exc_info=True)
        try:
            await self._request_reconnect(reason="stage-media-recover", timeout=1.0)
            logger.info("[PROGRAM] startup stage media reconnect requested")
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            logger.warning("[PROGRAM] startup stage media reconnect failed",
                           exc_info=True)

    async def _recover(self) -> None:
        sid = self.state.presented_stage_sid()
        peer = self.bridge.media_viewer
        stage_ws = getattr(self.bridge, "stage_ws", None)
        if not (self.bridge.online() and stage_ws is not None and not stage_ws.closed
                and sid):
            return
        if peer is not None:
            # Same-origin media is attached: only ask for a rebuild when the
            # server itself stopped seeing real frames from this programme.
            if peer.recent_video_for(sid):
                return
        else:
            # WebRTC viewers do not expose a server-side frame clock here.
            # A connected peer is already a live transport; do not cut it on
            # a health transition alone.
            pcs = getattr(self.rtc_manager, "pcs_by_session", {}).get(sid) or ()
            if any(getattr(pc, "connectionState", "") == "connected" for pc in pcs):
                return
        # 没有任何媒体意图时，渲染恢复不能凭空拉起媒体（否则留下无意图的
        # 低带宽连接，预检/编导台判据与舞台实际传输不一致）。
        if self._media_intended() is False:
            return
        try:
            await self._request_reconnect(reason="render-recovered", timeout=1.0)
            logger.info("[PROGRAM] stage media reconnect requested sid=%s", sid)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            logger.warning("[PROGRAM] stage media reconnect failed sid=%s",
                           sid, exc_info=True)

    async def run(self) -> None:
        if self.interval <= 0:
            logger.info("[PROGRAM] supervisor disabled (interval=%s)", self.interval)
            return
        logger.info("[PROGRAM] supervisor started url=%s interval=%.1fs",
                    self.render_url or "-", self.interval)
        while True:
            try:
                await self.check_once()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                logger.warning("[PROGRAM] supervisor check failed", exc_info=True)
            try:
                await asyncio.sleep(self.interval)
            except asyncio.CancelledError:
                raise
