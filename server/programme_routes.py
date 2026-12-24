"""节目设置 API。

``GET  /api/programme`` 读当前节目音色（舞台/编导台都可读）。
``POST /api/programme`` 写音色；控制令牌与 Show Control 共用
``KUNYU_CONTROL_TOKEN`` / ``EVENT_CONTROL_TOKEN``（未配置时放行，和现网一致）。
``POST /api/tts/preview`` 用当前节目音色合成一段试听（议程彩排用）：
只读节目设置 + 调用 8002 TTS，不建会话、不碰舞台、不改变会场音色。

形象不在这里写：切换仍走 ``/api/avatar/activate``（会做会议门禁、备份与回滚），
编导台只是把入口从舞台页搬过来。
"""
from __future__ import annotations

import asyncio
import hmac
import os

import aiohttp
from aiohttp import web

from server import programme_state
from tts.voice_guard import PLACEHOLDER_VOICES, require_voice
from utils.logger import logger

# 试听只服务串词彩排；限制长度，避免被当成通用 TTS 网关长时间占用 GPU。
PROGRAMME_WRITE_LOCK = asyncio.Lock()  # serialize paired host changes with legacy settings writes
TTS_PREVIEW_MAX_CHARS = 1200
_TTS_PREVIEW_TIMEOUT = 90

# 议程数字人彩排：合成同一段语音后交给 18830 渲成 MP4（自带 AAC 音轨），
# 页面用 <video> 播放即可保证口型与声音同源。页面按 90 字左右切段，
# 服务端再设一个上限兜底，避免一次请求长时间占住渲染卡。
AGENDA_VIDEO_MAX_CHARS = 600
_AGENDA_TTS_TIMEOUT = 120
_AGENDA_RENDER_TIMEOUT = 240
AGENDA_VIDEO_LOCK = web.AppKey("agenda_video_lock", asyncio.Lock)


# #922：开场预检用它把「TTS/音色服务依赖故障」与「所选音色未通过核验」分开。
VOICE_SERVICE_UNAVAILABLE = "voice_service_unavailable"


class SynthError(RuntimeError):
    """TTS 合成失败：携带可直接返回给页面的状态码与中文提示。"""

    def __init__(self, status: int, code: str, message: str, *, voices: list[str] | None = None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.voices = voices


class VoiceCatalogueUnavailable(RuntimeError):
    """音色库（TTS 服务）未配置、不可达、HTTP 失败或响应结构异常。

    这是依赖故障，不代表主持人设置里的音色不合法；调用方据此返回可行动的
    中文提示，而不是让页面误报「请检查主持设置」。
    """

    def __init__(self, reason: str, detail: str = ""):
        super().__init__(detail or reason)
        self.reason = reason
        self.detail = detail


def _meeting_is_live() -> bool:
    """会议正在主持时，彩排不得抢 18830 的渲染锁。

    正式播报按 1.6s 分片连续请求 /render；一次彩排渲染会把这些分片堵在
    渲染服务队列里，造成现场画面停格。会议一结束就恢复彩排渲染。
    """
    try:
        from host.runner import LIVE_STATES, runner
        brain = runner.brain
        return bool(brain and brain.state in LIVE_STATES)
    except Exception:  # noqa: BLE001 - 只读探测失败时按“未在开会”处理
        return False


def _control_token() -> str:
    return (os.getenv("KUNYU_CONTROL_TOKEN") or os.getenv("EVENT_CONTROL_TOKEN") or "").strip()


def _authorized(request: web.Request) -> bool:
    from server.auth_middleware import token_matches
    return token_matches(request, _control_token())


def _json(payload, status: int = 200) -> web.Response:
    return web.json_response(payload, status=status, headers={"Cache-Control": "no-store"})

ACTOR_UNKNOWN = "unknown"


def _source_address(request: web.Request) -> str:
    forwarded = str(request.headers.get("X-Forwarded-For") or "").split(",")[0].strip()
    return forwarded or str(request.remote or "").strip()


def _resolve_actor(request: web.Request, body: Any = None) -> tuple[str, str]:
    """解析写操作者，绝不返回空串。

    顺序：请求体 ``actor`` → ``X-Show-Actor`` 头 → 来源地址
    （``X-Forwarded-For`` 首跳或 socket 对端）→ ``unknown``。控制令牌是共享
    的、没有账号身份；旧页面（如编导台「一键调音」）不带 actor 时用来源地址
    兜底，``updated_by`` 至少能指向哪台机器改的，而不是静默空串。
    """
    raw = body.get("actor") if isinstance(body, dict) else None
    actor = str(raw or "").strip()[:programme_state.MAX_ACTOR_LEN]
    if actor:
        return actor, "body"
    actor = str(request.headers.get("X-Show-Actor") or "").strip()[
        :programme_state.MAX_ACTOR_LEN]
    if actor:
        return actor, "header"
    remote = _source_address(request)
    if remote:
        return ("ip:" + remote)[:programme_state.MAX_ACTOR_LEN], "remote"
    return ACTOR_UNKNOWN, "fallback"


async def get_programme(request: web.Request) -> web.Response:
    data = await asyncio.to_thread(programme_state.load)
    opt = request.app.get("opt")
    data["default_voice"] = str(getattr(opt, "REF_FILE", "") or "")
    return _json({"code": 0, "data": data})


async def _voice_catalogue(base: str) -> dict:
    """只读服务端音色目录，保留上传来源；不可达不推断默认值。

    失败时抛 ``VoiceCatalogueUnavailable``，区分 TTS 依赖故障与音色校验失败。
    """
    if not base:
        raise VoiceCatalogueUnavailable("unconfigured", "TTS_SERVER 未配置")
    try:
        timeout = aiohttp.ClientTimeout(total=3)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(f"{base}/v1/audio/voices") as resp:
                if resp.status != 200:
                    logger.warning("[PROGRAMME] voice lookup failed: HTTP %s", resp.status)
                    raise VoiceCatalogueUnavailable(
                        "http_error", f"TTS 返回 HTTP {resp.status}")
                payload = await resp.json(content_type=None)
    except VoiceCatalogueUnavailable:
        raise
    except Exception as exc:  # noqa: BLE001 - 查询失败时拒绝写入和合成
        logger.warning("[PROGRAMME] voice lookup failed: %s", type(exc).__name__)
        raise VoiceCatalogueUnavailable(
            "unreachable", f"音色库不可用: {exc}") from exc
    if not isinstance(payload, dict) or not isinstance(payload.get("voices"), list):
        logger.warning("[PROGRAMME] voice lookup failed: invalid response")
        raise VoiceCatalogueUnavailable("invalid_response", "音色目录响应异常")
    return payload


async def _known_voices(request: web.Request) -> list[str] | None:
    """音色库不可达或响应无效时返回 None，不能据此认定音色有效。"""
    try:
        payload = await _voice_catalogue(_tts_base(request))
    except VoiceCatalogueUnavailable:
        return None
    if payload is None:
        return None
    names = [name for name in payload["voices"] if isinstance(name, str) and name.strip()]
    # 与 /api/host/voices 一致：克隆音色可能仅列在 uploaded_voices。
    uploaded = payload.get("uploaded_voices")
    if isinstance(uploaded, list):
        for item in uploaded:
            name = item.get("name") if isinstance(item, dict) else None
            if isinstance(name, str) and name.strip() and name not in names:
                names.append(name)
    return names or None


async def _checked_voice(request: web.Request, value: str) -> str:
    """先在本机拦住危险值，再核实现有注册；旧配置和已删除音色也要在合成前复查。"""
    try:
        voice = require_voice(value)
    except ValueError as exc:
        # 守卫原始异常含内部配置和原值，页面只显示原因和可执行的下一步。
        reason = "音色无效" if value.strip() else "音色为空"
        if value.strip().lower() in PLACEHOLDER_VOICES:
            reason = "占位音色不可用"
        raise SynthError(400, "invalid", f"{reason}，请在节目设置中重新选择音色。") from exc
    known = await _known_voices(request)
    if known is None:
        raise SynthError(503, "voice_library_unavailable", "音色库读取失败，请稍后重试。")
    if voice not in known:
        raise SynthError(400, "unknown_voice", "所选音色已不可用，请重新选择。", voices=known)
    return voice


async def set_programme(request: web.Request) -> web.Response:
    if not _authorized(request):
        return _json({"code": "unauthorized", "message": "invalid control token"}, 401)
    try:
        body = await request.json()
    except Exception:
        return _json({"code": "invalid", "message": "invalid JSON"}, 400)
    if not isinstance(body, dict):
        return _json({"code": "invalid", "message": "expected a JSON object"}, 400)
    # 单字段接口，只有显式的 "" 才是编导台「恢复服务端默认音色」。
    if "voice" not in body:
        return _json({"code": "invalid", "message": "voice is required"}, 400)
    raw_voice = body["voice"]
    if not isinstance(raw_voice, str):
        return _json({"code": "invalid", "message": "voice must be a string"}, 400)
    voice = raw_voice.strip()
    if raw_voice and not voice:
        return _json({"code": "invalid", "message": "voice cannot be whitespace"}, 400)
    if len(voice) > programme_state.MAX_VOICE_LEN:
        return _json({"code": "invalid", "message": "voice name too long"}, 400)
    # 显式清除只移除覆盖项，不发送语音，音色库掉线时也应能恢复默认。
    if voice:
        try:
            voice = await _checked_voice(request, voice)
        except SynthError as exc:
            payload = {"code": exc.code, "message": exc.message}
            if exc.voices is not None:
                payload["data"] = {"voices": exc.voices}
            return _json(payload, exc.status)
    expected_version = body.get("expected_version")
    if expected_version is not None and (
            isinstance(expected_version, bool) or not isinstance(expected_version, int)
            or expected_version < 0):
        return _json({"code": "invalid",
                      "message": "expected_version must be a non-negative integer"}, 400)
    actor, actor_source = _resolve_actor(request, body)
    if actor_source != "body":
        logger.warning("[PROGRAMME] actor missing in POST /api/programme; "
                       "attributed to %s (%s)", actor, actor_source)
    try:
        async with PROGRAMME_WRITE_LOCK:
            data = await asyncio.to_thread(
                programme_state.save, voice, actor, expected_version)
    except programme_state.ProgrammeConflict as exc:
        # 两端同时改节目设置时，后写者不能静默覆盖先写者（#250）。
        logger.warning("[PROGRAMME] version conflict: expected=%s current=%s",
                       expected_version, exc.current.get("version"))
        return _json({
            "code": "conflict",
            "message": "节目设置已被其他人修改，请刷新后重试。",
            "data": {"version": exc.current.get("version"),
                     "voice": exc.current.get("voice")},
        }, 409)
    except Exception as exc:  # noqa: BLE001 - 磁盘满/只读目录
        logger.warning("[PROGRAMME] save failed: %s", exc)
        return _json({"code": "error", "message": "节目设置写入失败"}, 500)
    return _json({"code": 0, "data": data})


def _tts_base(request: web.Request) -> str:
    opt = request.app.get("opt")
    return str(getattr(opt, "TTS_SERVER", "") or os.getenv("TTS_SERVER", "")).rstrip("/")


async def _tts_profile(request: web.Request) -> tuple[str, str, int]:
    """Use the same server-owned voice and service for preparation and playback."""
    data = await asyncio.to_thread(programme_state.load)
    voice = str(data.get("voice") or getattr(request.app.get("opt"), "REF_FILE", "") or "").strip()
    return _tts_base(request), voice, data.get("updated_at", 0)


async def _rehearsal_host(request: web.Request, ref: object) -> tuple[str, str]:
    """Only an authorized, saved rehearsal version may supply a local avatar/voice."""
    from server.rehearsal_plan import REHEARSAL_READER, PlanCorrupt, valid_rundown_id
    reader = request.app.get(REHEARSAL_READER)
    if not reader or not reader[1](request):
        raise SynthError(403, "forbidden", "请从已授权的编导台试听本场主持人。")
    if not isinstance(ref, dict) or not valid_rundown_id(ref.get("rundown_id")) or (
            type(ref.get("version")) is not int or ref["version"] < 1):
        raise SynthError(400, "invalid", "请重新载入本场彩排。")
    try:
        record = await reader[0].load(ref["rundown_id"], "")
    except (PlanCorrupt, OSError) as exc:
        raise SynthError(503, "unavailable", "暂时读不到彩排，请稍后重试。") from exc
    plan = (record or {}).get("plan") or {}
    host = plan.get("stage_host")
    if (not record or record.get("rundown_id") != ref["rundown_id"] or record["version"] != ref["version"]
            or plan.get("schema") != "kunyu-kickoff-plan/1" or not isinstance(host, dict)
            or not isinstance(host.get("voice"), str)):
        raise SynthError(409, "plan_changed", "彩排已更新，请重新载入本场节目单。")
    return str(host.get("avatar_id") or "").strip(), host["voice"]


async def _preview_source(request: web.Request, rehearsal) -> tuple[str, str, str]:
    """(tts base, avatar, voice) for preview: saved version -> programme -> server default."""
    base, voice, _ = await _tts_profile(request)
    avatar = str(getattr(request.app.get("opt"), "avatar_id", "") or "").strip()
    if rehearsal is not None:
        avatar, voice = await _rehearsal_host(request, rehearsal)
    return base, avatar, voice


def _preview_cache_lookup(request: web.Request, *, text: str, avatar_id: str,
                          voice: str) -> tuple[bytes, str] | None:
    """Fixed-line clip for (avatar, voice, text) across the kinds the player uses.

    Text/voice/avatar are all part of the cache key, so any mismatch is a miss;
    kinds outside ``HOST_FIXED_CACHE_KINDS`` are never served from cache (the
    live player ignores those clips too).
    """
    from avatars.fixed_cache_player import cache_kinds  # noqa: PLC0415
    from avatars.fixed_cache_store import ClipStore  # noqa: PLC0415
    from server.fixed_cache_routes import (  # noqa: PLC0415
        _FixedCacheBadRequest, _fixed_cache_audio_only, _fixed_cache_dir,
        _fixed_cache_engine, _fixed_cache_target,
    )
    try:
        avatar_id, voice = _fixed_cache_target(request, avatar=avatar_id, voice=voice)
    except _FixedCacheBadRequest:
        return None
    store = ClipStore(_fixed_cache_dir())
    engine = _fixed_cache_engine(request)
    prefer_audio_only = _fixed_cache_audio_only(request)
    for kind in cache_kinds():
        clip = store.lookup_preferred(
            prefer_audio_only=prefer_audio_only,
            kind=kind, text=text, avatar_id=avatar_id,
            voice=voice, tts_engine=engine)
        if clip is None:
            continue
        try:
            return clip.audio_path.read_bytes(), kind
        except OSError:
            return None
    return None


async def _synth_wav(request: web.Request, text: str, timeout: float, *, max_bytes: int = 0,
                     rehearsal=None, voice: str | None = None) -> tuple[bytes, str, str]:
    """只读服务端节目音色；显式彩排引用使用该版本保存的音色，不写公共设置。"""
    base, resolved, _ = await _tts_profile(request)
    if voice is not None:
        resolved = voice
    elif rehearsal is not None:
        resolved = (await _rehearsal_host(request, rehearsal))[1]
    voice = resolved
    if not base:
        raise SynthError(503, "unavailable", "TTS_SERVER 未配置")
    voice = await _checked_voice(request, voice)
    payload = {"input": text, "response_format": "wav", "voice": voice}
    try:
        client_timeout = aiohttp.ClientTimeout(total=timeout)
        async with aiohttp.ClientSession(timeout=client_timeout) as session:
            async with session.post(f"{base}/v1/audio/speech", json=payload) as resp:
                if resp.status != 200:
                    detail = ((await resp.content.read(400)).decode("utf-8", "replace")[:200]
                              if max_bytes else (await resp.text())[:200])
                    logger.warning("[PROGRAMME] tts failed: HTTP %s %s",
                                   resp.status, detail)
                    raise SynthError(
                        502,
                        "tts_error",
                        f"节目音色 {voice or '默认'} 合成失败（HTTP {resp.status}）",
                    )
                if max_bytes:
                    buf = bytearray()
                    async for chunk in resp.content.iter_chunked(65536):
                        if len(buf) + len(chunk) > max_bytes:
                            raise SynthError(413, "invalid", "合成音频过长，请缩短提醒。")
                        buf.extend(chunk)
                    audio = bytes(buf)
                else:
                    audio = await resp.read()
                ctype = (resp.headers.get("Content-Type") or "audio/wav")
    except SynthError:
        raise
    except Exception as exc:  # noqa: BLE001 - TTS 不可达时返回可读错误
        logger.warning("[PROGRAMME] tts unreachable: %s", exc)
        raise SynthError(
            502,
            "tts_error",
            f"节目音色 {voice or '默认'} 暂不可用：{exc}",
        ) from exc
    if not audio:
        raise SynthError(502, "tts_error", "TTS 返回空音频")
    return audio, voice, ctype.split(";")[0].strip() or "audio/wav"


async def preview_tts(request: web.Request) -> web.StreamResponse:
    """用当前节目音色合成一段试听音频。

    议程彩排页不再用浏览器自带的中文语音：勾选试听后由这里按节目音色合成，
    保证听到的就是数字人上场时的声音。只读 ``/api/programme``，不建会话、
    不写设置，因此不会影响正在进行的会议。
    串词固定台词若已在 fixed cache（avatar+voice+text 一致）直接返回缓存 WAV，
    命中不触发 TTS；未命中才走合成，错误仍按原结构返回。
    """
    try:
        body = await request.json()
    except Exception:
        return _json({"code": "invalid", "message": "invalid JSON"}, 400)
    if not isinstance(body, dict):
        return _json({"code": "invalid", "message": "expected a JSON object"}, 400)
    text = str(body.get("text") or "").strip()
    if not text:
        return _json({"code": "invalid", "message": "text is required"}, 400)
    if len(text) > TTS_PREVIEW_MAX_CHARS:
        return _json({
            "code": "invalid",
            "message": f"试听文本最多 {TTS_PREVIEW_MAX_CHARS} 字；请分段后再试",
        }, 400)

    hit = None
    try:
        if (body.get("home_audio") == "pcm-v1" and "rehearsal" not in body
                and len(text) <= 64 and getattr(request.app.get("opt"), "tts", "") == "omnitts"):
            # 首页语音聊天要的是 PCM 流协议，不走整段 WAV 固定缓存。
            from server.home_voice_chat import stream_preview
            base, voice, _ = await _tts_profile(request)
            if base:
                checked = await _checked_voice(request, voice)
                streamed = await stream_preview(request, text, checked)
                if streamed is not None:
                    return streamed
        base, avatar, voice = await _preview_source(request, body.get("rehearsal"))
        if base and avatar and voice:
            hit = await asyncio.to_thread(
                _preview_cache_lookup, request, text=text,
                avatar_id=avatar, voice=voice)
        if hit is not None:
            audio, kind = hit
            logger.info("[PROGRAMME] preview fixed-cache hit avatar=%s voice=%s "
                        "kind=%s bytes=%d", avatar, voice, kind, len(audio))
            return web.Response(
                body=audio,
                content_type="audio/wav",
                headers={"Cache-Control": "no-store", "X-Fixed-Cache": "hit"},
            )
        audio, _voice, ctype = await _synth_wav(
            request, text, _TTS_PREVIEW_TIMEOUT,
            rehearsal=body.get("rehearsal"), voice=voice)
    except SynthError as exc:
        return _json({"code": exc.code, "message": exc.message}, exc.status)
    return web.Response(
        body=audio,
        content_type=ctype,
        headers={"Cache-Control": "no-store", "X-Fixed-Cache": "miss"},
    )


async def agenda_video(request: web.Request) -> web.Response:
    """议程彩排的数字人画面：节目音色 TTS + 18830 /render → 带音轨 MP4。

    渲染服务的 MP4 已带 AAC 音轨，页面直接播放就能口型/声音同源。这里不建
    WebRTC 会话、不碰正式舞台；但会议正在主持时会返回 409，让页面退回
    音频彩排，避免把现场播报的渲染分片堵在队列里。
    """
    try:
        body = await request.json()
    except Exception:
        return _json({"code": "invalid", "message": "invalid JSON"}, 400)
    if not isinstance(body, dict):
        return _json({"code": "invalid", "message": "expected a JSON object"}, 400)
    text = str(body.get("text") or "").strip()
    if not text:
        return _json({"code": "invalid", "message": "text is required"}, 400)
    if len(text) > AGENDA_VIDEO_MAX_CHARS:
        return _json({
            "code": "invalid",
            "message": f"彩排画面每段最多 {AGENDA_VIDEO_MAX_CHARS} 字；请分段后再试",
        }, 400)

    if _meeting_is_live():
        return _json({
            "code": "meeting_live",
            "message": "会议正在进行，彩排暂不生成数字人画面（已退回音频彩排）",
        }, 409)

    opt = request.app.get("opt")
    render_url = str(getattr(opt, "render_url", "") or os.getenv("RENDER_URL", "")).rstrip("/")
    if not render_url:
        return _json({"code": "unavailable", "message": "渲染服务未配置（render_url）"}, 503)

    lock = request.app.get(AGENDA_VIDEO_LOCK)
    if lock is None:
        lock = asyncio.Lock()
        request.app[AGENDA_VIDEO_LOCK] = lock
    # 渲染是单卡独占的：允许一个在跑，其余快速返回而不是默默排队数分钟
    # （TTS 120s + render 240s 最长可占锁 ~6min）。已在跑就直接告知忙。
    if lock.locked():
        return _json({
            "code": "busy",
            "message": "另一段彩排画面正在生成，请稍候再试",
        }, 429)
    async with lock:
        try:
            audio, voice, _ctype = await _synth_wav(request, text, _AGENDA_TTS_TIMEOUT, rehearsal=body.get("rehearsal"))
        except SynthError as exc:
            return _json({"code": exc.code, "message": exc.message}, exc.status)

        try:
            client_timeout = aiohttp.ClientTimeout(total=_AGENDA_RENDER_TIMEOUT)
            async with aiohttp.ClientSession(timeout=client_timeout) as session:
                async with session.post(
                        f"{render_url}/render",
                        data=audio,
                        headers={"Content-Type": "application/octet-stream"}) as resp:
                    if resp.status != 200:
                        detail = (await resp.text())[:200]
                        logger.warning("[PROGRAMME] agenda render failed: HTTP %s %s",
                                       resp.status, detail)
                        return _json({
                            "code": "render_error",
                            "message": f"数字人渲染失败（HTTP {resp.status}）",
                        }, 502)
                    mp4 = await resp.read()
        except Exception as exc:  # noqa: BLE001 - 渲染服务不可达
            logger.warning("[PROGRAMME] agenda render unreachable: %s", exc)
            return _json({
                "code": "render_error",
                "message": f"数字人渲染暂不可用：{exc}",
            }, 502)
    if not mp4:
        return _json({"code": "render_error", "message": "渲染服务返回空画面"}, 502)
    logger.info("[PROGRAMME] agenda avatar clip voice=%s text=%d chars",
                voice or "default", len(text))
    return web.Response(
        body=mp4,
        content_type="video/mp4",
        headers={"Cache-Control": "no-store"},
    )


def setup_programme_routes(app: web.Application) -> None:
    from server.copy_assist import setup_copy_assist
    from server.home_voice_chat import setup_home_voice_chat
    from server.voice_design import setup_voice_design
    from server.studio_routes import setup_studio
    def studio_busy():
        from server.show_routes import SHOW_STATE
        state = app.get(SHOW_STATE)
        return _meeting_is_live() or bool(state and state.snapshot()["meeting"].get("running"))

    setup_studio(app, studio_busy, _tts_profile, PROGRAMME_WRITE_LOCK)
    setup_voice_design(app, _authorized, studio_busy)
    setup_copy_assist(app, _authorized)
    setup_home_voice_chat(app, _authorized, _control_token)
    app[AGENDA_VIDEO_LOCK] = asyncio.Lock()
    app.router.add_get("/api/programme", get_programme)
    app.router.add_post("/api/programme", set_programme)
    app.router.add_post("/api/tts/preview", preview_tts)
    app.router.add_post("/api/agenda/video", agenda_video)
