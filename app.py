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

# .env 必须在任何本地模块导入前加载：utils/sensetime.py、llm.py、tts/kuntai.py
# 都在模块导入时读取环境变量，晚加载会让密钥/URL 回退成默认值。
from dotenv import load_dotenv
load_dotenv()

from threading import Thread,Event
import torch.multiprocessing as mp

from aiohttp import web
import aiohttp_cors
from avatars.base_avatar import BaseAvatar
from llm import llm_response
import registry
from server.routes import setup_routes
from server import security
from server.avatar_paths import avatar_directory
from server.rtc_manager import RTCManager
from server.session_manager import session_manager

import asyncio
from utils.logger import logger
import copy
opt = None
model = None
global_avatars = {} # avatar_id: payload
        

#####webrtc###############################
# rtc_manager replaces the old pcs set and duplicate offer handlers.
rtc_manager = None

def build_avatar_session(sessionid:str, params:dict)->BaseAvatar:
    opt_this = copy.deepcopy(opt)
    opt_this.sessionid = sessionid

    avatar_id = params.get('avatar',opt.avatar_id) 
    if avatar_id:
        avatar_dir = avatar_directory("./data/avatars", avatar_id)
        try:
            with os.scandir(avatar_dir) as entries:
                avatar_ready = any(True for _ in entries)
        except OSError:
            avatar_ready = False
        if not avatar_ready:
            raise FileNotFoundError(f"avatar data unavailable: {avatar_id}")
    opt_this.avatar_id = avatar_id
    ref_audio = params.get('refaudio','') #音色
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
    return await rtc_manager.handle_offer(request)

async def whep(request):
    return await rtc_manager.handle_whep(request)

async def on_shutdown(app):
    await rtc_manager.shutdown()

async def download_record(request):
    sessionid = request.match_info.get('sessionid')
    if not sessionid:
        return web.Response(status=400, text="sessionid is required")
    
    record_file = os.path.join('data', 'record', f"{sessionid}.mp4")
    
    if os.path.exists(record_file):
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


def main():
    global rtc_manager, opt, model,load_avatar
    # 解析命令行参数
    from config import parse_args
    opt = parse_args()

    # host brain/runner 通过回环 API（/is_speaking、/human…）驱动本服务。
    # 启用 HTTPS 时明文 HTTP 会被 TLS 端口直接断开，必须按实际协议构造基地址，
    # 否则 /api/host/start 会误报 "sessionid not found; connect the web page first"。
    # 必须在导入 host.* 之前设置（host.brain 在导入时读取该变量）。
    if not os.environ.get("HOST_SERVER_URL"):
        scheme = "https" if (getattr(opt, "ssl_cert", "") and getattr(opt, "ssl_key", "")) else "http"
        os.environ["HOST_SERVER_URL"] = f"{scheme}://127.0.0.1:{opt.listenport}"

    # 让 /api/host/status 如实上报主 TTS 插件（kuntai 内部降级链仍由它自己报）
    try:
        from host.runner import runner as host_runner
        host_runner.set_tts_plugin(opt.tts)
    except Exception:
        pass

    # 初始化管理数据库（形象管理）
    from server import admin_db
    admin_db.init_db(os.path.join(getattr(opt, 'data_path', './data'), 'admin.db'))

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
    appasync = web.Application(
        client_max_size=1024**2*100,
        middlewares=[security.security_middleware],
    )
    appasync["llm_response"] = llm_response
    appasync["opt"] = opt
    appasync["rtc_manager"] = rtc_manager

    appasync.on_shutdown.append(on_shutdown)
    appasync.router.add_post("/offer", offer)
    appasync.router.add_get("/record/{sessionid}", download_record)

    # 注册 server/routes.py 中的通用 API 路由
    setup_routes(appasync)
    # 可选访问控制（KUNYU_ACCESS_KEY 未设置时不改变行为）
    security.setup_security_routes(appasync)

    # CORS is closed by default (same-origin pages need none). Only an explicit
    # KUNYU_CORS_ORIGINS allow-list enables it for integrations.
    cors_origins = [
        item.strip() for item in os.getenv("KUNYU_CORS_ORIGINS", "").split(",")
        if item.strip()
    ]
    if cors_origins:
        cors = aiohttp_cors.setup(appasync, defaults={
            origin: aiohttp_cors.ResourceOptions(
                allow_credentials=True,
                expose_headers="*",
                allow_headers=["Content-Type", "X-Kunyu-Key"],
            )
            for origin in cors_origins
        })
        for route in list(appasync.router.routes()):
            cors.add(route)

    # /whep 注册在 CORS 之后：自行管理 OPTIONS，避免与 aiohttp_cors 冲突
    whep_resource = appasync.router.add_resource('/whep')
    whep_resource.add_route('POST', whep)
    whep_resource.add_route('OPTIONS', lambda _: web.Response(status=200))

    logger.info('start http server; http://<serverip>:'+str(opt.listenport))
    # logger.info('如果使用webrtc，推荐访问webrtc集成前端: http://<serverip>:'+str(opt.listenport)+'/dashboard.html')
    async def run_server():
        runner = web.AppRunner(appasync)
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
    
    
    
