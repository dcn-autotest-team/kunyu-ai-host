###############################################################################
#  WebRTC 连接管理 + RTC 音频/视频接收
###############################################################################

import json
import asyncio
import os
import re
import time
from typing import Dict, Optional
import queue

import traceback

from aiohttp import web
from aiortc import RTCPeerConnection, RTCSessionDescription, RTCIceServer, RTCConfiguration
from aiortc.contrib.media import MediaRelay
from aiortc.rtcrtpsender import RTCRtpSender
from server import metrics_store

from utils.logger import logger


def _configure_aiortc_video_bitrate() -> None:
    """Raise aiortc's 1080p encoder budget (default H264 = 1 Mbps).

    Measured on 150: 1920x1080@30 inbound H264 was 0.4-1.6 Mbps during speech,
    which is visibly soft on the big screen.  The render source itself is
    sharp (cache-frame Laplacian matches the 1920x1080 JPEG), so the loss is
    the second WebRTC encode.  6 Mbps keeps 1080p30 detail on a LAN; values
    stay env-tunable for remote/NAT deployments.
    """
    try:
        target = int(os.getenv("KUNYU_WEBRTC_VIDEO_BITRATE", "6000000"))
        ceiling = int(os.getenv("KUNYU_WEBRTC_VIDEO_MAX_BITRATE", "10000000"))
    except (TypeError, ValueError):
        target, ceiling = 6000000, 10000000
    try:
        from aiortc.codecs import h264, vpx
        h264.DEFAULT_BITRATE = max(h264.MIN_BITRATE, target)
        h264.MAX_BITRATE = max(h264.MAX_BITRATE, ceiling)
        # H264 is preferred; VP8 is the fallback. libvpx at 1080p needs more
        # than aiortc's 500 kbps default too, but keep it below H264.
        vpx.DEFAULT_BITRATE = max(vpx.MIN_BITRATE, min(target // 2, ceiling))
        vpx.MAX_BITRATE = max(vpx.MAX_BITRATE, min(ceiling, target))
        logger.info("[RTC] video encoder budget h264=%d/%d vpx=%d/%d bps",
                    h264.DEFAULT_BITRATE, h264.MAX_BITRATE,
                    vpx.DEFAULT_BITRATE, vpx.MAX_BITRATE)
    except Exception:
        logger.exception("[RTC] failed to configure video encoder bitrate")


_configure_aiortc_video_bitrate()


# def _rand_session_id(n: int = 6) -> int:
#     """生成 N 位随机 session ID"""
#     return random.randint(10 ** (n - 1), 10 ** n - 1)


from server.session_manager import DuplicateSessionError, MaxSessionError, session_manager

# 客户端自定义 sessionid 只允许这些字符；它会进入录制临时文件名和命令参数
_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

# 「舞台页还在播」的 hold：每 60s 复核一次，但不能无限续命（PR60 的 60s 后门）。
# 2026-12-11 起 hold 不再要求“会议进行中”：舞台页在线且仍持有节目意图，就认为
# 操作员要继续播，短暂断网/页面重连期间不释放渲染会话（否则回来要冷加载 10s）。
# 默认仍是 10 分钟上限（与原 PR60 相同），可用环境变量收紧/放宽；无论多久都必须
# 有上限，避免僵尸页长期占住卡 6 的渲染资源。
STAGE_HOLD_RECHECK_SEC = float(os.environ.get("KUNYU_STAGE_HOLD_RECHECK_SEC", "60"))
STAGE_HOLD_MAX_RECHECKS = int(os.environ.get("KUNYU_STAGE_HOLD_MAX_RECHECKS", "10"))
STAGE_HOLD_MAX_SEC = float(os.environ.get("KUNYU_STAGE_HOLD_MAX_SEC", "600"))


class InvalidOfferError(ValueError):
    pass


class ProgrammeChangedError(RuntimeError):
    pass


class SessionBusyError(RuntimeError):
    """已有会议会话占用数字人渲染，拒绝新连接（单卡只允许一个渲染会话）。"""


async def _drain_ice_checks(transports):
    # aiortc 1.15.0 / aioice 0.10.2: Connection.close() closes UDP but
    # connect() only cancels these tasks after its periodic loop finishes.
    # Cancel their owners, not private STUN timers: Transaction.run() and
    # StunProtocol.request() both release their resources in finally.
    tasks = set()
    for ice in transports:
        connection = getattr(ice, "_connection", None)
        for pair in getattr(connection, "_check_list", ()):
            if pair.state in (pair.State.WAITING, pair.State.FROZEN):
                # Don't start another queued check on next periodic tick.
                connection.check_state(pair, pair.State.FAILED)
            if pair.task is not None and not pair.task.done():
                tasks.add(pair.task)
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)


async def _close_peer(pc):
    """Retire only this peer's ICE checks, never another viewer of the programme."""
    transports = set()
    try:
        for transceiver in getattr(pc, "getTransceivers", lambda: ())():
            transports.add(transceiver.receiver.transport.transport)
        if getattr(pc, "sctp", None) is not None:
            transports.add(pc.sctp.transport.transport)
        for ice in transports:
            if ice.state in ("new", "checking"):
                # An incomplete offer may never have signalled end-of-candidates.
                await ice.addRemoteCandidate(None)
        await _drain_ice_checks(transports)
    finally:
        try:
            await pc.close()
        finally:
            # An inbound check may have been scheduled while close() yielded.
            await _drain_ice_checks(transports)


class RTCManager:
    """
    WebRTC 连接管理器。

    管理 PeerConnection 生命周期、音视频轨道收发、DataChannel。
    """

    def __init__(self, opt):
        """
        Args:
            opt: 全局配置
        """
        self.opt = opt
        self.pcs: set = set()
        # sessionid -> 关联的 PeerConnection，页面刷新重连后可只清理旧连接
        self.pcs_by_session: Dict[str, set] = {}
        # sessionid -> (发起 close 的 task, 实际清理 task)，并发 close 共享同一次清理
        self._closing_sessions: Dict[str, tuple] = {}
        # pc -> 该观众正在消费的节目播放器（多个 pc 共享同一个 player）
        self._players = {}
        # sessionid -> 节目输出：{"avatar", "player", "relay"}
        # 一个节目只渲染一次，所有页面通过 MediaRelay 订阅同一路音视频，
        # 不再“开一个页面就建一套 avatar + 渲染线程”。
        self._programs: Dict[str, dict] = {}
        # sessionid -> 最后一个观众离开后的回收定时器
        self._release_timers: Dict[str, asyncio.TimerHandle] = {}
        # Show Control supplies proof of a specific, still-owned programme.
        # No proof (or no Show Control installed) leaves normal idle GC unchanged.
        self.stage_hold_marker = None
        # sessionid -> {"started": monotonic 秒, "count": 复核次数}：给 PR60
        # 的 hold 续期设上限，防止一个已经没了画面的会话被 60s 一次无限钉住。
        self._hold_rechecks: Dict[str, Dict[str, float]] = {}
        # 页面刷新/切页后的续接宽限；会议进行中给更长窗口
        self.detach_grace = float(os.environ.get("KUNYU_RTC_DETACH_GRACE_SEC", "30"))
        self.meeting_grace = float(os.environ.get("KUNYU_RTC_MEETING_GRACE_SEC", "600"))
        # 同一时间只允许一个浏览器节目会话；并发首连时串行化建会话
        self._program_lock = asyncio.Lock()
        self._peer_connected: Dict[object, bool] = {}
        # pc -> 页面实例 id（同一标签页刷新用同一个 viewer_id，只替换自己那一路）
        self._viewer_ids: Dict[object, str] = {}
        # 多屏声音归属：stage 优先，其次 host，再其次首个 viewer。
        self._viewer_roles: Dict[object, str] = {}
        self._viewer_seq: Dict[object, int] = {}
        self._viewer_seq_next = 0
        # viewer_id -> 首次出现序号：刷新后同一标签页保持原来的声音优先级。
        self._viewer_priority: Dict[str, int] = {}
        # pc -> 本次连接的实例号：刷新后的新连接与旧 pagehide beacon 区分开。
        self._viewer_instances: Dict[object, int] = {}
        self._viewer_instance_next = 0
        self._viewer_session: Dict[object, str] = {}
        self._viewer_channels: Dict[object, set] = {}
        self._pending_connections = {}
        # pc -> 已挂到 avatar 上的字幕队列 / 推送任务，close 时确定性回收
        self._datachannel_queues: Dict[object, set] = {}
        self._datachannel_tasks: Dict[object, set] = {}
        # 未连接回收宽限期（测试可缩短）
        self.unconnected_timeout = 30.0
        # #313：已关闭会话上的 aioice/aiortc 回调错误只留一行 WARNING，并按类型计数。
        self._closed_noise_since: Dict[str, float] = {}
        self._noise_loop = None

    def _note_closed_session(self, sessionid: str) -> None:
        now = time.monotonic()
        self._closed_noise_since[sessionid] = now
        if len(self._closed_noise_since) > 8:
            oldest = min(self._closed_noise_since, key=self._closed_noise_since.get)
            self._closed_noise_since.pop(oldest, None)

    def _closed_session_label(self) -> Optional[str]:
        """关闭窗口内的会话标签；只有一个时精确，多个时宁可写 unknown。

        loop context 不带归属 session，异常多半来自刚关闭的 transport 回调。
        同一窗口关过多个会话时无法证明归属，标错比标 unknown 更糟。
        """
        if not self._closed_noise_since:
            return None
        now = time.monotonic()
        for sid, since in list(self._closed_noise_since.items()):
            if now - since > 300:
                self._closed_noise_since.pop(sid, None)
        labels = list(self._closed_noise_since)
        if not labels:
            return None
        return labels[0] if len(labels) == 1 else "unknown"

    @staticmethod
    def _is_closed_transport_error(exc) -> bool:
        """aioice/aiortc 在 transport 已关闭后的 AttributeError，不是业务异常。"""
        if not isinstance(exc, AttributeError):
            return False
        if "NoneType" not in str(exc or ""):
            return False
        frames = traceback.extract_tb(exc.__traceback__)
        return any("aioice" in f.filename or "aiortc" in f.filename for f in frames)

    def _install_close_noise_handler(self) -> None:
        """在 RTC 首次连接时包一层 loop handler；其它异常仍走原 handler。"""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        if self._noise_loop is loop:
            return
        previous = loop.get_exception_handler()

        def handle(active_loop, context):
            exc = context.get("exception")
            sessionid = self._closed_session_label()
            if sessionid and self._is_closed_transport_error(exc):
                metrics_store.record_rtc_close_noise(type(exc).__name__)
                logger.warning(
                    "[RTC] closed-session loop exception session=%s ts=%.3f type=%s reason=%s",
                    sessionid, time.time(), type(exc).__name__, str(exc)[:200])
                return
            if previous is not None:
                previous(active_loop, context)
            else:
                active_loop.default_exception_handler(context)

        loop.set_exception_handler(handle)
        self._noise_loop = loop


    def _track_peer(self, sessionid, pc, viewer_id=None, role=None):
        self._install_close_noise_handler()
        self.pcs.add(pc)
        self.pcs_by_session.setdefault(sessionid, set()).add(pc)
        self._peer_connected.setdefault(pc, False)
        if viewer_id:
            self._viewer_ids[pc] = str(viewer_id)[:64]
        self._viewer_roles[pc] = str(role or "")[:16]
        if viewer_id:
            priority = self._viewer_priority.get(str(viewer_id)[:64])
            if priority is None:
                priority = self._viewer_seq_next
                self._viewer_priority[str(viewer_id)[:64]] = priority
                self._viewer_seq_next += 1
        else:
            priority = self._viewer_seq_next
            self._viewer_seq_next += 1
        self._viewer_seq[pc] = priority
        instance = self._viewer_instance_next
        self._viewer_instances[pc] = instance
        self._viewer_instance_next += 1
        self._viewer_session[pc] = sessionid

        async def expire_unconnected_peer():
            if self._viewer_instances.get(pc) != instance:
                return
            if pc.connectionState != "connected" and pc in self.pcs_by_session.get(sessionid, ()):
                logger.warning("WebRTC session %s did not connect within %gs",
                               sessionid, self.unconnected_timeout)
                # 只回收这一路观众，不销毁整个节目：同一场会议可能还有别的
                # 页面在看，刷新后的新页面也可能马上接回来。
                await self._detach_peer(sessionid, pc, expired=True)

        def schedule_expiry():
            if self._viewer_instances.get(pc) != instance:
                return
            self._pending_connections.pop(pc, None)
            asyncio.create_task(expire_unconnected_peer())

        self._pending_connections[pc] = asyncio.get_running_loop().call_later(
            self.unconnected_timeout, schedule_expiry
        )

        @pc.on("connectionstatechange")
        async def on_connectionstatechange():
            if self._viewer_instances.get(pc) != instance:
                return
            logger.info("Connection state is %s", pc.connectionState)
            if pc.connectionState == "connected":
                self._peer_connected[pc] = True
                timer = self._pending_connections.pop(pc, None)
                if timer is not None:
                    timer.cancel()
            if (pc.connectionState in ("failed", "closed")
                    and pc in self.pcs_by_session.get(sessionid, ())):
                await self._detach_peer(sessionid, pc)

    def _ensure_program(self, sessionid, avatar_session):
        """每个节目会话只建一个 HumanPlayer + MediaRelay。

        第一个页面把音视频轨道加入自己的 PeerConnection；后续页面拿到的是
        MediaRelay 的订阅轨道，共享同一套帧、时间戳和字幕事件，不会重复渲染。
        """
        program = self._programs.get(sessionid)
        if program is not None and program.get("avatar") is avatar_session:
            return program

        from server.webrtc import HumanPlayer

        player = HumanPlayer(avatar_session)
        relay = MediaRelay()
        program = {"avatar": avatar_session, "player": player, "relay": relay}
        self._programs[sessionid] = program
        output = getattr(avatar_session, "output", None)
        if output is not None:
            output._player = player
        logger.info("[RTC] program ready session=%s avatar=%s",
                    sessionid, type(avatar_session).__name__)
        return program

    def _add_tracks(self, pc, avatar_session, sessionid):
        program = self._ensure_program(sessionid, avatar_session)
        player, relay = program["player"], program["relay"]
        self._players[pc] = player
        # 只读观众/编导台监视器按“最新帧”订阅：默认的 buffered=True 会给每个
        # 订阅者建无限队列，第二路编码稍慢就会越积越久，预览比大屏慢数秒。
        viewer = self._viewer_roles.get(pc) == "viewer"
        latest = not viewer
        pc.addTrack(relay.subscribe(player.audio, buffered=latest))
        pc.addTrack(relay.subscribe(player.video, buffered=latest))

    def _demote_other_stage_peers(self, sessionid, keep):
        """A new primary stage takes audio from a standby stage page.

        A page that yielded stage control keeps its media connection alive so
        its picture stays readable. That old pc must no longer rank as the
        stage audio owner, otherwise the new visible stage joins muted
        (audio_owner=false) and cannot open a meeting until the old page closes.
        """
        for pc in list(self.pcs_by_session.get(sessionid) or ()):
            if pc is not keep and self._viewer_roles.get(pc) == "stage":
                self._viewer_roles[pc] = "viewer"

    def _audio_owner_pc(self, sessionid):
        """节目里唯一该出声的观众：stage 优先，其次 host，再其次首个 viewer。"""
        pcs = list(self.pcs_by_session.get(sessionid) or ())
        if not pcs:
            return None
        rank = {"stage": 0, "host": 1}
        return min(pcs, key=lambda pc: (rank.get(self._viewer_roles.get(pc, ""), 2),
                                        self._viewer_seq.get(pc, 0)))

    def _viewer_state(self, sessionid, pc):
        pcs = list(self.pcs_by_session.get(sessionid) or ())
        owner = self._audio_owner_pc(sessionid)
        return {"type": "viewer_state", "audio_owner": bool(owner is pc),
                "viewer_count": len(pcs), "role": self._viewer_roles.get(pc, "")}

    def _notify_viewer_state(self, sessionid):
        pcs = list(self.pcs_by_session.get(sessionid) or ())
        for pc in pcs:
            payload = json.dumps(self._viewer_state(sessionid, pc), ensure_ascii=False)
            for channel in list(self._viewer_channels.get(pc, ())):
                try:
                    if getattr(channel, "readyState", "") == "open":
                        channel.send(payload)
                except Exception:
                    logger.debug("[RTC] viewer_state send failed", exc_info=True)

    async def _create_pc_and_answer(self, avatar_session, sessionid, offer,
                                    viewer_id=None, role=None):
        """创建 PeerConnection、添加轨道、SDP 交换，返回已完成 answer 的 pc"""
        # stun 为空时传空列表（禁用 STUN），否则传入指定 STUN
        ice_servers = [RTCIceServer(urls=self.opt.stun)] if self.opt.stun else []
        pc = RTCPeerConnection(
            configuration=RTCConfiguration(iceServers=ice_servers)
        )
        self._track_peer(sessionid, pc, viewer_id=viewer_id, role=role)
        try:
            await self._configure_peer_answer(pc, avatar_session, sessionid, offer)
        except (Exception, asyncio.CancelledError):
            # Roll back this offer only; a concurrent viewer may already have its answer.
            await self._detach_peer(sessionid, pc)
            raise
        return pc

    async def _configure_peer_answer(self, pc, avatar_session, sessionid, offer):
        # 添加发送轨道
        self._add_tracks(pc, avatar_session, sessionid)

        # 设置编解码器偏好
        capabilities = RTCRtpSender.getCapabilities("video")
        preferences = list(filter(lambda x: x.name == "H264", capabilities.codecs))
        preferences += list(filter(lambda x: x.name == "VP8", capabilities.codecs))
        preferences += list(filter(lambda x: x.name == "rtx", capabilities.codecs))
        transceiver = pc.getTransceivers()[1]
        transceiver.setCodecPreferences(preferences)

        # DataChannel（推送字幕等消息）
        self._setup_datachannel(pc, avatar_session)

        try:
            await pc.setRemoteDescription(offer)
        except (ValueError, IndexError, AssertionError) as exc:
            raise InvalidOfferError("invalid SDP offer") from exc
        # HumanPlayer always sends both tracks. Missing sections cannot negotiate.
        if not all(t.mid is not None for t in pc.getTransceivers()):
            raise InvalidOfferError("offer must include audio and video")
        answer = await pc.createAnswer()
        await pc.setLocalDescription(answer)

    def _meeting_active_session(self):
        """返回仍在进行中的会议所绑定的 sessionid（无会议/已结束返回 None）。

        单卡 4090 同时只能渲染一路 25fps；会议进行中时任何第二个页面都会把
        帧率拉垮（实测双会话掉到 3-6fps）。这里以 brain 状态为准判断“开会中”。
        """
        try:
            from host.runner import runner
        except Exception:
            return None
        brain = getattr(runner, "brain", None)
        if not brain:
            return None
        # idle=刚创建待启动；discussing/closing=会议进行中；closed=已结束
        if getattr(brain, "state", None) not in ("idle", "discussing", "closing"):
            return None
        return getattr(brain, "sessionid", None)

    async def _enforce_single_active_session(self, incoming_sid=None):
        """WHEP/外部集成路径的兼容策略：显式 sessionid 仍保持独占。

        浏览器页面（/offer）不再走这里：多个页面共享同一路节目输出，
        由 MediaRelay 分发，不会重复渲染。
        """
        active = self._meeting_active_session()
        alive = {sid for sid, pcs in self.pcs_by_session.items() if pcs}
        if active and active in alive:
            raise SessionBusyError(
                "已有会议正在使用数字人（同一时间只允许一个页面）。"
                "请关闭其他页面或等待会议结束后再连接。"
            )
        for sid in list(session_manager.sessions.keys()):
            # active 是后台仍在进行的会议；即使旧页面的 WebRTC 已掉线，也不能
            # 在这里回收它，否则第二个页面一连就把正在播的会议掐掉。
            if sid and sid != incoming_sid and sid != active:
                if self._stage_peer_attached(sid):
                    raise SessionBusyError(
                        "舞台正在预览/彩排中，不能通过 WHEP 连接替换；"
                        "请先在舞台页断开后再连接。"
                    )
                logger.info("Single-session policy: closing idle session %s", sid)
                await self.close_session(sid)

    def _stage_peer_attached(self, sessionid):
        """该会话是否仍挂载活跃的舞台 pc（预览/彩排或舞台页观众）。"""
        for pc in list(self.pcs_by_session.get(sessionid) or ()):
            if self._viewer_roles.get(pc) == "stage":
                return True
        return False

    def _current_program_sid(self):
        """当前可复用的节目会话；优先会议绑定，其次最近创建的浏览器会话。"""
        active = self._meeting_active_session()
        if active and session_manager.get_session(active) is not None:
            return active
        for sid in reversed(list(self._programs)):
            if sid != "prewarm" and session_manager.get_session(sid) is not None:
                return sid
        for sid, avatar in reversed(list(session_manager.sessions.items())):
            if sid != "prewarm" and avatar is not None:
                return sid
        return None

    def _cancel_release(self, sessionid):
        timer = self._release_timers.pop(sessionid, None)
        if timer is not None:
            timer.cancel()
        # 页面接回/换会/关闭后重新开始一轮新的宽限，旧 hold 的复核窗口不再适用。
        self._hold_rechecks.pop(sessionid, None)

    def _sync_brain_session(self, sessionid):
        """节目会话变化时把进行中的会议绑到它，避免 brain 指向已释放的 sid。"""
        if not sessionid:
            return
        try:
            from host.runner import runner
        except Exception:
            return
        brain = getattr(runner, "brain", None)
        if brain is None or getattr(brain, "state", None) not in ("idle", "discussing", "closing"):
            return
        if getattr(brain, "sessionid", None) != sessionid:
            logger.info("[RTC] meeting rebound to program session=%s", sessionid)
            try:
                brain.set_sessionid(sessionid)
            except Exception:
                logger.exception("[RTC] meeting rebind failed:")

    async def _replace_browser_peers(self, sessionid, viewer_id=None, *, role=None):
        """刷新页面的旧连接让位给新连接；节目和其他观众保持不动。

        只关闭同一个 viewer_id 的旧 pc。没有 viewer_id 时什么都不关：
        宁可让旧连接自行掉线，也不能把另一个屏幕踢黑。

        role='viewer'（编导台预览/只读观众）只能替换同 viewer_id 的只读连接，
        绝不能关掉主舞台的 RTC peer；否则同一浏览器标签继承/复制了相同
        sessionStorage viewer_id 时，console 预览一挂载就会把大屏媒体连接
        踢掉（画面冻结、播报无声，但控制面仍显示已连接）。
        """
        if not viewer_id:
            return
        pcs = self.pcs_by_session.get(sessionid, set())
        stale = [pc for pc in pcs if self._viewer_ids.get(pc) == viewer_id
                 and not (role == "viewer" and self._viewer_roles.get(pc) in ("stage", "host"))]
        for pc in stale:
            pcs.discard(pc)
            self.pcs.discard(pc)
            timer = self._pending_connections.pop(pc, None)
            if timer is not None:
                timer.cancel()
            self._players.pop(pc, None)
            self._peer_connected.pop(pc, None)
            self._viewer_ids.pop(pc, None)
            self._viewer_roles.pop(pc, None)
            self._viewer_seq.pop(pc, None)
            self._viewer_instances.pop(pc, None)
            self._viewer_session.pop(pc, None)
            self._viewer_channels.pop(pc, None)
            try:
                await _close_peer(pc)
            except Exception:
                logger.exception("close stale browser pc for %s failed:", sessionid)
            await self._discard_datachannel(pc, session_manager.get_session(sessionid))
        if self.pcs_by_session.get(sessionid) is not pcs:
            return
        if pcs:
            self._notify_viewer_state(sessionid)
        else:
            self.pcs_by_session.pop(sessionid, None)

    def _programme_voice_now(self) -> str:
        """编导台「节目设置」当前生效的音色（空设置 = config.yaml 默认）。"""
        saved = ""
        try:
            from server.programme_state import programme_voice
            saved = str(programme_voice() or "").strip()
        except Exception:  # 节目设置模块不可用时不能影响建会话
            saved = ""
        return saved or str(getattr(self.opt, "REF_FILE", "") or "")

    @staticmethod
    def _programme_voice_at_build(sessionid: str):
        """会话创建时的节目音色；None 表示无法判断（外部/旧会话）。"""
        session = session_manager.get_session(sessionid)
        opt = getattr(session, "opt", None)
        return getattr(opt, "programme_voice", None)

    def current_program_session(self) -> Optional[str]:
        """当前可复用的节目会话（舞台页已连上时，会议直接采用它）。"""
        sid = self._current_program_sid()
        if sid and sid != "prewarm" and session_manager.get_session(sid) is not None:
            return sid
        return None

    async def ensure_program_session(self, sessionid: str) -> str:
        """确保一个命名的节目会话存在，供 display 通过 /offer 订阅。

        控制面（kickoff/会议注册）在任何浏览器 offer 之前调用：节目由服务端
        建好一次，display 只是 MediaRelay 的订阅者，不建自己的会话、不占舞台
        位。这里不要求 pc/offer，也不把调用当成会议活动或改动 brain 绑定。
        """
        sid = str(sessionid or "").strip()
        if not sid:
            raise ValueError("sessionid is required")
        # 上一轮 close 还没回收完时先等它结束，避免在正在销毁的 avatar 上
        # 建出一个注定随会话消失的 program。
        pending = self._closing_sessions.get(sid)
        if pending is not None:
            try:
                await asyncio.shield(pending[1])
            except Exception:  # noqa: BLE001
                logger.debug("[RTC] waiting closed programme session failed", exc_info=True)
        async with self._program_lock:
            avatar = session_manager.get_session(sid)
            if avatar is not None and self._programs.get(sid) is not None:
                self._cancel_release(sid)
                return sid
            if avatar is None:
                try:
                    await session_manager.create_session({}, sid)
                except DuplicateSessionError:
                    # 外部并发建好了同一个 sid：继续复用它。
                    pass
                except (ValueError, FileNotFoundError) as exc:
                    raise InvalidOfferError("invalid avatar session parameters") from exc
                avatar = session_manager.get_session(sid)
                if avatar is None:
                    raise InvalidOfferError("avatar session was not created")
            self._ensure_program(sid, avatar)
            self._cancel_release(sid)
            logger.info("[RTC] programme session ensured session=%s", sid)
            return sid

    async def close_program_session(self, sessionid: str):
        """关闭一个节目会话；sid 已不存在时视为成功。"""
        if not sessionid:
            return
        try:
            await self.close_session(sessionid)
        except KeyError:
            pass

    async def _join_display_program(self, meeting, viewer_id=None):
        """display 只加入已有节目；没有节目时绝不新建会话。"""
        current = self._current_program_sid()
        if meeting:
            if session_manager.get_session(meeting) is None or current != meeting:
                raise ProgrammeChangedError("会议未开始或已结束")
            target = meeting
        else:
            if not current:
                raise ProgrammeChangedError("没有正在进行的会议")
            target = current
        self._cancel_release(target)
        if viewer_id:
            # 同一标签页刷新：只替换它自己的旧连接，其他 display 不受影响。
            await self._replace_browser_peers(target, viewer_id, role="viewer")
        logger.info("[RTC] display joins programme session=%s", target)
        return target, False

    async def _browser_session(self, params, resume=None, viewer_id=None, role=None):
        """浏览器页面的会话选择：续接 -> 复用当前节目 -> 新建。

        resume 只用于“同一标签页刷新/离开后回来”，此时关闭旧 pc、复用
        同一个 avatar/player；普通新页面则作为观众加入当前节目。
        role=viewer（display 别名）只能加入已有节目，不会新建会话；stage
        仍保持旧的建会话/重建语义。
        返回 (sessionid, created)。
        """
        force_new = bool(params.pop("new_session", False))
        meeting = str(params.pop("meeting", "") or "").strip() or None
        # 会议身份（instance）不等于节目会话；/offer 解析后把目标媒体会话放这里。
        program = str(params.pop("_meeting_program", "") or "").strip() or meeting
        # 直接调用 _browser_session 的调用方也可以传 display/operator 别名。
        role = str(role or "").strip().lower()
        role = {"operator": "stage", "display": "viewer"}.get(role, role)
        # Compatibility guard for stage pages built before 2026-12-11: when the
        # programme voice setting is empty they compared it with the session's
        # default voice and forced new_session on every reconnect. A browser
        # reconnect with a viewer_id and no explicit refaudio is not a request
        # to rebuild the programme; join the current one. Benchmark/tooling
        # offers (no viewer_id) keep their explicit new-session semantics.
        if force_new and viewer_id and not str(params.get("refaudio") or "").strip():
            current = self._current_program_sid()
            if current:
                logger.info("[RTC] browser new_session without refaudio joins "
                            "current programme session=%s", current)
                force_new = False
        async with self._program_lock:
            if role == "viewer":
                # display/viewer 是只读订阅方：只能加入当前节目，不能新建。
                return await self._join_display_program(program, viewer_id=viewer_id)
            if program:
                current = self._current_program_sid()
                if session_manager.get_session(program) is None or current != program:
                    raise ProgrammeChangedError("会议未开始或已结束")
            # A cached browser SID identifies a returning viewer, not permission
            # to switch an ongoing meeting. The previous programme can remain
            # alive while another screen is using it or during detach grace.
            if resume and not force_new:
                active = self._meeting_active_session()
                if (active and active != resume
                        and session_manager.get_session(active) is not None):
                    self._cancel_release(active)
                    logger.info("[RTC] returning viewer joins active meeting session=%s", active)
                    # 这个页面之前可能还挂在旧 sid（resume）上：先把它同 viewer_id
                    # 的旧 pc 从旧会话上摘掉，避免旧连接与新连接并存（双音轨/残留
                    # 帧）。节目和其它观众不受影响——只动同一 viewer_id 的 peer。
                    if viewer_id:
                        await self._replace_browser_peers(resume, viewer_id, role=role)
                        await self._replace_browser_peers(active, viewer_id, role=role)
                    return active, False
            resumed = None
            if resume and session_manager.get_session(resume) is not None:
                resumed = resume
            current = self._current_program_sid()
            # 舞台页还存着上一场/上一进程的旧 session 时，只要当前还有节目
            # 在播，就接当前节目，不把旧会话从宽限期里复活（否则同一条大屏
            # 会在一堆历史 session 之间跳）。
            prefer_current = bool(role in ("stage", "host") and current
                                  and resumed and current != resumed)
            target = None if force_new else (
                current if prefer_current else (resumed or current))
            if prefer_current and viewer_id:
                await self._replace_browser_peers(resumed, viewer_id, role=role)
                logger.info("[RTC] stage resumes current programme %s instead of stale %s",
                            current, resumed)
            if force_new:
                active = self._meeting_active_session()
                for sid in list(self._programs):
                    if sid != active:
                        await self.close_session(sid)
            if target:
                # 音色是会话级参数：续接旧会话会保留旧音色。只有“编导台节目
                # 设置”在建会话之后变了，才重建节目（下一次打开/重连生效）。
                # 不能用会话当前 REF_FILE 做比较：显式 refaudio 建的会话会被
                # 另一个页面反复重建（音频测试/外部集成就会来回抢会话）。
                setting_now = self._programme_voice_now()
                setting_at_build = self._programme_voice_at_build(target)
                if (setting_at_build is not None and setting_now
                        and str(setting_at_build).strip() != setting_now):
                    logger.warning(
                        "[RTC] programme voice %s -> %s; rebuilding session=%s",
                        setting_at_build or "(default)", setting_now or "(default)", target)
                    await self.close_session(target)
                    target = None
            if target:
                self._cancel_release(target)
                if target == resumed:
                    await self._replace_browser_peers(target, viewer_id, role=role)
                else:
                    logger.info("[RTC] viewer joins program session=%s", target)
                self._sync_brain_session(target)
                return target, False
            try:
                sid = await session_manager.create_session(params, None)
            except (ValueError, FileNotFoundError) as exc:
                raise InvalidOfferError("invalid avatar session parameters") from exc
            self._sync_brain_session(sid)
            return sid, True

    async def _negotiate(self, params, offer, sessionid=None, browser=False, resume_only=False):
        created = False
        viewer_id = None
        role = None
        if browser:
            # 浏览器使用“节目 + 观众”模型：不再因第二个页面而拒绝/回收。
            resume = params.pop("resume", None)
            if resume is not None:
                resume = str(resume).strip() or None
            viewer_id = params.pop("viewer_id", None)
            if viewer_id is not None:
                viewer_id = str(viewer_id).strip()[:64] or None
            role = str(params.pop("role", "") or "").strip().lower()
            # operator/display 是控制面/媒体面的新名字；旧 stage/viewer 继续可用。
            role = {"operator": "stage", "display": "viewer"}.get(role, role)
            if role not in ("stage", "host", "viewer"):
                role = None
            if resume_only:
                # Automatic recovery must not create, revoice, rebind or evict a programme.
                async with self._program_lock:
                    if (not resume or resume != self._current_program_sid()
                            or resume in self._closing_sessions or session_manager.get_session(resume) is None):
                        raise ProgrammeChangedError("节目已结束或切换，已停止续接")
                    sessionid = resume
                    self._cancel_release(sessionid)
            else:
                sessionid, created = await self._browser_session(
                    params, resume=resume, viewer_id=viewer_id, role=role
                )
        else:
            # WHEP/外部集成：回收旧会话与创建新会话是一个原子操作，必须与
            # 浏览器路径共用同一把节目锁，避免并发首连相互踩掉。
            async with self._program_lock:
                await self._enforce_single_active_session(sessionid)
                try:
                    sessionid = await session_manager.create_session(params, sessionid)
                    created = True
                except DuplicateSessionError:
                    raise
                except (ValueError, FileNotFoundError) as exc:
                    raise InvalidOfferError("invalid avatar session parameters") from exc
        try:
            pc = await self._create_pc_and_answer(
                session_manager.get_session(sessionid), sessionid, offer,
                viewer_id=viewer_id, role=role,
            )
        except (Exception, asyncio.CancelledError):
            # 本次新建的会话协商失败：没有观众也没有会议绑定时直接释放，
            # 避免占着会话槽位；已有节目只回收这一路失败的连接。
            if (created and self._meeting_active_session() != sessionid
                    and not self.pcs_by_session.get(sessionid)):
                await self.close_session(sessionid)
            raise
        if browser:
            if role == "stage":
                self._demote_other_stage_peers(sessionid, pc)
            # 新观众加入可能改变 audio_owner（例如 stage 后加入，原 host 要静音）。
            self._notify_viewer_state(sessionid)
        return pc, sessionid

    async def open_stage_stream(self, peer, viewer_id, resume, resume_only=False):
        """Attach the HTTPS stage to the same player/relay as the LAN viewers."""
        if resume_only:
            # Recovery of one audience receiver is never a request to create a
            # programme, apply other pending settings, or evict another viewer.
            async with self._program_lock:
                if (not resume or resume != self._current_program_sid()
                        or session_manager.get_session(resume) is None):
                    raise LookupError("stage programme changed")
                sid = resume
                self._cancel_release(sid)
        else:
            current = self._current_program_sid()
            sid, _ = await self._browser_session({}, resume=resume if resume == current else None,
                                                  viewer_id=viewer_id)
        avatar = session_manager.get_session(sid)
        self._track_peer(sid, peer, viewer_id=viewer_id, role="stage")
        try:
            if peer.closed.is_set():
                raise ConnectionError("stage left during programme selection")
            program = self._ensure_program(sid, avatar)
            player, relay = program["player"], program["relay"]
            self._players[peer] = player
            for track in (player.video, player.audio):
                peer.tracks[track.kind] = relay.subscribe(track, buffered=False)
            self._setup_datachannel(peer, avatar)
            peer.emit("datachannel", peer.channel)
            await peer.wait_for_complete()
            peer.emit("connectionstatechange")
            self._demote_other_stage_peers(sid, peer)
            self._notify_viewer_state(sid)
            return sid, dict(self._viewer_state(sid, peer), sessionid=sid,
                             viewer_instance=self._viewer_instances[peer],
                             voice=str(getattr(getattr(avatar, "opt", None), "REF_FILE", "") or ""))
        except BaseException:
            await self._detach_peer(sid, peer)
            raise

    async def close_stage_stream(self, sid, peer):
        await self._detach_peer(sid, peer)

    async def handle_stage_resume(self, request):
        # Separate URL: an older deployment must return 404, never interpret this as a creating /offer.
        return await self.handle_offer(request, resume_only=True)

    async def handle_offer(self, request, resume_only=False):
        """处理 WebRTC offer 信令"""
        try:
            params = await request.json()
        except (ValueError, web.HTTPBadRequest):
            params = None
        if (not isinstance(params, dict) or params.get("type") != "offer"
                or not isinstance(params.get("sdp"), str) or not params["sdp"].strip()):
            return web.json_response({"code": -1, "msg": "invalid offer"}, status=400)
        if resume_only and (params.get("role") != "stage" or not isinstance(params.get("resume"), str)
                            or not params["resume"].strip() or params.get("new_session") or params.get("refaudio")):
            return web.json_response({"code": -1, "msg": "invalid stage resume"}, status=400)
        meeting = str(params.get("meeting") or "").strip()
        if meeting:
            # 会议实例 id 与节目会话 id 解耦：instance 是每场唯一身份，
            # program_session_id 是舞台页/display 共享的媒体会话。
            registry = request.app.get("meeting_registry")
            record = registry.get(meeting) if registry is not None else None
            if record is None or record.get("state") not in ("live", "closing"):
                return web.json_response({"code": -1, "msg": "会议未开始或已结束"}, status=409)
            program = str(record.get("program_session_id") or "").strip()
            if not program or session_manager.get_session(program) is None:
                return web.json_response({"code": -1, "msg": "会议节目会话不可用"}, status=409)
            params["_meeting_program"] = program
        offer = RTCSessionDescription(sdp=params["sdp"], type="offer")

        t_start = time.monotonic()
        try:
            pc, sessionid = await self._negotiate(params, offer, browser=True, resume_only=resume_only)
        except ProgrammeChangedError as e:
            # 大屏续接被拒的可追溯证据：页面会据此丢弃旧 sid 并重建节目。
            if resume_only:
                logger.info("[RTC] stage resume rejected resume=%s (%s)",
                            str(params.get("resume") or "-")[:40], e)
            return web.json_response({"code": -1, "msg": str(e)}, status=409)
        except SessionBusyError as e:
            logger.warning("Rejecting offer: %s", e)
            return web.json_response({"code": -1, "msg": str(e)})
        except MaxSessionError as e:
            logger.warning("Rejecting offer: %s", e)
            # 503 让前端/探测能区分“服务繁忙/会话已满”和“协商成功但字段缺失”，
            # 也避免 200 被 res.json 兜底吞成难以理解的提示。
            return web.Response(
                content_type="application/json",
                status=503,
                headers={"Retry-After": "5"},
                text=json.dumps({"code": -1, "msg": str(e), "reason": "max_session"}),
            )
        except InvalidOfferError as e:
            return web.json_response({"code": -1, "msg": str(e)}, status=400)
        logger.info('offer sessionid=%s negotiated in %.2fs', sessionid, time.monotonic() - t_start)
        audio_owner = self._audio_owner_pc(sessionid) is pc
        # 音色是会话级参数：带 refaudio 续接已有节目不会改声音。把会话实际
        # 音色回给页面，页面可据此提示/重连，而不是“看着连上了、声音没变”。
        session = session_manager.get_session(sessionid)
        s_opt = getattr(session, "opt", None) if session is not None else None
        applied_voice = str(getattr(s_opt, "REF_FILE", "") or "")
        requested_voice = str(params.get("refaudio") or "").strip()
        if requested_voice and requested_voice != applied_voice:
            logger.warning(
                "[RTC] offer requested voice=%s but session=%s uses voice=%s "
                "(send new_session=true to rebuild the program)",
                requested_voice, sessionid, applied_voice or "-")

        return web.Response(
            content_type="application/json",
            text=json.dumps({
                "sdp": pc.localDescription.sdp,
                "type": pc.localDescription.type,
                "sessionid": sessionid,
                "audio_owner": audio_owner,
                "viewer_instance": self._viewer_instances.get(pc),
                "voice": applied_voice,
            }),
        )

    async def handle_viewer_leave(self, request):
        """页面 pagehide/关闭时主动释放自己的观众连接。

        ICE 超时可能要几十秒；主动上报让另一个页面立即接管声音/主输出，
        同时不会碰同节目的其他 viewer，也不销毁 avatar/渲染线程。
        """
        try:
            params = await request.json()
        except Exception:
            params = None
        if not isinstance(params, dict):
            return web.json_response({"code": "invalid", "message": "invalid JSON"}, status=400)
        sessionid = str(params.get("sessionid") or "").strip()
        viewer_id = str(params.get("viewer_id") or "").strip()[:64]
        if not sessionid or not viewer_id:
            return web.json_response({"code": "invalid", "message": "sessionid and viewer_id are required"}, status=400)
        raw_instance = params.get("instance")
        try:
            instance = None if raw_instance is None else int(raw_instance)
        except (TypeError, ValueError):
            instance = None
        victims = [pc for pc in list(self.pcs_by_session.get(sessionid) or ())
                   if self._viewer_ids.get(pc) == viewer_id
                   and (instance is None or self._viewer_instances.get(pc) == instance)]
        for pc in victims:
            await self._detach_peer(sessionid, pc)
        return web.json_response({"code": 0, "detached": len(victims)})

    def _detach_msgqueue(self, pc, avatar_session, msgqueue):
        """把字幕队列从 pc 记录和 avatar 上同时摘掉（可重复调用）。"""
        queues = self._datachannel_queues.get(pc)
        if queues is not None:
            queues.discard(msgqueue)
            if not queues:
                self._datachannel_queues.pop(pc, None)
        if avatar_session is not None:
            try:
                avatar_session.msgqueues.remove(msgqueue)
            except ValueError:
                pass

    async def _discard_datachannel(self, pc, avatar_session):
        """取消字幕推送任务并摘掉全部队列，保证 close 后 avatar 不再收消息。"""
        tasks = tuple(self._datachannel_tasks.pop(pc, ()))
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        for msgqueue in tuple(self._datachannel_queues.get(pc, ())):
            self._detach_msgqueue(pc, avatar_session, msgqueue)

    def _setup_datachannel(self, pc, avatar_session):
        """设置 DataChannel：把 avatar_session 的消息队列推送到客户端"""
        async def send_msg(channel, msgqueue):
            try:
                while True:
                    try:
                        msg = msgqueue.get_nowait()
                    except queue.Empty:
                        await asyncio.sleep(0.01)
                        continue
                    try:
                        channel.send(msg)
                    except Exception as exc:
                        # 通道已关闭/不可写：停止推送并摘掉队列，不能带着异常静默退出
                        logger.info("datachannel send stopped for %s: %s", channel.label, exc)
                        break
            except asyncio.CancelledError:
                logger.info('send_msg was cancelled')
            finally:
                self._detach_msgqueue(pc, avatar_session, msgqueue)
                tasks = self._datachannel_tasks.get(pc)
                if tasks is not None:
                    tasks.discard(asyncio.current_task())
                    if not tasks:
                        self._datachannel_tasks.pop(pc, None)
                logger.info('datachannel close')

        @pc.on("datachannel")
        async def on_datachannel(channel):
            logger.info("datachannel open: %s", channel.label)
            self._viewer_channels.setdefault(pc, set()).add(channel)
            sid = self._viewer_session.get(pc)
            if sid:
                try:
                    channel.send(json.dumps(self._viewer_state(sid, pc), ensure_ascii=False))
                except Exception:
                    logger.debug("[RTC] initial viewer_state send failed", exc_info=True)
            msgqueue = queue.Queue()
            self._datachannel_queues.setdefault(pc, set()).add(msgqueue)
            avatar_session.add_msgqueue(msgqueue)
            task = asyncio.ensure_future(send_msg(channel, msgqueue))
            self._datachannel_tasks.setdefault(pc, set()).add(task)

            @channel.on("close")
            async def on_close():
                self._viewer_channels.get(pc, set()).discard(channel)
                task.cancel()
                self._detach_msgqueue(pc, avatar_session, msgqueue)

            @channel.on("message")
            async def on_message(message):
                if isinstance(message, str) and message.startswith("ping"):
                    try:
                        channel.send("pong" + message[4:])
                    except Exception:
                        logger.debug("datachannel pong failed", exc_info=True)

    async def handle_whep(self, request):
        """
        处理 WHEP 信令（WebRTC HTTP Egress Protocol）

        - 请求 body 为裸 SDP offer（Content-Type: application/sdp）
        - 扩展参数通过 query string 传入（avatar, tts, tts_server 等）
        - 返回 SDP answer（Content-Type: application/sdp）
        - sessionid 通过 X-Session-ID 响应头返回
        """
        params = dict(request.query)
        # 客户端可通过 query param 自定义 sessionid，不传则自动生成
        client_sid = params.pop("sessionid", None) or None
        if client_sid is not None and not _SESSION_ID_RE.fullmatch(client_sid):
            return web.Response(status=400, text="invalid sessionid")

        offer_sdp = await request.text()
        if not offer_sdp.strip():
            return web.Response(status=400, text="invalid SDP offer")
        offer = RTCSessionDescription(sdp=offer_sdp, type="offer")

        try:
            pc, sessionid = await self._negotiate(params, offer, client_sid)
        except SessionBusyError as e:
            logger.warning("Rejecting whep: %s", e)
            return web.Response(status=409, text=str(e))
        except DuplicateSessionError as e:
            return web.Response(status=409, text=str(e))
        except MaxSessionError as e:
            logger.warning("Rejecting whep: %s", e)
            return web.Response(
                status=503,
                content_type="text/plain",
                text=str(e),
            )
        except InvalidOfferError as e:
            return web.Response(status=400, text=str(e))
        logger.info("whep sessionid=%s", sessionid)

        return web.Response(
            status=201,
            content_type="application/sdp",
            text=pc.localDescription.sdp,
            headers={"X-Session-ID": sessionid},
        )

    async def handle_rtcpush(self, push_url, sessionid: str):
        """RTCPush 模式：主动推流"""
        import aiohttp
        await session_manager.create_session({}, sessionid)
        try:
            pc = RTCPeerConnection()
            self._track_peer(sessionid, pc)
            self._add_tracks(pc, session_manager.get_session(sessionid), sessionid)
            await pc.setLocalDescription(await pc.createOffer())

            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as session:
                async with session.post(push_url, data=pc.localDescription.sdp) as response:
                    response.raise_for_status()
                    answer_sdp = await response.text()

            await pc.setRemoteDescription(
                RTCSessionDescription(sdp=answer_sdp, type='answer')
            )
        except (Exception, asyncio.CancelledError):
            await self.close_session(sessionid)
            raise

    async def _detach_peer(self, sessionid, pc, expired=False):
        """只回收一路观众连接；节目会话按宽限期回收。

        - 刷新页面：旧 pc 关闭，新页面马上 resume，节目和渲染线程不动；
        - 多屏：关掉一个观众不影响另一个观众；
        - 最后一个观众离开：会议进行中保留更久，否则短宽限后释放。
        """
        if pc is None:
            return
        pcs = self.pcs_by_session.get(sessionid)
        if pcs is None or pc not in pcs:
            return
        pcs.discard(pc)
        self.pcs.discard(pc)
        timer = self._pending_connections.pop(pc, None)
        if timer is not None:
            timer.cancel()
        was_connected = self._peer_connected.pop(pc, False)
        # The browser's role alone is not proof: a marker requires the server's
        # authenticated primary stage and a corroborating on-screen session.
        hold = None
        if was_connected and self._viewer_roles.get(pc) == "stage" and self._viewer_ids.get(pc):
            hold = self._read_stage_hold(sessionid)
        self._viewer_ids.pop(pc, None)
        self._viewer_roles.pop(pc, None)
        self._viewer_seq.pop(pc, None)
        self._viewer_instances.pop(pc, None)
        self._viewer_session.pop(pc, None)
        self._viewer_channels.pop(pc, None)
        self._players.pop(pc, None)
        avatar = session_manager.get_session(sessionid)
        try:
            await _close_peer(pc)
        except Exception:
            logger.exception("detach pc for session %s failed:", sessionid)
        await self._discard_datachannel(pc, avatar)
        # Another final detach may already have retired this group while we
        # were closing. A reconnect creates a new group for the same SID;
        # never pop it, schedule its GC, or close its programme from this task.
        if self.pcs_by_session.get(sessionid) is not pcs:
            return
        if pcs:
            self._notify_viewer_state(sessionid)
            return
        self.pcs_by_session.pop(sessionid, None)
        meeting_bound = self._meeting_active_session() == sessionid
        if expired and not was_connected and not meeting_bound:
            await self.close_session(sessionid)
            return
        self._schedule_release(sessionid, meeting_bound, hold=hold)

    def _read_stage_hold(self, sid):
        if not callable(self.stage_hold_marker):
            return None
        try:
            return self.stage_hold_marker(sid)
        except Exception:
            logger.warning("[RTC] stage hold proof unavailable", exc_info=True)
            return None

    def _schedule_release(self, sessionid, meeting_bound, *, hold=None, recheck=False):
        if sessionid in self._release_timers or not session_manager.has_session(sessionid):
            return
        delay = self.meeting_grace if meeting_bound else self.detach_grace
        # On a positively identified hold, recheck once a minute; never spin on
        # a zero grace configuration or allocate more than one timer per SID.
        if recheck:
            delay = STAGE_HOLD_RECHECK_SEC
        loop = asyncio.get_running_loop()
        logger.info("[RTC] session %s idle in %.0fs (meeting=%s)",
                    sessionid, delay, meeting_bound)
        async def expire():
            # End/reattach may have replaced this timer while its task was queued.
            if self._release_timers.get(sessionid) is handle:
                await self._release_if_idle(sessionid, hold=hold)
        handle = loop.call_later(delay, lambda: asyncio.ensure_future(expire()))
        self._release_timers[sessionid] = handle

    def notice_meeting_change(self, sessionid, live):
        """会议开始/结束时重新计算无人观看会话的宽限。

        会议结束后还按“会议宽限”把会话留 10 分钟，会让卡 6 在空会议室里
        继续空转；这里立即切回短宽限。
        """
        if not sessionid or sessionid not in self._release_timers:
            return
        if self.pcs_by_session.get(sessionid):
            return
        if not session_manager.has_session(sessionid):
            return
        self._cancel_release(sessionid)
        self._schedule_release(sessionid, meeting_bound=bool(live))

    async def _release_if_idle(self, sessionid, *, hold=None):
        self._release_timers.pop(sessionid, None)
        if self.pcs_by_session.get(sessionid):
            return
        if not session_manager.has_session(sessionid):
            return
        if hold is not None and self._read_stage_hold(sessionid) == hold:
            window = self._hold_rechecks.get(sessionid)
            if window is None:
                window = {"started": time.monotonic(), "count": 0}
            window["count"] = int(window.get("count") or 0) + 1
            elapsed = time.monotonic() - float(window.get("started") or 0.0)
            # 复核有上限：证明一直“有效”也不能无限续期，否则一个已经不再
            # 出画的会话会永久占着渲染资源（60s 一次 recheck 的后门）。
            if window["count"] < STAGE_HOLD_MAX_RECHECKS and elapsed < STAGE_HOLD_MAX_SEC:
                self._hold_rechecks[sessionid] = window
                logger.info("[RTC] stage hold for %s recheck %d/%d (%.0fs)",
                            sessionid, window["count"],
                            STAGE_HOLD_MAX_RECHECKS, elapsed)
                self._schedule_release(sessionid, meeting_bound=False, hold=hold, recheck=True)
                return
            logger.info("[RTC] stage hold for %s exceeded %d rechecks / %.0fs; releasing",
                        sessionid, window["count"], elapsed)
            self._hold_rechecks.pop(sessionid, None)
        logger.info("[RTC] releasing idle program session %s", sessionid)
        await self.close_session(sessionid)

    async def close_session(self, sessionid: str):
        """关闭某个会话的 PeerConnection 并等待回收完成。

        并发/重入调用共享同一次清理：后到的调用等待清理结束，而不是在旧会话
        尚未回收时提前返回（否则同 sessionid 重连会撞上 Duplicate 409）。
        清理跑在独立 task 里，调用方被取消（页面刷新、请求断开）也会继续。
        """
        current = asyncio.current_task()
        pending = self._closing_sessions.get(sessionid)
        if pending is not None:
            owner, task = pending
            if owner is current:
                return
            await asyncio.shield(task)
            return

        # 同步摘除，保证这次 close 只处理此刻属于该会话的 pc，
        # 也避免在切换 task 的间隙把后来注册的新连接带进本次清理。
        self._cancel_release(sessionid)
        pcs = self.pcs_by_session.pop(sessionid, set())
        had_session = sessionid in session_manager.sessions
        avatar = session_manager.get_session(sessionid)
        program = self._programs.pop(sessionid, None)
        players = set()
        for pc in pcs:
            player = self._players.pop(pc, None)
            if player is not None:
                players.add(player)
            self._peer_connected.pop(pc, None)
            self._viewer_ids.pop(pc, None)
            self._viewer_roles.pop(pc, None)
            self._viewer_seq.pop(pc, None)
            self._viewer_instances.pop(pc, None)
            self._viewer_session.pop(pc, None)
            self._viewer_channels.pop(pc, None)
        self._note_closed_session(sessionid)
        if program is not None and program.get("player") is not None:
            players.add(program["player"])
        started = time.monotonic()
        task = asyncio.create_task(
            self._close_session(sessionid, pcs, avatar, had_session, players, started)
        )
        self._closing_sessions[sessionid] = (current, task)

        def forget(finished):
            entry = self._closing_sessions.get(sessionid)
            if entry is not None and entry[1] is finished:
                self._closing_sessions.pop(sessionid, None)
            if not finished.cancelled():
                finished.exception()  # 标记异常已取回，避免 never-retrieved 告警

        task.add_done_callback(forget)
        await asyncio.shield(task)

    async def _close_session(self, sessionid: str, pcs: set, avatar,
                             had_session: bool, players: set = frozenset(),
                             started: Optional[float] = None):
        try:
            for pc in pcs:
                timer = self._pending_connections.pop(pc, None)
                if timer is not None:
                    timer.cancel()
                try:
                    await _close_peer(pc)
                except Exception:
                    logger.exception("close pc for session %s failed:", sessionid)
                finally:
                    self._peer_connected.pop(pc, None)
                    self._viewer_ids.pop(pc, None)
                    self._viewer_roles.pop(pc, None)
                    self._viewer_seq.pop(pc, None)
                    self._viewer_instances.pop(pc, None)
                    self._viewer_session.pop(pc, None)
                    self._viewer_channels.pop(pc, None)
                    await self._discard_datachannel(pc, avatar)
            # 一个节目只有一个 HumanPlayer；多个观众共享同一实例，只能关一次。
            for player in players:
                try:
                    await player.close()
                except Exception:
                    logger.exception("close player for session %s failed:", sessionid)
            close_recording = getattr(avatar, "close_recording", None)
            if close_recording is not None:
                try:
                    await asyncio.to_thread(close_recording)
                except Exception:
                    logger.exception("Could not finalize recording for %s", sessionid)
        finally:
            self.pcs.difference_update(pcs)
            # 只回收本次 close 开始时就存在的会话；构建中的占位也覆盖（remove 幂等）
            if had_session:
                session_manager.remove_session(sessionid)
            self._note_closed_session(sessionid)
            logger.info(
                "[RTC] session close finished session=%s elapsed_ms=%d peers=%d had_session=%s",
                sessionid, int(max(0.0, time.monotonic() - (started or time.monotonic())) * 1000),
                len(pcs), had_session)

    async def shutdown(self):
        """关闭所有 PeerConnection（含正在关闭中的会话）"""
        for timer in list(self._release_timers.values()):
            timer.cancel()
        self._release_timers.clear()
        sessionids = set(self.pcs_by_session) | set(self._closing_sessions) | set(self._programs)
        await asyncio.gather(*(self.close_session(sid) for sid in sessionids))
