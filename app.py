###############################################################################
#  Copyright (C) 2024 LiveTalking@lipku https://github.com/lipku/LiveTalking
#  email: lipku@foxmail.com
# 
#  Licensed under the Apache License, Version 2.0 (the "License");
#  you may not use this file except in compliance with the License.
#  You may obtain a copy of the License at
#  
#       http://www.apache.org/licenses/LICENSE-2.0
# 
#  Unless required by applicable law or agreed to in writing, software
#  distributed under the License is distributed on an "AS IS" BASIS,
#  WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
#  See the License for the specific language governing permissions and
#  limitations under the License.
###############################################################################

import json
import os
import time
from datetime import datetime

# .env 必须在任何本地模块导入前加载：utils/sensetime.py、llm.py、tts/kuntai.py
# 都在模块导入时读取环境变量，晚加载会让密钥/URL 回退成默认值。
from dotenv import load_dotenv
load_dotenv()

from threading import Thread,Event
import torch.multiprocessing as mp

from aiohttp import web
from avatars.base_avatar import BaseAvatar
from llm import llm_response
import registry
from server.parse_errors import ParseErrorApplication
from server.routes import (api_error_envelope_middleware, configure_cors,
                           json_content_type_middleware,
                           security_headers_middleware, setup_routes)
from server.app_logging import configure_logging
from server.client_abort import install_client_abort_loop_handler
from server.avatar_paths import avatar_directory
from server.rtc_manager import RTCManager
from server.session_manager import session_manager
from server.programme_state import programme_voice

import asyncio
from utils.logger import logger
from utils.recording import find_recording
from utils.storage import data_root
import copy
opt = None
model = None
global_avatars = {} # avatar_id: payload
TTS_WARM_CANCEL = Event()  # set when a real page connects; aborts in-flight warm
        

#####webrtc###############################
# rtc_manager replaces the old pcs set and duplicate offer handlers.
rtc_manager = None

def build_avatar_session(sessionid:str, params:dict)->BaseAvatar:
    opt_this = copy.deepcopy(opt)
    opt_this.sessionid = sessionid

    avatar_id = params.get('avatar',opt.avatar_id) 
    # 远程渲染服务一次只加载一个形象；显式选了别的 avatar 时回到当前默认，
    # 避免待机帧和发言帧来自两个不同的人。
    if (opt.model == 'remote_m150' and avatar_id and opt.avatar_id
            and avatar_id != opt.avatar_id):
        logger.warning("[RemoteM150] avatar %s is not renderable by pinned service; using %s",
                       avatar_id, opt.avatar_id)
        avatar_id = opt.avatar_id
    if avatar_id:
        avatar_directory(data_root() / "avatars", avatar_id)
    opt_this.avatar_id = avatar_id
    ref_audio = params.get('refaudio','') #音色
    # 记录建会话时的节目音色设置（不是最终会话音色）：RTC 层据此判断
    # “节目设置是否变了”，只在这种情况下重建会话，避免和显式 refaudio
    # 的测试/外部会话来回抢着重建。
    programme_at_build = programme_voice()
    opt_this.programme_voice = programme_at_build or getattr(opt, "REF_FILE", "")
    if not ref_audio:
        # 舞台页不再自己保存音色：编导台「节目设置」写入的下一场音色在这里生效。
        ref_audio = programme_at_build
    ref_text = params.get('reftext','')
    if (avatar_id and avatar_id != opt.avatar_id):
        # Avoid reloading if already cached globally
        if avatar_id not in global_avatars:
            global_avatars[avatar_id] = load_avatar(avatar_id)
        avatar_this = global_avatars[avatar_id]
    else:
        # Default avatar loaded at startup
        avatar_this = global_avatars.get(opt.avatar_id)
    if ref_audio: #请求参数配置了参考音频
        opt_this.REF_FILE = ref_audio
        opt_this.REF_TEXT = ref_text
    custom_config=params.get('custom_config','') #动作编排配置
    if custom_config:
        opt_this.customopt = json.loads(custom_config)

    avatar_session = registry.create("avatar", opt.model, opt=opt_this, model=model, avatar=avatar_this)
    return avatar_session

async def offer(request):
    # A real page is connecting: never let a keep-warm request sit ahead of
    # the user's first TTS line in the shared TTS queue.
    TTS_WARM_CANCEL.set()
    return await rtc_manager.handle_offer(request)

async def whep(request):
    return await rtc_manager.handle_whep(request)

async def on_shutdown(app):
    await rtc_manager.shutdown()

async def download_record(request):
    sessionid = request.match_info.get('sessionid')
    if not sessionid:
        return web.Response(status=400, text="sessionid is required")
    
    record_file = await asyncio.to_thread(find_recording, sessionid)
    if record_file is not None:
        return web.FileResponse(record_file)
    else:
        return web.Response(status=404, text="Record not found")


async def _prewarm_session():
    """启动后预建一个会话，把首次连接要付的成本前移到启动阶段。

    - 只构建会话对象（TTS 初始化、ASR 预热、会话结构），不接 PeerConnection、
      不启渲染线程，避免和真实会话抢 GPU
    - 建完即释放，会话槽位不占
    - WC_PREWARM=0 可关闭（排查启动问题时用）
    """
    if os.environ.get('WC_PREWARM', '1') == '0':
        logger.info('[PREWARM] 已由 WC_PREWARM=0 关闭')
        return
    await asyncio.sleep(1.0)          # 先让监听就位，不和端口拉起抢时序
    sid = 'prewarm'
    t0 = time.monotonic()
    try:
        avatar_session = await asyncio.get_event_loop().run_in_executor(
            None, build_avatar_session, sid, {}
        )
    except Exception:
        logger.exception('[PREWARM] 预热失败；首次连接会照旧付这笔成本')
        return
    logger.info('[PREWARM] 会话预热完成 %.2fs', time.monotonic() - t0)
    # 再跑一遍完整的首帧推理（unet → vae 解码），把新实例第一次连接时
    # 那段「GPU 首次执行」的开销也提前吃掉。放线程池里跑，别卡住事件循环。
    def _warm_infer():
        import numpy as _np
        fake_feat = [_np.ones((50, 384), dtype=_np.uint8)] * opt.batch_size
        return avatar_session.inference_batch(0, fake_feat)

    try:
        t1 = time.monotonic()
        await asyncio.get_event_loop().run_in_executor(None, _warm_infer)
        logger.info('[PREWARM] 首帧推理预热完成 %.2fs', time.monotonic() - t1)
    except Exception:
        logger.exception('[PREWARM] 首帧推理预热失败（不影响服务）')
    session_manager.add_session(sid, avatar_session)
    await asyncio.sleep(0.5)
    session_manager.remove_session(sid)


async def _prewarm_local_audio():
    """Warm the one-time 24k→16k resampler without sending a TTS request."""
    try:
        await asyncio.sleep(0.3)

        def _warm():
            import resampy
            import numpy as np
            start = time.perf_counter()
            resampy.resample(np.zeros(30720, dtype=np.float32), 24000, 16000)
            logger.info("[WARMUP] local resampler done in %.2fs", time.perf_counter() - start)

        await asyncio.get_running_loop().run_in_executor(None, _warm)
    except Exception:
        logger.exception("[WARMUP] local resampler warm failed (non-fatal)")


async def _prewarm_tts():
    """Keep the TTS decoder warm while no real page is connected.

    The first long live line pays a decoder/graph warmup cost (first chunk
    ~2s vs ~1.3s warm). A short throw-away synthesis every few seconds while
    the service is idle removes that cost from the user's opening line.
    The loop pauses as soon as a real WebRTC page session exists, so it cannot
    race a meeting's first TTS request. Disable with KUNYU_TTS_WARMUP=0.
    """
    if os.environ.get("KUNYU_TTS_WARMUP", "1") == "0":
        logger.info("[WARMUP] TTS 已由 KUNYU_TTS_WARMUP=0 关闭")
        return
    interval = max(4.0, float(os.environ.get("KUNYU_TTS_KEEPWARM_SEC", "8") or 8))
    await asyncio.sleep(0.3)

    def _has_real_session() -> bool:
        try:
            from server.session_manager import session_manager
            return any(sid != "prewarm" for sid in list(session_manager.sessions))
        except Exception:
            return False

    def _warm():
        import requests
        text = os.environ.get(
            "KUNYU_TTS_WARMUP_TEXT",
            "今天我们讨论项目交付、风险控制和下一步排期。",
        )
        body = {
            "input": text,
            "voice": getattr(opt, "REF_FILE", "") or "",
            "response_format": "wav",
            "speed": 1.0,
            "language": getattr(opt, "omni_tts_language", "Chinese"),
            "task_type": getattr(opt, "omni_tts_task_type", "Base"),
            "stream": True,
            "stream_format": "audio",
            "initial_codec_chunk_frames": getattr(
                opt, "omni_tts_initial_codec_chunk_frames", 0),
        }
        t0 = time.perf_counter()
        first = None
        total = 0
        url = getattr(opt, "TTS_SERVER").rstrip("/") + "/v1/audio/speech"
        with requests.post(url, json=body, stream=True, timeout=(3, 30)) as res:
            if res.status_code != 200:
                return
            for chunk in res.iter_content(chunk_size=None):
                if TTS_WARM_CANCEL.is_set():
                    res.close()
                    return
                if not chunk:
                    continue
                if first is None:
                    first = time.perf_counter() - t0
                total += len(chunk)
        logger.info("[WARMUP] TTS done first=%.2fs audio=%.2fs wall=%.2fs",
                    first or 0.0, max(0, total - 44) / 48000.0,
                    time.perf_counter() - t0)

    loop = asyncio.get_running_loop()
    while True:
        if _has_real_session():
            TTS_WARM_CANCEL.set()
            await asyncio.sleep(2.0)
            continue
        TTS_WARM_CANCEL.clear()
        try:
            await loop.run_in_executor(None, _warm)
        except Exception:
            logger.exception("[WARMUP] TTS 预热失败（不影响服务）")
        await asyncio.sleep(interval)


def main():
    global rtc_manager, opt, model,load_avatar
    # 启动即统一日志（时间戳/轮转/stderr 级别），之后的报错都能定位时间（#252）。
    configure_logging()
    # 本进程启动时刻：只收口比它更早的 live 会议，避免误伤其他实例。
    startup_cutoff = datetime.now().isoformat(timespec="seconds")
    # 解析命令行参数
    from config import parse_args
    opt = parse_args()

    # host brain/runner 通过回环 API（/is_speaking、/human…）驱动本服务。
    # 启用 HTTPS 时明文 HTTP 会被 TLS 端口直接断开，必须按实际协议构造基地址，
    # 否则 /api/host/start 会误报 "sessionid not found; connect the web page first"。
    # 必须在导入 host.* 之前设置（host.brain 在导入时读取该变量）。
    tls_enabled = bool(getattr(opt, "ssl_cert", "") and getattr(opt, "ssl_key", ""))
    want_scheme = "https" if tls_enabled else "http"
    env_host_url = (os.environ.get("HOST_SERVER_URL") or "").strip()
    if not env_host_url:
        os.environ["HOST_SERVER_URL"] = f"{want_scheme}://127.0.0.1:{opt.listenport}"
    elif tls_enabled and env_host_url.startswith("http://"):
        # 环境里残留的 http 回环地址与当前 HTTPS 端口冲突：brain 发明文到 TLS
        # 端口会被直接断开，表现为会议主持链路整体不可用。以实际 TLS 为准覆盖。
        fixed = "https://" + env_host_url[len("http://"):]
        logger.warning(
            "[HOST] HOST_SERVER_URL=%s 与 HTTPS 端口不一致，改用 %s",
            env_host_url, fixed)
        os.environ["HOST_SERVER_URL"] = fixed
    logger.info("[HOST] HOST_SERVER_URL=%s (tls=%s)",
                os.environ.get("HOST_SERVER_URL"), tls_enabled)

    # 让 /api/host/status 如实上报主 TTS 插件（kuntai 内部降级链仍由它自己报）
    try:
        from host.runner import runner as host_runner
        host_runner.set_tts_plugin(opt.tts)
    except Exception:
        pass

    # 初始化管理数据库（形象管理）
    from server import admin_db
    admin_db.init_db(str(data_root(getattr(opt, "data_path", "./data")) / "admin.db"))

    # 上一次进程遗留的 live 会议在 SQLite 里会永远显示“进行中”；
    # 启动时收口为 closed + meta.ended_reason=process_restart。
    try:
        from host.minutes.store import reconcile_interrupted_meetings
        stopped = reconcile_interrupted_meetings(cutoff=startup_cutoff)
        if stopped:
            logger.warning("[HOST] marked %d interrupted meeting(s) closed", stopped)
    except Exception:
        logger.warning("[HOST] meeting reconcile failed:", exc_info=True)

    # 预热 LLM 客户端，避免第一轮 chat 多付 0.9s 初始化
    try:
        from llm import warm_up_llm
        warm_up_llm(opt)
    except Exception:
        pass

    # ─── 加载 avatar 插件（触发 @register 注册）──────────────────────
    _avatar_modules = {
        'musetalk':   'avatars.musetalk_avatar',
        'wav2lip':    'avatars.wav2lip_avatar',
        'ultralight': 'avatars.ultralight_avatar',
        'remote_m150': 'avatars.remote_m150_avatar',
    }
    import importlib
    avatar_mod = importlib.import_module(_avatar_modules[opt.model])
    load_model = avatar_mod.load_model
    load_avatar = avatar_mod.load_avatar
    warm_up = avatar_mod.warm_up
    logger.info(opt)

    if opt.model == 'remote_m150':
        # 远程渲染：模型在 150 上，本机不加载任何权重。
        if not getattr(opt, 'render_url', ''):
            logger.error("[RemoteM150] render_url 未配置（config.yaml render_url），退出")
            raise SystemExit(1)
        model = None
        global_avatars[opt.avatar_id] = None
        warm_up(opt.batch_size, model)
    elif opt.model == 'musetalk':
        model = load_model()
        global_avatars[opt.avatar_id] = load_avatar(opt.avatar_id) 
        warm_up(opt.batch_size,model)      
    elif opt.model == 'wav2lip':
        model = load_model("./models/wav2lip.pth")
        global_avatars[opt.avatar_id] = load_avatar(opt.avatar_id)
        warm_up(opt.batch_size,model,256)
    elif opt.model == 'ultralight':
        model = load_model(opt)
        global_avatars[opt.avatar_id] = load_avatar(opt.avatar_id)
        warm_up(opt.batch_size,global_avatars[opt.avatar_id],160)

    # init rtc manager
    session_manager.set_max_session(opt.max_session)
    session_manager.init_builder(build_avatar_session)
    rtc_manager = RTCManager(opt)
    # share avatar_sessions (RTCManager handles it but routes.py expects it)

    # 虚拟摄像头或 RTMP 模式：启动后台渲染线程
    if opt.transport == 'virtualcam' or opt.transport == 'rtmp':
        thread_quit = Event()
        params = {}
        # session 0 for virtualcam
        session_manager.add_session('0', build_avatar_session('0', params))
        rendthrd = Thread(target=session_manager.get_session('0').render, args=(thread_quit,))
        rendthrd.start()
        if opt.transport == 'virtualcam':
            logger.info("[VirtualCam] Virtual camera output enabled - digital human will be rendered to virtual camera")

    #############################################################################
    # 解析层畸形请求（#524）：400 JSON + 单行 WARNING，需自定义 aiohttp Server。
    appasync = ParseErrorApplication(client_max_size=1024**2*100)
    from server.auth_middleware import control_auth_middleware, warn_auth_posture
    warn_auth_posture()
    # 控制面中间件顺序（外→内）：安全响应头（#225）→ 错误信封（#223）→
    # 鉴权（#177/#181/#232）→ JSON Content-Type 闸门（#222）。静态方法守卫
    # 由 setup_routes 追加到最内层（#188）。
    appasync.middlewares.append(security_headers_middleware)
    appasync.middlewares.append(api_error_envelope_middleware)
    appasync.middlewares.append(control_auth_middleware)
    appasync.middlewares.append(json_content_type_middleware)
    appasync["llm_response"] = llm_response
    appasync["opt"] = opt
    appasync["rtc_manager"] = rtc_manager

    appasync.on_shutdown.append(on_shutdown)
    appasync.router.add_post("/offer", offer)
    appasync.router.add_post("/api/rtc/stage-resume", rtc_manager.handle_stage_resume)
    appasync.router.add_post("/api/rtc/viewer-leave", rtc_manager.handle_viewer_leave)
    appasync.router.add_get("/record/{sessionid}", download_record)

    # 注册 server/routes.py 中的通用 API 路由
    setup_routes(appasync)

    # CORS 收敛为同源 + 显式白名单（issue #180）：默认空清单 = 不产生任何
    # 跨源许可；需要本地/联调跨源时用 KUNYU_CORS_ORIGINS 精确列出。
    configure_cors(appasync)

    # /whep 注册在 CORS 之后：自行管理 OPTIONS，避免与 aiohttp_cors 冲突
    whep_resource = appasync.router.add_resource('/whep')
    whep_resource.add_route('POST', whep)
    whep_resource.add_route('OPTIONS', lambda _: web.Response(status=200))

    logger.info('start http server; http://<serverip>:'+str(opt.listenport))
    # logger.info('如果使用webrtc，推荐访问webrtc集成前端: http://<serverip>:'+str(opt.listenport)+'/dashboard.html')
    async def run_server():
        runner = web.AppRunner(appasync)
        # #242：断开类 context 在 loop handler 里记一行 WARNING，其余交给默认处理。
        install_client_abort_loop_handler(asyncio.get_running_loop())
        await runner.setup()
        try:
            ssl_ctx = None
            cert, key = getattr(opt, 'ssl_cert', ''), getattr(opt, 'ssl_key', '')
            if cert and key:
                import ssl as _ssl
                ssl_ctx = _ssl.SSLContext(_ssl.PROTOCOL_TLS_SERVER)
                ssl_ctx.load_cert_chain(cert, key)
                logger.info('[TLS] HTTPS enabled (cert=%s)', cert)
            site = web.TCPSite(runner, '0.0.0.0', opt.listenport, ssl_context=ssl_ctx)
            await site.start()
            # 启动即预热一次会话：用户第一次点「开始连接」不用再等建模
            asyncio.create_task(_prewarm_session())
            # TTS 解码器预热放到后台，避免第一句开场多付一次冷启动
            asyncio.create_task(_prewarm_tts())
            # 首次重采样是纯本地开销；即使 TTS keep-warm 关闭也应提前做掉
            asyncio.create_task(_prewarm_local_audio())
            if opt.transport == 'rtcpush':
                for k in range(opt.max_session):
                    push_url = opt.push_url + (str(k) if k else "")
                    await rtc_manager.handle_rtcpush(push_url, str(k))
            await asyncio.Event().wait()
        finally:
            await runner.cleanup()

    try:
        asyncio.run(run_server())
    finally:
        if opt.transport in ('virtualcam', 'rtmp'):
            thread_quit.set()
            rendthrd.join(timeout=5)
            session_manager.get_session('0').close_recording()


if __name__ == '__main__':
    mp.set_start_method('spawn')
    main()
    
    
    
