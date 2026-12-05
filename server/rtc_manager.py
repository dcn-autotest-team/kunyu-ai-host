###############################################################################
#  WebRTC 连接管理 + RTC 音频/视频接收
###############################################################################

import json
import asyncio
import re
import time
from typing import Dict
import queue

from aiohttp import web
from aiortc import RTCPeerConnection, RTCSessionDescription, RTCIceServer, RTCConfiguration
from aiortc.rtcrtpsender import RTCRtpSender

from utils.logger import logger


# def _rand_session_id(n: int = 6) -> int:
#     """生成 N 位随机 session ID"""
#     return random.randint(10 ** (n - 1), 10 ** n - 1)


from server.session_manager import DuplicateSessionError, MaxSessionError, session_manager

# 客户端自定义 sessionid 只允许这些字符；它会进入录制临时文件名和命令参数
_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


class InvalidOfferError(ValueError):
    pass


class SessionBusyError(RuntimeError):
    """已有会议会话占用数字人渲染，拒绝新连接（单卡只允许一个渲染会话）。"""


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
        self._players = {}
        self._pending_connections = {}
        # pc -> 已挂到 avatar 上的字幕队列 / 推送任务，close 时确定性回收
        self._datachannel_queues: Dict[object, set] = {}
        self._datachannel_tasks: Dict[object, set] = {}
        # 单会话准入必须串行：检查、回收、创建之间不能让出事件循环，
        # 否则两个并发 offer 都可能通过检查并同时构建 avatar（双占 GPU）。
        self._admission_lock = asyncio.Lock()
        # 未连接回收宽限期（测试可缩短）
        self.unconnected_timeout = 30.0

    def _track_peer(self, sessionid, pc):
        self.pcs.add(pc)
        self.pcs_by_session.setdefault(sessionid, set()).add(pc)

        async def expire_unconnected_peer():
            if pc.connectionState != "connected" and pc in self.pcs_by_session.get(sessionid, ()):
                logger.warning("WebRTC session %s did not connect within %gs",
                               sessionid, self.unconnected_timeout)
                await self.close_session(sessionid)

        def schedule_expiry():
            self._pending_connections.pop(pc, None)
            asyncio.create_task(expire_unconnected_peer())

        self._pending_connections[pc] = asyncio.get_running_loop().call_later(
            self.unconnected_timeout, schedule_expiry
        )

        @pc.on("connectionstatechange")
        async def on_connectionstatechange():
            logger.info("Connection state is %s", pc.connectionState)
            if pc.connectionState == "connected":
                timer = self._pending_connections.pop(pc, None)
                if timer is not None:
                    timer.cancel()
            if (pc.connectionState in ("failed", "closed")
                    and pc in self.pcs_by_session.get(sessionid, ())):
                await self.close_session(sessionid)

    def _add_tracks(self, pc, avatar_session):
        from server.webrtc import HumanPlayer

        player = HumanPlayer(avatar_session)
        self._players[pc] = player
        pc.addTrack(player.audio)
        pc.addTrack(player.video)

    async def _create_pc_and_answer(self, avatar_session, sessionid, offer):
        """创建 PeerConnection、添加轨道、SDP 交换，返回已完成 answer 的 pc"""
        # stun 为空时传空列表（禁用 STUN），否则传入指定 STUN
        ice_servers = [RTCIceServer(urls=self.opt.stun)] if self.opt.stun else []
        pc = RTCPeerConnection(
            configuration=RTCConfiguration(iceServers=ice_servers)
        )
        self._track_peer(sessionid, pc)

        # 添加发送轨道
        self._add_tracks(pc, avatar_session)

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

        return pc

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
        """服务端强制单渲染会话，不再依赖“只开一个标签页”的操作纪律。

        - 会议进行中且绑定会话仍存活：拒绝新连接（防止抢 GPU/打断会议）；
        - 其余情况：回收所有旧会话（含“打开画面但没开会”的陈旧页面），
          再让新连接成为唯一渲染会话。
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
            # 在这里回收它，否则第二个页面一连就把正在播的会议掐掉。旧页面
            # 稍后由 /api/host/rebind 或显式 close 回收。
            if sid and sid != incoming_sid and sid != active:
                logger.info("Single-session policy: closing idle session %s", sid)
                await self.close_session(sid)

    async def _negotiate(self, params, offer, sessionid=None):
        # A second /offer must not build another avatar while the first is still
        # being created. Keep the check/reserve/build sequence serialized.
        async with self._admission_lock:
            await self._enforce_single_active_session(sessionid)
            try:
                sessionid = await session_manager.create_session(params, sessionid)
            except DuplicateSessionError:
                raise
            except (ValueError, FileNotFoundError) as exc:
                raise InvalidOfferError("invalid avatar session parameters") from exc
            try:
                pc = await self._create_pc_and_answer(
                    session_manager.get_session(sessionid), sessionid, offer
                )
            except (Exception, asyncio.CancelledError):
                await self.close_session(sessionid)
                raise
        return pc, sessionid

    async def handle_offer(self, request):
        """处理 WebRTC offer 信令"""
        try:
            params = await request.json()
        except (ValueError, web.HTTPBadRequest):
            params = None
        if (not isinstance(params, dict) or params.get("type") != "offer"
                or not isinstance(params.get("sdp"), str) or not params["sdp"].strip()):
            return web.json_response({"code": -1, "msg": "invalid offer"}, status=400)
        offer = RTCSessionDescription(sdp=params["sdp"], type="offer")

        t_start = time.monotonic()
        try:
            pc, sessionid = await self._negotiate(params, offer)
        except SessionBusyError as e:
            logger.warning("Rejecting offer: %s", e)
            return web.json_response({"code": -1, "msg": str(e)})
        except MaxSessionError as e:
            logger.warning("Rejecting offer: %s", e)
            return web.Response(
                content_type="application/json",
                text=json.dumps({"code": -1, "msg": str(e)}),
            )
        except InvalidOfferError as e:
            return web.json_response({"code": -1, "msg": str(e)}, status=400)
        logger.info('offer sessionid=%s negotiated in %.2fs', sessionid, time.monotonic() - t_start)

        return web.Response(
            content_type="application/json",
            text=json.dumps({
                "sdp": pc.localDescription.sdp,
                "type": pc.localDescription.type,
                "sessionid": sessionid,
            }),
        )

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
            msgqueue = queue.Queue()
            self._datachannel_queues.setdefault(pc, set()).add(msgqueue)
            avatar_session.add_msgqueue(msgqueue)
            task = asyncio.ensure_future(send_msg(channel, msgqueue))
            self._datachannel_tasks.setdefault(pc, set()).add(task)

            @channel.on("close")
            async def on_close():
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
            self._add_tracks(pc, session_manager.get_session(sessionid))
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
        pcs = self.pcs_by_session.pop(sessionid, set())
        had_session = sessionid in session_manager.sessions
        avatar = session_manager.get_session(sessionid)
        task = asyncio.create_task(self._close_session(sessionid, pcs, avatar, had_session))
        self._closing_sessions[sessionid] = (current, task)

        def forget(finished):
            entry = self._closing_sessions.get(sessionid)
            if entry is not None and entry[1] is finished:
                self._closing_sessions.pop(sessionid, None)
            if not finished.cancelled():
                finished.exception()  # 标记异常已取回，避免 never-retrieved 告警

        task.add_done_callback(forget)
        await asyncio.shield(task)

    async def _close_session(self, sessionid: str, pcs: set, avatar, had_session: bool):
        try:
            for pc in pcs:
                timer = self._pending_connections.pop(pc, None)
                if timer is not None:
                    timer.cancel()
                try:
                    await pc.close()
                except Exception:
                    logger.exception("close pc for session %s failed:", sessionid)
                finally:
                    player = self._players.pop(pc, None)
                    if player is not None:
                        try:
                            await player.close()
                        except Exception:
                            logger.exception("close player for session %s failed:", sessionid)
                    await self._discard_datachannel(pc, avatar)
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

    async def shutdown(self):
        """关闭所有 PeerConnection（含正在关闭中的会话）"""
        sessionids = set(self.pcs_by_session) | set(self._closing_sessions)
        await asyncio.gather(*(self.close_session(sid) for sid in sessionids))
