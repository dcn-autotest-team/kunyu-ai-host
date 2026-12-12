"""Ephemeral, primary-stage-only PCM reminder channel (independent of the avatar)."""
from __future__ import annotations

import asyncio
import hmac
import io
import json
import secrets
import sys
import time
import wave
from collections import OrderedDict
from contextlib import contextmanager

from aiohttp import web

from server.show_state import ShowCommandError


MAX_BYTES = 4 * 1024 * 1024
MAX_SEC = 60
MAX_TEXT = 320
NO_STORE = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}


def error(message, status=409, code="unavailable"):
    return ShowCommandError(message, status, code)


def wav_seconds(raw):
    try:
        with wave.open(io.BytesIO(raw), "rb") as w:
            width, channels, rate, count = (w.getsampwidth(), w.getnchannels(),
                                           w.getframerate(), w.getnframes())
            if not (1 <= channels <= 2 and 1 <= width <= 4 and 8000 <= rate <= 96000
                    and 0 < count <= rate * MAX_SEC and w.getcomptype() == "NONE"):
                raise ValueError
            if len(w.readframes(count)) != width * channels * count:
                raise ValueError
            return count / rate
    except (wave.Error, EOFError, ValueError, OSError, ZeroDivisionError):
        raise error("请使用 60 秒内的单声道或双声道 PCM WAV。", 400, "invalid")


class StageAudio:
    def __init__(self, bridge):
        self.bridge = bridge
        self.key = ""
        self.generation = 0
        self._clip_fence = None
        self.clip = self.ws = self.lease = self.timer = None
        self.request_id = self.producer = None
        self.busy = False
        self.ending = 0
        self.ids = OrderedDict()
        self.stop_ids = OrderedDict()
        self.tasks = set()
        self.deadline = 0.0

    def rotate(self, online=False):
        self.revoke(notify=False)
        self.key = secrets.token_urlsafe(32) if online else ""

    def currently(self, lease):
        item = self.bridge.state.active_lease()
        return bool(item and item["id"] == lease)

    async def sync_lease(self):
        # Lease renewals do not bump the show revision. Send ONLY to the current
        # primary; a reconnect has a different socket/key and no replay rights.
        ws = self.ws
        if ws is not None and ws is self.bridge.stage_ws and not ws.closed:
            try:
                await ws.send_json({"type": "state", "data": self.bridge.state.snapshot()})
                return True
            except (ConnectionError, RuntimeError, OSError):
                return False
        return False

    def validate(self, lease, revision, *, play=True, fence=None):
        if not self.currently(lease):
            raise error("请先接管播控。", 403, "lease_required")
        state = self.bridge.state.snapshot()
        # Only an admitted play may follow a bound page turn. New requests
        # (including stops) still need the exact revision they arrived with.
        matches = (state["revision"] == revision if fence is None else self._fence(state) == fence)
        if type(revision) is not int or not matches:
            raise error("节目已变化，请刷新后重试。", 409, "conflict")
        if not self.key or not self.bridge.online():
            raise error("大屏未连接，未播出。")
        if play and self.ending:
            raise error("会议正在结束，未播出。")
        if play and state["audio"]["muted"]:
            raise error("现场已静音，未播出。")
        return state

    def once(self, lease, request_id, *, stopping=False):
        ids = self.stop_ids if stopping else self.ids
        key = (lease, request_id)
        if not request_id or len(request_id) > 64:
            raise error("缺少或无效的操作编号。", 400, "invalid")
        now = time.monotonic()
        while ids and next(iter(ids.values())) <= now:
            ids.popitem(last=False)
        # Paired stop and play share a command ID, but have separate dedupe
        # ledgers. A reverse proxy may forward the stop before the WAV upload.
        if (not stopping and request_id.startswith("notice:")
                and self.stop_ids.get(key, 0) > now):
            raise error("提醒已取消，未播出。", 409, "cancelled")
        if key in ids:
            raise error("请求已处理或正在处理中，不会再次播出。", 409, "duplicate")
        if len(ids) >= 512:
            if not stopping:
                raise error("提醒过于频繁，请稍后重试。", 429, "busy")
            # A full play ledger must never strand the current reminder.
            ids.popitem(last=False)
        ids[key] = now + 300

    def abort(self):
        self.generation += 1
        self._clip_fence = None
        self.ws = self.clip = self.lease = None
        self.request_id = None
        if self.producer is not None:
            self.producer.cancel()
        if self.timer:
            self.timer.cancel()
            self.timer = None
        return self.generation

    def revoke(self, *, notify=True):
        ws = self.ws
        generation = self.abort()
        if notify and ws is not None and ws is self.bridge.stage_ws and not ws.closed:
            # Never delay the emergency action waiting on a browser ACK.
            task = asyncio.create_task(self._send_stop(ws, generation))
            self.tasks.add(task)
            task.add_done_callback(self.tasks.discard)
        return generation

    async def _send_stop(self, ws, generation):
        if ws is not self.bridge.stage_ws or ws is None or ws.closed:
            return False
        try:
            reply = await self.bridge.send_command("stage_audio_stop", {"generation": generation},
                                                   self.bridge.state.snapshot()["revision"], timeout=2)
            return self.ack(reply, "stopped")
        except Exception:
            return False

    @staticmethod
    def ack(reply, field):
        return (reply.get("acked") is True and not reply.get("error")
                and (reply.get("result") or {}).get(field) is True)

    def _fence(self, state):
        """Track an in-flight cue, not the slide number. No host import or I/O."""
        deck = state["graphic"].get("program") or {}
        if not (deck.get("kind") == "deck" and deck.get("layout") == "full"
                and deck.get("rundown_id") and deck.get("cue_id")):
            return (state["revision"],)
        meeting = state.get("meeting") or {}
        runner = getattr(sys.modules.get("host.runner"), "runner", None)
        brain = getattr(runner, "brain", None)
        phase = None
        if getattr(brain, "state", None) in ("discussing", "closing"):
            # Do not block the event loop behind a host transition or minutes write.
            lock = getattr(brain, "_lock", None)
            if lock is None or not lock.acquire(blocking=False):
                return object()  # cannot establish cue identity; fail closed
            try:
                i = brain.current
                if not 0 <= i < len(brain.agenda) or not brain.item_started_at:
                    return object()
                item = brain.agenda[i]
                phase = (id(brain), brain.state, brain.run_id, i, brain.item_started_at,
                         item.get("id"), item.get("speaker"), item.get("owner"))
            finally:
                lock.release()
        elif meeting.get("running"):
            # No authoritative live cursor: keep the existing strict contract.
            return (state["revision"],)
        return (self.bridge.state.last_non_page_revision,
                (state.get("lease") or {}).get("control_run"),
                meeting.get("instance_id"), meeting.get("program_session_id"),
                deck.get("id"), deck["rundown_id"], deck["cue_id"], phase)

    def valid(self, generation):
        if (generation != self.generation or self.ws is None
                or self.ws is not self.bridge.stage_ws or self.ws.closed
                or not self.currently(self.lease) or time.monotonic() >= self.deadline):
            return False
        state = self.bridge.state.snapshot()
        return (not state["audio"]["muted"]
                and (self._clip_fence is None or self._fence(state) == self._clip_fence))

    def watch(self, generation, checks=0):
        if generation != self.generation:
            return
        if not self.valid(generation):
            self.revoke()
        else:
            # Only burst during the bound cue's final handoff; ordinary playback
            # retains the existing half-second cadence.
            if checks and self._clip_fence is not None:
                self.timer = asyncio.get_running_loop().call_later(.025, self.watch, generation, checks - 1)
            else:
                self.timer = asyncio.get_running_loop().call_later(.5, self.watch, generation)

    async def play(self, lease, revision, produce, *, request_id=None):
        admitted = self.validate(lease, revision)
        # At most one file read / TTS request, even if repeatedly interrupted.
        if self.busy or self.clip:
            raise error("已有提醒在准备或播放；先停止，再发送。", 409, "busy")
        fence = self._fence(admitted)
        self.busy = True
        generation = self.abort()
        self.request_id = request_id
        self.ws, self.lease = self.bridge.stage_ws, lease
        self.deadline = time.monotonic() + 40
        self.watch(generation)
        started = False
        try:
            try:
                self.producer = asyncio.create_task(produce())
                produced = await asyncio.wait_for(self.producer, timeout=35)
            except asyncio.CancelledError:
                if generation != self.generation and not getattr(asyncio.current_task(), "cancelling", lambda: 0)():
                    raise error("提醒已取消，未播出。", 409, "cancelled")
                raise
            finally:
                # Only the producer owns busy. During a stage ACK wait the clip
                # itself fences new plays; stop frees it without waiting 8s.
                self.producer = None
                self.busy = False
            # produce may return just bytes (WAV file) or (bytes, text) for typed
            # reminders; the typed text is forwarded so the stage can show the
            # matching caption while the clip plays.
            raw, caption = produced if isinstance(produced, tuple) else (produced, None)
            if not self.valid(generation):
                raise error("提醒已取消，未播出。", 409, "cancelled")
            self.validate(lease, revision, fence=fence)
            if not raw or len(raw) > MAX_BYTES:
                raise error("音频超过 4 MiB 或为空。", 400, "invalid")
            duration = wav_seconds(raw)
            clip_id = secrets.token_hex(16)
            self._clip_fence = fence
            self.clip = (clip_id, raw)
            self.deadline = time.monotonic() + 8 + duration + 1
            if not await self.sync_lease() or not self.valid(generation):
                raise error("大屏连接已变化，未播出。", 409, "cancelled")
            args = {
                "clip_id": clip_id, "generation": generation, "lease_id": lease,
                "expires_at": int(time.time()*1000) + 8000
            }
            if caption:
                args["text"] = caption
            revision = self.validate(lease, revision, fence=fence)["revision"]
            deck = admitted["graphic"].get("program") or {}
            action = "stage_audio_play"
            timeout = 8
            if (deck.get("kind") == "deck" and deck.get("layout") == "full"
                    and deck.get("rundown_id") and deck.get("cue_id")):
                # The browser downloads and prepares silently. Order the final
                # permission and any stop on the very same primary socket.
                started_wait = time.monotonic()
                ready = await self.bridge.send_command("stage_audio_prepare", args, revision, timeout=timeout)
                if not self.valid(generation) or not self.ack(ready, "ready"):
                    raise error(ready.get("error") or "本条提醒已失效，未播出。", 409, "cancelled")
                revision = self.validate(lease, revision, fence=fence)["revision"]
                timeout -= time.monotonic() - started_wait
                if timeout <= 0:
                    raise asyncio.TimeoutError
                action = "stage_audio_commit"
                if self.timer:
                    self.timer.cancel()
                self.timer = asyncio.get_running_loop().call_later(.025, self.watch, generation, 7)
            response = await self.bridge.send_command(action, args, revision, timeout=timeout)
            if not self.valid(generation):
                raise error("提醒已被停止。", 409, "cancelled")
            if not self.ack(response, "started"):
                raise error(response.get("error") or "大屏没有确认开始播放，已撤销。", 409, "not_confirmed")
            self.deadline = time.monotonic() + duration + .5
            self._clip_fence = None
            started = True
            return {"started": True}
        except asyncio.TimeoutError:
            raise error("准备提醒超时。", 504, "timeout")
        finally:
            if generation == self.generation and not started:
                self.revoke()

    async def stop(self, lease, revision, *, request_id=""):
        self.validate(lease, revision, play=False)
        if (request_id.startswith("notice:") and self.ws is not None
                and self.request_id != request_id):
            # once() has fenced the delayed send. Never silence a different
            # reminder, and never claim the stage confirmed a stop it didn't see.
            raise error("本条提醒已撤销，另一条提醒未停止。", 409, "busy")
        ws = self.bridge.stage_ws
        generation = self.abort()
        if not await self._send_stop(ws, generation):
            raise error("大屏未确认停止，请查看现场。", 409, "not_confirmed")
        return {"stopped": True}

    async def cleanup(self, app):
        self.rotate()
        for task in tuple(self.tasks):
            task.cancel()
        if self.tasks:
            await asyncio.gather(*tuple(self.tasks), return_exceptions=True)


async def read_file(request):
    try:
        reader = await request.multipart()
        item = await reader.next()
        if item is None or item.name != "file":
            raise ValueError
        data = bytearray()
        while True:
            chunk = await item.read_chunk(65536)
            if not chunk:
                break
            if len(data) + len(chunk) > MAX_BYTES:
                raise error("每段提醒最多 4 MiB。", 413, "invalid")
            data.extend(chunk)
        if await reader.next() is not None:
            raise ValueError
        return bytes(data)
    except (ValueError, AssertionError):
        raise error("请上传一个 WAV 文件。", 400, "invalid")


async def produce(request):
    if request.content_type == "multipart/form-data":
        return await read_file(request), None
    if request.content_type != "application/json":
        raise error("请选择文字或 WAV 文件。", 415, "invalid")
    raw = bytearray()
    async for chunk in request.content.iter_chunked(4096):
        raw.extend(chunk)
        if len(raw) > 8192:
            raise error("文本过长。", 413, "invalid")
    try:
        payload = json.loads(raw)
    except (UnicodeError, ValueError):
        payload = None
    text = payload.get("text") if isinstance(payload, dict) else None
    if not isinstance(text, str) or not 1 <= len(text.strip()) <= MAX_TEXT:
        raise error("请输入 1 至 320 字的提醒。", 400, "invalid")
    from server.programme_routes import SynthError, _synth_wav
    try:
        audio, _, _ = await _synth_wav(request, text.strip(), 30, max_bytes=MAX_BYTES)
        return audio, text.strip()
    except SynthError as exc:
        raise error(exc.message, exc.status, exc.code)


LANE = web.AppKey("stage_audio_lane", StageAudio)


@contextmanager
def ending(app):
    lane = app.get(LANE)
    if lane is not None:
        lane.ending += 1
        lane.revoke()
    try:
        yield
    finally:
        if lane is not None:
            lane.ending -= 1


def setup(app, bridge, authorized):
    lane = bridge.stage_audio
    app[LANE] = lane

    async def post(request):
        if not authorized(request):
            return web.json_response({"code": "unauthorized", "message": "invalid control token"}, status=401, headers=NO_STORE)
        h = request.headers
        lease = h.get("X-Show-Lease", "")
        try:
            raw_rev = h.get("X-Show-Revision", "")
            revision = int(raw_rev) if raw_rev.isascii() and raw_rev.isdecimal() and len(raw_rev) <= 18 else None
            stopping = request.path.endswith("/stop")
            lane.validate(lease, revision, play=not stopping)
            request_id = h.get("X-Show-Command-Id", "")
            lane.once(lease, request_id, stopping=stopping)
            if stopping:
                result = await lane.stop(lease, revision, request_id=request_id)
            else:
                result = await lane.play(lease, revision, lambda: produce(request), request_id=request_id)
            return web.json_response({"code": 0, "data": result}, headers=NO_STORE)
        except ShowCommandError as exc:
            return web.json_response({"code": exc.code, "message": exc.message}, status=exc.status, headers=NO_STORE)

    async def fetch(request):
        key = request.headers.get("X-Kunyu-Stage", "")
        if (not lane.key or not key.isascii() or not hmac.compare_digest(key, lane.key)
                or not lane.valid(lane.generation) or not lane.clip
                or request.match_info["clip"] != lane.clip[0]):
            return web.Response(status=404, headers=NO_STORE)
        # A delayed commit must revalidate the same ephemeral clip immediately
        # before unmute. Keep the exact primary-stage checks; never resend WAV.
        if request.query.get("recheck") == "1":
            return web.Response(status=204, headers=NO_STORE)
        return web.Response(body=lane.clip[1], content_type="audio/wav", headers=NO_STORE)

    app.router.add_post("/api/show/stage-audio", post)
    app.router.add_post("/api/show/stage-audio/stop", post)
    app.router.add_get("/api/show/stage-audio/{clip:[0-9a-f]{32}}", fetch, allow_head=False)
    app.on_cleanup.append(lane.cleanup)
