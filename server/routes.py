###############################################################################
#  服务器路由 — 统一异常处理的 API 路由
###############################################################################

import json
import asyncio
import os
import threading
from aiohttp import web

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


def json_error(msg: str, code: int = -1, status: int = 200):
    """返回错误 JSON 响应"""
    return web.Response(
        status=status,
        content_type="application/json",
        text=json.dumps({"code": code, "msg": str(msg)}, ensure_ascii=False),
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
    """文本输入（echo/chat 模式），支持 voice/emotion 参数"""
    try:
        params: dict = await request.json()

        sessionid: str = params.get('sessionid', '')
        avatar_session = get_session(request, sessionid)
        if avatar_session is None:
            return json_error("session not found")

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

        if params['type'] == 'echo':
            avatar_session.put_msg_txt(params['text'], datainfo)
        elif params['type'] == 'chat':
            llm_response = request.app.get("llm_response")
            if llm_response:
                asyncio.get_event_loop().run_in_executor(
                    None, llm_response, params['text'], avatar_session, datainfo
                )

        return json_ok()
    except Exception as e:
        logger.exception('human route exception:')
        return json_error(str(e))


async def interrupt_talk(request):
    """打断当前说话"""
    try:
        params = await request.json()
        sessionid = params.get('sessionid', '')
        avatar_session = get_session(request, sessionid)
        if avatar_session is None:
            return json_error("session not found")
        avatar_session.flush_talk()
        return json_ok()
    except Exception as e:
        logger.exception('interrupt_talk exception:')
        return json_error(str(e))


async def humanaudio(request):
    """上传音频文件"""
    try:
        form = await request.post()
        sessionid = str(form.get('sessionid', ''))
        fileobj = form["file"]
        filebytes = fileobj.file.read()

        datainfo = {}

        avatar_session = get_session(request, sessionid)
        if avatar_session is None:
            return json_error("session not found")
        if hasattr(avatar_session, "capture_audio_context"):
            datainfo.update(avatar_session.capture_audio_context())
        # 解码/重采样耗时与音频时长相关，放到默认线程池执行，避免阻塞事件循环；
        # 同一会话串行、跨会话并行
        loop = asyncio.get_event_loop()
        await loop.run_in_executor(None, _put_audio_file_serialized, avatar_session, filebytes, datainfo)
        return json_ok()
    except Exception as e:
        logger.exception('humanaudio exception:')
        return json_error(str(e))


async def set_audiotype(request):
    """设置自定义状态（动作编排）"""
    try:
        params = await request.json()
        sessionid = params.get('sessionid', '')
        avatar_session = get_session(request, sessionid)
        if avatar_session is None:
            return json_error("session not found")
        avatar_session.set_custom_state(params['audiotype'])
        return json_ok()
    except Exception as e:
        logger.exception('set_audiotype exception:')
        return json_error(str(e))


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
        sessionid = params.get('sessionid', '')
        avatar_session = get_session(request, sessionid)
        if avatar_session is None:
            return json_error("session not found")
        op = params.get('type')
        if op == 'start_record':
            return await _apply_recording(avatar_session.start_recording)
        if op == 'end_record':
            return await _apply_recording(avatar_session.stop_recording)
        return json_error("invalid recording operation")
    except Exception as e:
        logger.exception('record exception:')
        return json_error(str(e))


async def is_speaking(request):
    """查询是否正在说话"""
    params = await request.json()
    sessionid = params.get('sessionid', '')
    avatar_session = get_session(request, sessionid)
    if avatar_session is None:
        return json_error("session not found")
    return json_ok(data=avatar_session.is_speaking())

async def sse_handler(request):
    """SSE 事件流，推送服务器状态更新到客户端"""
    sessionid = request.query.get('sessionid', '')
    avatar_session = session_manager.get_session(sessionid)
    if avatar_session is None:
        return json_error("session not found")

    response = web.StreamResponse(
        status=200,
        reason='OK',
        headers={
            'Content-Type': 'text/event-stream',
            'Cache-Control': 'no-cache',
            'Connection': 'keep-alive',
            'Access-Control-Allow-Origin': '*',
        }
    )
    await response.prepare(request)

    import queue
    msgqueue = queue.Queue()
    avatar_session.add_msgqueue(msgqueue)

    try:
        while True:
            try:
                msg = msgqueue.get_nowait()
                await response.write(f"data: {msg}\n\n".encode('utf-8'))
            except queue.Empty:
                await asyncio.sleep(0.01)
    except (asyncio.CancelledError, ConnectionResetError):
        logger.info('SSE connection closed for session: %s', sessionid)
    finally:
        if msgqueue in avatar_session.msgqueues:
            avatar_session.msgqueues.remove(msgqueue)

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


def _method_info_allowed(request):
    """仅向已获授权的调用方展示方法；不代替业务处理器的权限检查。"""
    try:
        if request.path.startswith("/api/event/"):
            from event_host.routes import _authorized
            return bool(os.getenv("EVENT_CONTROL_TOKEN", "").strip()) and _authorized(request)
        return bool(_admin_token()) and _admin_authorized(request)
    except (ImportError, TypeError):
        return False


def _no_static_entry(directory, url):
    # aiohttp 的 FileResponse 要到 prepare 才决定是否 404。只在明确缺失时
    # 给出方法提示；文件、压缩副本、目录、链接或未知状态交还静态处理器。
    if "%" in url:  # 编码路径仍由 aiohttp 自行解析
        return False
    target = directory / url[1:]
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


def _setup_web(app, path):
    # 只索引根静态目录之前注册的字面量 POST 接口。保留资源引用而非
    # 复制路由表：同一路径可分次注册，CORS 也会稍后补上 OPTIONS。
    by_path = {}
    for route in app.router.routes():
        if route.method != "POST" or not isinstance(route.resource, web.PlainResource):
            continue
        url = route.resource.canonical
        if url.startswith("/api/") or url in {"/offer", "/human", "/humanaudio"}:
            by_path[url] = []
    for resource in app.router.resources():
        if isinstance(resource, web.PlainResource) and resource.canonical in by_path:
            by_path[resource.canonical].append(resource)

    root = app.router.add_static('/', path=path)
    directory = root.get_info()["directory"]

    @web.middleware
    async def static_method_guard(request, handler):
        # 已注册的 GET/HEAD、业务自己的 404、其他静态目录和预检仍走原处理器。
        if request.method in {"GET", "HEAD"} and request.match_info.route.resource is root:
            resources = by_path.get(request.rel_url.raw_path)
            if (resources and _method_info_allowed(request) is True
                    and await asyncio.to_thread(_no_static_entry, directory, resources[0].canonical)):
                allowed = sorted({route.method for resource in resources for route in resource})
                return web.json_response(
                    {"code": "method_not_allowed", "message": "方法不允许", "allowed_methods": allowed},
                    status=405, headers={"Allow": ", ".join(allowed), "Cache-Control": "no-store"},
                )
        return await handler(request)

    # app.py 的控制鉴权中间件在外层，拒绝响应不改写。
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

    # 注册 avatar 生成 / 形象管理路由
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

    # 会议实例生命周期：权威 instance_id（= 节目会话 id）留档与起停
    try:
        from server.meeting_routes import setup_meeting_routes
        setup_meeting_routes(app)
        logger.info("[MEETING] lifecycle routes enabled")
    except Exception as e:
        logger.warning("[MEETING] failed to register meeting routes: %s", e)

    from server.history_routes import setup_history_routes
    setup_history_routes(app)

    _setup_web(app, 'web')
