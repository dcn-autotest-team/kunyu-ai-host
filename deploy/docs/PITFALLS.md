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

## P20. 公网 `/kunyu` 下舞台 WS 4403：relay 写受信 `X-Forwarded-Host`（2026-12-15，#358）

- 现象：公网 `https://<域名>/kunyu/index.html` 的舞台页连 `/kunyu/api/show/ws?role=operator` 被 4403 关闭；内网直连 150:8010 正常。
- 根因：路径中继把上游 `Host` 改写成 `127.0.0.1:8010`；`server/show_routes.py::_same_origin` 用浏览器 Origin 的 netloc 对比改写后的 Host，必然不等。
- 修复：relay 只在 WS 握手先剥离客户端 `X-Forwarded-Host/Proto/For`，再写自己的（来源 `KUNYU_DECK_PUBLIC_ORIGIN`，不从客户端头推导）；应用只在「直连 peer ∈ {127.0.0.1, ::1}」且「恰好一条格式合法 XFH」时改用它，否则退回原判据。受信分支忽略大小写、默认端口 80/443 等价；`Origin: null`/不可解析仍 4403。
- 部署前提：relay 进程必须设 `KUNYU_DECK_PUBLIC_ORIGIN=https://kunyu.yanwh.ggff.net`（不带 `/kunyu`）并重启 relay；未设置时不上受信头，行为与修复前一致（仍 4403）。
- 拒绝面：内网/公网客户端直连 8010 自带的 `X-Forwarded-Host` 一律不采信；不要用“回环 peer 就放行 stage”替代 Origin 检查（8010 监听 `0.0.0.0`，内网机器可直连）。
- 回归：`tests/test_stage_ws_origin_trust.py`（16 用例判据矩阵）、`tests/test_kunyu_path_proxy.py::KunyuPathProxyWebSocketHeadersTests`（剥离/写入握手头）。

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


## 150 运行时细节（2026-12 汇总，原 `AGENTS.md` §3 全文）

### 首页「和 AI 对话」的访问白名单（2026-12-11）

- 现象：点首页「和 AI 对话」后提示「管理员尚未为这台设备开放语音对话」，没有弹出浏览器麦克风授权。
- 根因：`server/home_voice_chat.py` 的 `trusted` 默认是空列表——无 `KUNYU_CONTROL_TOKEN` 时只按 TCP peer 的 CIDR 放行，且必须显式配置 `KUNYU_HOME_CHAT_TRUSTED_CIDRS`（值还必须是私有网段子集）。空配置 = 所有设备 403。
- 修法：`.env` 加 `KUNYU_HOME_CHAT_TRUSTED_CIDRS=127.0.0.0/8,192.168.41.0/24` 后重启 8010。
- 页面入口：2026-12-11 起普通 `index.html`（无参数）与舞台控制页都显示入口，只排除投放/观众/全屏/大屏态（`?program_output=1`、`role=display|viewer`、`viewer=1`、`bigscreen-on`）。
- 验收：假麦克风（`--use-file-for-fake-audio-capture=<TTS 合成的提问 wav>`）实测全链路通：正在听 → 正在识别 → AI 正在想 → 鲲语正在回答（音频实际播放 1 次，页面无报错）。

### 首页语音对话过公网 relay 没有转写（2026-12-11）

- 现象：公网 `https://218.23.116.223:33829/kunyu/index.html` 点「和 AI 对话」能授权麦克风、能到「正在听，请说话…」，但一直没有任何转写/回答；同一条链路上用大帧（1600B）裸 WS 客户端能拿到 `is_final`，直连 8010 的浏览器全链路正常。
- 根因：`home-voice-input.js`（AudioWorklet）每 20ms 交 128 采样，客户端原样转发 → 每秒 50 个 256B 小帧；这条链路（frp → haproxy/apache `mod_proxy_wstunnel` → ssh 反向隧道 → 150 `kunyu_path_proxy.py`）上密集小帧收不成可用音频，ASR 侧只看到字节、没有 partial/final。判据是帧大小而非网络：relay 计数 up 346054B 而 down 0。
- 修法：`web/assets/js/home-voice-chat.js` 的 `sendPcm()` 攒满 800 采样（1600B / 50ms）再发，静音判定/`is_speaking:false` 前强制 flush；relay WS 握手不再透传浏览器自带 `Sec-WebSocket-Extensions`（避免上游按未协商的扩展解帧）。局域网与公网共用同一路径，50ms 攒帧对识别时延无感。
- 验收（同一路径点击复验）：Playwright + 假麦克风经公网入口跑通 入口可见 → 正在听 → 正在识别 → AI 正在想 → 回复音频播放；内网 8010 同时回归通过；`tests/test_home_voice_chat.py`、`tests/test_home_voice_relay.py`、`tests/home_voice_entry.test.cjs` 全 PASS。提交 `90f0479`。
- **口令坑（2026-12-11）**：`KUNYU_PROXY_PASSWORD="$(cat /tmp/kunyu_proxy_creds)"` 会把 `user=kunyu` / `password=<口令>` 两行整段当口令，于是文件里写的口令、实际却要输入两行原文（按文件里的值输 401）。启动一律取密码行：`KUNYU_PROXY_PASSWORD="$(sed -n 's/^password=//p' /tmp/kunyu_proxy_creds)"`；口令本体不写入仓库。当前入口 `https://218.23.116.223:33829/kunyu/`，Basic 用户 `kunyu`，口令见 `/tmp/kunyu_proxy_creds`（0600）。公网弱口令只作临时用，长期要加 IP 白名单或换 SSO。


- **HTTPS 自签证书**：`/root/kunyu-app/certs/{cert,key}.pem`；浏览器采集（麦克风/系统音频）要求安全上下文，必须用 `https://` 或 localhost 隧道访问，`http://IP` 下 `navigator.mediaDevices` 不可用。
- **浏览器收音**：150 没有声卡，页面用 `getDisplayMedia`（电脑声音，共享时必须勾选“分享系统音频”）或 `getUserMedia`（麦克风）采集，经 WebSocket `/api/host/audio` 推 16k PCM；刷新后需要重新共享。服务端 `soundcard` 不可用属正常。
- **收音准确率/长稳（2026-12-05 实测）**：256s 合成 WAV 长稳无报错、无内存单调增长（app 406→683→674MB，ASR 400MB 平，卡 6 HBM 68% 不变，25fps）；Qwen3 可选后端 256s 同样 16 段/0 异常，CER 26.05%。干净真实会议片段直接 ASR CER：SenseVoice 平均 24.12%、Qwen3-8001 19.49%；经主持链路无插话约 32%（SenseVoice）/26%（Qwen3+重叠）。`MAX_SPEECH_FRAMES=180` 硬切已加 `HOST_ASR_SPLIT_OVERLAP_SEC=0.5` 尾部重叠+去重，20 组片段噪声/混响 CER 降 1.6–2.3 个点；`HOST_ASR_BACKEND=qwen3` 可选（无自动 fallback）。**18s 重叠修复已于 2026-12-05 00:58 重启 8010 部署，30s 生产烟测 CER 30.25%/backend=kuntai/出现“我们社区”；Qwen 仍未启用。** 改动目前只在 150 工作树，尚未回源 Windows/git，**下次 `sync-150.sh` 会覆盖**；真实 Windows 麦克风/系统音频/多人抢话/60min 未测。证据/复现见 `deploy/docs/ASR-ACCURACY-LONGRUN.md`。
- **ASR 修复门禁缺口（2026-12-05，P0）**：`host/kuntai_asr.py` 的 18s 重叠修复已部署到 8010，但**没有跑 §8 的五道性能门禁、没有 GATE.md**；同步/发布前必须补跑。源码尚未回源 Windows/git，`sync-150.sh` 会覆盖。详见 `deploy/docs/HANDOFF-20261205.md`。
- **一个节目、多观众（2026-12-07）**：8010 只保留一路数字人渲染（`session_manager` 里的节目会话），所有页面通过 `MediaRelay` 订阅同一路音视频；第二个页面不再建 avatar/渲染线程，也不会抢 GPU。刷新/切页带 `resume` + `viewer_id` 接回同一节目，只替换自己那一路连接；最后一个观众离开后，会议中留 10 分钟、空闲留 30 秒再释放。WHEP/外部集成仍保持显式 sessionid 独占语义。不要再按“单会话闸门/只开一个标签页”运维；旧文档中的拒绝提示已废弃。详见 `deploy/docs/STAGE-MULTIVIEW-20261207.md`。
- **音色库（8002）持久化**：speaker 存在容器内 `.cache/vllm-omni/speakers`，容器重建会丢；`/root/prod/start_all.sh` 启动成功后自动跑 `python3 scripts/seed_voices_8002.py`（只补缺失音色并校验 `config.yaml` 的 `REF_FILE`；`KUNYU_SKIP_VOICE_SEED=1` 跳过）。音色来源在 `data/voice-seeds/`（FLEURS/AISHELL/user-spark/legacy），默认音色变更需按 §8 走门禁。
- **不要 `docker restart prod-tts`**（2026-12-07 实测）：容器 entrypoint 是 `sleep infinity`，`docker restart` 只保留容器文件系统（speaker cache 在），**不会自动拉起 vLLM**；8002 会整段不可用。需要重启时运行 `/root/prod/start_all.sh`，或按其中 `launch_tts_serve()` 用 `docker exec -d prod-tts` 重启 vLLM；健康检查 `curl http://127.0.0.1:8002/v1/audio/voices` 200 且含 `zh_meet_m01`。容器重建才会丢 speaker；重启进程不会。
- **TTS 防卡顿配置**（150 config）：`omni_tts_prebuffer_sec: 1.92`、`omni_tts_initial_codec_chunk_frames: 12`；`tts: omnitts`。1.28 为基线，1.92 消除 m01 长句 157/275ms 空洞；不要改回纯流式/1.28 以下。**2026-12-07 起 `KUNYU_TTS_WARMUP=0`**：关闭 60s 周期 TTS 预热，避免与共享 8002 的首句争用；启动只做一次本地重采样预热（0.68s，不发 TTS 请求）。
- **渲染延迟（2026-12-07：30fps + 音画屏障）**：默认输出 **30fps**（`KUNYU_RENDER_FPS=30`；渲染服务 `MUSETALK_FPS=30`，素材仍 25fps）。播放分片 **1.28 首片 / 1.6 后片 / 1.2 下限**，audio-first on、`STARTUP_RESERVE=0.1`、`FIRST_MIN_SEC=0.96`、`KUNYU_TTS_WARMUP=0`。**首片 PCM 必须等 `/render` 返回后才交给 pacer**（`REMOTE_RENDER_AUDIO_FIRST_DECODE_LEAD=0.2`；首片 render 超时 4s 则 audio-only 放行）；首帧后视频允许提前 2 帧入队（`REMOTE_RENDER_VIDEO_QUEUE_LEAD=0.066`）。修复前 trace 有 audio 比 video 早 750–1843ms，修后 video→audio 1–3ms、浏览器长句 A/V 偏移约 27–41ms 且不漂移；WebRTC 视频 ticks 用精确 `90000/30=3000`，旧 2999 会 30 分钟累积约 0.6s。30fps 实测：1.28s 片 render 0.96s、1.6s 片 1.08s；浏览器解码 30.0fps/1080p。固定缓存 `fixed_cache_store.FPS` 跟随 `KUNYU_RENDER_FPS`，30fps 缓存由 `/render` 直接生成并按 `clip.meta.fps=30` 1:1 播放；`tpl_warm_illustrated_woman` 与 `tpl_warm_studio_woman` 各已重建 10 条（5.92s=178 帧，178/178 唯一帧；缓存播放 30.0fps、A/V 40ms）。详见 `deploy/docs/PLAYBACK-AVSYNC-30FPS-20261207.md`。render gating 证据仍以 `tests/baseline/gates/RELEASE-0.2.0/` 为准（该基线是 25fps 历史对照）。
- **发布前话音同步门禁（2026-12-08）**：核查发现 150 `.env` 的 `REMOTE_RENDER_AUDIO_FIRST_VIDEO=drop` 与 §7.2 的 `delay` 不一致；`drop` 在 TTS/渲染迟到时按解码时刻丢帧，冷 TTS 可整片丢光（`video frame drops=42/42`），浏览器 30fps 实际是保持帧、嘴唇冻结，但元素偏移仍恒定 27–29ms。已改 `delay`（备份 `/root/kunyu-backups/env-before-avsync-20261208-030515.bak`，无会议时重启 8010）。隔离实测：delay 0 丢帧、30fps、元素偏移 28.0–30.8ms/漂移 0、斜率 0ms/min；drop 对照 30s 丢 150 帧/8 片。新门禁 `tests/tools/av_sync_gate.py`（真实 Chromium，20Hz 音频包络+嘴部像素差+`requestVideoFrameCallback`+服务端丢帧日志，两阶段：14s 节拍+30s 长句）；硬判据含 **`av.frame_media_offset`**（rVFC 视频帧 `mediaTime` - 音频播放头，|p50|≤100ms/p95_abs≤150ms/drift≤150ms），部署后实测 p50 **-20.3ms**、p95_abs **38.9ms**、slope 1.94ms/min、0 丢帧、29.87fps。嘴部包络 `av.content_lag` 在节拍段会周期性错一拍（100/−250/450ms），**只作诊断 SKIP、不硬判**。artifact `AVSYNC-RELEASE-FINAL-20261208`（12 PASS/0 FAIL/3 SKIP）、部署后 `AVSYNC-POSTDEPLOY3-20261208`（13 PASS/0 FAIL/3 SKIP），故障对照 `AVSYNC-DROP-BASELINE-20261208`（FAIL）。同时发现 T16 无固定缓存并已重建 10 条 30fps/m01 clip；30fps/T16 基线 `tests/baseline/20261208_t16_30fps/` 已批准为官方 render 基线（2026-12-08，旧 25fps 保留回滚；见 `deploy/docs/BASELINE-CHANGE-20261208-RENDER-30FPS.md`、`deploy/docs/RELEASE-PREP-20261208.md`）。
- **嘴型/清晰度修复（2026-12-08）**：根因不是单一参数：`_video_queue` 仅 8 帧把解码/渲染钉在播放速度（长句 `video resync drops` 533–1342）；长句首片只等 0.2s 导致第 2/3 片迟到；慢 TTS（0.53–0.59x）自适应预缓冲 4.11s 仍欠载；音频 pacer 停顿后按原 t0 补发会冲到视频前面；旧 `av_sync_gate` 只统计 `video frame drops`（delay 恒 0），漏掉 `video resync drops`；aiortc H264 默认 1 Mbps 让 1080p 发虚。已改：`REMOTE_RENDER_RAW_QUEUE=64`/`SOURCE_QUEUE=16`、长句 `REMOTE_RENDER_LONG_DECODE_LEAD=1.0`（短回答保持 0.2s）、慢供给预缓冲 cap 8s + 0.15 速率安全量、音频/视频共用 `_af_anchor_shift`、gate 计入 resync、H264 6 Mbps/VP8 3 Mbps。证据 `AVSYNC-FIX2-20261208`（13 PASS/0 resync）与旧配置对照 `AVSYNC-OLD-ALL-CONTROL-20261208`（1342 resync/2 FAIL）；详见 `deploy/docs/AVSYNC-BLUR-ROOTCAUSE-20261208.md`。当前 production voice `zh_spark_yanglan` 的 T16 10 条 30fps 固定缓存已于 2026-12-08 13:19 重建（m01 10 条保留）；换音色/形象后必须重跑 prebuild，否则固定话术会退回现场 TTS。
- **固定话术缓存（2026-12-06 / 2026-12-08 T16）**：`meeting_host/cache/clips/wave_stage_man` = m01 **10 条** + m02 9 条（1920×1080，17MB）；m01 10 条含 KB 答案 `联调验收定在周三。`，用于 E2E-A 9/9。**当前生产形象 `tpl_meeting_room_man`（T16）已于 2026-12-08 重建 m01 10 条 30fps clip（7.1MB，全部 `meta.fps=30`），E2E-A 由 miss 转 PASS**。换音色/形象必须 `deploy/agent/deploy.sh prebuild-cache` 重建，缓存 key 含 voice/avatar/pipeline；`fixed_cache_build` CLI 已加载 `.env`，缓存命令仍建议 `--no-prune`。
- **aiortc 依赖必须锁版本**（150 venv）：`aiortc==1.15.0`、`av==17.1.0`、`pylibsrtp==1.0.0`、`aioice==0.10.2`、`cryptography==44.0.3`、`pyOpenSSL==25.0.0`。cryptography 51 会让 DTLS 卡在 connecting、0 帧。
- **卡 6 首启超时**：`musetalk-render` 首次加载偶发 `Vector core execution timed out (507034)`，systemd 会自动重启兜住；若 `NRestarts` 快速增长再换卡 7/报修。
- **LLM**：`MAGPIE_BASE_URL=http://127.0.0.1:18010/v1`、`HOST_LLM_MODEL=qwen4-35b`、`LLM_DISABLE_THINKING=1`。Magpie（141）从 150 不可达。qwen4-35b 上下文 131072；主持问答按 12000 字符截断。**2026-12-08 编导台 chat 防欠载**：`HOST_CHAT_MAX_SPEECH_CHARS=2000`（超出不再送 TTS）、`HOST_TTS_MAX_FRAGMENT_CHARS=90`（原 140）；完整回答原子写入 `meeting_host/chat/last.json`，`GET /api/host/last-chat` 读取，编导台「屏幕资料 → 抓取最近答疑」回退到它（只显示不朗读）。门禁 `tests/baseline/gates/LIPSTALL-TTS-BUDGET-20261208.GATE.md`（五道最终 0 FAIL；中途 `tts.duration` 单句 15.9–16.7% 抖动未改阈值，见文档）。
- **数据位置**：`/root/kunyu-app/data/admin.db`；`data/avatars/wave_stage_man` 软链到 `/root/musetalk-poc/code/data/avatars/wave_stage_man`（a36 旧链保留）；固定缓存 `meeting_host/cache/clips/wave_stage_man`（m01 10 + m02 9）与 `meeting_host/cache/clips/tpl_meeting_room_man`（T16 m01 10 条 30fps，2026-12-08）；纪要 `meeting_host/minutes`；KB `meeting_host/kb`。
- **管理后台监控**：`manage.html#admin` 的运行监控含主机负载（CPU/内存/磁盘/网络/进程）、`npu-smi` 八卡状态、应用→渲染/TTS/ASR/LLM 五条链路探活、会议转写/话权/TTS/渲染与 WebRTC 观看链路；面板 3 秒刷新。接口 `GET /api/admin/metrics`；`host.html` 每 5 秒把浏览器侧 `getStats()` 摘要 POST 到 `/api/host/webrtc-stats`。主机负载依赖 `psutil`（已加入 requirements），NPU 依赖 `npu-smi`。
- **数字人模板库（2026-12-07）**：`data/avatar_src/templates/clips_720p/` 是从 `01-30-.mp4` 拆出的 30 个 3.8s 动作片段（10 主播 × 3 动作）；9 个 MuseTalk 包 `tpl_*` 在 `/root/musetalk-poc/code/data/avatars/`（1080p，full_imgs 为 JPG）。**当前生产以 `/api/avatar` 的 `renderable=true` 为准；2026-12-08 03:05 UTC 当前为 T16 `tpl_meeting_room_man`（380 帧，照片级）**。T16 `tpl_meeting_room_man`、T13 `tpl_warm_studio_woman` 为首选推荐；`wave_stage_man` v4 保留回滚。模板库页面 `https://192.168.41.150:8010/templates.html` 可直接点「使用此模板」自助切换：`POST /api/avatar/activate` 会做会议门禁、备份、调用 render `/avatar` 热切换、健康校验、失败回滚（API 约 0.4s，页面约 3s；不重启进程/8010）；会议中返回 409。**2026-12-09 起切换成功后服务端立刻给舞台 WS 下发 `avatar_reconnect`**（不占编导租约、不改节目状态），舞台 700ms 后重建 WebRTC 会话，新形象 1–3 秒自动上屏；编导台同时摘掉旧回传帧、显示「形象切换中」，收到新会话新帧后自动恢复——不需要再切标签页。**2026-12-08 起舞台页不再放形象/音色选择**：统一在编导台「节目设置」里选（`/console.html` → 节目设置；形象仍走 `/api/avatar/activate`，音色写 `GET/POST /api/programme`，落 `meeting_host/show/programme.json`，舞台建会话未带 `refaudio` 时读取）。舞台页只保留开始连接/断开、录制、完整字幕、字幕样式、下载与大屏；`host.html` 的音色下拉保留为会议页本机覆盖。详见 `deploy/docs/DIGITAL-HUMAN-TEMPLATES-20261207.md`。
- **远程编导台 / Show Control v1（2026-12-06）**：`/console.html` 为权威演出控制面（ShowState revision + 租约 + 幂等命令 + 审计 + Program/Preview/PANIC）；舞台 `/index.html` 自动探测 `/api/show/state` 并加载 `show-agent.js`，否则回退旧 `stage-control.js`。控制面不建立第二路 WebRTC；状态/审计落 `meeting_host/show/`。验收 `venv/bin/python tests/tools/show_control_gate.py`（0 FAIL；真实媒体/90 分钟彩排为 SKIP）。旧 `/api/control/*` 保留兼容，`?show_control=0` 可强制回退。细节见 `deploy/docs/SHOW-CONTROL-20261206.md`；v0 说明见 `DIRECTOR-CONSOLE-20261206.md`。
  - **2026-12-08 韧性修正**：编导台租约 TTL 300s、后台也续约、租约持久化（刷新/8010 重启后自动接回，另一个编导接管时不抢回）；`stage.online` 改为 WS 连接态（心跳旧显示「画面暂停」，`stage.stale` 才是心跳旧）；舞台页按 `sessionStorage owner_id` 认主，第二个标签页 `4008` 待命、现役大屏关闭后自动接管（不再永久断线）；`index.html` 在窗口被遮挡时也自动重连。门禁 `CONSOLE-RESILIENCE-20261208B`：26 PASS / 3 SKIP / 0 FAIL。
  - **2026-12-10 后台大屏页占位（现场故障）**：编导台点「确认上屏」后 `index.html` 既不大屏也没有名牌、编导台播出条显示「舞台页在后、画面已暂停」。根因是多开了几个 `index.html` 标签页：唯一舞台位被一个**最小化/在后台**的旧页占着（`stage.viewport.visible=false`），新打开的可见页一直收 `4008` 待命、拿不到 ShowState，所以既不进大屏也不显示 lower third；同一批 owner 每 8–15 秒重试，日志一天刷了 10 万条 `stage rejected`。修复：`/api/show/ws` 新增 `visible=1|0`（舞台页注册时带 `document.visibilityState`），`StageBridge.attach` 在「现役页 `viewport.visible=false` 且新页 `visible=1`」时允许接管（旧页 4009）；舞台页切回前台会立刻重连；编导台把 `display.bigscreen` 从关切到开时即使未连节目也拉起大屏层（刷新后的首次对账仍保留原门槛）；同一 owner 的拒绝日志 30 秒只记一条 info。手动应急：关掉多余的大屏标签页再刷新当前页。回归 `tests/test_show_routes.py::test_hidden_incumbent_yields_to_visible_page` 等 3 项。
  - **2026-12-10 只读观众屏（舞台位模型修正）**：`index.html` 原来既当“输出舞台页”又当“观众页”：第二个标签页被 `4008` 拒后就空白待命，多屏内容不一致（名牌/资料/安全画面只在舞台页显示）。现在拆开两个角色：**唯一写入舞台页**继续执行命令、回报监视帧、拥有大屏/声音输出；其它 `index.html` 以 `role=viewer` 连 `/api/show/ws`，接收同一份 ShowState（`program`/`graphic`/`captions`/`audio`，只落显示层，不执行 `avatar.desired`/大屏/命令/帧），屏幕一致且 PANIC/黑场能覆盖所有屏。舞台页离开后服务端等 5 秒（`VIEWER_PROMOTE_DELAY_SEC`）再给观众屏发 `promote`，可见页才去抢舞台位（后台页不抢），刷新/重连仍由同 owner 先接管。编导台的监视画面和命令执行仍只认唯一舞台页。回归 `tests/test_show_routes.py::test_viewer_gets_state_and_never_becomes_stage`、`tests/test_stage_viewer_mode.py`（只读显示名牌 + promote 接管）。
- **屏幕资料侧栏（2026-12-07，2026-12-08 改为广播图形层）**：`index.html` 常态页 + 大屏 `#bigscreenSidebar`、`host.html` 全屏 `#hostStageSidebar` 显示结构化资料（Markdown 表格/框线图/代码）原文与 KB 引用。**2026-12-08 起默认由 Show Control 的 `graphic` 驱动**：编导台「屏幕资料」源（`graphic_preview` → `graphic_take` → `graphic_clear`/`graphic_page`）是唯一上屏路径；资料在同一场会议内常驻、不自动消失（**会议收尾/换会时自动清场**：`MeetingEndWatcher` 观察 `host.runner` 的 brain，进入 `closed` 或换成新 brain 后调用 `ShowState.reset_after_meeting()` 撤下 `graphic.program`/`graphic.preview`/`previous_deck`，把 `lower_third`/`qa_card` 退回 `avatar_live` 后下发舞台；`holding`/`emergency_line`/`blackout` 与编导待播画面 `preview` 不动（屏幕资料预览 `graphic.preview` 随会议收尾清空，避免下一场资料面板自动带入旧文本并可一键上屏，#936）。2026-12-10 现场：会议收尾后刷新大屏仍出现上一场“联调验收…”资料和“正式开场”名牌，根因是收尾没有清 ShowState），`layout=side` 为 62/38 两栏（数字人左、资料右，视频不缩尺寸），另有 `over_shoulder`/`full`；一页 6 行（视口矮时 3–5 行）自动分页、表头重复。`host_log`（1.5s 轮询）与 DataChannel `_display_text` 仅在 `?show_control=0` 回退时自动上屏；chat/TTS 分段永不进资料层（服务端 `_display_partial`）。数字人仍只念 speech-first 摘要，字幕/TTS 不变；解析/分页 `web/assets/js/stage-sidebar.js`（`paginateBlocks`，Node 测试 `tests/test_stage_sidebar_js.py`）、样式 `web/assets/stage-sidebar.css`、舞台验收 `tests/test_index_stage_sidebar.py`、编导台验收 `tests/test_console_graphic.py`、ShowState 验收 `tests/test_show_state.py`。
- **编导台视觉基线（2026-12-07 用户选定 / 2026-12-08 已合并）**：用户选定 **S1 深空控制台**，已合并到真实 `/console.html`。方向：科技演播室、常暗监视墙、信号源机架、HUD、切播台（FTB/PANIC 按住）、运行单、事件日志、帧跟踪；KUTAI 红白灰主题不变，**不要回退到 v2 卡片仪表盘**。S2/S3 未选。编导台里的现场字幕/弹幕 feed 已删除（`captionFeed`/`captionCount`/`renderCaptions` 移除），舞台端字幕开关保留。第二轮专业审计（2026-12-08）：HUD 分辨率/REC/帧龄/P95/信号状态接真实 state，去掉 `1080P50`/`m02`/假队列/随机音平/随机帧迹；抽屉焦点/Escape、1440×900 高度、离线暂停动效。第三轮可读性/操作流（用户反馈“字体不清晰、操作不易用”）：正文 15px、提示 12.5px、信号名 14px、输入 14px；切播台 4 步状态条、动态“下一步”、无文案源直接应用预览、草稿关闭后可继续编辑、不可执行的 TAKE/PANIC 变灰、PGM/右轨 LIVE 跟随真实状态。门禁 `CONSOLE-S1-UX-20261208`：26 PASS / 3 SKIP / 0 FAIL（旧 `CONSOLE-S1-LIVE-20261208` / `CONSOLE-S1-OPT-20261208` 保留历史）。详见 `deploy/docs/CONSOLE-S1-20261208.md`（§8–§9）、`deploy/docs/CONSOLE-VISUAL-DIRECTION-20261207.md`。
- **大屏待机与浅色全屏（2026-12-10，回归修复）**：`index.html` 大屏不能只看 `#video.srcObject` 就撤待机封面；渲染单元没出画面时的 **2×2 占位帧**会直接露出黑视频，浅色模式尤其明显。`syncBigscreenVideo` 只在 `readyState≥2 && videoWidth/videoHeight>2 && !ended` 时切真实画面，否则保留待机海报；`markStageLive` 首帧后同步一次，并监听 `loadedmetadata/loadeddata/canplay/playing/resize/timeupdate/emptied/ended`。浅色待机的 `#08080A` 强制覆盖已移除，浅色模式保持浅色外框；深色待机仍深色。回归 `tests/test_stage_bigscreen_standby.py`（4 项：浅色待机/2×2/真实帧/深色待机）。
- **本机 8010 启动**：`powershell -ExecutionPolicy Bypass -File scripts/start_windows.ps1 -AvatarId a36 -Port 8010`；若系统代理开启，确保 `NO_PROXY` 含 `192.168.41.150` 与内网网段（脚本已补）。

## 从 AGENTS.md §3 迁入（2026-12-11）

> 2026-12-11 把 `AGENTS.md` §3 的长段背景/复现/参数逐条搬到这里，`AGENTS.md` 只留结论 + 指针。小节标题沿用 `AGENTS.md` §3 原条目名；带「/」的合并条目按主题对应下面多个小节，可直接按名跳转。

### 编导台入口（2026-12-10 起）

`/console.html` 是跳转页，默认落到新版 `web/console-next.html?rehearsal=1&remote=1`（真实播控）。旧界面保留在 `/console-legacy.html` 作为回滚；`console-notion-demo.html` 只做兼容跳转。新版页面未接管播控时全部写入按钮只读，接管后才写 Show Control；关闭页面自动交还租约，刷新自动接回。进页时若播控空闲，页面会主动弹一次「接管并占用播控？」（`#takeoverPrompt`，确认即 `lease_acquire`；选「先只读查看」不再重复弹）；若已被别的编导占用则不弹窗，只在条上显示「交接控制」按钮。

### 编导台进页第二步（2026-12-10）

接管成功后若数字人画面没连上，会再问一次（`#avatarPrompt`）。舞台页在线时直接发 `avatar_start` 并跳到「会议议程 → 画面来源 → 数字人主持」；舞台页离线（控制台没有接收方）时给「打开舞台页」，复用窗口名 `kunyu-flow-stage` 打开/聚焦 `index.html`，舞台一上线自动补 `avatar_start`。`index.html` 是唯一舞台页（`show-agent` 只挂在它上面），控制台不能绕过它单独连数字人。数字人面板的状态按 `stage.online + avatar.conn` 实时刷新，不再只读 `desired`，也不会在舞台离线时显示“画面已连接”。

### 接管后自动连数字人 / 零尺寸不再否决连接（2026-12-11）

编导台「接管播控」或进页授权成功后自动发 `avatar_start`（`desired` 已是 connected 但媒体没连上则发 `avatar_reconnect`），不再要求操作员手动点「连接数字人」；只在舞台页在线、未 stale、且当前没有在连媒体时发，舞台离线仍提示先打开舞台页。舞台 `viewport.width/height=0` 只当作布局事实，不再否决 `prepare`/`reconnect`/「画面已连接」判定；只有 `viewport.visible=false`（明确在后台）才提示「舞台页在后台」。服务端 `StageBridge` 的零尺寸让位看护不变（无头页占住唯一舞台位时仍让位）。回归 `tests/test_console_rehearsal.py::test_zero_size_stage_still_auto_connects_after_takeover`、`tests/test_console_stage_entry_visibility.py`。

### 信号源并入会议议程（2026-12-11）

新版编导台左侧 rail 不再单独列「信号源」：数字人主持 / 嘉宾名牌 / 品牌待机改为「会议议程」页底部一行「画面来源」芯片（`[data-source]`），点选后右侧仍是同一个 `#ops` 编辑器、同一个 `#apply`/`#take`，租约、安全画面与形象切换门禁不变。`selectSource()` 保留 `side='source'` 双态：来源视图隐藏 `#edit`，点回「会议议程」恢复 cue 编辑器；`?panel=host` 映射到数字人主持，`guest`/`standby` 直达对应来源。诊断页返回按进入前的 `side` 恢复来源面板，`markRail` 只高亮 `agenda`。回归 `tests/test_console_rehearsal.py::test_rail_still_switches_after_opening_diagnostics`、`tests/test_director_same_screen.py`、`tests/test_console_avatar_choice.py`。

### 会议主线（2026-12-10）

三页（kickoff / meeting-agenda / minutes）顶部共用 `nav[data-meeting-flow]` 流程条（`web/assets/js/meeting-flow.js` + `meeting-flow.css`），主线为 **① 编排节目单 kickoff → ② 议程彩排 meeting-agenda → ③ 接管播控 console → ④ 开会大屏 index → ⑤ 纪要 minutes**；编导台 `console-next.html` 自 2026-12-11 起不挂（保留工具轨与「打开/聚焦舞台页」`#rbStageOpen`，顶部 `#directorPhaseClock` 改由本页每 10 秒自取 `api/host/status`，并继续用 `kunyu-flow-console` 窗口名供大屏页「上一步」找回）；大屏 `index.html` 自 2026-12-11 起也不挂（用户要求去掉顶部条，只保留一行 `<head>` 脚本占 `kunyu-flow-stage` 窗口名，编导台「打开/聚焦舞台页」与纪要页「上一步」仍复用已开标签页；2026-12-25 起舞台页改为全幅沉浸画面（铺满视口、无卡片黑边/白底控制条）且移除舞台页与大屏模式的会议纪要入口，纪要改由编导台「更多操作/会后」或普通首页页头菜单进入；全幅直播态（`#videoFrame.is-live`）叠左上品牌胶囊与底部「小泰 / 日期时间 / 退出大屏·Esc」信息条，字幕上移到信息条上方，待机封面不叠品牌标，整屏资料/大屏覆盖层不显示）；`host.html` 是听会/答疑/结束会议的主持控制页，作为辅助入口不挂流程条。流程条只读 `/api/show/state` 与 `/api/host/status`，不持租约、不写 ShowState；内嵌模式（`?embedded=1` / `?desk=1`）不显示。流程条右侧有「← 上一步」与「下一步」，已走过的步骤可点回看，更后面的步骤只显示状态；回退带 `?from=<当前步骤>`，kickoff/agenda 据此从 `sessionStorage` 恢复上次交接的运行单，回退到播控/大屏时按窗口名复用已开标签页，不重开一页顶掉正在播的画面。kickoff 新增「带去议程彩排 →」写 `kunyu.meeting-agenda.incoming` 后跳 `#handoff`，原「交给正式编导台 →」保留为直达捷径。细则与交接键见 `docs/MEETING-MAINLINE.md`。

### 会议议程交接（2026-12-10）

`console.html`/`console-next.html` 收到 `?agenda=handoff` 不再展开编导台里的议程嵌入卡，直接跳 `meeting-agenda.html#handoff` 全页编辑（交接单放在一次性 `sessionStorage(kunyu.meeting-agenda.incoming)`，不塞进地址栏）；议程页「交给正式编导台」写回 `kunyu.console.agenda` 并回 `console.html?agenda=loaded`，编导台启动时强制载入一次后把参数从地址栏移除（刷新以本页草稿为准）。

### 议程「一次播完」（2026-12-10）

议程页/编导台嵌入卡新增「一次播完（不逐项确认）」。空闲时点击会以自动推进模式开跑；在「等待人工确认」时点击则从当前环节起改为自动推进。有串词的播完自动继续，空串词环节直接跳过；仍可随时「人工接管」。常规「开始本机彩排」保持原样（嘉宾/茶歇/问答/机动仍需人工确认）。实现见 `meeting-agenda-runner.js` 的 `autoAdvance`/`playThrough`。

### 议程彩排数字人（2026-12-10）

独立打开 `meeting-agenda.html` 彩排时，`POST /api/agenda/video` 用节目音色合成 WAV 再交 18830 `/render` 成带 AAC 音轨的 MP4，页面 `<video>` 直接播放（口型与声音同源），字幕按串词文本叠在画面底部。默认静音只关声音，画面/口型/字幕照常。`host.runner` 处于 `discussing/closing` 时接口 409，页面退回 `POST /api/tts/preview` 音频彩排，避免抢现场播报的渲染队列；内嵌编导台不重复渲染。

### 新版编导台隔离彩排

`venv/bin/python scripts/rehearsal_server.py --host 0.0.0.0 --port 18127`，独立状态目录 `test-artifacts/rehearsal/`，不读写 150 正式节目；地址 `https://<host>:18127/console-next.html?rehearsal=1&remote=1`。该实例没有数字人/Avatar 会话，说话/打断/上传音频会返回 409。

### 节目单冲突横幅与幂等保存（2026-12-11）

两个窗口改同一份节目单时，409 横幅现在回答三件事：服务端版本、保存者（409 的 `updated_by`）、本机时间；并在 GET 服务端当前版后按环节 id 比出「对方新增/删除/改动 N 项」再让人选「用服务端 / 保留本地」。同时服务端对**同一会议、同一份内容**的重发（`pagehide` 兜底、重复点击、两窗打出同样改动）改判为幂等：返回 200 + `idempotent: true`，不写盘、版本不涨、不弹横幅；不同内容或不同 `meeting_key` 仍 409。回归 `tests/test_rehearsal_plan.py::RehearsalPlanApiTest::test_identical_content_resend_is_idempotent`、`tests/test_rehearsal_plan_wiring.py::WiringBrowserEvidence::test_two_windows_identical_edit_is_idempotent_and_silent`。

跨窗口同步（`BroadcastChannel 'kunyu.rehearsal-plan.v1'`）：保存成功广播；空闲且没在编辑（无 `dialog[open]`、焦点不在输入框）的页面经页面注册的 `onRemote` 静默换成新版，dirty 页面立刻升级成人工裁决横幅，正在编辑或页面没注册 `onRemote` 时只弹一条提示、**不动版本镜像**（否则会把旧内容当成最新版静默覆盖）。广播只在同一浏览器的标签页之间生效，跨浏览器/跨机器仍靠 409 兜底。挂起在裁决上的修改关页/刷新会被 `beforeunload` 拦一次（`KunyuRehearsalPlan.unsynced()`），裁决完成后不再拦。回归 `tests/test_rehearsal_plan_wiring.py::WiringBrowserEvidence::test_second_window_conflict_stops_and_keep_local_retries_once`（含 A→B 广播收敛、beforeunload 拦截/放行）。

**自动同步会被未提交改动整轮跳过（2026-12-12 实测）**：`kunyu-git-sync.timer` 每 5 分钟 fetch 一次，但只要工作树有**已跟踪文件的未提交改动**，整轮就 `skip: working tree has local changes (N paths)`，既拉不到新提交也不重启——`journalctl -u kunyu-git-sync.service` 里连续看到 skip 就是这个原因。先让写这些文件的会话提交（或确认可提交后由主控提交），再跑 `/usr/bin/python3 -I scripts/git_sync.py --dry-run` 确认变成 `up to date`/`pull`。未跟踪文件（如新的 gate artifact）不挡同步。

**遗留舞台连接会一直挡住自动部署（2026-12-14，issue #309）**：`restart_gate.busy_reason()` 原来只要 `stage.online && avatar.conn=="connected"` 就判 `stage media connected`。实测一个**没人要数字人**（`avatar.desired="disconnected"`）但标签页没关的公网舞台页，能持续保持 `conn=connected` + 心跳 1s 以内；于是 `kunyu-git-sync` 每轮都 `deferred / stage media connected`，远端提交永远不落地，只能人工 `--force`。重启实测代价：页面 1 秒内自动重连、ShowState 回到同一 revision（观众只黑 1–3 秒）。现判据改为**只有 `desired=connected` 才挡**，`desired=disconnected` 视为遗留会话放行；缺失/未知 `desired` 仍保守拦截。回归 `tests/test_restart_gate.py`、`tests/test_git_sync_recovery.py`。同族的 `display.bigscreen=true` 遗留会让首页「和 AI 对话」入口永久隐藏（大屏态不显示私人入口），见 #309。 同理 `stage.viewport.visible` 也只在 `stage.online` 为真时才算观众；页面关掉后留下的 `visible=true`（实测 390×844、心跳 120s 未更新）不再挡部署。

**150 上「改完 ≠ 生效」（2026-12-11 复核）**：本机 `/root/kunyu-app` 就是源码真身，`web/` 静态文件保存即被 8010 直接读取（新开/刷新页面立刻拿到新前端），但 **Python 改动只在 `systemctl restart kunyu-app` 后进内存**；`git push backup main` 对本机是备份，`kunyu-git-sync` 拉到的 `HEAD` 与本地相同时是 `noop`、不会重启。所以本机改完 server/*.py 要自己重启并盯 `systemctl show kunyu-app -p ExecMainStartTimestamp`，不要看 GitHub 版本号就以为已部署。


### 新版已接

播出/待播、上屏/回切、安全画面与长按静音、输出开关（声音/字幕/大屏/录制）、节目形象启用（`/api/avatar/activate`）与音色（`/api/programme`）、文字屏幕资料与演示文稿（`graphic_*`/`deck_back`）、说话/打断/音频上传、运行单面板（`#meetingAgenda`）、上线预检、会议状态、事件日志（`/api/show/audit`）、服务器指标（`/api/admin/metrics`）。

### 画面类型含 PPT（2026-12-10）

新版台编辑单个环节时，「画面类型」新增「演示文稿（PPT）」；按环节添加/选择 PPT、选页送入待播，确认上屏走 `graphic_take`，大屏按 `graphic.program` 显示同一页；播出条 `pgPrev`/`pgNext` 直接发 `graphic_page` 给后台翻页。回归：`tests/test_console_rehearsal.py::test_screen_type_deck_takes_air_and_pages_from_console`、`tests/test_presentation_workflow.py::test_screen_type_deck_goes_to_stage_and_pages_from_console`。

### 新版会议控制（2026-12-10）

工具页「会议主持」卡在开会时显示「下一项」「结束会议」，对应 `POST /api/host/advance`、`POST /api/host/close`（走 `brain.advance` / `brain.close_meeting`）。实测按钮推进 0→1、按钮结束出纪要，纪要含 `[advance]`/`[closing]`。

### 新版文稿/形象/移动端实测（2026-12-10）

生产上传 2 页 PDF 后预览→上屏→翻页→回切→撤下全部 applied；「启用此形象」对当前形象返回 `changed:false` 且不重启渲染；形象切换受模板可渲染限制（当前仅 `tpl_stage_man_illustrated` 可渲染），其余形象会 400，属产品限制。390×844 下工作区与工具页横向溢出 0。

### 音画实测与基线恢复（2026-12-10）

生产从 T13 暖光女主持 + `zh_spark_yanglan` 恢复到批准基线 **T16 `tpl_meeting_room_man` + `zh_meet_m01`**（工具页「呈现基线」可一键恢复）。`tests/tools/av_sync_gate.py --id AVSYNC-COMMERCIAL-20261210B`：**14 PASS / 0 FAIL / 2 REVIEW / 1 SKIP**，frame media offset p50 **-22.9ms**、p95_abs **43.3ms**、drift 61.9ms、slope -3.3ms/min，元素偏移 35ms，丢帧 0，29.35fps；REVIEW 为嘴部包络弱相关与浏览器 rVFC 采样稀疏。门禁注意：`--components` 的 `tts.duration` 有抖动（首跑 17.4% FAIL、重跑 PASS）；`--e2e` 两次均缺 `host_speech.final_to_audio_s` 观测（E2E FAIL），需单独补测后再用于发布门禁。

### 操作员麦克风验收（2026-12-10 用户选择先跳过物理麦）

150 无声卡，物理麦克风只能在操作员机器上跑；步骤与一键证据校验见 `deploy/docs/OP-MIC-CHECK.md`（`scripts/check_meeting_evidence.py`，PASS 退出码 0）。

### 浏览器麦克风实测（2026-12-10）

host.html 用 Chromium 假麦克风（`--use-file-for-fake-audio-capture`，16.96s 片源）走真实 `getUserMedia → /api/host/audio` 链路；`capture=browser`、WS 帧 2261，ASR 转写「鲲语，请问联调验收具体定在什么时候？」，主持 `[answer]` 回应，结束出纪要（抽取模式 llm，失败 0）。片源循环会导致重复转写/重复回答，属假设备副作用。

### 形象切换实测（2026-12-10）

新版台「更换形象 → 启用此形象」把生产从 T04 切到 T16（`/health` 380 帧）再切回 T04（95 帧），舞台保持在线、applied revision 追平；`/api/avatar` 的 `renderable` 只表示“已加载”，模板库形象都可通过 `/api/avatar/activate` 热切换，面板文案已改为「可切换/仅预览」。

### 真实文档资料包（2026-12-10）

用 pandoc 生成 `kb_doc.docx`（含“联调验收定在周三下午三点，张伟负责权限与审计”等事实），`POST /api/kb/upload` 到 meeting_id `mainconf-20261205`；KB ready、3 chunks；新版台检索同一问题返回 `found`，引用 `kb_doc / 时间与分工`，送入预览后 citations 保留。

### 新版纪要入口

工具页「会议纪要」卡直接读 `/api/host/minutes/list`，提供「打开最近纪要」（`/minutes.html?file=<md>`）和「纪要列表」；预检/会议状态/审计也在工具页，打开期间自动刷新。

### 说话/打断的降级

舞台页未声明会话（观众页没绑定会议）时，新版台自动改用 `/api/host/speak`、`/api/host/interrupt`，不会只报 409。

### 播报与画面解耦（2026-12-11）

数字人不在画面上时（整屏资料/PPT `graphic.program.layout=full`，或 program 不在 `avatar_live`/`lower_third`），新版台「发送播报」改走舞台独立音轨 `POST /api/show/stage-audio`（服务端 TTS 合成 + 舞台独立 `Audio` 播放），不再依赖数字人媒体流的音轨；数字人可见时仍走 `say_text` 保留口型。原因：舞台页被遮挡/后台时数字人媒体连接会周期性重建，重建瞬间 `#audio` 没有音源，现场表现为“已发送但没声”。「打断当前播报」会先停这条独立音轨。回归 `tests/test_console_rehearsal.py::RehearsalAgainstRealState::test_say_on_full_deck_uses_independent_stage_audio`。

### 语音提醒弹窗（2026-12-11 改版）

编导台「语音提醒」只在「大屏在线 + 持租约 + 未静音」时可发：文字 ≤320 字走 `POST /api/show/stage-audio` 由服务端 TTS 合成，WAV 直接上传（≤4MB、扩展名 .wav，无字幕）；文字提醒把原稿随 `stage_audio_play` 的 `text` 下发，舞台播放期间用 `showSubtitleCue(text,"鲲语")` 上同文字幕，停止/播完/切换时 `clearSubtitles` 撤下（`captions.off` 时按输出开关隐藏）；`stage_audio_play`/`stage_audio_stop` 必须收到舞台 `started`/`stopped` 的 ACK 才算成功，客户端超时/断连会提示“不要重复发送”或“稍后重试”。租约、大屏在线、静音状态变化时，开着的弹窗通过 `paintStatus` 里的 `window.__kunyuNoticeSync` 实时刷新，不会停在“请先接管播控”。常见错误翻成可执行提示：旧版大屏页回 `unsupported action: stage_audio_play` → 刷新大屏页（index.html）；服务重启导致 `Failed to fetch` → 稍后重试；`提醒已取消/大屏连接已变化` → 播控或大屏连接刚变化，重试。回归 `tests/test_console_rehearsal.py::test_voice_reminder_dialog_end_to_end`；真实舞台页（PPT 不变、数字人断开）解码播放跑 `CHROMIUM_BIN=... venv/bin/python tests/verify_standalone_stage_player.py`（11/11，含字幕；该脚本原先用 `asyncio.timeout`，已补 Python 3.10 shim）。

### 新版全链路实测（2026-12-10，150 生产）

host.html 打开画面后用 wav 片源起真实听会；新版台完成接管→应用待播→上屏（applied 287）→发送播报→打断→安全静音→恢复→停止出纪要。纪要含 ASR 转写、`[yield]` 让话、`[answer]` 主持回应与资料缺口，文件 `meeting_host/minutes/20261210-162236-049120.md`，入口 `/minutes.html?file=20261210-162236-049120.md` 返回 200。

### 说话/打断的前提

要有舞台页声明会话（先开会/连上数字人），否则返回 409「舞台页尚未声明会话」，不是新版台本身的故障。

### 舞台页 / 观众屏（2026-12-10）

`/api/show/ws` 分两个角色——`role=stage` 是唯一写入舞台页（执行命令、回传监视帧、拥有大屏/声音输出，同一时间只认一个）；`role=viewer` 是只读观众屏，收同一份 ShowState 显示名牌/资料/字幕/安全画面，但不执行命令、不报帧、不占舞台位。舞台页离开 5 秒后服务端给观众屏发 `promote`，可见页才去接管；现役页在后台（`viewport.visible=false`）时新可见页可直接接管。`index.html` 被 4008/4009 拒绝后自动转观众屏，不再空白待命。详见 `deploy/docs/PITFALLS.md`。

### 屏幕资料侧栏（2026-12-10 跟随主题 / 浮层玻璃改版）

数字人仍只念 speech-first 摘要，字幕/TTS 不变。**2026-12-10 起跟随主题 + 按“是否遮挡画面”分两种面色**：浮层（默认/`is-over`/大屏/主持全屏）盖在视频上，用半透明烟熏玻璃（深色 `rgba(13,14,18,.65)`、浅色 `rgba(250,251,253,.68)`）+ 16px 背景模糊 + 上沿内高光/大软投影拉开层次（不支持 backdrop-filter 的浏览器自动退回 0.84/0.88 的厚底）；两栏（`is-docked`）、整屏（`is-full`）、手机 sheet 不挡画面，直接用页面自己的面色（`--kt-surface-solid` / `--kt-page-bg`）。**待机海报态例外**：海报（`#videoEmpty` 没有 `.hide`）还在时画面上是整幅品牌海报、没有数字人可让位，`is-docked` 按浮层玻璃呈现（`#videoFrame:has(.video-empty:not(.hide))` 覆盖令牌）。**不要用 `#btnStart` 判断**：连上渲染后按钮先隐藏、海报要等首帧才退场，那段时间正是首页最常被看到的状态。两栏高度**随内容**（早先 `top`+`bottom` 同时固定会撑成满列、4 行表格下留一大片空白）；广播字号按面板宽度 clamp（两栏 15–20px、宽表 14–18px，肩上浮层 15–18px），`is-over.has-wide-table` 加宽到 `min(46%,560px)` / `min(44vw,760px)` 以免第四列被裁。**2026-12-10 视觉改版**：头部去掉全大写英文眉题（Screen material），收成一行四件（标题 / 类型 / 同步状态 / 关闭钮），标题与正文共用同一条左网格线；类型前用 1px 发丝线分隔，不再有第二条状态行。面板 26px 大圆角 + 1px 发丝描边 + 上沿镜面高光 + 大而软的投影；品牌红只留 5px 同步呼吸点和标题下 16×2px 短线（不再有贯穿全高的信号轨）。新资料上屏时头部下沿发丝线亮一次红（`is-updating`），正文按块 40ms 递进入场。`stage-sidebar.js?v=` 同步 bump。令牌 `--ss-o-*`（浮层）/`--ss-s-*`（实体），对比度门禁 `tests/test_index_stage_sidebar.py`（浮层 0.55≤α<1 且正文 ≥7、表头 ≥4.5（α<0.8 必须同时有 backdrop-filter 模糊）；两栏 α=1 且等于页面卡片色；待机下两栏为半透明）。改 CSS 同步 bump `web/index.html`、`web/host.html` 的 `stage-sidebar.css?v=`。

### 会议收尾自动清场（2026-12-10）

`MeetingEndWatcher`（`server/show_routes.py`）每 2s 只读 `host.runner.runner.brain.state`；会议 `closing`→`closed`（或 runner 换/清 brain）后调用 `ShowState.reset_after_meeting()` 撤下 `graphic.program`/`graphic.preview`/`previous_deck`，把 `lower_third`/`qa_card` 退回 `avatar_live` 并下发舞台。`holding`/`emergency_line`/`blackout` 和编导待播画面 `preview` 不动；屏幕资料预览 `graphic.preview` 随会议收尾清空，避免下一场资料面板自动带入旧文本并可一键上屏（#936，回归 `tests/test_show_state.py::test_reset_clears_preview_cross_meeting_without_breaking_same_session_flow`、`tests/test_console_rehearsal.py::RehearsalAgainstRealState::test_meeting_reset_does_not_leak_material_preview_to_next_session`）。舞台刷新/多观众仍从同一份 ShowState 恢复，所以收尾后刷新不会再带出上一场的屏幕资料/名牌。**编导推屏的内容不做“无人控台自动清场”（2026-12-10 用户明确要求）：即使关掉编导台/大屏页，桌面上的名牌与屏幕资料也保留在 ShowState 里，重新打开 `index.html` 照常恢复。**验收 `tests/test_show_state.py::test_reset_after_meeting_clears_material_and_name_card`、`tests/test_show_routes.py::MeetingEndWatcherTest`。

### 连接中只换主持音色（2026-12-11）

2026-12-11 现场反馈：首次上屏把数字人连上后，在「数字人主持」里换主持音色一直不生效。原因有两层：`/api/avatar/activate` 只要舞台保留连接（`avatar.desired=connected`，或 stage online 且 session `conn` 为 connected/connecting）就对**任何**形象/音色变更返回 409「数字人连接保留中」；编导台 `profileWouldInterrupt()` 也在 `!!f.voice` 时提前挡住「确认上屏」，操作员看不到请求、只看到按钮不可点。现在把「换形象」和「换音色」拆开：换音色只重绑媒体会话（服务端保存 `programme_voice` 后走 `_reconnect_stage_after_switch` → `avatar_reconnect`），形象与渲染进程不动，连接保留期间直接生效；换形象仍需先结束会议（409 文案同步改为「请先结束会议再切换形象」）。回归 `tests/test_avatar_programme_pair.py::AvatarProgrammePairTest::test_connected_stage_blocks_face_switch_but_allows_voice_rebind`、`tests/test_console_avatar_choice.py::AvatarChoiceTest::test_live_connection_applies_voice_only_with_stage_rebind`。

### 固定缓存播报「一顿一顿」：音频时钟不能和视频工作共用渲染循环（2026-12-24）

- 现象：固定话术缓存（小泰 `a924-glide-b` 的 audio-only 路径）播报明显变慢/卡顿；生产日志 3.68s 缓存句 notify start→end 拖到 4.988s，同场 live TTS 长句 14.24s→14.230s 正常。页面有声音、字幕正常，但听感一顿一顿。
- 根因：`#843` 让小泰固定台词改走纯音频缓存后，`_run_audio_only` 把 20ms PCM 放进 `_frame_queue`；`#867` 为防止纯音频行没画面触发舞台 10s 看门狗，又在 `_render_audio_first_loop` 每轮循环加了 `_push_stall_video_frame()`。原循环仍用固定 `quit_event.wait(0.02)` 逐帧推音频且无预缓冲，于是 1080p 停顿帧转换、帧源 JPEG tap、队列深度统计等同步开销都叠加到每个 20ms 音频槽上；WebRTC 发送端按墙钟追赶、跳时间戳，表现为卡顿。live TTS 本来就走独立 `_af_pacer_loop` + 0.25s 预缓冲，所以正常。
- 修复/约定：**任何 audio-only / 缓存 / 兜底 PCM 都必须经 `RemoteMuseAvatar.enqueue_audio_only_pcm()` 进入 `_af_pacer_loop`（墙钟 20ms + lookahead 预缓冲）；禁止在渲染循环里用固定 sleep 给音频定时，也禁止在音频 20ms 循环里做视频编码/解码/tap 等同步重活。** `_render_audio_first_loop` 仅负责视频/标记；残余旧队列路径用 legacy 同款绝对 deadline 纠偏。`_af_pacer_loop` 对 `_af_direct_audio` 跳过首帧渲染保留。
- 证据与回归：生产部署 `1f3737a` 后 1.92s 缓存句实测 56.697→58.598=1.901s，3.68s 句 10.253→13.898=3.645s；隔离 Chromium 抓取对齐漂移 ±75ms→±10ms。回归 `tests/test_remote_m150.py::AudioOnlyPacerPacingTest`（慢视频 12ms/帧下仍按 pacer 预缓冲 ~0.75s 推完 1s 音频并保持 20ms 节奏）；静态规则 `scripts/rules_gate.py::check_audio_pacing` 防止 audio-only 回退到固定 `wait(0.02)` 或绕过 pacer。
- 教训：`#867` 只测了“画面不断 + 有声音/音频能量”，没测“音频时长/节奏”，所以把音频拖慢 35% 也能全绿。以后改 `_render_audio_first_loop` / `_push_stall_video_frame` / 帧源 tap 时必须抓一段真实音频，断言 notify span ≈ clip 时长（≤1.05×）且音频队列有预缓冲，而不能只看有没有声音。
