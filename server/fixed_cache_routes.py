"""固定台词缓存：按 avatar+voice 的状态 + 异步手动预热（#346）。

独立路由模块，不往 ``server/show_routes.py`` 加路径，也不改 8002 引擎：

- ``GET  /api/show/fixed-cache`` 读既有 ClipStore，返回已预热/期望/缺失/任务/失败原因；
- ``POST /api/show/fixed-cache/prewarm`` 触发既有 ``avatars.fixed_cache_prebuild``
  （202，同一组合运行中再次触发幂等返回 ``already_running=true``）。

缓存 key 含音色：换音色后旧 clip 全部 miss，固定台词逐条现场合成（首声慢 1–3 秒）。
这里不开自动预热入口；换音色时由页面提示 + 一键触发。
"""
from __future__ import annotations

import asyncio
import hmac
import os
import threading
import time

from aiohttp import web

from utils.logger import logger

FIXED_CACHE_SERVICE = web.AppKey("fixed_cache_service", object)


def _control_token() -> str:
    return (os.getenv("KUNYU_CONTROL_TOKEN") or os.getenv("EVENT_CONTROL_TOKEN") or "").strip()


def _authorized(request: web.Request) -> bool:
    from server.auth_middleware import token_matches
    return token_matches(request, _control_token())


def _no_store(payload, status: int = 200) -> web.Response:
    return web.json_response(payload, status=status, headers={"Cache-Control": "no-store"})


def _unauthorized() -> web.Response:
    return _no_store({"code": "unauthorized", "message": "invalid control token"}, 401)


class _FixedCacheBadRequest(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message

    def response(self) -> web.Response:
        return _no_store({"code": self.code, "message": self.message}, self.status)


def _fixed_cache_opt(request: web.Request, name: str, default):
    return getattr(request.app.get("opt"), name, default)


def _live_session_opt(request: web.Request):
    """The live programme session's opt (what the player uses for cache keys)."""
    try:
        from host.runner import LIVE_STATES, runner
        brain = getattr(runner, "brain", None)
        if not brain or getattr(brain, "state", None) not in LIVE_STATES:
            return None
        from server.session_manager import session_manager
        session = session_manager.get_session(str(getattr(brain, "sessionid", "") or ""))
        return getattr(session, "opt", None)
    except Exception:
        return None


def _fixed_cache_target(request: web.Request, *, avatar=None, voice=None) -> tuple:
    """Resolve and validate avatar+voice; explicit empty strings are rejected."""
    live_opt = _live_session_opt(request)
    if avatar is None:
        avatar = (getattr(live_opt, "avatar_id", "") if live_opt is not None else "")
        if not avatar:
            avatar = _fixed_cache_opt(request, "avatar_id", "")
    avatar_id = str(avatar or "").strip()
    if not avatar_id:
        raise _FixedCacheBadRequest(
            400, "invalid_avatar", "avatar 不能为空（当前服务也没有默认形象）")
    if len(avatar_id) > 64:
        raise _FixedCacheBadRequest(400, "invalid_avatar", "avatar 名字过长")
    try:
        from server.avatar_paths import avatar_directory
        avatar_directory(".", avatar_id)  # 只校验名字是否安全，不要求目录存在
    except ValueError:
        raise _FixedCacheBadRequest(400, "invalid_avatar", "avatar 非法")
    if voice is None:
        if live_opt is not None:
            voice = str(getattr(live_opt, "REF_FILE", "") or "")
        if not voice:
            from server import programme_state
            voice = (programme_state.programme_voice()
                     or str(_fixed_cache_opt(request, "REF_FILE", "") or ""))
    voice = str(voice or "").strip()
    try:
        from tts.voice_guard import require_voice
        voice = require_voice(voice, source="voice")
    except ValueError as exc:
        raise _FixedCacheBadRequest(400, "invalid_voice", str(exc))
    return avatar_id, voice


def _fixed_cache_presenter(request: web.Request) -> str:
    try:
        from server.show_routes import SHOW_STATE
        state = request.app.get(SHOW_STATE)
        if state is None:
            return ""
        snap = state.snapshot() or {}
        return str(((snap.get("display") or {}).get("presenter") or "")).strip()
    except Exception:
        return ""


def _fixed_cache_audio_only(request: web.Request, avatar_id=None) -> bool:
    from avatars.fixed_cache_player import AUDIO_ONLY_PRESENTERS
    if _fixed_cache_presenter(request) not in AUDIO_ONLY_PRESENTERS:
        return False
    if avatar_id is None:
        return True
    live_opt = _live_session_opt(request)
    if live_opt is not None:
        stage_avatar = str(getattr(live_opt, "avatar_id", "") or "").strip()
    else:
        stage_avatar = str(_fixed_cache_opt(request, "avatar_id", "") or "").strip()
    if not stage_avatar:
        return False
    return str(avatar_id).strip() == stage_avatar


def _fixed_cache_kinds() -> tuple:
    from avatars.fixed_cache_player import cache_kinds
    return cache_kinds()


def _fixed_cache_dir() -> str:
    return os.getenv("HOST_FIXED_CACHE_DIR", "meeting_host/cache")


def _fixed_cache_engine(request: web.Request) -> str:
    # 播放器用 opt.tts 作为缓存 key 的 tts_engine，预热必须与它逐字一致。
    return str(_fixed_cache_opt(request, "tts", "omnitts") or "omnitts")


def _fixed_cache_guard(app_url: str, allow_unknown: bool) -> dict:
    """同 idle_guard，但在进程内读 runner，避免自调用 /api/host/status 时
    被控制令牌挡成 401 而误判「无法确认空闲」。"""
    try:
        from host.runner import runner
        data = runner.status() or {}
    except Exception as exc:  # noqa: BLE001
        if allow_unknown:
            return {"ok": False, "error": str(exc), "allowed": True}
        raise SystemExit(f"refuse: cannot verify idle ({exc})")
    brain = data.get("brain") or {}
    state = brain.get("state") if isinstance(brain, dict) else None
    busy = bool(data.get("running")) or state in ("discussing", "closing")
    if busy:
        raise SystemExit(
            f"refuse: meeting live (running={data.get('running')} state={state})")
    return {"ok": True, "running": data.get("running"), "state": state}


def _fixed_cache_runtime(request: web.Request, voice: str) -> dict:
    """Build the shipped TTS/render clients for one prewarm batch."""
    from avatars import fixed_cache_build as build

    tts_server = str(_fixed_cache_opt(request, "TTS_SERVER", "")
                     or os.getenv("TTS_SERVER", "http://127.0.0.1:8002"))
    language = str(_fixed_cache_opt(request, "omni_tts_language", "Auto") or "Auto")
    task_type = str(_fixed_cache_opt(request, "omni_tts_task_type", "Base") or "Base")
    try:
        initial_frames = int(
            _fixed_cache_opt(request, "omni_tts_initial_codec_chunk_frames", 0) or 0)
    except (TypeError, ValueError):
        initial_frames = 0
    if initial_frames <= 0:
        initial_frames = 8  # 与 fixed_cache_prebuild CLI 默认一致
    render_url = str(_fixed_cache_opt(request, "render_url", "")
                     or os.getenv("RENDER_URL", "http://127.0.0.1:18830"))
    cache_dir = _fixed_cache_dir()

    def synth(text: str):
        return build._audio_from_tts(text, tts_server, voice, language,
                                     task_type, initial_frames, cache_dir)

    def render(audio):
        return build.render_mp4(audio, render_url)

    return {"synth_fn": synth, "render_fn": render, "cache_dir": cache_dir,
            "tts_server": tts_server, "render_url": render_url, "language": language,
            "task_type": task_type, "initial_frames": initial_frames}


def _fixed_cache_estimate_payload(*, kind: str, text: str, avatar_id: str,
                                  voice: str, audio_only: bool, cache_dir: str,
                                  tts_engine: str) -> dict:
    """Synchronous estimate for one line (no TTS/render requests)."""
    from avatars import fixed_cache_build as build
    from avatars.fixed_cache_store import ClipStore
    from tts import line_policy

    store = ClipStore(cache_dir)
    clip = store.lookup_preferred(
        prefer_audio_only=audio_only, kind=kind, text=text,
        avatar_id=avatar_id, voice=voice, tts_engine=tts_engine,
        check_video=False)
    if clip is None and line_policy.use_live_stream(text):
        first_s = line_policy.live_stream_first_sound_seconds()
        return {
            "kind": kind, "chars": line_policy.text_chars(text),
            "tier": line_policy.text_tier(text),
            "strategy": "live_stream", "audio_only": bool(audio_only),
            "cached": False, "building": False,
            "estimated_ready_s": 0.0,
            "estimated_first_sound_s": first_s,
            "streaming_playback": True, "playback": "live_stream",
            "message": "边生成边播，预计约 %d 秒起声" % max(1, round(first_s)),
        }
    stream_render = build._stream_render_enabled()
    split_workers = build._split_workers()
    endpoints = build._render_endpoint_count()
    total_est = line_policy.estimate_generation_seconds(
        text, audio_only=audio_only, stream_render=stream_render,
        split_workers=split_workers, render_endpoints=endpoints)
    strategy = (
        "cache_hit" if clip is not None else
        line_policy.select_build_strategy(
            text, audio_only=audio_only, stream_render=stream_render,
            split_workers=split_workers))
    started = None
    if clip is None:
        started = build.inflight_build_started(
            store, kind=kind, text=text, avatar_id=avatar_id, voice=voice,
            tts_engine=tts_engine, audio_only=audio_only)
    remaining = None
    if started is not None:
        remaining = max(0.5, total_est - max(0.0, time.time() - started))
    ready_s = 0.0 if clip is not None else round(
        remaining if remaining is not None else total_est, 1)
    first_s = line_policy.estimate_first_sound_seconds(
        cached=clip is not None, remaining_s=remaining, play_latency_s=0.25,
        audio_only=audio_only, text=text, stream_render=stream_render,
        split_workers=split_workers, render_endpoints=endpoints)
    if clip is not None:
        message = "已就绪，点击即可播报"
    elif remaining is not None:
        message = "正在后台生成，预计还需约 %d 秒" % max(1, round(remaining))
    else:
        message = "预计生成约 %d 秒" % max(1, round(total_est))
    return {
        "kind": kind, "chars": line_policy.text_chars(text),
        "tier": line_policy.text_tier(text),
        "strategy": strategy,
        "audio_only": bool(audio_only),
        "cached": clip is not None,
        "building": started is not None,
        "estimated_ready_s": ready_s,
        "estimated_first_sound_s": first_s,
        "streaming_playback": False,
        "playback": "whole_clip",
        "message": message,
    }


async def _fixed_cache_estimate(request: web.Request, body: dict) -> web.Response:
    if not _authorized(request):
        return _unauthorized()
    if not isinstance(body, dict):
        return _no_store({"code": "invalid", "message": "expected a JSON object"}, 400)
    text = body.get("text")
    kind = str(body.get("kind") or "advance").strip()
    if not isinstance(text, str) or not text.strip() or len(text) > 4000:
        return _no_store({"code": "invalid", "message": "text 必填且不超过 4000 字"}, 400)
    if kind not in _fixed_cache_kinds():
        return _no_store({"code": "invalid", "message": "kind 不支持"}, 400)
    try:
        avatar_id, voice = _fixed_cache_target(
            request, avatar=body.get("avatar"), voice=body.get("voice"))
    except _FixedCacheBadRequest as exc:
        return exc.response()
    audio_only = _fixed_cache_audio_only(request, avatar_id)
    runtime = _fixed_cache_runtime(request, voice)
    try:
        data = await asyncio.to_thread(
            _fixed_cache_estimate_payload, kind=kind, text=text.strip(),
            avatar_id=avatar_id, voice=voice, audio_only=audio_only,
            cache_dir=runtime.get("cache_dir") or _fixed_cache_dir(),
            tts_engine=_fixed_cache_engine(request))
    except Exception:  # noqa: BLE001
        logger.exception("[FixedCache] estimate failed kind=%s avatar=%s", kind, avatar_id)
        return _no_store({"code": "unavailable", "message": "生成时长估算失败"}, 503)
    return _no_store({"code": 0, "data": data})


async def show_fixed_cache_estimate_post(request: web.Request) -> web.Response:
    """POST /api/show/fixed-cache/estimate — 预计生成秒数/是否已就绪（不合成）。"""
    if not _authorized(request):
        return _unauthorized()
    try:
        body = await request.json()
    except web.HTTPRequestEntityTooLarge:
        raise
    except ValueError:
        return _no_store({"code": "invalid", "message": "invalid JSON"}, 400)
    return await _fixed_cache_estimate(request, body)


def _fixed_cache_service(request: web.Request):
    from avatars import fixed_cache_admin
    service = request.app.get(FIXED_CACHE_SERVICE)
    if service is None:
        service = fixed_cache_admin.service
        request.app[FIXED_CACHE_SERVICE] = service
    return service


async def show_fixed_cache_get(request: web.Request) -> web.Response:
    """GET /api/show/fixed-cache[?avatar=&voice=] — 当前组合的缓存状态。"""
    if not _authorized(request):
        return _unauthorized()
    try:
        avatar_id, voice = _fixed_cache_target(
            request, avatar=request.query.get("avatar"),
            voice=request.query.get("voice"))
    except _FixedCacheBadRequest as exc:
        return exc.response()
    service = _fixed_cache_service(request)
    try:
        data = await asyncio.to_thread(
            service.status, avatar_id=avatar_id, voice=voice,
            kinds=_fixed_cache_kinds(), cache_dir=_fixed_cache_dir(),
            tts_engine=_fixed_cache_engine(request),
            prefer_audio_only=_fixed_cache_audio_only(request, avatar_id))
    except Exception:  # noqa: BLE001 - 只读扫描失败也要给可见错误
        logger.exception("[FixedCache] status failed avatar=%s voice=%s",
                         avatar_id, voice)
        return _no_store({"code": "unavailable",
                          "message": "固定台词缓存状态读取失败"}, 503)
    return _no_store({"code": 0, "data": data})


async def show_fixed_cache_line_post(request: web.Request) -> web.Response:
    """POST /api/show/fixed-cache/line — 为自定义台词生成固定缓存片段（会中也可用，供播前准备）。"""
    if not _authorized(request):
        return _unauthorized()
    try:
        body = await request.json()
    except web.HTTPRequestEntityTooLarge:
        raise
    except ValueError:
        return _no_store({"code": "invalid", "message": "invalid JSON"}, 400)
    if not isinstance(body, dict):
        return _no_store({"code": "invalid", "message": "expected a JSON object"}, 400)
    text = body.get("text")
    kind = str(body.get("kind") or "advance").strip()
    if not isinstance(text, str) or not text.strip() or len(text) > 4000:
        return _no_store({"code": "invalid", "message": "text 必填且不超过 4000 字"}, 400)
    kinds = _fixed_cache_kinds()
    if kind not in kinds:
        return _no_store({"code": "invalid", "message": "kind 不支持"}, 400)
    try:
        avatar_id, voice = _fixed_cache_target(
            request, avatar=body.get("avatar"), voice=body.get("voice"))
    except _FixedCacheBadRequest as exc:
        return exc.response()
    runtime = _fixed_cache_runtime(request, voice)
    from avatars import fixed_cache_build as build
    from avatars.fixed_cache_store import ClipStore
    store = ClipStore(runtime.get("cache_dir") or _fixed_cache_dir())
    audio_only = _fixed_cache_audio_only(request, avatar_id)
    from tts import activity, line_policy
    if line_policy.use_live_stream(text) or activity.live_tts_active():
        engine = _fixed_cache_engine(request)
        existing = await asyncio.to_thread(
            store.lookup_preferred, prefer_audio_only=audio_only, kind=kind,
            text=text.strip(), avatar_id=avatar_id, voice=voice,
            tts_engine=engine, check_video=False)
        if existing is not None:
            return _no_store({"code": 0, "data": {
                "status": "hit", "dir": str(existing.dir),
                "key": existing.meta.key,
                "audio_only": bool(existing.meta.audio_only),
                "strategy": "cache_hit",
                "tier": line_policy.text_tier(text),
                "chars": line_policy.text_chars(text),
                "cached": True, "building": False,
                "streaming_playback": False, "playback": "whole_clip",
                "estimated_ready_s": 0.0,
                "estimated_first_sound_s": 0.3,
                "message": "已就绪，点击即可播报",
            }})
        first_s = line_policy.live_stream_first_sound_seconds()
        return _no_store({"code": 0, "data": {
            "status": "stream_live", "strategy": "live_stream",
            "tier": line_policy.text_tier(text),
            "chars": line_policy.text_chars(text),
            "audio_only": bool(audio_only), "cached": False, "building": False,
            "streaming_playback": True, "playback": "live_stream",
            "estimated_ready_s": 0.0,
            "estimated_first_sound_s": first_s,
            "message": "边生成边播，预计约 %d 秒起声" % max(1, round(first_s)),
        }})
    cancel_event = threading.Event()
    task = asyncio.create_task(asyncio.to_thread(
        build.build_async, store, text.strip(), kind, avatar_id, voice,
        _fixed_cache_engine(request),
        tts_server=runtime.get("tts_server") or str(
            _fixed_cache_opt(request, "TTS_SERVER", "")
            or os.getenv("TTS_SERVER", "http://127.0.0.1:8002")),
        render_url=runtime.get("render_url") or str(
            _fixed_cache_opt(request, "render_url", "")
            or os.getenv("RENDER_URL", "http://127.0.0.1:18830")),
        language=runtime.get("language") or "Auto",
        task_type=runtime.get("task_type") or "Base",
        initial_frames=int(runtime.get("initial_frames") or 8),
        allow_live=True, audio_only=audio_only, interactive=True,
        cancel_event=cancel_event))
    try:
        while not task.done():
            transport = request.transport
            if transport is not None and transport.is_closing():
                cancel_event.set()
                break
            await asyncio.wait({task}, timeout=0.25)
        result = await task
    except asyncio.CancelledError:
        cancel_event.set()
        task.cancel()
        raise
    if isinstance(result, dict):
        result.setdefault("streaming_playback", False)
        result.setdefault("playback", "whole_clip")
        if "tier" not in result:
            from tts import line_policy
            result["tier"] = line_policy.text_tier(text)
            result["chars"] = line_policy.text_chars(text)
        if "estimated_ready_s" not in result:
            result["estimated_ready_s"] = 0.0 if result.get("status") == "hit" else None
    return _no_store({"code": 0, "data": result})


async def show_fixed_cache_prewarm_post(request: web.Request) -> web.Response:
    """POST /api/show/fixed-cache/prewarm — 异步预热，202 + 任务快照。"""
    if not _authorized(request):
        return _unauthorized()
    try:
        body = await request.json()
    except web.HTTPRequestEntityTooLarge:
        raise
    except ValueError:
        return _no_store({"code": "invalid", "message": "invalid JSON"}, 400)
    if not isinstance(body, dict):
        return _no_store({"code": "invalid", "message": "expected a JSON object"}, 400)
    force = body.get("force", False)
    if not isinstance(force, bool):
        return _no_store({"code": "invalid", "message": "force must be a boolean"}, 400)
    try:
        avatar_id, voice = _fixed_cache_target(
            request, avatar=body.get("avatar"), voice=body.get("voice"))
    except _FixedCacheBadRequest as exc:
        return exc.response()
    kinds = _fixed_cache_kinds()
    from avatars.fixed_cache_prebuild import load_sources
    items = await asyncio.to_thread(load_sources, source="cache",
                                    avatar_id=avatar_id, kinds=kinds,
                                    source_dir=_fixed_cache_dir())
    if not items:
        return _no_store({
            "code": "no_source",
            "message": "缓存里没有该形象的固定台词文本可复制；先保留一个已缓存音色，"
                       "或用 deploy/agent/deploy.sh prebuild-cache --from seed 建一次。",
            "data": {"avatar": avatar_id, "voice": voice, "kinds": list(kinds)},
        }, 409)
    runtime = _fixed_cache_runtime(request, voice)
    service = _fixed_cache_service(request)
    started = service.start(
        avatar_id=avatar_id, voice=voice, items=items, kinds=kinds,
        cache_dir=runtime["cache_dir"], tts_engine=_fixed_cache_engine(request),
        synth_fn=runtime["synth_fn"], render_fn=runtime["render_fn"],
        guard_fn=_fixed_cache_guard, force=force,
        audio_only=_fixed_cache_audio_only(request, avatar_id),
        app_url=os.getenv("HOST_SERVER_URL", "https://127.0.0.1:8010"))
    return _no_store({"code": 0, "data": started}, 202)


def setup_fixed_cache_routes(app: web.Application) -> None:
    from avatars import fixed_cache_admin
    # 进程内任务表随 app 生命周期；磁盘上只有既有 ClipStore，无新状态文件。
    app[FIXED_CACHE_SERVICE] = fixed_cache_admin.PrewarmService()
    app.router.add_get("/api/show/fixed-cache", show_fixed_cache_get)
    app.router.add_post("/api/show/fixed-cache/prewarm", show_fixed_cache_prewarm_post)
    app.router.add_post("/api/show/fixed-cache/line", show_fixed_cache_line_post)
    app.router.add_post("/api/show/fixed-cache/estimate",
                        show_fixed_cache_estimate_post)
