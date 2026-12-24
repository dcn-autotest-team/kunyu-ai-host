"""Ephemeral, primary-stage-only PCM reminder channel (independent of the avatar)."""
from __future__ import annotations

import asyncio
import hashlib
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
from utils.logger import logger


MAX_BYTES = 4 * 1024 * 1024
MAX_SEC = 60
MAX_TEXT = 320
PRESET_TEXT = "还剩两分钟，请留意时间。"
PRESET_TTL = 120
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
        self._preset = self._expiry = self._clip_profile = None

    def discard_preset(self):
        if self._expiry:
            self._expiry.cancel()
            self._expiry = None
        if self._preset:
            _, task = self._preset
            self._preset = None
            if not task.done():
                task.cancel()
                return task

    async def cancel_warming(self):
        # An edited text / uploaded WAV takes precedence. Never race two TTS calls.
        if self._preset and not self._preset[1].done():
            task = self.discard_preset()
            await asyncio.gather(task, return_exceptions=True)

    def preset_scope(self, lease):
        meeting = self.bridge.state.snapshot().get("meeting") or {}
        return (self.bridge.stage_ws, lease, meeting.get("instance_id"),
                meeting.get("program_session_id"))

    async def preset(self, request, lease, *, prepare_revision=None):
        """One server-selected phrase. Preparation has no clip ID, URL or play grant."""
        from server.programme_routes import _tts_profile, _synth_wav
        warming = prepare_revision is not None
        scope = self.preset_scope(lease)
        profile = await _tts_profile(request)
        if warming:
            self.validate(lease, prepare_revision)
            if self.busy or self.clip:
                # Explicit playback supersedes background warming. This is an
                # advisory response, not a client error to log as 409: the
                # reminder itself still has to start normally.
                return None
        if scope != self.preset_scope(lease) or not self.currently(lease):
            raise error("播控已变化，提醒未播出。", 409, "cancelled")
        if not profile[0] or not profile[1]:
            # An implicit, unknown service default is not a reusable voice.
            if warming:
                raise error("请在发送时按当前节目音色合成。")
            await self.cancel_warming()
            audio, _, _ = await _synth_wav(request, PRESET_TEXT, 30, max_bytes=MAX_BYTES)
            return audio, PRESET_TEXT, None

        key = (scope, profile)
        if self._preset and self._preset[0] != key:
            if warming and not self._preset[1].done():
                raise error("正在准备其他音色。", 409, "busy")
            await self.cancel_warming()
            self.discard_preset()

        if not self._preset:
            task = asyncio.create_task(_synth_wav(request, PRESET_TEXT, 30, max_bytes=MAX_BYTES))
            self._preset = (key, task)
            self._expiry = asyncio.get_running_loop().call_later(PRESET_TTL, self.discard_preset)
            self.tasks.add(task)
            def complete(done):
                self.tasks.discard(done)
                failed = done.cancelled() or done.exception() is not None
                if failed and self._preset and self._preset[1] is done:
                    self.discard_preset()
            task.add_done_callback(complete)
        _, task = self._preset
        try:
            # A lost fill-button response cannot cancel a joined, explicit send;
            # an explicit STOP, mute, session change or disconnect still can.
            audio, voice, _ = await (asyncio.shield(task) if warming else task)
        except asyncio.CancelledError:
            if task.cancelled() and not getattr(asyncio.current_task(), "cancelling", lambda: 0)():
                raise error("提醒已取消，未播出。", 409, "cancelled")
            raise
        current = await _tts_profile(request)
        if (not self._preset or self._preset[1] is not task or not self.currently(lease)
                or self.preset_scope(lease) != scope or current != profile or voice != profile[1]):
            if self._preset and self._preset[1] is task:
                self.discard_preset()
            raise error("节目或音色已变化，请重新发送。", 409, "conflict")
        try:
            if not audio or len(audio) > MAX_BYTES:
                raise error("音频超过 4 MiB 或为空。", 400, "invalid")
            wav_seconds(audio)
        except ShowCommandError:
            self.discard_preset()
            raise
        return audio, PRESET_TEXT, profile

    def rotate(self, online=False):
        self.discard_preset()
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
        self._clip_fence = self._clip_profile = None
        self.ws = self.clip = self.lease = None
        self.request_id = None
        if self.producer is not None:
            self.producer.cancel()
        if self.timer:
            self.timer.cancel()
            self.timer = None
        return self.generation

    def revoke(self, *, notify=True):
        # Natural completion releases playback rights, not a reusable fixed WAV.
        if self._preset and not self._preset[1].done():
            self.discard_preset()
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
            return {"stage_online": False, "delivered": False, "acked": False,
                    "effect_ms": None, "error": "舞台连接已变化"}
        try:
            return await self.bridge.send_command("stage_audio_stop", {"generation": generation},
                                                  self.bridge.state.snapshot()["revision"], timeout=2)
        except Exception as exc:  # noqa: BLE001 - 停止失败由调用方按 not_confirmed 处理
            return {"stage_online": False, "delivered": False, "acked": False,
                    "effect_ms": None, "error": str(exc)[:300]}

    @staticmethod
    def ack(reply, field):
        result = reply.get("result") if isinstance(reply, dict) else None
        return (isinstance(reply, dict) and reply.get("acked") is True and not reply.get("error")
                and isinstance(result, dict) and result.get(field) is True)

    def _ack_summary(self, reply, field=None):
        """Consistent audit ack shape; missing fields fail closed, never claim an ACK."""
        reply = reply if isinstance(reply, dict) else {}
        result = reply.get("result") if isinstance(reply.get("result"), dict) else {}
        online = reply.get("stage_online")
        if online is None:
            try:
                online = self.bridge.online()
            except Exception:  # noqa: BLE001 - 假桥/已关闭桥按离线记
                online = False
        acked = reply.get("acked") is True
        summary = {
            "stage_online": bool(online),
            "delivered": bool(reply.get("delivered", acked)),
            "acked": acked,
            "effect_ms": reply.get("effect_ms"),
            "error": reply.get("error"),
        }
        if field is not None:
            summary[field] = result.get(field) is True
        return summary

    @staticmethod
    def _note(detail, **values):
        if detail is not None:
            detail.update(values)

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

    async def play(self, lease, revision, produce, *, request_id=None, detail=None):
        admitted = self.validate(lease, revision)
        # At most one file read / TTS request, even if repeatedly interrupted.
        if self.busy or self.clip:
            raise error("已有提醒在准备或播放；先停止，再发送。", 409, "busy")
        fence = self._fence(admitted)
        self.busy = True
        generation = self.abort()
        self.request_id = request_id
        self._note(detail, generation=generation)
        self.ws, self.lease = self.bridge.stage_ws, lease
        self.deadline = time.monotonic() + 40
        self.watch(generation)
        started = False
        prepared = False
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
            raw, caption, *profiles = produced if isinstance(produced, tuple) else (produced, None)
            if detail is not None:
                detail["kind"] = "text" if isinstance(caption, str) else "wav"
                if isinstance(caption, str):
                    detail["text"] = caption[:MAX_TEXT]
                if isinstance(raw, (bytes, bytearray)):
                    detail["bytes"] = len(raw)
            if not self.valid(generation):
                raise error("提醒已取消，未播出。", 409, "cancelled")
            self.validate(lease, revision, fence=fence)
            if not raw or len(raw) > MAX_BYTES:
                raise error("音频超过 4 MiB 或为空。", 400, "invalid")
            duration = wav_seconds(raw)
            clip_id = secrets.token_hex(16)
            self._note(detail, bytes=len(raw), duration_sec=round(duration, 3),
                       sha256=hashlib.sha256(raw).hexdigest(), clip_id=clip_id)
            self._clip_fence = fence
            self._clip_profile = profiles[0] if profiles else None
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
                self._note(detail, stage_action="stage_audio_prepare")
                started_wait = time.monotonic()
                ready = await self.bridge.send_command("stage_audio_prepare", args, revision, timeout=timeout)
                self._note(detail, ack=self._ack_summary(ready, "ready"))
                if not self.valid(generation) or not self.ack(ready, "ready"):
                    raise error(ready.get("error") or "本条提醒已失效，未播出。", 409, "cancelled")
                prepared = True
                revision = self.validate(lease, revision, fence=fence)["revision"]
                timeout -= time.monotonic() - started_wait
                if timeout <= 0:
                    raise asyncio.TimeoutError
                action = "stage_audio_commit"
                if self.timer:
                    self.timer.cancel()
                self.timer = asyncio.get_running_loop().call_later(.025, self.watch, generation, 7)
            self._note(detail, stage_action=action)
            response = await self.bridge.send_command(action, args, revision, timeout=timeout)
            summary = self._ack_summary(response, "started")
            if prepared:
                summary["ready"] = True
            self._note(detail, ack=summary)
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

    async def stop(self, lease, revision, *, request_id="", detail=None):
        self.validate(lease, revision, play=False)
        if (request_id.startswith("notice:") and self.ws is not None
                and self.request_id != request_id):
            # once() has fenced the delayed send. Never silence a different
            # reminder, and never claim the stage confirmed a stop it didn't see.
            raise error("本条提醒已撤销，另一条提醒未停止。", 409, "busy")
        if self._preset and not self._preset[1].done():
            self.discard_preset()
        active_clip = self.clip[0] if self.clip else None
        ws = self.bridge.stage_ws
        generation = self.abort()
        self._note(detail, clip_id=active_clip, generation=generation)
        reply = await self._send_stop(ws, generation)
        self._note(detail, ack=self._ack_summary(reply, "stopped"))
        if not self.ack(reply, "stopped"):
            raise error("大屏未确认停止，请查看现场。", 409, "not_confirmed")
        return {"stopped": True}

    def record_audit(self, action, *, actor="anonymous", command_id="", lease_id="",
                     status="ok", detail=None, error=None):
        """Append one operator-visible audit record without altering playback."""
        state = getattr(self.bridge, "state", None)
        audit = getattr(state, "_audit", None)
        if not callable(audit):
            return
        detail = detail if isinstance(detail, dict) else {}
        args = {key: detail[key] for key in
                ("kind", "text", "bytes", "duration_sec", "sha256", "clip_id",
                 "generation", "stage_action") if key in detail}
        record = {
            "command_id": str(command_id or "")[:64],
            "actor": str(actor or "anonymous").strip()[:80] or "anonymous",
            "action": action,
            "args": args,
            "lease_id": str(lease_id or "")[:128] or None,
            "status": status,
            "duplicate": False,
        }
        ack = detail.get("ack")
        if ack is not None:
            record["ack"] = ack
        if status == "ok":
            record["degraded"] = False
        if error is not None:
            record["code"] = error.code
            record["message"] = str(error.message)[:300]
        try:
            audit(record)
        except Exception:  # noqa: BLE001 - 审计失败不能影响播出/停止响应
            logger.warning("[SHOW] stage audio audit append failed", exc_info=True)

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
    lane = request.app[LANE]
    if request.content_type == "multipart/form-data":
        await lane.cancel_warming()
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
        if text.strip() == PRESET_TEXT:
            return await lane.preset(request, lane.lease)
        await lane.cancel_warming()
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
        lane.discard_preset()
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
        stopping = request.path.endswith("/stop")
        preset = request.path.endswith("/preset")
        request_id = h.get("X-Show-Command-Id", "")
        actor = (h.get("X-Show-Actor") or "").strip()[:80]
        if not actor:
            try:
                held = lane.bridge.state.active_lease()
            except Exception:  # noqa: BLE001 - 仅在审计里回退到当前租约操作员
                held = None
            actor = str((held or {}).get("actor") or "anonymous")[:80] or "anonymous"
        detail = {}
        action = "stage_audio_stop" if stopping else "stage_audio_play"
        try:
            raw_rev = h.get("X-Show-Revision", "")
            revision = int(raw_rev) if raw_rev.isascii() and raw_rev.isdecimal() and len(raw_rev) <= 18 else None
            lane.validate(lease, revision, play=not stopping)
            if preset:
                # Not a preview API: no supplied text/voice, no WAV returned,
                # and never consume a play ID or send any command to the stage.
                if request.can_read_body:
                    raise error("预设不接收自定义内容。", 400, "invalid")
                from server.programme_routes import SynthError
                try:
                    prepared = await lane.preset(request, lease, prepare_revision=revision)
                except SynthError as exc:
                    raise error(exc.message, exc.status, exc.code)
                return web.json_response({"code": 0, "data": {"prepared": prepared is not None}},
                                         headers=NO_STORE)
            lane.once(lease, request_id, stopping=stopping)
            if stopping:
                result = await lane.stop(lease, revision, request_id=request_id, detail=detail)
            else:
                result = await lane.play(lease, revision, lambda: produce(request), request_id=request_id, detail=detail)
            if not preset:
                lane.record_audit(action, actor=actor, command_id=request_id, lease_id=lease,
                                  status="ok", detail=detail)
            return web.json_response({"code": 0, "data": result}, headers=NO_STORE)
        except ShowCommandError as exc:
            if not preset:
                lane.record_audit(action, actor=actor, command_id=request_id, lease_id=lease,
                                  status="error", detail=detail, error=exc)
            return web.json_response({"code": exc.code, "message": exc.message}, status=exc.status, headers=NO_STORE)

    async def fetch(request):
        key = request.headers.get("X-Kunyu-Stage", "")
        if (not lane.key or not key.isascii() or not hmac.compare_digest(key, lane.key)
                or not lane.valid(lane.generation) or not lane.clip
                or request.match_info["clip"] != lane.clip[0]):
            return web.Response(status=404, headers=NO_STORE)
        if lane._clip_profile:
            from server.programme_routes import _tts_profile
            generation = lane.generation
            current = await _tts_profile(request)
            if not lane.valid(generation) or current != lane._clip_profile:
                return web.Response(status=404, headers=NO_STORE)
        # A delayed commit must revalidate the same ephemeral clip immediately
        # before unmute. Keep the exact primary-stage checks; never resend WAV.
        if request.query.get("recheck") == "1":
            return web.Response(status=204, headers=NO_STORE)
        return web.Response(body=lane.clip[1], content_type="audio/wav", headers=NO_STORE)

    app.router.add_post("/api/show/stage-audio", post)
    app.router.add_post("/api/show/stage-audio/stop", post)
    app.router.add_post("/api/show/stage-audio/preset", post)
    app.router.add_get("/api/show/stage-audio/{clip:[0-9a-f]{32}}", fetch, allow_head=False)
    app.on_cleanup.append(lane.cleanup)
