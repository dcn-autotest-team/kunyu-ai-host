###############################################################################
#  服务器路由 — 统一异常处理的 API 路由
###############################################################################

import asyncio
import json
import os
import secrets
import threading
from pathlib import Path

from aiohttp import web

from server.home_chat_entry import ENTRY_COOKIE, ENTRY_COOKIE_PROOF
from server.static_artifacts import mount_web_root
from server.static_dir_routes import setup_static_dir_routes
from utils.logger import logger
from utils.recording import RecordingError


# ─── 路由工具函数 ──────────────────────────────────────────────────────────

def json_ok(data=None):
    """返回成功 JSON 响应"""
    body = {"code": 0, "msg": "ok"}
    if data is not None:
        body["data"] = data
    return web.Response(
        content_type="application/json",
        text=json.dumps(body),
    )


def json_error(msg: str, code=-1, status: int = 200):
    """返回错误 JSON 响应。

    保留历史字段 `msg` 与整数 `code`（老页面/老客户端按它判断），同时补一份
    `message` 与 `code="invalid"` 的语义字段，逐步向 #223 的统一信封靠拢。
    """
    text = str(msg)
    return web.Response(
        status=status,
        content_type="application/json",
        text=json.dumps({"code": code, "message": text, "msg": text}, ensure_ascii=False),
    )

# ─── 全站 HTTP 安全头 + JSON 写接口 Content-Type 闸门 ─────────────────────
# 对应 issue #225（零安全响应头、控制面可被任意页面 iframe 嵌入）与 #222
# （写接口不校验 Content-Type，text/plain 的 JSON 体被当 JSON 执行）。

_SECURITY_STATIC_HEADERS = (
    ("X-Content-Type-Options", "nosniff"),
    ("X-Frame-Options", "SAMEORIGIN"),
    ("Referrer-Policy", "no-referrer"),
    # 页面里大量 inline script；只上不依赖 script-src 的两条指令，避免把整站打死。
    ("Content-Security-Policy", "frame-ancestors 'self'; object-src 'none'; base-uri 'self'"),
)
# HTML 文档改用 origin-only Referer：同源请求带 origin、跨站只带 origin 不带路径，
# 既是老浏览器/WebView 入口回退（Referer 白名单）成立的前提，也不泄露文档路径。
# API 与静态资源继续 no-referrer。
_DOCUMENT_REFERRER_POLICY = "strict-origin-when-cross-origin"
# 同站来过的证明：只写在 HTML 文档响应上；HttpOnly 防脚本读取，
# SameSite=Lax 保证跨站 iframe/子请求不带，第三方页面也无法为本域设置。
_ENTRY_COOKIE_HEADER = (f"{ENTRY_COOKIE}={ENTRY_COOKIE_PROOF}; Path=/; Max-Age=1800; "
                        "HttpOnly; SameSite=Lax")
_WRITE_METHODS = frozenset({"POST", "PUT", "PATCH"})
_FORM_CONTENT_TYPES = frozenset({"multipart/form-data", "application/x-www-form-urlencoded"})
# 明确读表单/文件的接口：其余写接口一律要求 application/json。
_FORM_PATHS = frozenset({
    "/humanaudio",
    "/api/kb/upload",
    "/api/avatar",            # 建形象：multipart 上传视频或 JSON
    "/api/avatar/task",
    "/api/host/feed",
    "/api/tts/transcribe",
    "/api/show/audio",
    "/api/control/audio",
    "/v1/audio/transcriptions",
    "/v1/audio/voices",       # 8010 上恒 501；保留 multipart 探测语义
    "/api/stage/covers/upload",
})
_FORM_PREFIXES = (
    "/api/show/decks",        # 文稿上传：multipart
    "/api/show/stage-audio",  # 文本走 JSON，WAV 走 multipart
)
# SDP / 裸文本接口：请求体本来就不是 JSON（WebRTC offer/whep），不参与闸门。
_RAW_BODY_PATHS = frozenset({"/offer", "/whep"})


_ERROR_MESSAGES = {
    400: "请求参数不正确",
    401: "缺少或错误的凭据",
    403: "没有权限",
    404: "接口或资源不存在",
    405: "方法不允许",
    409: "当前状态不允许该操作",
    413: "请求体过大",
    415: "请求体类型不受支持",
    429: "请求过于频繁",
    500: "服务器内部错误",
    503: "服务暂不可用",
}


def _error_code(status: int) -> str:
    return {
        400: "invalid", 401: "unauthorized", 403: "forbidden", 404: "not_found",
        405: "method_not_allowed", 409: "conflict", 413: "payload_too_large",
        415: "unsupported_media_type", 429: "rate_limited",
        500: "internal", 503: "unavailable",
    }.get(status, "error")


@web.middleware
async def api_error_envelope_middleware(request, handler):
    """API 路径的错误统一成 JSON 信封；未捕获异常回 500 但不回栈（#223）。

    只作用于 API 面（/api/*、/v1/audio/* 与 LiveTalking 老接口）；静态页面
    与重定向保持 aiohttp 原行为，避免把正常导航也包成 JSON。
    """
    try:
        return await handler(request)
    except web.HTTPException as exc:
        if exc.status < 400 or not _is_api_surface(request.path):
            raise
        if (exc.content_type or "").lower() == "application/json":
            raise
        headers = {"Cache-Control": "no-store"}
        allow = exc.headers.get("Allow")
        if allow:
            headers["Allow"] = allow
        return web.json_response(
            {"code": _error_code(exc.status),
             "message": _ERROR_MESSAGES.get(exc.status, "请求失败")},
            status=exc.status, headers=headers,
        )
    except Exception:
        if not _is_api_surface(request.path):
            raise
        trace_id = secrets.token_hex(8)
        logger.exception("[API] unhandled error trace_id=%s path=%s", trace_id, request.path)
        return web.json_response(
            {"code": "internal", "message": _ERROR_MESSAGES[500], "trace_id": trace_id},
            status=500, headers={"Cache-Control": "no-store"},
        )



def configure_cors(app):
    """只按显式白名单开 CORS；默认无跨源许可（#180）。

    不再使用 ``"*"`` + allow_credentials（规范不允许且等于对任意网页开写权限）。
    需要本地/联调跨源时用 KUNYU_CORS_ORIGINS 精确列出，逗号分隔；
    通配 ``*`` 会被忽略并告警。
    """
    import aiohttp_cors  # noqa: PLC0415

    origins = []
    for item in (os.getenv("KUNYU_CORS_ORIGINS") or "").split(","):
        origin = item.strip().rstrip("/")
        if not origin:
            continue
        if origin == "*":
            logger.warning("[CORS] KUNYU_CORS_ORIGINS 含通配 *，已忽略："
                           "不允许任意来源携带凭据")
            continue
        origins.append(origin)
    if not origins:
        return None
    cors = aiohttp_cors.setup(app, defaults={
        origin: aiohttp_cors.ResourceOptions(
            allow_credentials=True,
            expose_headers="*",
            allow_headers="*",
        )
        for origin in origins
    })
    for route in list(app.router.routes()):
        cors.add(route)
    return cors


def _is_html_document(request: web.Request, response: web.StreamResponse) -> bool:
    """Document response, including FileResponse before its Content-Type is prepared."""
    if (response.content_type or "").lower() == "text/html":
        return True
    return (isinstance(response, web.FileResponse)
            and Path(request.path).suffix.lower() in {".html", ".htm"})


def _apply_security_headers(request: web.Request, response: web.StreamResponse) -> None:
    headers = response.headers
    is_document = _is_html_document(request, response)
    for key, value in _SECURITY_STATIC_HEADERS:
        if is_document and key == "Referrer-Policy":
            continue  # 文档默认值在下面按 is_document 选，避免覆盖处理器显式设置
        headers.setdefault(key, value)
    if is_document:
        # 处理器显式给的 no-referrer（如带 token 的分享页）保持权威。
        headers.setdefault("Referrer-Policy", _DOCUMENT_REFERRER_POLICY)
        if not any(f"{ENTRY_COOKIE}=" in value
                   for value in headers.getall("Set-Cookie", ())):
            headers.add("Set-Cookie", _ENTRY_COOKIE_HEADER)
    raw_hsts = (os.getenv("KUNYU_HSTS_MAX_AGE") or "").strip()
    try:
        hsts = max(0, int(raw_hsts))
    except ValueError:
        hsts = 0
    # 自签证书环境强开 HSTS 会让浏览器无法绕过证书告警；默认关闭，显式开启。
    if hsts and request.secure:
        headers.setdefault("Strict-Transport-Security", f"max-age={hsts}")


@web.middleware
async def security_headers_middleware(request, handler):
    """给正常响应与 aiohttp 抛出的 HTTPException 都补安全头。"""
    try:
        response = await handler(request)
    except web.HTTPException as exc:
        _apply_security_headers(request, exc)
        raise
    _apply_security_headers(request, response)
    return response


def _is_form_path(path: str) -> bool:
    return path in _FORM_PATHS or any(path.startswith(p) for p in _FORM_PREFIXES)


@web.middleware
async def json_content_type_middleware(request, handler):
    """写接口只接受声明为 JSON 的请求体，堵住 CORS 简单请求绕过预检（#222）。"""
    if request.method not in _WRITE_METHODS:
        return await handler(request)
    # 没有请求体时不存在“按 JSON 解析”的攻击面，交给业务层报 400。
    if not request.can_read_body:
        return await handler(request)
    # WebRTC 信令是裸 SDP，不是 JSON；按业务自己的解析走。
    if request.path in _RAW_BODY_PATHS:
        return await handler(request)
    if request.content_type == "application/json":
        return await handler(request)
    if request.content_type in _FORM_CONTENT_TYPES and _is_form_path(request.path):
        return await handler(request)
    return web.json_response(
        {"code": "unsupported_media_type",
         "message": "请求体必须为 application/json；文件上传接口使用 multipart/form-data"},
        status=415, headers={"Cache-Control": "no-store"},
    )


from server.session_manager import session_manager
from server.avatar_routes import setup_avatar_routes

def get_session(request, sessionid: str):
    """从 app 中获取 session 实例"""
    return session_manager.get_session(sessionid)


# 音频上传解码/重采样是 CPU 密集操作，放到默认线程池执行，避免阻塞事件循环
# （WebRTC 信令与所有会话共用该 loop）；同一会话串行、跨会话并行
_humanaudio_lock_guard = threading.Lock()


def _get_humanaudio_lock(avatar_session):
    """同一会话的上传需要串行（分块入队不能交错），不同会话之间可以并行"""
    lock = getattr(avatar_session, '_humanaudio_lock', None)
    if lock is None:
        with _humanaudio_lock_guard:
            lock = getattr(avatar_session, '_humanaudio_lock', None)
            if lock is None:
                lock = threading.Lock()
                avatar_session._humanaudio_lock = lock
    return lock


def _put_audio_file_serialized(avatar_session, filebytes, datainfo):
    with _get_humanaudio_lock(avatar_session):
        avatar_session.put_audio_file(filebytes, datainfo)


# ─── 路由处理函数 ──────────────────────────────────────────────────────────

async def human(request):
    """文本输入（echo/chat 模式），支持 voice/emotion 参数。"""
    try:
        params = await request.json()
    except web.HTTPRequestEntityTooLarge:
        raise
    except Exception:
        return json_error("invalid JSON", status=400)
    if not isinstance(params, dict):
        return json_error("expected a JSON object", status=400)
    sessionid: str = str(params.get('sessionid') or '')
    avatar_session = get_session(request, sessionid)
    if avatar_session is None:
        return json_error("session not found", status=404)
    kind = params.get('type')
    text = params.get('text')
    if kind not in ('echo', 'chat'):
        return json_error("type must be echo or chat", status=400)
    if not isinstance(text, str) or not text.strip():
        return json_error("text is required", status=400)

    if params.get('interrupt'):
        avatar_session.flush_talk()

    datainfo = {}
    if params.get('tts'):  # tts 参数透传（voice, emotion 等）
        datainfo['tts'] = params.get('tts')
    if params.get('kind'):
        # Fixed-line cache hint (opening/closing). Optional: when the
        # caller does not send it, datainfo is exactly the legacy dict.
        datainfo['kind'] = str(params.get('kind'))
    # 会议追踪：把 brain 的 line/turn 上下文透传给 TTS/渲染/WebRTC，
    # 仅用于观测，不改变任何播放语义。
    if params.get('trace_id'):
        datainfo['_trace_id'] = str(params.get('trace_id'))[:160]
    try:
        if params.get('turn_id') is not None:
            datainfo['_turn_id'] = int(params.get('turn_id'))
    except (TypeError, ValueError):
        pass

    if hasattr(avatar_session, '_fixed_cache'):
        try:
            from server.show_routes import SHOW_STATE
            state = request.app.get(SHOW_STATE)
            snap = state.snapshot() if state is not None else {}
            presenter = str(((snap.get("display") or {}).get("presenter") or "")).strip()
            if presenter:
                datainfo['_stage_presenter'] = presenter
        except Exception:
            pass
    try:
        if kind == 'echo':
            avatar_session.put_msg_txt(text, datainfo)
        else:
            llm_response = request.app.get("llm_response")
            if llm_response:
                asyncio.get_event_loop().run_in_executor(
                    None, llm_response, text, avatar_session, datainfo
                )
    except Exception:
        logger.exception('human route exception:')
        return json_error("internal error", status=500)
    return json_ok()


async def interrupt_talk(request):
    """打断当前说话"""
    try:
        params = await request.json()
    except web.HTTPRequestEntityTooLarge:
        raise
    except Exception:
        return json_error("invalid JSON", status=400)
    if not isinstance(params, dict):
        return json_error("expected a JSON object", status=400)
    sessionid = str(params.get('sessionid') or '')
    avatar_session = get_session(request, sessionid)
    if avatar_session is None:
        return json_error("session not found", status=404)
    try:
        avatar_session.flush_talk()
    except Exception:
        logger.exception('interrupt_talk exception:')
        return json_error("internal error", status=500)
    return json_ok()

async def humanaudio(request):
    """上传音频文件"""
    try:
        form = await request.post()
    except web.HTTPRequestEntityTooLarge:
        raise
    except Exception:
        return json_error("invalid multipart form", status=400)
    sessionid = str(form.get('sessionid', ''))
    fileobj = form.get("file")
    if fileobj is None or not hasattr(fileobj, "file"):
        return json_error("file is required", status=400)
    filebytes = fileobj.file.read()

    avatar_session = get_session(request, sessionid)
    if avatar_session is None:
        return json_error("session not found", status=404)
    datainfo = {}
    if hasattr(avatar_session, "capture_audio_context"):
        datainfo.update(avatar_session.capture_audio_context())
    try:
        # 解码/重采样耗时与音频时长相关，放到默认线程池执行，避免阻塞事件循环；
        # 同一会话串行、跨会话并行
        loop = asyncio.get_event_loop()
        await loop.run_in_executor(None, _put_audio_file_serialized, avatar_session, filebytes, datainfo)
    except Exception:
        logger.exception('humanaudio exception:')
        return json_error("internal error", status=500)
    return json_ok()


async def set_audiotype(request):
    """设置自定义状态（动作编排）"""
    try:
        params = await request.json()
    except web.HTTPRequestEntityTooLarge:
        raise
    except Exception:
        return json_error("invalid JSON", status=400)
    if not isinstance(params, dict):
        return json_error("expected a JSON object", status=400)
    sessionid = str(params.get('sessionid') or '')
    avatar_session = get_session(request, sessionid)
    if avatar_session is None:
        return json_error("session not found", status=404)
    if 'audiotype' not in params:
        return json_error("audiotype is required", status=400)
    try:
        avatar_session.set_custom_state(params['audiotype'])
    except Exception:
        logger.exception('set_audiotype exception:')
        return json_error("internal error", status=500)
    return json_ok()


async def _apply_recording(action):
    """执行录制动作；RecordingError 转成 409 + 一句人话，而不是一条异常堆栈。

    失败信息会原样回显到页面（index.html / show-agent 都读 msg），所以保持简短可读。
    """
    try:
        await asyncio.to_thread(action)
    except RecordingError as exc:
        logger.warning("record rejected: %s", exc)
        return json_error(str(exc), status=409)
    return json_ok()


async def record(request):
    """录制控制"""
    try:
        params = await request.json()
    except web.HTTPRequestEntityTooLarge:
        raise
    except Exception:
        return json_error("invalid JSON", status=400)
    if not isinstance(params, dict):
        return json_error("expected a JSON object", status=400)
    sessionid = str(params.get('sessionid') or '')
    avatar_session = get_session(request, sessionid)
    if avatar_session is None:
        return json_error("session not found", status=404)
    op = params.get('type')
    if op == 'start_record':
        return await _apply_recording(avatar_session.start_recording)
    if op == 'end_record':
        return await _apply_recording(avatar_session.stop_recording)
    return json_error("invalid recording operation", status=400)


async def is_speaking(request):
    """查询是否正在说话"""
    try:
        params = await request.json()
    except web.HTTPRequestEntityTooLarge:
        raise
    except Exception:
        return json_error("invalid JSON", status=400)
    if not isinstance(params, dict):
        return json_error("expected a JSON object", status=400)
    sessionid = str(params.get('sessionid') or '')
    avatar_session = get_session(request, sessionid)
    if avatar_session is None:
        return json_error("session not found", status=404)
    return json_ok(data=avatar_session.is_speaking())


def _sse_heartbeat_sec() -> float:
    try:
        return max(0.05, float(os.getenv("KUNYU_SSE_HEARTBEAT_SEC", "20") or 20))
    except ValueError:
        return 20.0


class _SseQueue:
    """把渲染线程的 `send_msg`（`.put(msg)`）桥接到事件循环内的有界队列。

    不能用 `queue.Queue` + 10ms 轮询：那会让每条连接 100Hz 空转，且客户端
    静默断开时永远不写、永远检测不到断连（issue #224）。
    """

    __slots__ = ("_loop", "_queue", "closed")

    def __init__(self, loop, maxsize: int = 256):
        self._loop = loop
        self._queue: asyncio.Queue[str] = asyncio.Queue(maxsize=maxsize)
        self.closed = False

    def put(self, msg) -> None:
        if self.closed:
            return
        try:
            self._loop.call_soon_threadsafe(self._offer, str(msg))
        except RuntimeError:
            self.closed = True

    def _offer(self, msg: str) -> None:
        if self.closed:
            return
        if self._queue.full():
            try:
                self._queue.get_nowait()
            except asyncio.QueueEmpty:
                pass
        try:
            self._queue.put_nowait(msg)
        except asyncio.QueueFull:
            pass

    async def get(self) -> str:
        return await self._queue.get()


async def sse_handler(request):
    """SSE 事件流：心跳保活、有界队列、断连即退出并清理（issue #224）。"""
    sessionid = request.query.get('sessionid', '')
    avatar_session = session_manager.get_session(sessionid)
    if avatar_session is None:
        # EventSource 遇到 200 + application/json 会无限重连；明确 404 让调用方
        # 立刻进入失败分支，而不是假装连上了。
        return json_error("session not found", status=404)

    response = web.StreamResponse(
        status=200,
        reason='OK',
        headers={
            'Content-Type': 'text/event-stream',
            'Cache-Control': 'no-cache',
            'Connection': 'keep-alive',
            'X-Accel-Buffering': 'no',
        }
    )
    msgqueue = _SseQueue(asyncio.get_running_loop())
    avatar_session.add_msgqueue(msgqueue)
    await response.prepare(request)
    heartbeat = _sse_heartbeat_sec()
    closed_reason = "client closed"
    try:
        await response.write(b"retry: 5000\n\n")
        while True:
            try:
                msg = await asyncio.wait_for(msgqueue.get(), timeout=heartbeat)
            except asyncio.TimeoutError:
                if request.transport is None:
                    closed_reason = "transport gone"
                    break
                await response.write(b": ping\n\n")
                continue
            await response.write(f"data: {msg}\n\n".encode('utf-8'))
    except asyncio.CancelledError:
        closed_reason = "cancelled"
        raise
    except (ConnectionError, RuntimeError) as exc:
        closed_reason = type(exc).__name__
    finally:
        msgqueue.closed = True
        try:
            avatar_session.msgqueues.remove(msgqueue)
        except ValueError:
            pass
        logger.info('SSE connection closed for session %s (%s)', sessionid, closed_reason)
    return response



# 管理面接口的令牌模型：与 server/show_routes._authorized 一致——
# 配了 KUNYU_CONTROL_TOKEN（或 EVENT_CONTROL_TOKEN）就要求 X-Control-Token，
# 没配则保持开放（兼容现有 150 内网部署）。admin_config/admin_sessions 原先
# 完全无鉴权并返回全量配置（含 ssl 路径、TTS 服务器、文件路径等），在
# 0.0.0.0 自签 HTTPS 上内网任意主机可读走，属未鉴权配置泄露。
_SECRETISH_KEYS = ("ssl_key", "ssl_cert", "ref_file", "ref_text", "tts_server")


def _admin_token() -> str:
    return (os.getenv("KUNYU_CONTROL_TOKEN") or os.getenv("EVENT_CONTROL_TOKEN") or "").strip()


def _admin_authorized(request: web.Request) -> bool:
    token = _admin_token()
    if not token:
        return True
    provided = request.headers.get("X-Control-Token", "")
    import hmac
    return hmac.compare_digest(str(provided), token)


# 运行时帧率的来源顺序：环境变量（app.py 的 load_dotenv 已注入）> .env 文件 > argparse opt.fps。
# argparse 默认值（config.py --fps default=25）只是 25fps 时代的兜底，不代表运行中的渲染帧率，
# 不能让运维在管理后台把 30fps 误读成 25。
_FPS_ENV_KEYS = ("KUNYU_RENDER_FPS", "REMOTE_RENDER_FPS")
_ENV_FILE_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env"
)


def _coerce_fps(raw):
    """把任意来源的帧率值规范成 int；非法/越界返回 None（交给下一级来源）。"""
    try:
        fps = int(str(raw).strip())
    except (TypeError, ValueError):
        return None
    return fps if 1 <= fps <= 60 else None


def _env_file_fps(path=None):
    """从 .env 读取帧率（未跑 load_dotenv 的进程/单测兜底）；读不到返回 None。"""
    env_path = path or _ENV_FILE_PATH
    try:
        with open(env_path, "r", encoding="utf-8") as fh:
            values = {}
            for line in fh:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, _, val = line.partition("=")
                key = key.strip()
                if key in _FPS_ENV_KEYS and key not in values:
                    values[key] = val.strip().strip('"').strip("'")
    except OSError:
        return None
    for key in _FPS_ENV_KEYS:
        if key in values:
            fps = _coerce_fps(values[key])
            if fps:
                return fps
    return None


def resolve_render_fps(opt=None, env_path=None):
    """解析管理后台应展示的运行帧率：env > .env > opt.fps（都取不到返回 None）。

    与 utils.recording.record_fps / server/webrtc 同源，保证只读快照和实际出帧一致。
    """
    for key in _FPS_ENV_KEYS:
        fps = _coerce_fps(os.getenv(key))
        if fps:
            return fps
    fps = _env_file_fps(env_path)
    if fps:
        return fps
    return getattr(opt, "fps", None)


def _config_snapshot(opt) -> dict:
    """vars(opt) 快照，但 fps 用运行时来源覆盖 argparse 默认值。"""
    cfg = dict(vars(opt))
    runtime_fps = resolve_render_fps(opt)
    if runtime_fps is not None:
        cfg["fps"] = runtime_fps
    return cfg


def _redact_config(cfg: dict) -> dict:
    """减少配置面的敏感信息暴露：对疑似含密钥/凭证的键只保留类型提示。"""
    redacted = {}
    for k, v in cfg.items():
        if any(s in k.lower() for s in _SECRETISH_KEYS):
            redacted[k] = "***" if v else v
        else:
            redacted[k] = v
    return redacted


async def admin_config(request):
    """Admin: 获取全局配置参数（令牌可选，敏感键脱敏）"""
    if not _admin_authorized(request):
        return web.json_response({"code": -1, "msg": "unauthorized"}, status=401)
    try:
        opt = request.app.get("opt")
        if opt:
            return json_ok(data={"config": _redact_config(_config_snapshot(opt))})
        return json_error("Config not found")
    except Exception as e:
        logger.exception('admin_config exception:')
        return json_error(str(e))


async def admin_sessions(request):
    """Admin: 获取活跃的会话及其配置（令牌可选，敏感键脱敏）"""
    if not _admin_authorized(request):
        return web.json_response({"code": -1, "msg": "unauthorized"}, status=401)
    try:
        sessions_info = []
        for sid, avatar_session in session_manager.sessions.items():
            if avatar_session:
                s_opt = getattr(avatar_session, 'opt', None)
                s_data = {
                    "sessionid": sid,
                    "speaking": avatar_session.is_speaking() if hasattr(avatar_session, 'is_speaking') else False,
                    "recording": getattr(avatar_session, 'recording', False),
                }
                if s_opt:
                    s_data.update({
                        "model": getattr(s_opt, "model", ""),
                        "avatar_id": getattr(s_opt, "avatar_id", ""),
                        "REF_FILE": getattr(s_opt, "REF_FILE", ""),
                        "transport": getattr(s_opt, "transport", ""),
                        "batch_size": getattr(s_opt, "batch_size", 0),
                        "customopt": getattr(s_opt, "customopt", []),
                    })
                sessions_info.append(s_data)
        return json_ok(data={"sessions": sessions_info})
    except Exception as e:
        logger.exception('admin_sessions exception:')
        return json_error(str(e))


# ─── 路由注册 ──────────────────────────────────────────────────────────────

async def index(request):
    """默认首页重定向"""
    opt = request.app.get("opt")
    pagename = 'index.html'
    if opt and opt.transport == 'rtmp':
        pagename = 'rtmpapi.html'
    elif opt and opt.transport == 'rtcpush':
        pagename = 'rtcpushapi.html'
    raise web.HTTPFound(f'/{pagename}')


_LEGACY_API_PATHS = frozenset({
    "/offer", "/whep", "/human", "/humanaudio", "/interrupt_talk",
    "/set_audiotype", "/record", "/is_speaking", "/sse",
})


def _is_api_surface(path: str) -> bool:
    """根静态目录会吞掉所有未注册 GET；这些路径必须由下面的守卫兜底。"""
    return (path == "/api" or path.startswith("/api/")
            or path.startswith("/v1/audio/")
            or path in _LEGACY_API_PATHS or path.startswith("/record/"))


def _no_static_entry(directory, url):
    # aiohttp 的 FileResponse 要到 prepare 才决定是否 404。只在明确缺失时
    # 给出方法提示；文件、压缩副本、目录、链接或未知状态交还静态处理器。
    # url 是挂载点之后的相对路径（根目录传入不含前缀的 raw_path）。
    if "%" in url:  # 编码路径仍由 aiohttp 自行解析
        return False
    target = directory / url.lstrip("/")
    try:
        if target.resolve() != target:
            return False
        for suffix in ("", ".br", ".gz"):
            try:
                target.with_name(target.name + suffix).lstat()
            except FileNotFoundError:
                continue
            return False
    except (OSError, RuntimeError, ValueError):
        return False
    return True


# 错误页跟随站点主题：显式选择优先，其次跟随系统；无脚本时保持浅色。
_ERROR_PAGE_HTML = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>__TITLE__</title>
<script>
try{
  var t=localStorage.getItem('kunyu_theme');
  if(t==='dark'||(t!=='light'&&matchMedia('(prefers-color-scheme:dark)').matches))
    document.documentElement.dataset.theme='dark';
}catch(e){}
</script>
<style>
:root{--bg:#F5F5F7;--fg:#3A3A3C;--muted:#6B7280;--card:#FFFFFF;--line:#D4D4D8;--brand:#C8102E;--on-brand:#FFFFFF}
html[data-theme="dark"]{--bg:#101115;--fg:#E8E9EC;--muted:#9AA0AA;--card:#1A1B20;--line:#3A3C42;--brand:#E11D2E;--on-brand:#FFFFFF}
*{box-sizing:border-box}
body{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;padding:24px;font:15px/1.7 system-ui,-apple-system,'Segoe UI',sans-serif;color:var(--fg);background:var(--bg)}
main{width:min(520px,100%);text-align:center;background:var(--card);border:1px solid var(--line);border-radius:16px;padding:32px 24px}
.code{margin:0 0 8px;font-size:40px;font-weight:700;letter-spacing:.02em}
.msg{margin:0 0 8px}
.hint{margin:0 0 22px;color:var(--muted);font-size:13px}
.actions{display:flex;flex-wrap:wrap;gap:10px;justify-content:center}
.btn{display:inline-flex;align-items:center;justify-content:center;min-height:44px;min-width:120px;padding:0 18px;border-radius:10px;border:1px solid var(--line);background:transparent;color:var(--fg);font:inherit;font-weight:600;text-decoration:none;cursor:pointer}
.btn.primary{background:var(--brand);border-color:var(--brand);color:var(--on-brand)}
.btn:focus-visible{outline:2px solid var(--brand);outline-offset:2px}
</style>
</head>
<body>
<main>
<p class="code">__CODE__</p>
<p class="msg">__MESSAGE__</p>
<p class="hint">__HINT__</p>
<div class="actions">
<a class="btn primary" href="/">返回首页</a>
<button class="btn" type="button" onclick="if(history.length>1){history.back()}else{location.assign('/')}">返回上一页</button>
</div>
</main>
</body>
</html>
"""


def _error_page_response(status: int, code: str, message: str,
                         hint: str) -> web.Response:
    """页面类错误统一给可读 HTML：跟随主题、有明确下一步（#563）。"""
    html = (_ERROR_PAGE_HTML
            .replace("__TITLE__", f"{code} · 鲲语")
            .replace("__CODE__", code)
            .replace("__MESSAGE__", message)
            .replace("__HINT__", hint))
    return web.Response(
        status=status,
        text=html,
        content_type="text/html",
        headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
    )


def _page_not_found_response() -> web.Response:
    """页面类未匹配路径的 404：非空 HTML，不让浏览器拿到空体（#508）。"""
    return _error_page_response(
        404, "404",
        "你要访问的页面不存在，可能已被移动或删除。",
        "检查地址是否完整，或从首页重新进入。",
    )


def _setup_web(app, path):
    # 索引根静态目录之前注册的 API 资源。保留资源引用而非复制路由表：
    # 同一路径可分次注册，CORS 也会稍后补上 OPTIONS。
    # aiohttp 允许同一路径在穿插注册后重建资源，所以按 canonical 聚合成列表，
    # 不丢方法：Allow 必须覆盖该路径全部真实方法（#188）。
    by_path = {}
    for resource in app.router.resources():
        if not isinstance(resource, web.PlainResource):
            continue
        if not _is_api_surface(resource.canonical):
            continue
        if not any(route.method not in {"GET", "HEAD", "OPTIONS", "*"}
                   for route in resource):
            continue
        by_path.setdefault(resource.canonical, []).append(resource)

    # 目录入口（/tts、/tts/）：目录里有 index 跳转页就 301 到它，没有 index
    # 的目录维持根静态资源的 403（issue #386）。
    dir_entries = setup_static_dir_routes(app, path)
    if dir_entries:
        logger.info("[STATIC] dir index redirects enabled: %s", ", ".join(dir_entries))

    root = mount_web_root(app, path)
    directory = root.get_info()["directory"]

    @web.middleware
    async def static_method_guard(request, handler):
        # 已注册的 GET/HEAD、业务自己的 404、其他静态目录和预检仍走原处理器。
        on_root = request.match_info.route.resource is root
        raw_path = request.rel_url.raw_path
        if on_root:
            resources = by_path.get(raw_path)
            if resources and request.method in {"GET", "HEAD"}:
                if await asyncio.to_thread(_no_static_entry, directory, raw_path):
                    allowed = sorted({route.method for resource in resources
                                      for route in resource})
                    return web.json_response(
                        {"code": "method_not_allowed", "message": "方法不允许",
                         "allowed_methods": allowed},
                        status=405,
                        headers={"Allow": ", ".join(allowed), "Cache-Control": "no-store"},
                    )
            if (not resources and _is_api_surface(raw_path)
                    and await asyncio.to_thread(_no_static_entry, directory, raw_path)):
                # 未知 API 不再是 application/octet-stream 的空体 404（#223）。
                return web.json_response(
                    {"code": "not_found", "message": "接口不存在"},
                    status=404, headers={"Cache-Control": "no-store"},
                )
            if (not resources and not _is_api_surface(raw_path)
                    and request.method in {"GET", "HEAD"}
                    and await asyncio.to_thread(_no_static_entry, directory, raw_path)):
                # 未匹配的页面/静态文件不再落成空体（#508）：aiohttp 的
                # HTTPNotFound 被渲染成 0 字节 application/octet-stream，浏览器
                # 判成 ERR_INVALID_RESPONSE。这里给非空 HTML；API 面仍是上面的
                # JSON 404，正常命中的静态文件继续交给下面的静态处理器。
                return _page_not_found_response()
        elif isinstance(request.match_info.route.resource, web.StaticResource):
            # 独立静态挂载（/event/、/kunyu/ …）独占该前缀，按它自己的目录
            # 判定：未命中同样给 HTML 404（#508）。FileResponse 到 prepare 才
            # 404，异常出口兜不住，必须先判。
            if (request.method in {"GET", "HEAD"}
                    and not _is_api_surface(raw_path)
                    and await asyncio.to_thread(
                        _no_static_entry,
                        request.match_info.route.resource.get_info()["directory"],
                        request.match_info.get("filename", ""))):
                return _page_not_found_response()
        try:
            response = await handler(request)
        except web.HTTPException as exc:
            # 预判之外还有主动抛出的 404：压缩副本/备份守卫在打开文件前就
            # raise HTTPNotFound，同样会落成 0 字节 application/octet-stream
            # （#508）。这里在异常出口统一兜底：非 API 的 GET/HEAD 一律换成
            # 非空 HTML；API 面（含业务自己抛的 404）保持原形状，405 等方法
            # 错误不参与。
            if (exc.status == 404 and request.method in {"GET", "HEAD"}
                    and not _is_api_surface(raw_path)):
                return _page_not_found_response()
            if (exc.status == 403 and request.method in {"GET", "HEAD"}
                    and not _is_api_surface(raw_path)
                    and request.path.endswith("/")):
                # 目录不提供浏览：给可读 403 与返回入口（#563）。
                return _error_page_response(
                    403, "403",
                    "这个目录不提供浏览。",
                    "请从首页进入需要的页面，或返回上一页。",
                )
            raise
        if on_root and isinstance(response, web.FileResponse):
            # 静态直出补压缩与缓存（#219）：300KB 级 HTML 走 gzip，页面/资源
            # 带 Cache-Control 让 ETag 条件请求真正生效。
            response.enable_compression()
            suffix = Path(request.path).suffix.lower()
            response.headers.setdefault(
                "Cache-Control",
                "no-cache" if suffix in {".html", ".htm"} else "public, max-age=300",
            )
            response.headers.setdefault("Vary", "Accept-Encoding")
        return response

    # app.py 的控制鉴权中间件在外层：未授权请求在进入本守卫前已被 401 拦住。
    app.middlewares.append(static_method_guard)


def setup_routes(app):
    """注册所有路由到 aiohttp app"""
    app.router.add_get("/", index)
    app.router.add_post("/human", human)
    app.router.add_post("/humanaudio", humanaudio)
    app.router.add_post("/set_audiotype", set_audiotype)
    app.router.add_post("/record", record)
    app.router.add_post("/interrupt_talk", interrupt_talk)
    app.router.add_post("/is_speaking", is_speaking)
    app.router.add_get("/api/admin/config", admin_config)
    app.router.add_get("/api/admin/sessions", admin_sessions)
    app.router.add_get('/sse', sse_handler)

    # ── Local ASR endpoint (SenseVoice/FunASR) ── Issue #604 ──
    try:
        from server.asr_server import asr_websocket_handler, is_funasr_available
        if is_funasr_available():
            app.router.add_get("/api/asr", asr_websocket_handler)
            logger.info("[ASR] Local SenseVoice ASR endpoint enabled at /api/asr")
        else:
            logger.info("[ASR] funasr not installed — local ASR endpoint disabled "
                        "(pip install funasr modelscope)")
    except Exception as e:
        logger.warning(f"[ASR] Failed to register ASR endpoint: {e}")

    # 注册 avatar 生成 / 形象管理路由（惰性导入：PIL 只在真正起服务时要）
    from server.avatar_routes import setup_avatar_routes
    setup_avatar_routes(app)

    # 注册 SenseTime TTS/ASR 适配器（/v1/audio/*）
    from server.sensetime_routes import setup_sensetime_routes
    setup_sensetime_routes(app)
    logger.info("[TTS] SenseTime adapter enabled at /v1/audio/*")

    # 注册会议主持控制 API（/api/host/*）
    try:
        from server.host_routes import setup_host_routes
        setup_host_routes(app)
        logger.info("[HOST] meeting host routes enabled at /api/host/*")
    except Exception as e:
        logger.warning("[HOST] failed to register host routes: %s", e)

    # 会议归档包（#340）：一场会的纪要/待办/资料/录屏打包下载
    try:
        from server.archive_routes import setup_archive_routes
        setup_archive_routes(app)
        logger.info("[ARCHIVE] meeting archive package enabled at /api/host/minutes/archive")
    except Exception as e:
        logger.warning("[ARCHIVE] failed to register archive routes: %s", e)

    # 会议声纹与说话人标签（复用 meeting_host/minutes/meetings.db）
    try:
        from server.voiceprint_routes import setup_voiceprint_routes
        setup_voiceprint_routes(app)
        logger.info("[HOST] voiceprint routes enabled at /api/host/voiceprints")
    except Exception as e:
        logger.warning("[HOST] failed to register voiceprint routes: %s", e)

    # 节目设置（形象/音色：下一次打开或重连画面生效）
    try:
        from server.programme_routes import setup_programme_routes
        setup_programme_routes(app)
        logger.info("[PROGRAMME] settings routes enabled at /api/programme")
    except Exception as e:
        logger.warning("[PROGRAMME] failed to register programme routes: %s", e)

    # 注册会议知识库 API（/api/kb/*）
    try:
        from server.kb_routes import setup_kb_routes
        setup_kb_routes(app)
        logger.info("[KB] meeting knowledge base routes enabled at /api/kb/*")
    except Exception as e:
        logger.warning("[KB] failed to register kb routes: %s", e)

    # 会议术语表/热词（#324）：全局 + 会级覆盖，供 ASR 热词与 KB 同义词召回
    try:
        from server.vocab_routes import setup_vocab_routes
        setup_vocab_routes(app)
        logger.info("[VOCAB] glossary routes enabled at /api/vocab")
    except Exception as e:
        logger.warning("[VOCAB] failed to register vocab routes: %s", e)

    # #328 双语字幕：final 字幕 → LLM 增量翻译（术语表锁定译法，失败降级）
    try:
        from server.translate_routes import setup_translate_routes
        setup_translate_routes(app)
        logger.info("[TRANSLATE] caption translation enabled at /api/host/caption/translate")
    except Exception as e:
        logger.warning("[TRANSLATE] failed to register caption translation route: %s", e)

    # #328 后半：会后双语纪要 GET /api/host/minutes?lang=；只追加最内层中间件，
    # 无 lang 的请求原样放行，路由仍由 host_routes 注册。
    try:
        from server.minutes_lang_routes import setup_minutes_lang_routes
        setup_minutes_lang_routes(app)
        logger.info("[MINUTES] bilingual minutes enabled at GET /api/host/minutes?lang=")
    except Exception as e:
        logger.warning("[MINUTES] failed to register bilingual minutes: %s", e)

    # #328：公开分享纪要 GET /api/public/minutes/{token}?lang=；token 校验沿用现有 handler。
    try:
        from server.public_minutes_lang_routes import setup_public_minutes_lang_routes
        setup_public_minutes_lang_routes(app)
        logger.info("[SHARE] public minutes lang enabled at GET /api/public/minutes/{token}?lang=")
    except Exception as e:
        logger.warning("[SHARE] failed to register public minutes lang: %s", e)

    # 会前 Brief 只读接口（#333）：资料简报正文 + 文档清单。
    try:
        from server.kb_brief_routes import setup_kb_brief_routes
        setup_kb_brief_routes(app)
        logger.info("[KB] pre-meeting brief enabled at /api/kb/brief")
    except Exception as e:
        logger.warning("[KB] failed to register brief route: %s", e)

    # 会议记忆管理接口（#332）：列表 / 软删 / 恢复 / 结构化写入。
    try:
        from server.kb_memory_routes import setup_kb_memory_routes
        setup_kb_memory_routes(app)
        logger.info("[KB] meeting memory enabled at /api/kb/memory")
    except Exception as e:
        logger.warning("[KB] failed to register memory routes: %s", e)

    # 拒答问题清单只读接口（#344）：/api/kb/open-questions
    try:
        from server.kb_open_question_routes import setup_kb_open_question_routes
        setup_kb_open_question_routes(app)
        logger.info("[KB] refused-question list enabled at /api/kb/open-questions")
    except Exception as e:
        logger.warning("[KB] failed to register open-question route: %s", e)

    # 注册大会事件包/操作台（附加式；模块缺失或注册失败不影响主流程）
    try:
        from server.monitor_routes import setup_monitor_routes
        setup_monitor_routes(app)
        logger.info("[METRICS] admin monitor enabled at /api/admin/metrics")
    except Exception as e:
        logger.warning("[METRICS] failed to register admin monitor: %s", e)

    try:
        from server.profile_routes import setup_profile_routes
        setup_profile_routes(app)
        logger.info("[PROFILE] admin profile switch enabled at /api/admin/profiles")
    except Exception as e:
        logger.warning("[PROFILE] failed to register profile routes: %s", e)

    try:
        from event_host.routes import setup_event_routes
        setup_event_routes(app)
        # 必须在 add_static('/') 之前挂，否则会被根静态目录吞掉。
        if os.path.isdir("event_host/web"):
            app.router.add_static('/event/', path='event_host/web')
        logger.info("[EVENT] event pack routes enabled at /api/event/*")
    except Exception as e:
        logger.warning("[EVENT] failed to register event routes: %s", e)

    # 大会 Q&A（附加式；模块缺失时不影响主持主流程）
    try:
        from event_host.qa_routes import setup_qa_routes
        setup_qa_routes(app)
        logger.info("[EVENT] Q&A routes enabled at /api/event/qa/*")
    except Exception as e:
        logger.warning("[EVENT] failed to register Q&A routes: %s", e)

    # 大会复盘/备份台词（附加式）
    try:
        from event_host.recap_routes import setup_recap_routes
        setup_recap_routes(app)
        logger.info("[EVENT] recap/backup routes enabled at /api/event/*")
    except Exception as e:
        logger.warning("[EVENT] failed to register recap routes: %s", e)

    # 舞台待机轮播图：观众只读，管理侧上传/排序/恢复默认
    try:
        from server.stage_cover_routes import setup_stage_cover_routes
        setup_stage_cover_routes(app)
        logger.info("[STAGE] standby carousel enabled at /api/stage/covers")
    except Exception as e:
        logger.warning("[STAGE] failed to register standby carousel routes: %s", e)

    # 远程编导台：舞台注册、状态聚合、播控中继与缩略图
    try:
        from server.control_routes import setup_control_routes
        setup_control_routes(app)
        logger.info("[CONTROL] director console enabled at /api/control/*")
    except Exception as e:
        logger.warning("[CONTROL] failed to register control routes: %s", e)

    # Show Control Plane v1：权威 ShowState、租约、审计、Program/Preview
    try:
        from server.show_routes import setup_show_routes
        setup_show_routes(app)
        logger.info("[SHOW] show control enabled at /api/show/*")
    except Exception as e:
        logger.warning("[SHOW] failed to register show routes: %s", e)

    # 固定台词缓存状态/手动预热（#346）：独立模块，不占用 show_routes.py。
    try:
        from server.fixed_cache_routes import setup_fixed_cache_routes
        setup_fixed_cache_routes(app)
        logger.info("[FIXEDCACHE] status/prewarm enabled at /api/show/fixed-cache")
    except Exception as e:
        logger.warning("[FIXEDCACHE] failed to register fixed cache routes: %s", e)

    # 进入彩排/开始听会时预热接下来 N 项固定台词（#615）：独立路由模块，
    # 复用既有 fixed_cache_prebuild，不往 show_routes.py 加路径。
    try:
        from server.prewarm_agenda_routes import setup_prewarm_agenda_routes
        setup_prewarm_agenda_routes(app)
        logger.info("[PREWARM-AGENDA] enabled at /api/show/prewarm-agenda")
    except Exception as e:
        logger.warning("[PREWARM-AGENDA] failed to register routes: %s", e)

    # 音色 A/B 样本刷新持久化（#446）：合成走 8002，写 GET /api/tts/ab 读的 manifest。
    try:
        from server.tts_ab_routes import setup_tts_ab_routes
        setup_tts_ab_routes(app)
        logger.info("[TTS-AB] sample refresh enabled at /api/tts/ab/refresh")
    except Exception as e:
        logger.warning("[TTS-AB] failed to register sample refresh routes: %s", e)

    # 会议实例生命周期：权威 instance_id（= 节目会话 id）留档与起停
    try:
        from server.meeting_routes import setup_meeting_routes
        setup_meeting_routes(app)
        logger.info("[MEETING] lifecycle routes enabled")
    except Exception as e:
        logger.warning("[MEETING] failed to register meeting routes: %s", e)

    # 会议模板与复用（#338）：我的模板只存环节/时长/要点，独立于 meeting_host/
    try:
        from server.template_routes import setup_template_routes
        setup_template_routes(app)
        logger.info("[TEMPLATE] meeting template routes enabled at /api/templates")
    except Exception as e:
        logger.warning("[TEMPLATE] failed to register template routes: %s", e)

    from server.history_routes import setup_history_routes
    setup_history_routes(app)

    _setup_web(app, 'web')
