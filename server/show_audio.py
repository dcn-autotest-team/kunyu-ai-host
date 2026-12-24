"""无 TURN 兜底：``GET /api/show/audio`` 用 WebSocket 推送本场 20ms PCM。

这是 WebRTC 的**兜底**，不是替代：公网 UDP 不通（无 TURN）时手机建不了
RTP，但 HTTPS/WS 仍可达。数据源是 ``WebRTCOutput.push_audio_frame`` 的旁路：
那正是渲染链路（本机 BaseAvatar 或 150 RemoteMuseAvatar）交给播放器的同一
路 20ms / 320-sample int16 PCM，不是第二次合成，也不是 TTS 直出；静音补帧
同样经过这条路径，所以时间轴连续。旁路只做一次 640 字节拷贝 + 有界环形
缓冲，不碰舞台、RTP 或渲染主链路。

协议 ``kunyu-show-audio-v1``::

    → {"type": "hello", "protocol": "kunyu-show-audio-v1",
       "sampleRate": 16000, "channels": 1, "format": "s16le",
       "frameSamples": 320, "frameMs": 20}
    → <640-byte binary> × N        # 每 20ms 一帧，按真实时钟

发送侧每 20ms 取一帧：环形缓冲最多 500ms；取帧落后超过 200ms 就跳到最近
10 帧并计数（不往后堆积延迟）。发送阻塞跨过整帧时跳过落后的时隙并计数；
客户端过慢、发送缓冲超过 1.5s 时丢当前帧，不无限增长内存。

源静默时最多补 200ms 静音吸收抖动，之后不再发空帧（150 的音频 pacer 本来
就不插静音）。只要节目还活着（近 5s 有帧源视频帧，与 /api/show/frame 同
判据）连接就保持，主持开口后下一帧即恢复；两边都停 ``IDLE_TIMEOUT_SEC``
才关闭（1013），让页面回到 404 后重连。升级前：未鉴权 → 4401；没有 3s 内
的 PCM 且没有 5s 内的视频帧 → HTTP 404；并发已满 → HTTP 503。

限制：RTP 发送侧的 duck（停顿探针静音）在 ``PlayerStreamTrack`` 内完成，
本旁路在其之前取帧，所以兜底通道不会被 duck 静音；无 TURN 场景下 RTP 本来
不出流，这个差异不影响兜底用途。
"""
from __future__ import annotations

import asyncio
import threading
import time
from collections import deque
from typing import Deque, Optional, Tuple

from aiohttp import web

from server import frame_source
from utils.logger import logger

# 与 server/webrtc.py 的 SAMPLE_RATE / AUDIO_PTIME 和 stage_media 的节目 PCM 一致。
SAMPLE_RATE = 16000
CHANNELS = 1
FORMAT = "s16le"
FRAME_SAMPLES = 320
FRAME_MS = 20
FRAME_BYTES = FRAME_SAMPLES * 2
PROTOCOL = "kunyu-show-audio-v1"

# 渲染线程可能按批推送（本机合成/网络抖动）；500ms 环形缓冲吸收突发，
# 发送侧只保留最近 200ms，不让延迟越积越大（也能吸收本机批量推帧）。
RING_FRAMES = 25
MAX_LAG_FRAMES = 10
# 3s 内没有新 PCM、且帧源 5s 内没有视频帧 = 本场没有节目（渲染会话未运行/
# 已停）。两条旁路任一新鲜就算节目活着，静默会议不会掉成 404。
LIVE_TTL_SEC = 3.0
IDLE_TIMEOUT_SEC = 12.0
MAX_CLIENTS = 4
# 16k×16bit×mono×50fps = 32KB/s；最多积压 1.5s 未发出，再多就丢帧。
MAX_PENDING_BYTES = 48 * 1024
# 源静默起点最多补 10 帧（200ms）静音，掩盖说话帧之间的一次抖动；长时间
# 静默不发空帧，省掉 32KB/s 的无效流量。
SILENCE_PAD_FRAMES = 10
# 单帧调度抖动不丢帧；落后 ≥2 帧（40ms）才跳过，避免慢客户端/长停顿后突发。
CATCH_UP_FRAMES = 2
_MAX_MSG_BYTES = 2048
SILENCE = bytes(FRAME_BYTES)


def _video_live() -> bool:
    """节目还活着？帧源旁路 5s 内有视频帧（与 /api/show/frame 同判据）。"""
    return frame_source.SOURCE.live() is not None


class AudioTap:
    """渲染线程旁路：只收 20ms / 320-sample PCM，超界丢最旧帧并计数。"""

    def __init__(self, capacity: int = RING_FRAMES, clock=time.monotonic):
        self._capacity = max(2, int(capacity))
        self._frames: Deque[Tuple[int, bytes]] = deque(maxlen=self._capacity)
        self._lock = threading.Lock()
        self._clock = clock
        self._seq = 0
        self._last = 0.0
        self.offers = 0
        self.rejected = 0
        self.overwritten = 0
        self._warned = False

    def observe(self, frame, now: Optional[float] = None) -> bool:
        """渲染线程每推一帧调一次；不转换异常格式，避免给主链路加负担。"""
        self.offers += 1
        try:
            data = frame.tobytes() if hasattr(frame, "tobytes") else bytes(frame)
        except Exception:  # noqa: BLE001 - 旁路失败不能打断渲染/RTP
            data = b""
        if len(data) != FRAME_BYTES:
            self.rejected += 1
            if not self._warned:
                self._warned = True
                logger.warning("[SHOW-AUDIO] non-20ms PCM rejected (%d bytes); "
                               "fallback stays off", len(data))
            return False
        now = self._clock() if now is None else now
        with self._lock:
            if len(self._frames) == self._capacity:
                self.overwritten += 1
            self._seq += 1
            self._frames.append((self._seq, data))
            self._last = now
        return True

    def latest_seq(self) -> int:
        with self._lock:
            return self._seq

    def fresh(self, now: Optional[float] = None) -> bool:
        now = self._clock() if now is None else now
        with self._lock:
            return bool(self._seq) and now - self._last <= LIVE_TTL_SEC

    def take(self, next_seq: int, max_lag: int = MAX_LAG_FRAMES):
        """取 ``next_seq`` 的帧；落后超过 ``max_lag`` 时跳到最近帧。

        返回 ``(bytes|None, 下一次的 seq, 丢掉/跳过的帧数)``。``None`` 表示
        该帧还没生成（发送侧补 20ms 静音并保持时钟），不是错误。
        """
        with self._lock:
            if not self._frames:
                return None, next_seq, 0
            first, last = self._frames[0][0], self._frames[-1][0]
            floor = max(first, last - max(0, int(max_lag)))
            skipped = 0
            if next_seq < floor:
                skipped = floor - next_seq
                next_seq = floor
            if next_seq > last:
                return None, next_seq, skipped
            return self._frames[next_seq - first][1], next_seq + 1, skipped

    def stats(self) -> dict:
        with self._lock:
            return {"seq": self._seq, "buffered": len(self._frames),
                    "offers": self.offers, "rejected": self.rejected,
                    "overwritten": self.overwritten}


SOURCE = AudioTap()


def _pending_bytes(ws) -> int:
    """aiohttp 传输层还没写出去的字节；假 ws/已关闭传输都按 0 处理。"""
    transport = getattr(ws, "transport", None)
    try:
        return int(transport.get_write_buffer_size()) if transport is not None else 0
    except Exception:  # noqa: BLE001
        return 0


class AudioServer:
    """进程内一份：多个连接共享同一 tap，各自按真实时钟取帧。"""

    def __init__(self, tap: Optional[AudioTap] = None,
                 max_clients: int = MAX_CLIENTS,
                 idle_timeout: float = IDLE_TIMEOUT_SEC, video_fresh=None):
        self.tap = SOURCE if tap is None else tap
        self.video_fresh = _video_live if video_fresh is None else video_fresh
        self.max_clients = max(1, int(max_clients))
        self.idle_timeout = max(0.1, float(idle_timeout))
        self.connections = 0
        self.sessions = 0
        self.rejected_busy = 0
        self.frames_sent = 0
        self.silence_sent = 0
        self.underruns = 0
        self.dropped_frames = 0

    def programme_active(self) -> bool:
        """近 3s 有 PCM，或近 5s 有视频帧：本场节目（渲染）还在跑。"""
        return self.tap.fresh() or bool(self.video_fresh())


    async def handle(self, request: web.Request, authorized):
        if not authorized(request, True):
            ws = web.WebSocketResponse(heartbeat=20)
            await ws.prepare(request)
            await ws.send_json({"type": "error", "message": "invalid control token"})
            await ws.close(code=4401, message=b"unauthorized")
            return ws
        from server.show_routes import _origin_required, _reject_origin
        if _origin_required(request):
            return await _reject_origin(request)
        if not self.programme_active():
            return web.Response(status=404, text="no programme audio yet",
                                headers={"Cache-Control": "no-store",
                                         "X-Audio-Source": "none"})
        if self.connections >= self.max_clients:
            self.rejected_busy += 1
            return web.Response(status=503, text="show audio busy",
                                headers={"Cache-Control": "no-store",
                                         "Retry-After": "3"})
        ws = web.WebSocketResponse(heartbeat=20, max_msg_size=_MAX_MSG_BYTES)
        # 检查与占位之间没有 await：并发握手不会超过上限。
        self.connections += 1
        self.sessions += 1
        try:
            await ws.prepare(request)
            await ws.send_json({"type": "hello", "protocol": PROTOCOL,
                                "sampleRate": SAMPLE_RATE, "channels": CHANNELS,
                                "format": FORMAT, "frameSamples": FRAME_SAMPLES,
                                "frameMs": FRAME_MS})
            stream = asyncio.create_task(self._stream(ws))
            watch = asyncio.create_task(self._watch(ws))
            try:
                done, _ = await asyncio.wait({stream, watch},
                                             return_when=asyncio.FIRST_COMPLETED)
                for task in done:
                    exc = task.exception()
                    if exc is not None:
                        raise exc
            finally:
                for task in (stream, watch):
                    task.cancel()
                await asyncio.gather(stream, watch, return_exceptions=True)
        except ConnectionResetError:
            pass
        finally:
            self.connections -= 1
            if not ws.closed:
                await ws.close()
        return ws

    @staticmethod
    async def _watch(ws):
        """吃掉客户端消息（协议只读下行），客户端关帧时让发送循环退出。"""
        try:
            async for _msg in ws:
                pass
        except ConnectionResetError:
            pass

    async def _stream(self, ws):
        loop = asyncio.get_running_loop()
        start = loop.time()
        # 从最新的帧开始，不重放连接前环形缓冲里的旧音频。
        next_seq = self.tap.latest_seq()
        last_live = start
        quiet = 0
        tick = 0
        frames = silence = underruns = dropped = 0
        try:
            while True:
                tick += 1
                target = start + tick * (FRAME_MS / 1000.0)
                delay = target - loop.time()
                if delay > 0:
                    await asyncio.sleep(delay)
                if ws.closed:
                    return
                now = loop.time()
                # send_bytes 被背压拖过整帧：跳过落后时隙，不突发补发。
                if now - target >= CATCH_UP_FRAMES * FRAME_MS / 1000.0:
                    missed = int((now - target) // (FRAME_MS / 1000.0))
                    tick += missed
                    dropped += missed
                    self.dropped_frames += missed
                data, next_seq, stale = self.tap.take(next_seq)
                if stale:
                    dropped += stale
                    self.dropped_frames += stale
                payload = None
                if data is None:
                    underruns += 1
                    self.underruns += 1
                    quiet += 1
                    if quiet <= SILENCE_PAD_FRAMES:
                        # 只补到 200ms：长时间静默不伪造 32KB/s 空流量。
                        payload = SILENCE
                        silence += 1
                        self.silence_sent += 1
                else:
                    quiet = 0
                    frames += 1
                    self.frames_sent += 1
                    payload = data
                if data is not None or self.video_fresh():
                    last_live = now
                elif now - last_live > self.idle_timeout:
                    await ws.close(code=1013, message=b"programme audio paused")
                    return
                if payload is None:
                    continue
                if _pending_bytes(ws) > MAX_PENDING_BYTES:
                    dropped += 1
                    self.dropped_frames += 1
                    continue
                await ws.send_bytes(payload)
        finally:
            logger.info("[SHOW-AUDIO] closed frames=%d silence=%d underruns=%d "
                        "dropped=%d tap=%s", frames, silence, underruns, dropped,
                        self.tap.stats())


AUDIO_SERVER = web.AppKey("show_audio_server", AudioServer)


def setup(app: web.Application, authorized):
    """注册 WS 端点；``authorized(request, ws)`` 与控制面同一判据。"""
    server = AudioServer()
    app[AUDIO_SERVER] = server

    async def show_audio_ws(request: web.Request):
        return await server.handle(request, authorized)

    app.router.add_get("/api/show/audio", show_audio_ws)
    return server
