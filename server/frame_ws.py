"""``GET /api/show/frame/ws``：把最新一帧 640×360 JPEG 以最高 30fps 推给页面。

低带宽手机连不上 WebRTC 时，页面靠这个 WS 拿连续画面（轮询
``GET /api/show/frame`` 只能 2–5fps）。数据源与 HTTP 端点完全相同：

- ``stage``  — 舞台页回传的帧（``ShowState.frame()``），最高优先级；
- ``render`` — 渲染线程旁路最新帧（``StageFrameSource.live()``，非二次推理）；
- ``still``  — 当前形象包待机静帧（没有渲染会话时）。

协议 ``kunyu-show-frame-v1``::

    → {"fps": 30, "width": 640, "height": 360, "source": "render", "tsPerFrame": true}
    → {"ts": <epoch ms>}          # 每帧 JPEG 前先发一条；= 帧采集时间，与 X-Frame-Ts 同源
    → <JPEG binary> × N           # 同一帧 ts 只发一次；没有新帧就不发 ts、也不发 JPEG
    ← 无上行消息（客户端按自己的心跳超时判死）

文本帧是为了向后兼容：只处理二进制消息的老页面会忽略 ``{"ts": ...}``，
仍能解码紧随其后的 JPEG。

帧按 ``ts`` 去重：渲染旁路/静帧的编码与尺寸由帧源一次完成，本模块只对
非 640×360 的舞台帧按 (ts, 尺寸, 来源) 做一次转码并缓存，多客户端共用，
不按连接数放大 CPU。有 WS 客户端时帧源把 live 编码率提到 30fps，最后一个
客户端离开后恢复 2–5fps 节流。

无任何帧源时不升级成“先发错误再挂着”的连接：首条文本
``{"error": "no_frame_source"}``，随后以 4404 / reason ``no_frame_source``
关闭。鉴权、并发上限（16）与断连释放和 ``/api/show/audio`` 同一模式。
"""
from __future__ import annotations

import asyncio
import time
from collections import deque
from typing import Callable, Optional, Tuple

from aiohttp import web

from server import frame_source
from utils.logger import logger

PATH = "/api/show/frame/ws"
PROTOCOL = "kunyu-show-frame-v1"
WS_FPS = frame_source.STREAM_FPS
MIN_FPS = 1.0
MAX_CLIENTS = 16
CLOSE_NO_SOURCE = 4404
_MAX_MSG_BYTES = 2048
# 单帧发送被背压拖过半秒就放弃补发，从当前时刻重新计时，不让延迟堆积。
MAX_LAG_SEC = 0.5

Frame = Tuple[bytes, int, Tuple[int, int], str]
Pick = Callable[[], Optional[Frame]]


def clamp_fps(raw, ceiling: float = WS_FPS) -> float:
    """``?fps=`` 夹紧到 1–30；缺省/坏值取上限 30。"""
    if raw is None or str(raw).strip() == "":
        return ceiling
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return ceiling
    if value != value:  # NaN
        return ceiling
    return min(ceiling, max(MIN_FPS, value))


class FrameFanout:
    """多客户端共用的 JPEG 转码缓存：同一帧只转一次。"""

    def __init__(self, size: Tuple[int, int] = frame_source.TARGET_SIZE,
                 quality: int = frame_source.JPEG_QUALITY):
        self.size = (int(size[0]), int(size[1]))
        self.quality = int(quality)
        self._key = None
        self._jpeg: Optional[bytes] = None
        self._lock: Optional[asyncio.Lock] = None
        self.normalized = 0

    async def normalize(self, frame: Frame) -> Optional[bytes]:
        blob, ts, size, source = frame
        if (int(size[0]), int(size[1])) == self.size:
            return blob
        key = (int(ts), int(size[0]), int(size[1]), source)
        if self._key == key and self._jpeg is not None:
            return self._jpeg
        if self._lock is None:
            self._lock = asyncio.Lock()
        async with self._lock:
            if self._key == key and self._jpeg is not None:
                return self._jpeg
            try:
                jpeg = await asyncio.to_thread(frame_source.normalize_jpeg, blob,
                                               self.size, self.quality)
            except Exception:  # noqa: BLE001 - 单帧坏图不能拖垮整条推流
                logger.warning("[FRAME] jpeg normalize failed ts=%s source=%s",
                               ts, source, exc_info=True)
                return None
            self._key, self._jpeg = key, jpeg
            self.normalized += 1
            return jpeg


class FrameStreamServer:
    """进程内一份：每个连接按自己的 fps 取同一帧源，发送结果共享。"""

    def __init__(self, pick: Pick, authorized,
                 fanout: Optional[FrameFanout] = None,
                 max_clients: int = MAX_CLIENTS, fps: float = WS_FPS,
                 on_client: Optional[Callable[[bool], None]] = None):
        self.pick = pick
        self.authorized = authorized
        self.fanout = fanout or FrameFanout()
        self.max_clients = max(1, int(max_clients))
        self.fps = min(WS_FPS, max(MIN_FPS, float(fps)))
        self.on_client = on_client
        self.connections = 0
        self.sessions = 0
        self.frames_sent = 0
        self.ts_sent = 0
        self.deduped = 0
        self.rejected_busy = 0
        # 每帧「ts→发送」的毫秒数；有界，只用于排障/基准。
        self.latencies = deque(maxlen=4096)

    def _note_streaming(self, on: bool) -> None:
        if self.on_client is None:
            return
        try:
            self.on_client(on)
        except Exception:  # noqa: BLE001 - 帧源计数失败不能拒绝连接
            logger.warning("[FRAME] stream state callback failed", exc_info=True)

    async def handle(self, request: web.Request) -> web.WebSocketResponse:
        if not self.authorized(request, True):
            ws = web.WebSocketResponse(heartbeat=20)
            await ws.prepare(request)
            await ws.send_json({"type": "error", "message": "invalid control token"})
            await ws.close(code=4401, message=b"unauthorized")
            return ws
        from server.show_routes import _origin_required, _reject_origin
        if _origin_required(request):
            return await _reject_origin(request)
        if self.connections >= self.max_clients:
            self.rejected_busy += 1
            return web.Response(status=503, text="frame stream busy",
                                headers={"Cache-Control": "no-store",
                                         "Retry-After": "3"})
        fps = clamp_fps(request.query.get("fps"), self.fps)
        ws = web.WebSocketResponse(heartbeat=20, max_msg_size=_MAX_MSG_BYTES,
                                   compress=False)
        # 检查与占位之间没有 await：并发握手不会超过上限。
        self.connections += 1
        self.sessions += 1
        streaming = False
        try:
            await ws.prepare(request)
            self._note_streaming(True)
            streaming = True
            picked = self.pick()
            jpeg = None if picked is None else await self.fanout.normalize(picked)
            if picked is None or jpeg is None:
                await ws.send_json({"error": "no_frame_source"})
                await ws.close(code=CLOSE_NO_SOURCE, message=b"no_frame_source")
                return ws
            await ws.send_json({"fps": fps, "width": self.fanout.size[0],
                                "height": self.fanout.size[1],
                                "source": picked[3], "tsPerFrame": True})
            await self._send_frame(ws, int(picked[1]), jpeg)
            stream = asyncio.create_task(self._stream(ws, fps, int(picked[1])))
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
            if streaming:
                self._note_streaming(False)
            if not ws.closed:
                await ws.close()
        return ws

    @staticmethod
    async def _watch(ws: web.WebSocketResponse) -> None:
        """协议只读下行；客户端关帧时让发送循环退出。"""
        try:
            async for _msg in ws:
                pass
        except ConnectionResetError:
            pass

    async def _send_frame(self, ws: web.WebSocketResponse, ts: int,
                          jpeg: bytes) -> None:
        """一帧 = 一条 ``{"ts"}`` 文本 + 一条 JPEG 二进制，严格 1:1。"""
        await ws.send_json({"ts": int(ts)})
        self.ts_sent += 1
        await ws.send_bytes(jpeg)
        self.frames_sent += 1
        self.latencies.append(max(0.0, time.time() * 1000 - int(ts)))

    async def _stream(self, ws: web.WebSocketResponse, fps: float,
                      last_ts: int) -> None:
        loop = asyncio.get_running_loop()
        interval = 1.0 / fps
        start = loop.time()
        tick = 0
        while not ws.closed:
            tick += 1
            target = start + tick * interval
            delay = target - loop.time()
            if delay > 0:
                await asyncio.sleep(delay)
            elif delay < -MAX_LAG_SEC:
                # 背压把发送拖过半秒：不补发历史帧，从现在重新计时。
                start = loop.time()
                tick = 0
            picked = self.pick()
            if picked is None:
                continue
            ts = int(picked[1])
            if ts == last_ts:
                self.deduped += 1
                continue
            jpeg = await self.fanout.normalize(picked)
            if jpeg is None or ws.closed:
                continue
            last_ts = ts
            await self._send_frame(ws, ts, jpeg)



FRAME_SERVER = web.AppKey("frame_stream_server", FrameStreamServer)


def setup(app: web.Application, authorized, pick: Pick,
          *, max_clients: int = MAX_CLIENTS, fps: float = WS_FPS,
          fanout: Optional[FrameFanout] = None,
          on_client: Optional[Callable[[bool], None]] = None) -> FrameStreamServer:
    """注册 ``GET /api/show/frame/ws``；``pick`` 返回 (jpeg, ts, (w,h), source)。"""
    server = FrameStreamServer(pick, authorized, fanout=fanout,
                               max_clients=max_clients, fps=fps,
                               on_client=on_client)
    app[FRAME_SERVER] = server
    app.router.add_get("/api/show/frame/ws", server.handle)
    return server
