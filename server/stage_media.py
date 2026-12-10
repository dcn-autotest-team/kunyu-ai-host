"""Same-origin transport for the active stage when WebRTC media cannot get through.

The primary stage exchanges its private control-socket key for a short-lived,
single-use WebSocket ticket. Only the current programme can be viewed. Frames
are never saved to disk, nor is this endpoint a general-purpose proxy.
"""
import asyncio
import hmac
import io
import json
import os
import re
import secrets
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from fractions import Fraction
from urllib.parse import urlsplit

import av
from aiohttp import web
from pyee.asyncio import AsyncIOEventEmitter

from utils.logger import logger


MIME = 'video/mp4; codecs="avc1.42C01F,mp4a.40.2"'
PROTOCOL = "kunyu-stage-v1"
# 20 ms mono PCM frames. Accommodate one short video/encoder hiccup without
# dropping speech or tearing down the programme. Still bound both queues and
# retain the independent 2s encoder clock, send and video deadlines below.
_STAGE_AUDIO_QUEUE_LIMIT = 75  # 1.5s, at most 48,000 PCM bytes per queue.
# The first real picture may take several seconds while the renderer loads a
# template (150 measured a 10.65s cold load; a warm renderer delivers its first
# chunk in ~0.9s). Wait past that worst case but stay under the browser's 15s
# same-origin media deadline so the server, not the browser, ends a dead stream.
_STAGE_WARMUP_VIDEO_WAIT = 14  # seconds; frontend gives up at 15s.
_END_CAUSES = {
    "stage media audio backlog": "audio_backlog",
    "stage media encoder fell behind": "encoder_lag",
    "stage media fragment too large": "fragment_limit",
    "stage video wait expired": "upstream_video_timeout",
    "stage socket write expired": "send_timeout",
}


async def _timed_io(operation, seconds, label):
    try:
        return await asyncio.wait_for(operation, timeout=seconds)
    except asyncio.TimeoutError as exc:
        raise asyncio.TimeoutError(label) from exc


_VIEWER = re.compile(r"[a-zA-Z0-9_-]{1,64}\Z")


class _Sink(io.RawIOBase):
    def __init__(self):
        self.data = bytearray()

    def writable(self):
        return True

    def write(self, buf):
        if len(self.data) + len(buf) > 3 * 1024 * 1024:
            raise BufferError("stage media fragment too large")
        self.data.extend(buf)
        return len(buf)

    def take(self):
        buf = bytes(self.data)
        self.data.clear()
        return buf


class StageMux:
    """Low-latency fragmented MP4. Both tracks use the same monotonic clock."""
    def __init__(self):
        self.sink = _Sink()
        self.out = None
        self.pcm = deque()
        self.samples = 0
        self.last_pts = -1

    def _open(self, frame):
        self.out = av.open(self.sink, "w", format="mp4", options={
            "movflags": "empty_moov+default_base_moof+frag_keyframe",
            "frag_duration": "180000", "max_interleave_delta": "100000",
            "flush_packets": "1",
        })
        scale = min(1, 1280 / frame.width, 720 / frame.height)
        self.video = self.out.add_stream("libx264", rate=30)
        self.video.width = max(2, int(frame.width * scale) // 2 * 2)
        self.video.height = max(2, int(frame.height * scale) // 2 * 2)
        self.video.pix_fmt = "yuv420p"
        self.video.codec_context.thread_count = 2
        self.video.codec_context.time_base = Fraction(1, 90000)
        self.video.options = {"preset": "ultrafast", "tune": "zerolatency",
                              "profile": "baseline", "level": "3.1", "crf": "23",
                              "x264-params": "keyint=30:scenecut=0:vbv-maxrate=3000:vbv-bufsize=1500"}
        self.audio = self.out.add_stream("aac", rate=16000)
        self.audio.layout = "mono"
        self.audio.bit_rate = 48000

    def push(self, video, audio, elapsed):
        if self.out is None:
            self._open(video)
        self.pcm.extend(audio)
        if len(self.pcm) > _STAGE_AUDIO_QUEUE_LIMIT or elapsed * 16000 - self.samples > 32000:
            raise BufferError("stage media encoder fell behind")
        while self.samples <= round(elapsed * 16000):
            pcm = av.AudioFrame(format="s16", layout="mono", samples=320)
            if self.pcm:
                src = self.pcm.popleft()
                if (src.sample_rate, src.samples, src.layout.name, src.format.name) != (16000, 320, "mono", "s16"):
                    raise ValueError("unexpected programme PCM format")
                data = bytes(src.planes[0])[:640]
            else:
                data = bytes(640)
            pcm.planes[0].update(data)
            pcm.pts, pcm.sample_rate, pcm.time_base = self.samples, 16000, Fraction(1, 16000)
            self.samples += 320
            for packet in self.audio.encode(pcm):
                self.out.mux(packet)
        scaled = video.reformat(width=self.video.width, height=self.video.height, format="yuv420p")
        if scaled is video:
            # The relay's other subscribers may still be encoding the original.
            scaled = av.VideoFrame.from_ndarray(scaled.to_ndarray(), format="yuv420p")
        self.last_pts = max(self.last_pts + 1, round(elapsed * 90000))
        scaled.pts, scaled.time_base = self.last_pts, Fraction(1, 90000)
        for packet in self.video.encode(scaled):
            self.out.mux(packet)
        return self.sink.take()

    def close(self):
        if self.out is not None:
            try:
                for stream in (self.audio, self.video):
                    for packet in stream.encode(None):
                        self.out.mux(packet)
            finally:
                self.out.close()
                self.out = None
        return self.sink.take()


class _Messages(AsyncIOEventEmitter):
    label = "stage-stream"
    readyState = "open"

    def __init__(self):
        super().__init__()
        self.queue = asyncio.Queue(maxsize=64)

    def send(self, text):
        self.queue.put_nowait(text)


class StageViewer(AsyncIOEventEmitter):
    """One viewer of the RTCManager programme, with an HTTPS media sink."""
    def __init__(self):
        super().__init__()
        self.connectionState = "connected"
        self.tracks = {}
        self.channel = _Messages()
        self.closed = asyncio.Event()
        self.control_ws = None
        self.control_gap_stopped = False
        self.programme_sid = None
        self.last_video_send = None

    def recent_video_for(self, sid):
        return (not self.closed.is_set() and self.programme_sid == sid and
                self.last_video_send is not None and time.monotonic() - self.last_video_send <= 5)

    async def close(self):
        if self.closed.is_set():
            return
        self.connectionState = "closed"
        self.channel.readyState = "closed"
        self.channel.emit("close")
        self.closed.set()
        for track in self.tracks.values():
            track.stop()


class StageMediaGate:
    def __init__(self):
        self.ticket = None
        self.busy = False
        self.receiver = None  # (viewer, confirmed programme); no token or credential

    def same_receiver_busy(self, viewer, resume):
        return self.busy and bool(resume) and self.receiver == (viewer, resume)

    def issue(self, control_ws, origin, viewer, resume, resume_only=False):
        value = secrets.token_urlsafe(32)
        self.ticket = (value, time.monotonic() + 12, control_ws, origin, viewer, resume)
        if resume_only:
            self.ticket += (True,)
        return value

    def consume(self, value, control_ws, origin):
        item = self.ticket
        if (not item or not value or not value.isascii() or not hmac.compare_digest(item[0], value)
                or time.monotonic() >= item[1] or item[2] is not control_ws or item[3] != origin):
            return None
        self.ticket = None
        return item[4:]


GATE = web.AppKey("stage_media_gate", StageMediaGate)


def enabled():
    return os.getenv("KUNYU_STAGE_HTTPS_MEDIA", "1") != "0"


def _same_origin_post(request):
    origin = request.headers.get("Origin", "")
    try:
        src = urlsplit(origin)
        if src.scheme not in ("https", "http") or not src.netloc or src.path or src.query or src.fragment or src.username:
            return False
    except ValueError:
        return False
    # Fetch Metadata is browser-controlled. The authenticated path proxy forwards
    # it unchanged even though it replaces Host with the loopback upstream.
    site = request.headers.get("Sec-Fetch-Site")
    if site is not None:
        return site == "same-origin"
    return origin == request.scheme + "://" + request.host


async def media_ticket(request):
    from server.show_routes import SHOW_STAGE, _authorized
    bridge = request.app[SHOW_STAGE]
    owner_ws = bridge.stage_ws
    key = request.headers.get("X-Kunyu-Stage", "")
    if not enabled() or not request.app.get("rtc_manager"):
        raise web.HTTPServiceUnavailable(text="同源媒体通道未启用")
    if (not _authorized(request) or not _same_origin_post(request) or not bridge.online()
            or not key.isascii() or not key or not hmac.compare_digest(key, bridge.media_key)):
        raise web.HTTPForbidden(text="只有当前主舞台可连接节目流")
    if request.content_type != "application/json" or request.content_length is None or request.content_length > 2048:
        raise web.HTTPBadRequest(text="invalid stage media request")
    try:
        data = await request.json()
    except ValueError:
        raise web.HTTPBadRequest(text="invalid stage media request")
    if (not isinstance(data, dict) or not isinstance(data.get("viewer_id"), str)
            or not _VIEWER.fullmatch(data["viewer_id"])):
        raise web.HTTPBadRequest(text="invalid stage viewer")
    resume = str(data.get("resume") or "")
    resume_only = data.get("resume_only", False)
    if not isinstance(resume_only, bool) or (resume_only and not resume):
        raise web.HTTPBadRequest(text="invalid stage resume")
    if resume and not _VIEWER.fullmatch(resume):
        raise web.HTTPBadRequest(text="invalid stage resume")
    if bridge.stage_ws is not owner_ws or not bridge.online() or not hmac.compare_digest(key, bridge.media_key):
        raise web.HTTPForbidden(text="主舞台已更换")
    gate = request.app[GATE]
    if resume_only and gate.same_receiver_busy(data["viewer_id"], resume):
        # The same stage may already have noticed its disconnect while the old
        # sender is still unwinding. Never evict it or issue a second attach.
        raise web.HTTPServiceUnavailable(text="原舞台通道正在释放", headers={"Retry-After": "1"})
    token = gate.issue(owner_ws, request.headers["Origin"], data["viewer_id"], resume, resume_only)
    result = {"ticket": token}
    if resume_only:
        result["resume_only"] = True
    return web.json_response(result, headers={"Cache-Control": "no-store"})


async def _pump(ws, peer):
    video, audio = peer.tracks["video"], peer.tracks["audio"]
    pending = deque()
    mux = StageMux()
    # Keep libav off the aiohttp loop and close it on the same worker even when
    # a browser disappears in the middle of an encode.
    pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="stage-media")
    loop = asyncio.get_running_loop()

    # Media zero belongs to the first real picture. Audio received before it
    # cannot be shown anyway, so warmup keeps memory bounded by discarding the
    # oldest frames instead of failing a socket the renderer is still warming.
    start = None
    warmed = False

    def queued_seconds():
        return sum(float(frame.samples) / float(frame.sample_rate or 16000)
                   for frame in pending)

    async def collect_audio():
        while True:
            frame = await audio.recv()
            if len(pending) >= _STAGE_AUDIO_QUEUE_LIMIT:
                if warmed:
                    raise BufferError("stage media audio backlog")
                pending.popleft()
            pending.append(frame)

    async def recv_picture():
        while True:
            frame = await video.recv()
            # The stage uses 2px placeholder frames while the renderer warms up.
            # They must not choose the fixed dimensions of the MP4 stream or
            # keep a stalled real picture alive indefinitely.
            if frame.width > 2 and frame.height > 2:
                return frame

    async def stream():
        nonlocal start, warmed
        previous_slot = -1
        while True:
            wait = 12 if warmed else _STAGE_WARMUP_VIDEO_WAIT
            frame = await _timed_io(recv_picture(), wait, "stage video wait expired")
            now = loop.time()
            if not warmed:
                warmed = True
                # The retained backlog (never more than the normal 1.5s queue)
                # becomes the media origin, so the first picture is interleaved
                # after the queued programme audio rather than after silence.
                start = now - queued_seconds()
            elif start is None:
                start = now
            slot = round((now - start) * 30)
            if slot <= previous_slot:
                continue  # Never encode more than 30fps even for a faster programme.
            previous_slot = slot
            batch = list(pending)
            pending.clear()
            chunk = await loop.run_in_executor(pool, mux.push, frame, batch, now - start)
            if chunk:
                await _timed_io(ws.send_bytes(chunk), 3, "stage socket write expired")
                peer.last_video_send = time.monotonic()

    async def messages():
        while True:
            data = await peer.channel.queue.get()
            await _timed_io(ws.send_json({"event": data}), 3, "stage socket write expired")

    async def watch_socket():
        # Receive-only: the only expected application action is closing the tab.
        await ws.receive()

    tasks = [asyncio.create_task(coro) for coro in
             (stream(), collect_audio(), messages(), watch_socket(), peer.closed.wait())]
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            task.result()
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        try:
            await loop.run_in_executor(pool, mux.close)
        finally:
            pool.shutdown(wait=False)


async def media_ws(request):
    from server.show_routes import SHOW_STAGE
    bridge = request.app[SHOW_STAGE]
    gate = request.app[GATE]
    protocols = [x.strip() for x in request.headers.get("Sec-WebSocket-Protocol", "").split(",")]
    if not enabled() or not bridge.online() or len(protocols) != 2 or protocols[0] != PROTOCOL:
        raise web.HTTPForbidden(text="invalid stage media request")
    owner_ws = bridge.stage_ws
    ids = gate.consume(protocols[1], owner_ws, request.headers.get("Origin"))
    if not ids:
        raise web.HTTPForbidden(text="expired stage media ticket")
    if gate.busy:
        # A valid strict ticket can win the ticket race before the in-flight
        # attach learns its sid. Browsers hide HTTP upgrade failures, so signal
        # this exact, authorized same-receiver conflict as retryable. This tiny
        # socket never creates a StageViewer, acquires the gate or sends media.
        if len(ids) == 3 and ids[2] and gate.same_receiver_busy(ids[0], ids[1]):
            retry = web.WebSocketResponse(protocols=[PROTOCOL], max_msg_size=1024)
            await retry.prepare(request)
            if bridge.stage_ws is not owner_ws or not bridge.online() or not bridge.media_key:
                await retry.close(code=1008, message=b"stage ownership changed")
            else:
                await retry.close(code=1013, message=b"previous stage stream still active")
            return retry
        raise web.HTTPConflict(text="主舞台媒体通道正在使用")
    ws = web.WebSocketResponse(protocols=[PROTOCOL], heartbeat=15, max_msg_size=1024)
    peer = StageViewer()
    manager = request.app["rtc_manager"]
    sid = None
    gate.busy = True  # No intervening await between the busy check and acquire.
    try:
        await ws.prepare(request)
        if bridge.stage_ws is not owner_ws or not bridge.online():
            raise PermissionError("stage ownership changed")
        peer.control_ws = owner_ws
        bridge.media_viewer = peer
        try:
            sid, info = await manager.open_stage_stream(peer, *ids)
        except LookupError:
            if len(ids) != 3:
                raise
            await ws.close(code=1008, message=b"stage programme changed")
            return ws
        if peer.closed.is_set() or bridge.stage_ws is not owner_ws:
            raise PermissionError("stage ownership changed")
        peer.programme_sid = sid
        gate.receiver = (ids[0], sid)
        await ws.send_json({"session": info, "mime": MIME})
        await _pump(ws, peer)
        # The control socket may drop independently of the media socket. The
        # bridge closes the viewer in this case; distinguish it from a normal
        # programme end so only a re-authorized primary can resume.
        if not ws.closed and peer.control_gap_stopped:
            await ws.close(code=1000, message=b"programme output changed")
        elif not ws.closed and (not bridge.media_key or bridge.stage_ws is not peer.control_ws or peer.control_ws.closed):
            await ws.close(code=1012, message=b"stage control connection changed")
    except Exception as exc:
        # After a WS upgrade errors are protocol close frames, never HTTP 500 bodies.
        # Never log the upstream exception message, ticket, programme text or session id.
        cause = _END_CAUSES.get(str(exc), "other") if isinstance(exc, (BufferError, asyncio.TimeoutError)) else "other"
        logger.warning("[STAGE-MEDIA] stream ended: %s reason=%s", type(exc).__name__, cause)
        if ws.prepared and not ws.closed:
            await ws.close(code=1011, message=b"programme stream unavailable")
    finally:
        try:
            # _pump has exited (including encoder shutdown). Stop only the
            # local viewer before releasing the sender slot, not the programme.
            await peer.close()
        finally:
            if bridge.media_viewer is peer:
                bridge.media_viewer = None
            gate.receiver = None
            gate.busy = False
            # Potentially slow RTC detach / WS close must not hold or later
            # release a successor's sender slot.
            try:
                if sid:
                    await manager.close_stage_stream(sid, peer)
            finally:
                if ws.prepared and not ws.closed:
                    await ws.close()
    return ws

