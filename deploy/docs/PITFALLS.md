# 踩坑与修复记录（2026-12-04 ~ 2026-12-05）

> 目的：现场出问题时，Agent 能按时间线找到“当时为什么这么改、证据在哪、怎么回滚”。
> 这不是计划；每条都有日志/命令/文件路径。当前生产仍是 **150 host systemd**，Docker 是蓝绿目标。

## P1. HTTPS 下 `sessionid not found`（已修，14:00）

- 现象：页面已打开画面，点开始听会报 `sessionid not found; connect the web page first`。
- 根因：150 是 HTTPS（config 有 `ssl_cert/ssl_key`），`host/runner.py::_session_exists` 用明文 `http://127.0.0.1:8010/is_speaking` 探测，TLS 端口直接断连 → 永远 false。
- 修复：
  - `app.py:150` 按 SSL 配置设置 `HOST_SERVER_URL=https://127.0.0.1:8010`（必须在 import host.* 之前）；
  - `host/brain.py:42` 新增 `local_post()`，回环 HTTPS `verify=False`，并抑制每 0.5s 一次的 InsecureRequestWarning；
  - `host/runner.py:330` 用 `local_post`。
- 证据：`grep InsecureRequest` 无；真实 WebRTC `/api/host/start` 200，`asr_connected=true`。
- 注意：这些是 150 热修，不在 git；快照 `kunyu-demo-snapshot-20261204-1612.tar.gz`。

## P2. 渲染分片 RTF > 1，句间 1–4s 空档（已修，15:13/15:16）

- 现象：开场白播 2s 停 1–4s；日志 `[RemoteM150] chunk audio=1.72s render=4.07s`。
- 根因：`/root/musetalk-poc/musetalk_api.py` 的 `BATCH=16`，每个 2.4s 小分片都付一次固定开销；2.4s 渲染 2.94–4.07s（RTF 1.5–2.4）。
- 修复：
  - `BATCH = int(os.environ.get("MUSETALK_BATCH","16"))`；
  - systemd drop-in `/etc/systemd/system/musetalk-render.service.d/batch.conf`：`MUSETALK_BATCH=32`；
  - `/root/kunyu-app/config.yaml`：`omni_tts_prebuffer_sec: 1.5 → 2.5`。
- 证据：10.56s 整句 6.49→4.74s；2.4s 分片 2.94→0.98s；E2E 12s 513 帧，max gap 35ms，>100ms 空档 0。
- 回滚：删 batch.conf + `systemctl daemon-reload/restart musetalk-render`；config 备份 `config.yaml.bak-prebuffer-20261204`。

## P3. 无音频设备时页面不让开会（已修，15:30）

- 现象：点开始听会，`NotFoundError`/没有共享音频，会议根本发不出 `/api/host/start`；用户要求“会议正常要播”。
- 修复：
  - 服务端 `capture=none`：`host/runner.py::_start_input` 直接使用 `SilentSource`，不连 ASR、不开音频设备；
  - `host/audio_capture.py` 新增 `SilentSource`；
  - `web/host.html` 新增「仅播放（不听会）」按钮 + 错误提示引导；
  - `runner.status` 在 capture none 时用 brain 状态显示 running。
- 证据：`PROBE_CAPTURE=none` start 200、running true、513 帧/max gap 35ms；UI 页面 video readyState 4、1280×698。
- 边界：仅播放不听会、不转录；接好音频后点「恢复听会」可切回。

## P4. 第二个页面把正在播的会议掐掉（已修，16:00）

- 现象：15:50:04 日志 `Single-session policy: closing idle session e3d2c1cf`，同秒 `Connection state is closed`、正在说的句子 `cancelled=True`，随后新会话 `3cf91bd3` 开始 WAV 回归。用户看到右上角“未连接”、数字人停止。
- 根因：`server/rtc_manager.py::_enforce_single_active_session` 在旧页面 WebRTC 已掉线/新页面连接时，把 `runner.brain` 正在跑的会话当成 idle 回收。
- 修复：循环里跳过 `active`（brain 正在进行的会话）：`if sid and sid != incoming_sid and sid != active`；新页面在旧 PC 存活时收到 busy，不再杀旧会议。
- 证据：
  - 第二个 `/offer` 返回 `{"code":-1,"msg":"已有会议正在使用数字人..."}`，原会议 `running=true/sessionid` 不变；
  - 关旧 PC → 新 `/offer` 允许 → `/api/host/rebind` 200，会议保留。
- 边界：页面掉线后需自动重连/点「重新连接画面」；不要开两个标签页。

## P5. 页面被其他 Agent/回归测试覆盖（16:03，已恢复）

- 现象：`web/host.html` mtime 16:03，`btnPlaybackOnly` 消失；预演找不到按钮。
- 根因：另一个会话在 150 跑基线/同步，覆盖了工作区页面。
- 处理：从快照/备份恢复 `host.html`（当前 16:05 版本含仅播放）；`grep -c btnPlaybackOnly` = 5（文件、HTTP 各 5）。
- 纪律：演示前冻结；不要 `sync-150.sh`；不要同时跑其他 Agent；快照见文末。

## P6. Docker Compose 下载慢（已修，17:00+）

- 现象：GitHub 30MB 二进制只有几十 KB/s，2 分钟超时只下到 7MB。
- 修复：
  - 包内自带 `deploy/bin/docker-compose-linux-aarch64`（v5.8.1，30MB）；
  - `deploy/agent/install-compose.sh` 先复制本地二进制；
  - 无匹配架构才按 `ghfast.top` → `ghproxy.net` → `mirror.ghproxy.com` → GitHub 依次尝试；
  - 下载后用 `docker compose version` 校验，截断文件不会被安装。
- 证据：`install-compose.sh` 输出 `compose ready (bundled)`；`docker compose version` v5.8.1。

## P7. PyPI 下载慢/版本漂移（已修，17:30+）

- 现象：app 镜像拉 `av` 33MB 卡在几十 KB/s；ASR 镜像从 PyPI 解析出 `opentelemetry-api 1.46`，启动 500。
- 修复：
  - 用清华源做 **cp311 wheelhouse**：app 168MB、asr 36MB、render 72MB；
  - Dockerfile 全部改 `pip install --no-index --find-links=/wheels`，构建不访问 PyPI；
  - ASR `requirements.txt` pin `opentelemetry-api==1.45.3`（FastAPI 0.162.5 telemetry 与 1.46 不兼容：`get_logger() takes 1 positional argument but 3 were given`）。
- 证据：app/asr/render 三个镜像都离线重建成功；ASR 容器 healthy。

## P8. Docker Hub 基础镜像不可达（已绕开）

- 现象：`docker build` 拉 `python:3.10-slim-bookworm` 超时（`/tmp/build-app.log`）。
- 修复：app/asr/render 全部改用本机已有的 `quay.io/ascend/vllm-omni:v0.20.0`（Ubuntu 22.04/Python 3.11/CANN/torch_npu），不再依赖 Docker Hub；`Dockerfile.cpu` 保留通用路径但未验证。
- 注意：app 镜像继承 vllm 依赖，pip 会报 vllm/transformers/opencv 版本告警；app 不调用 vllm，预演通过，但正式交付最好做瘦身镜像。

## P9. render/tts/llm 容器无法在 150 实跑（未闭环）

- 卡 6 是现网 `musetalk-render`（HBM 约 44GB）；卡 7 曾被其他服务占，后又出现他人 TTS `18816`（约 24.5GB）；卡 2/4/5 是现网 TTS/LLM。
- 已构建 `kunyu-render:demo` 24.8GB、`kunyu-tts/llm` compose 定义；但不能抢卡，未实跑。
- 结论：full（5 容器）`up` 需要蓝绿机或停旧栈窗口；不能把“镜像构建成功”写成“render 容器已验证”。

## P10. 蓝绿 Compose 预演（17:20–17:50，已跑）

- 使用 `deploy/docker/compose.rehearsal.yaml`：app 18001、asr 18000，render/TTS/LLM 用 host 18830/8002/18010。
- 生产 tag `kunyu-app:demo` + `kunyu-asr:demo`：两容器 healthy；app `/api/host/status` 200，asr `/healthz` 200。
- E2E：仅播放 513 帧/12s max gap 35ms；browser 采集→Docker ASR 512 帧/max gap 32ms；stop 200。
- UI：headless Chromium「仅播放」video `readyState=4/1280×698/currentTime=13.2`；假麦克风听会 `asr=true/81帧`；结束出纪要。
- 预演容器已 `down`；现网 8010/18830 未被改动。

## P11. 基础镜像缺 ffmpeg/系统库，apt 在离线机器会卡住（已修）

- 现象：`vllm-omni` 基础镜像里 `ffmpeg`、`libsndfile`、`libGL`、`ca-certificates` 都缺；app/render Dockerfile 原来的 `apt-get install` 在离线机器直接失败。
- 修复：
  - 包内放 **静态 ffmpeg 7.0.2 aarch64**：`deploy/bin/ffmpeg`（app 用）和 `deploy/docker/render/bin/ffmpeg`（render 用），各 49MB，不依赖主机 libs；
  - app/render/asr Dockerfile 删除 `apt-get`；
  - ASR 依赖 `soundfile==0.14.0` wheel 自带 libsndfile，不再装系统包；
  - `.dockerignore` 排掉 `optimization/`（6.1GB），app 构建上下文从 6.8GB 降到约 440MB。
- 证据：`docker build --network=none` 构建 app/asr/render 全部成功（app 25.5GB、asr 24.4GB、render 24.8GB）；app 离线镜像 `docker run` 18002 `/api/host/status` 200；app+asr 离线镜像在 18001/18000 healthy，browser E2E 524 帧/max gap 27ms、stop 200。
- 回滚：静态 ffmpeg 来源 `https://johnvansickle.com/ffmpeg/releases/`；许可按该构建为准。

## P12. render 容器实跑：只读 code 挂载导致 CANN 500（已修，22:35）

- 环境：卡 7 空闲，`kunyu-render:demo` 以 `ASCEND_RT_VISIBLE_DEVICES=7`、端口 18930 启动。
- 现象：`/health` 200、模型加载 10.8s；第一次 `/render` 返回 500：
  `OSError: [Errno 30] Read-only file system: '/root/musetalk-poc/code/kernel_meta'`
  随后 `Compilation_Error(E40021) Failed to compile Op Add9`。
- 根因：compose 把 `/root/musetalk-poc` 挂成 `:ro`，CANN 首次推理需要写 `code/kernel_meta`。
- 修复：
  - 把 `/srv/kunyu/cache/render_kernel_meta` 以 rw 挂到 `/root/musetalk-poc/code/kernel_meta`；
  - `export-current.sh` 创建 `render/code/kernel_meta` 目录；
  - `compose.yaml` render 加该 rw 卷；
  - `deploy.sh` 新增 `prewarm-render`，`up` 后自动 POST `deploy/docker/render/warm.wav`。
- 证据：
  - 首次 `/render` 34.7s（CANN 编译缓存）；
  - 第二次 10.56s 音频 **3.2s**（RTF 0.30）；
  - app+asr+render 三容器蓝绿 E2E：start 200、browser ASR true、504 帧/12s、max gap 46ms、stop 200；
  - 通过真实 `compose.yaml` render 服务（卡 7/18930）验证：health 200，`prewarm-render` 200。
- **prewarm 的坑**：1s 的 warm WAV 会触发 `GroupNormSwish` 显存分配失败（500）；fixture 改为 **2.4s** 后 prewarm 200。`deploy/docker/render/warm.wav` 已是 2.4s。
- 边界：这是卡 7 蓝绿测试，不是现网 8010/卡 6 切换；现网 render 仍 host systemd。注意卡 7 后来出现了他人 TTS `18816`（约 24.5GB HBM），卡 7 并非长期独占；共卡/切分实验前必须确认卡归属。

## P13. 暂停期间代码漂移：监控/psutil 未进旧镜像（已修，22:50）

- 现象：22:27 另一个会话新增 `server/admin_metrics.py`、`/api/admin/metrics`、`/webrtc-stats`，并更新 `web/host.html`/`host/runner.py`、`requirements.txt` 加 `psutil>=5.9`；此前构建的 `kunyu-app:demo` 不含这些代码/依赖。
- 修复：把 `psutil==7.2.2` 加入 cp311 wheelhouse，用当前代码重新 `--network=none` 构建 `kunyu-app:demo`（25.5GB）；镜像内验证 `psutil 7.2.2`、`server/admin_metrics.py`、`btnPlaybackOnly`；容器 `/api/admin/metrics` 200。
- 教训：暂停/交接后必须重新检查代码 mtime/镜像 digest；不能拿暂停前的镜像当最新。
- 证据：`/tmp/app-rebuild-final.log`、`/root/kunyu-backups/kunyu-app-code-20261204-final.tar.gz`。

## P14. 256s 长稳无报错，但收音准确率有三处硬边界（2026-12-05 实测）

- 环境：蓝绿 app 18001 + ASR 18000（SenseVoice CPU）+ 现网 render 18830/卡 6、TTS 8002、LLM 18010；生产 8010 当时未重启（后于 00:58 部署重叠修复）。
- 长稳：256s WAV（8×30s 真实会议片段+2s 静音），完成 2560 源帧、16 段转写、0 空段；app RSS 406→683→674MiB（stop 后 486），ASR 400.7→400.9MiB，卡 6 HBM 68% 全程不变，render health 25fps，app/ASR 日志 0 Traceback/Exception；RTC 视频 6767 帧≈24.5fps。
- **不是断流**：长稳中 RTC 音频帧在开场后停在 540，是因为主持人中途不说话、音轨没有音频帧；两段 `/speak` 单独验证同一音轨分别 +161/+157 帧。不要误判为音轨死亡。
- **准确率**：AISHELL-4 30s 真实会议片段，直接 SenseVoice 平均 clean 24.12%、babble10 29.56%、babble5 35.18%、reverb 31.44%、babble+reverb 40.62%；Qwen3-ASR 8001 对应 19.49/23.09/30.39/22.66/31.45%，混响提升最大。经过主持链路后，无插话长稳首轮 CER 31.93%、8 次 32.67%；30s 单段测试因主持人开始回应后 `_gated_frame` 置零，只剩 61/119 字、CER 57.14。
- **18s 硬切丢字**：`host/kuntai_asr.py MAX_SPEECH_FRAMES=180` 在无 600ms 停顿时强制 flush，清空 `_pre`、不重叠；离线复现 00L clean 片段 `max_frames=180` 输出“必须来/社区…”丢“我们”，`max_frames=300` 恢复“必须来我们社区…”。把 `PRE_ROLL_FRAMES` 3→6/9 不能修复，根因是硬切。
- **主持人播报期间不转写人声**：`_gated_frame` 为防自回声主动置零；这是设计限制，不是 ASR 故障。演示时避免抢话。
- 证据/复现：`deploy/docs/ASR-ACCURACY-LONGRUN.md`、`deploy/evidence/20261205-accuracy-soak/`。
- 结论：演示前不要切 Qwen/不要改切句参数；演示后先做 Qwen 适配 + 18s 重叠切句 + 60 分钟真实麦克风长稳。当前只能说“合成 WAV 链路 4 分钟稳定”，不能说“真实会议室已验收”。

## P15. 18s 切句边界修复已部署 + Qwen3 可选后端未启用（2026-12-05）

- 修复 `host/kuntai_asr.py`：18s 硬切时保留尾部 `HOST_ASR_SPLIT_OVERLAP_SEC=0.5`（默认 0.5s）给下一段，并用 `_trim_overlap()` 去掉下一段重复前缀；正常静音 flush 不重叠，首包延迟不变。
- 20 组 AISHELL-4 片段平均 CER（旧→新）：clean 24.28→24.42（噪声内）、babble10 30.14→28.57、babble5 36.74→34.79、reverb 33.24→30.92、babble+reverb 43.14→41.34；00L clean 31.09→30.25，恢复“必须来**我们**社区”。
- 新增 `host/qwen_asr.py`，`HOST_ASR_BACKEND=qwen3` 时复用同一 VAD/切句、改调 8001 `/v1/audio/transcriptions`；默认仍是 `kuntai`。20 组平均 CER（Qwen + 0.5s）：clean 19.80、babble10 22.95、babble5 31.33、reverb 25.34、babble+reverb 34.89；30s 端到端 26.05%（SenseVoice 31.93%）；256s 长稳 16 段、0 异常、CER 26.05%，单段推理 0.30–0.45s，卡 1 HBM 71% 不涨。
- **18s 修复已部署**：2026-12-05 00:58 重启 `kunyu-app`（4 秒恢复），生产 30s 烟测 `backend=kuntai`、2 段、CER 30.25%、出现“必须来**我们**社区”，日志首段 `overlap=0.5s`，0 异常；Qwen 仍关闭。改动只在 150 工作树，尚未回源 Windows/git，下一次 `sync-150.sh` 会覆盖。
- **Qwen 未启用**：源码/蓝绿镜像已验证，但生产 `.env` 仍是 `HOST_ASR_BACKEND=kuntai`。QwenASR 没有自动 fallback，8001 不可达时整场 ASR 会失败；上线前必须加 Qwen→Kuntai/SenseTime 降级。
- **流程缺口（P0）**：`host/` 是受管改动，按 `AGENTS.md` §8 必须跑五道性能门禁并产出 `tests/baseline/gates/<id>.GATE.md`；本次**没有跑**，30s 烟测不能替代。同步/发布前必须补跑，详见 `HANDOFF-20261205.md`。
- 注意：Qwen 256s 长稳期间，8010 出现一场非本测试发起的仅播放会议（`running=true`），共用 render/TTS；因此 Qwen 长稳不是隔离环境。
- 测试：`tests/test_kuntai_asr_overlap.py` 3/3、`tests/test_qwen_asr.py` 3/3、`tests/test_turn_detector.py` 5/5（ONNX skip）、`tests/test_voice_failover.py` 10/10。
- 证据/复现：`deploy/docs/ASR-ACCURACY-LONGRUN.md`、`deploy/evidence/20261205-accuracy-soak/`；源码改动前备份 `/root/kunyu-backups/kuntai_asr.py.pre-overlap-20261205`。

## P16. 设置页「一键下载并启动」连到旧测试端口 8015（已修，2026-12-05 03:00）

- 现象：Windows 运行下载到的 `kunyu-capture-oneclick.cmd`，PowerShell 在 `Invoke-WebRequest` 报 `基础连接已经关闭: 发送时发生错误`；同一浏览器访问 8010 设置页正常。
- 根因：
  - 静态脚本 `web/assets/downloads/kunyu-capture-oneclick.cmd` 写死 `https://192.168.41.150:8015/...`（8015 是测试实例，`OPTIMIZATION-DECISIONS-20261205.md` 已要求只留 8010）；
  - zip 内 `start-demo.cmd`/`start.cmd` 与 README 也默认 8015，即使下载成功，采集器仍会连错端口。
- 修复：
  - 设置页主按钮改为 `downloadCaptureOneClick()`：拉取脚本模板后注入 `location.origin`，服务地址跟随当前页面（8010 / 本机回退 / 换域名端口都无需改脚本）；取不到模板时回退静态文件（默认 8010）。
  - 下载优先用 `curl.exe -k --noproxy "*" --retry 2`（自签证书 + 绕系统代理），无 curl 才回退 PowerShell（TLS1.2 + 证书放行 + `DefaultWebProxy` 置空），失败提示增加代理/网络排查。
  - zip 内默认统一 8010；新增 `scripts/build_capture_zip.py`（固定时间戳、可复现构建），下载 URL 升到 `?v=5` 破缓存。
- 证据：`tests.test_manage_settings_ui` 8/8、`tests.test_settings_features` 4/5（唯一 FAIL 是既有 `web/VERSION` 与根 `VERSION` 不一致，与本次无关）；zip sha256 见 P19；8010/8015 均返回新 zip。
- 回滚：还原 `web/manage.html` 的按钮/JS 与 `web/assets/downloads/*`；旧 zip 可从 `kunyu-demo-snapshot-20261204-1612.tar.gz` 取回。
- 边界：8015 测试实例（pid 2338183）当前仍在监听，与“只留 8010”的决策不一致；本次未停，需人工确认后收。以上改动目前只在 150 工作树，**下次 `sync-150.sh` 会覆盖**，需先回源 git。

## P17. 会议未开始时采集器无限“重连中”（已修，2026-12-05 03:20）

- 现象：采集器连 `wss://192.168.41.150:8010/api/host/audio?source=app`，状态一直 `重连中（5 次）· 已送 0 帧`，不显示服务器拒绝原因；`/api/host/status` 是 `running=false, capture=server`。
- 根因：服务端在会议未开始/采集模式不符时先发 `{"code":-1,...}` 再立即关闭；采集器队列里已有 loopback PCM，发送线程在读取线程解析拒绝消息之前就撞上 `ConnectionClosed`，被当成普通断线进入重连循环。本地 20/20 复现。
- 修复：`capture_app/capture_app.py::_run` 在发送循环的 `finally` 中等读取线程收尾（≤1s）并复查 `fatal["message"]`，拒绝会进入 `rejected` 分支并显示“请先打开 host.html?capture=app 并点开始听会”；`tests/test_capture_app_ws_reject.py` 预置 PCM 帧防回归。
- 证据：修复前本地复现 20/20 误判，修复后 0/20；`tests.test_capture_app_ws_reject` 2/2（含接管用例）、`tests.test_capture_app_server` 26/26、`tests.test_manage_settings_ui` 8/8；最终 zip sha256 见 P19。
- 使用顺序：浏览器先开 `https://192.168.41.150:8010/host.html?capture=app` → 打开画面 → 开始听会（status 变 `capture=app, running=true`）→ 再点采集器「开始采集」。无麦克风时只采系统回放，语音打断不可用；P18 起顺序不再敏感。

## P18. 采集链路改为“傻瓜式”：自动开页 / 自动采集 / 自动等待（2026-12-05 03:45）

- 目标：现场只做“双击一键脚本 → 页面点一次开始听会”。
- 改动：
  - `capture_app/start-demo.cmd`：自动打开 `host.html?capture=app&oneclick=1`，并给采集器传 `--autostart`。
  - 采集器 `--autostart`：窗口显示 600ms 后自动开始采集；会议未开始/采集模式不符时不再退出，显示“等待会议开始（自动连接）”，每 2s 自动重试，会议一开始自动接上。
  - 服务端 4001 `another capture client took over` 被识别为“本实例已被另一个采集器接管”，旧实例退出，避免双击启动两个实例互踢。
  - `web/host.html` 的 `oneclick=1`：加载 0.9s 后自动打开画面（已有会议在跑则不抢会话），现场只剩一次「开始听会」；开始成功后补一次音频播放，避免再找「开启声音」。
- 证据：`tests.test_capture_app_ws_reject` 2/2（拒绝后自动恢复、4001 退出）、`tests.test_capture_app_server` 26/26（含 `--autostart` 解析）、`tests.test_manage_settings_ui` 8/8；host.html/manage.html 内联 JS `node --check` 通过；最终 zip sha256 见 P19。
- 现场流程：设置页点「一键下载并启动」→ 双击下载的 `.cmd` → 浏览器自动打开页面并自动打开画面 → 点一次「开始听会」。采集器窗口自动开始，正常时显示“已连接”，没开始会议时显示“等待会议开始”。
- 边界：首次仍需安装 Python 依赖；无麦克风时只采系统回放、语音打断不可用；浏览器首次需信任 150 自签证书；双击两次只会保留后启动的采集器实例。

## P19. 无感模式：自动开画面 + 自动开始会议 + 可选开机自启（2026-12-05 03:55）

- 目标：双击一次脚本后现场零点击；专用演示机可登录即自动开始。
- 硬约束：浏览器默认拦截“有声自动播放”。解决：`start-demo.cmd` 优先用 Edge/Chrome 的**独立演示 profile** 启动，带 `--ignore-certificate-errors --autoplay-policy=no-user-gesture-required --start-maximized`（证书放行只作用于这个独立演示配置）；没有 Edge/Chrome 才回退默认浏览器（此时可能仍需点一次「开启声音」）。
- 页面：新增 `autostart=1`；自动 `connect()` 成功后自动调用 `startLoopback()`，事件包未加载时最多等 5s；已有会议在跑不抢会话。
- 采集器：`--autostart`（P18）+ 拒绝等待重连（P17）+ 接管退出（P18），现场无需点「开始采集」。
- 可选：`安装开机自启.cmd` 在 Startup 和桌面创建「鲲语会议演示」快捷方式；要求解压到固定目录，删除快捷方式即取消。真正“上电即开”还需 Windows 自动登录（系统层，代码侧不再处理）。
- 证据：`tests.test_capture_app_ws_reject` 2/2、`tests.test_capture_app_server` 28/28（含 oneclick/autostart 静态断言）、`tests.test_manage_settings_ui` 8/8；host.html/manage.html 内联 JS `node --check` 通过；当前 zip sha256 `8280ee952650bd1877ddeca8930c992b9d73d6a6a0522941068277d460255566`。
- 极限说明：浏览器自动播放策略是代码侧最后一道硬边界，已用专用浏览器配置绕过；再往下是登录自启/自动登录，已提供可选安装脚本。首次仍需装 Python 依赖；无麦克风仍只能“仅系统回放”。

## 当前证据/回滚点

| 文件 | 内容 |
|---|---|
| `/root/kunyu-backups/kunyu-demo-snapshot-20261204-1612.tar.gz` | app 代码/配置/证书/systemd 快照 |
| `/root/kunyu-backups/kunyu-accuracy-longrun-20261205.tar.gz` | 收音准确率/长稳文档+原始证据（32KB，SHA256 见同名 SUMS） |
| `/root/kunyu-backups/kunyu-asr-fix-qwen-20261205.tar.gz` | 18s 重叠修复（已部署）+ Qwen 可选后端源码/测试/证据包（SHA256 见 `SHA256SUMS-asr-fix-20261205`） |
| `/root/kunyu-backups/kuntai_asr.py.pre-overlap-20261205` | 18s 重叠修复前的 ASR 源码 |
| `/root/kunyu-backups/kunyu-deploy-package-20261204-offline.tar.gz` | 离线部署包：compose 二进制 + 3 个 wheelhouse + docs |
| `/root/kunyu-backups/SHA256SUMS-final` | 上述包校验和 |
| `/root/musetalk-poc/musetalk_api.py.bak-batch-20261204` | render BATCH 改动前 |
| `/root/kunyu-app/config.yaml.bak-prebuffer-20261204` | prebuffer 1.5 前 |
| `/root/musetalk-render.service.bak-20261204` | 渲染 systemd 原版 |
| `/root/kunyu-app/web/host.html.bak-playbackonly-20261204` | 仅播放改动前 |

## 必须记住的三条纪律

1. 演示前冻结：不跑 `sync-150.sh`、不开第二个页面/回归测试、不改代码。
2. 生产 150 仍是 host systemd；app/asr/render 容器已蓝绿实跑，tts/llm 容器未实跑；不要切现网 8010。
3. 任何“已构建/已配置”不等于“已跑过”；以 `preflight`/`verify`/E2E 输出为准。
