# 鲲语 AI 会议主持 — Agent 交接说明

> 本文件面向接手本项目的任意 agent。只写可执行事实与命令；当前状态以文中日期 + 实际核查为准。
> 最后核对：2026-12-08。当前发布：**v0.2.0**（git tag `v0.2.0`；发布说明 `deploy/docs/RELEASE-0.2.0-PLAYBACK-20261206.md`）；2026-12-08 发布前准备/话音同步验收见 `deploy/docs/RELEASE-PREP-20261208.md`。
> 模块职责、成员清单与上下游：`docs/MODULE-MAP.md`（L2 模块地图，2026-12-07）。

> 首次处理故障：先按[故障排查与验收手册](docs/AGENT-TROUBLESHOOTING.md)记录反例、判据和放行证据。

## 1. 部署拓扑（当前）

- **源码唯一真身（2026-12-09 起）**：**150 上的 `/root/kunyu-app`**（git，main）。Windows `D:\agent\kunyu-ai-host` 已退役，不再作为发布源，也不再从它覆盖 150；改动直接在 150 仓库提交并推送 GitHub。
- **GitHub**：`https://github.com/dcn-autotest-team/kunyu-ai-host`（main）。150 的 `backup` 远端已可用（2026-12-09 实测 `git push backup main` 成功）。
- **主部署：150 服务器**（`ssh kuntai` = root@192.168.41.150）
  - 应用：`/root/kunyu-app`，systemd `kunyu-app.service`（Restart=always），HTTPS **8010**
  - 渲染：`/root/musetalk-poc`，systemd `musetalk-render.service`，卡 6，`0.0.0.0:18830`
  - TTS：`127.0.0.1:8002`（Qwen3-TTS，当前默认音色 `zh_meet_m01`）。音色库 **16**：现行种子 15（meet 3 / fleurs 4 / spark 7 / f5 1）+ 用户克隆 `yanwh` 1；`zh_female_ref1` 已于 2026-12-09 删除（备份 `/root/kunyu-backups/tts-voices-20261209/`），f03/f04/m02/m03/m04/test_low 退役。`yanwh` 参考音已从 speaker embedding 还原并写入 `data/voice-seeds/user-clones/`，容器重建后 `seed_voices_8002.py` 可恢复全部 16 个；审计用 `seed_voices_8002.py --dry-run --json`（`deploy.sh verify` 的 `voice_library` 同源）。**音色可选≠已缓存**：固定话术缓存按 avatar×voice，当前节目音色 `zh_fleurs_f02` 为 0 条，详见 `deploy/docs/VOICE-CACHE-MATRIX-20261209.md`。
  - ASR：Qwen3-ASR `127.0.0.1:8001`（vLLM，主持链路 `HOST_ASR_BACKEND=qwen3`）；`host/hybrid_asr.py` 在 8001 不可达/连续失败时切换到 `18800` SenseVoice → SenseTime → 本地 funasr。Qwen3 14 段 fixture CER **1.47%**（SenseVoice 3.68%）、E2E 转写 **0%**、live miss 2.095s。
  - LLM：`127.0.0.1:18010/v1`（qwen4-35b，卡 4，**LLM_DISABLE_THINKING=1**；上下文 131072，主持问答截断 12000 字符）
  - 访问：`https://192.168.41.150:8010/host.html`（自签证书，浏览器首次需信任）
- **本机 8010**：仍保留为回退（本机 4090 + 本地 musetalk），在用户确认 150 稳定前不要停。

## 2. 代码同步（历史流程，2026-12-09 起停用）

> **不要再用本节流程。** 发布源已改为 150 本地 `/root/kunyu-app`；`scripts/sync-150.sh` 会把旧工作树覆盖到 150，属于回退风险，除非用户明确重新授权。150 直接 `git commit` 后 `git push backup main` 即可。

150 不能认证 GitHub（私有仓库），因此用“本地提交 → SSH archive 覆盖”的单向同步：

```bash
# 1) 本地先 commit（同步只取 git HEAD，未提交改动会被拒绝）
git add <files> && git commit -m "..." && git push origin main

# 2) 同步到 150：自动写 VERSION、重启、健康检查（已一致则跳过）
bash scripts/sync-150.sh

# 只检查是否一致（不一致退出码 1）
bash scripts/sync-150.sh --check

# 版本号一致也强制覆盖 / 只同步不重启
bash scripts/sync-150.sh --force
bash scripts/sync-150.sh --no-restart
```

脚本行为与边界：
- 覆盖 `/root/kunyu-app` 的代码文件，**排除** `config.yaml`、`.env`、`certs/`、`data/`、`meeting_host/`、`venv/`、`logs/`（这些是 150 部署专属，不能被仓库版本冲掉）。
- 覆盖后写 `/root/kunyu-app/VERSION` = 提交号；重启 `kunyu-app.service`；轮询 HTTPS `/api/host/status` 直到 200，并确认 `systemctl is-active`。
- **不要直接在 150 上改代码**：下一次同步会覆盖。要改就改本地仓库，提交后同步。
- 若改了 `config.yaml` 的**结构**（新增配置项），需要手工在 150 的 `/root/kunyu-app/config.yaml` 补对应键（同步不会覆盖它）。

核对三处一致：

```bash
git -C D:/agent/kunyu-ai-host rev-parse HEAD
ssh kuntai 'cat /root/kunyu-app/VERSION'
# 期望三者相同（GitHub main 用 git ls-remote 或网页核对）
```

## 3. 150 运行时要点（踩过的坑）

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
- **屏幕资料侧栏（2026-12-07，2026-12-08 改为广播图形层）**：`index.html` 常态页 + 大屏 `#bigscreenSidebar`、`host.html` 全屏 `#hostStageSidebar` 显示结构化资料（Markdown 表格/框线图/代码）原文与 KB 引用。**2026-12-08 起默认由 Show Control 的 `graphic` 驱动**：编导台「屏幕资料」源（`graphic_preview` → `graphic_take` → `graphic_clear`/`graphic_page`）是唯一上屏路径；资料常驻、不自动消失，`layout=side` 为 62/38 两栏（数字人左、资料右，视频不缩尺寸），另有 `over_shoulder`/`full`；一页 6 行（视口矮时 3–5 行）自动分页、表头重复。`host_log`（1.5s 轮询）与 DataChannel `_display_text` 仅在 `?show_control=0` 回退时自动上屏；chat/TTS 分段永不进资料层（服务端 `_display_partial`）。数字人仍只念 speech-first 摘要，字幕/TTS 不变；解析/分页 `web/assets/js/stage-sidebar.js`（`paginateBlocks`，Node 测试 `tests/test_stage_sidebar_js.py`）、样式 `web/assets/stage-sidebar.css`、舞台验收 `tests/test_index_stage_sidebar.py`、编导台验收 `tests/test_console_graphic.py`、ShowState 验收 `tests/test_show_state.py`。
- **编导台视觉基线（2026-12-07 用户选定 / 2026-12-08 已合并）**：用户选定 **S1 深空控制台**，已合并到真实 `/console.html`。方向：科技演播室、常暗监视墙、信号源机架、HUD、切播台（FTB/PANIC 按住）、运行单、事件日志、帧跟踪；KUTAI 红白灰主题不变，**不要回退到 v2 卡片仪表盘**。S2/S3 未选。编导台里的现场字幕/弹幕 feed 已删除（`captionFeed`/`captionCount`/`renderCaptions` 移除），舞台端字幕开关保留。第二轮专业审计（2026-12-08）：HUD 分辨率/REC/帧龄/P95/信号状态接真实 state，去掉 `1080P50`/`m02`/假队列/随机音平/随机帧迹；抽屉焦点/Escape、1440×900 高度、离线暂停动效。第三轮可读性/操作流（用户反馈“字体不清晰、操作不易用”）：正文 15px、提示 12.5px、信号名 14px、输入 14px；切播台 4 步状态条、动态“下一步”、无文案源直接应用预览、草稿关闭后可继续编辑、不可执行的 TAKE/PANIC 变灰、PGM/右轨 LIVE 跟随真实状态。门禁 `CONSOLE-S1-UX-20261208`：26 PASS / 3 SKIP / 0 FAIL（旧 `CONSOLE-S1-LIVE-20261208` / `CONSOLE-S1-OPT-20261208` 保留历史）。详见 `deploy/docs/CONSOLE-S1-20261208.md`（§8–§9）、`deploy/docs/CONSOLE-VISUAL-DIRECTION-20261207.md`。
- **本机 8010 启动**：`powershell -ExecutionPolicy Bypass -File scripts/start_windows.ps1 -AvatarId a36 -Port 8010`；若系统代理开启，确保 `NO_PROXY` 含 `192.168.41.150` 与内网网段（脚本已补）。

## 4. 验收命令

```bash
# 150 应用与版本
ssh kuntai 'systemctl is-active kunyu-app musetalk-render; cat /root/kunyu-app/VERSION'
# 150 状态（HTTPS）
curl -k -sS https://192.168.41.150:8010/api/host/status
# 渲染服务
curl -sS http://192.168.41.150:18830/health
# 管理后台监控（负载/链路/会议）
curl -k -sS https://192.168.41.150:8010/api/admin/metrics
# 本机回退
curl -sS http://127.0.0.1:8010/api/host/status
```

真实会议验收：浏览器打开 150 的 `host.html` → 打开画面 → 收音设置选电脑声音 → 开始听会（共享屏幕并勾选音频）→ 说话看转写/主持回应 → 结束出纪要。录屏/录音文件在 150 的 `data/record/`。

## 5. 回滚

- 回退到本机演示：浏览器改开 `http://127.0.0.1:8010/host.html`（本机 8010 仍在跑）。
- 停 150 应用：`ssh kuntai 'systemctl stop kunyu-app'`；恢复：`systemctl start kunyu-app`。
- 代码回滚：本地 `git revert <commit>` → 提交 → `bash scripts/sync-150.sh`（会重新覆盖并重启）。
- 注意：同步不会恢复数据（纪要/KB/admin.db），数据回滚需单独备份。

## 6. 协作纪律

- 同一时间只允许一个写入者对 `D:\agent\kunyu-ai-host` 的代码文件负责；发现他人未提交改动先保留、不覆盖。
- 不动 150 上他人的服务/容器/卡（卡 0–5 有 ASR/TTS/llm35b；卡 6 是本项目渲染；卡 7 目前有他人 TTS `18816`（vLLM），不要擅自回收/切分）。
- 改动先提交再同步；生产变更一次一个执行者，不在会议进行中重启。

## 7. 一键部署包（Agent 入口）

- **入口**：`deploy/agent/deploy.sh`；**契约**：`deploy/agent/contract.json`（Agent 只解析这个）。
- **文档**：`deploy/docs/AGENT-DEPLOY.md`（一键步骤）、`RUNBOOK.md`（现网运维）、`MODEL-IMAGE-MANIFEST.md`（权重/镜像/端口）、`PITFALLS.md`（踩坑/证据/回滚）、`PORTABLE-BUNDLE.md`（另一台机器搬运/时间）、`NPU-PARTITION.md`（vNPU/共卡实测与限制）、`CAPACITY-PLAN.md`（4卡+KB/RAG/MinerU 规划）、`ASR-ACCURACY-LONGRUN.md`（收音准确率/长稳实测）、`HANDOFF-20261205.md`（未闭环风险/门禁缺口）、`HANDOFF-PERF-20261205.md`（性能基线/优化直测/未闭环风险）、`HANDOFF-20261205-ONECLICK-CAPTURE.md`（外挂采集一键/无感链路：端口/竞态/接管/自动开始/开机自启）、`EXPERIENCE-HANDOFF-20261205.md`（体验优化合并/踩坑）、`TODO-20261205.md`（未完成项）、`VOICE-LIBRARY-TODO-20261205.md`（音色库/主持音色遗留）、`TODO-CLOSEOUT-20261205.md`（统一收口）、`TODO-MASTER-20261205.md`（**唯一执行清单**：全部 TODO 去重/有效性分析/优先级）、`RELEASE-0.1.0-20261205.md`（初始版本发布说明/证据/已知限制）、`RELEASE-0.1.1-20261206.md`（补丁版本：文本保真/种子脚本/显示名）、`RELEASE-0.2.0-PLAYBACK-20261206.md`（**播放性能版发布说明/一键部署/回滚**）、`PLAYBACK-SMOOTH-20261206.md`（播放卡顿修复/实测/门禁）、`PERF-ROOTCAUSE-20261206.md`（端到端根因 R1–R8/修复清单）、`BASELINE-CHANGE-20261206-V2.md`（v2 1080p render 基线变更）、`BASELINE-CHANGE-WAVE-M01-20261206.md`（m01 候选对照，未签核）、`AVATAR-WAVE-DEPLOY-20261206.md`（v2 形象切换/回滚）、`TTS-VOICE-ASSETS-20261206.md`（克隆音色备份/恢复）、`EXTERNAL-PATH-TUNNEL-20261205.md`（临时外网隧道/同源 TTS）、`DIRECTOR-CONSOLE-20261206.md`（v0 编导台/客屏/旧控制通道）、`SHOW-CONTROL-20261206.md`（**v1 权威演出控制面/租约/Preview-Take-Panic/验收**）、`STAGE-MULTIVIEW-20261207.md`（**一个节目多观众/刷新续接/多屏验收**）、`PLAYBACK-AVSYNC-30FPS-20261207.md`（**音画首帧屏障/30fps/渲染与浏览器实测**）、`OPTIMIZATION-BACKLOG-20261208.md`（**60fps/插帧/BATCH 实验结论与做不了的项**）、`RELEASE-PREP-20261208.md`（**发布前准备/话音同步验收/阻断与证据**）、`BASELINE-CHANGE-20261208-RENDER-30FPS.md`（**30fps/T16 render 基线变更，APPROVED 2026-12-08**）、`AVSYNC-BLUR-ROOTCAUSE-20261208.md`（**嘴型/清晰度根因：8 帧解码队列、长句 lead、慢 TTS 预缓冲、resync 门禁盲区、1 Mbps H264**）、`VOICE-CACHE-MATRIX-20261209.md`（**音色库 16 口径/固定缓存 avatar×voice 矩阵/审计命令**）、`GAPS.md`（未闭环项）。
- **v0.2.0 发布补充（2026-12-06）**：`BASELINE-CHANGE-20261206-V020.md`（m01 TTS 基线采用/证据）、`optimization/voice_ab/voice_ab_signoff.json`（f03 vs m01 A/B sha256）、`tests/baseline/gates/RELEASE-0.2.0/`（dry-run、cache 9/0 与 8/1 原始证据）。
- **只读体检**（不改变现网）：
  ```bash
  ./deploy/agent/deploy.sh preflight --json
  ./deploy/agent/deploy.sh verify
  ./deploy/agent/deploy.sh status --json
  ```
  150 现状：`preflight` 用测试状态目录验证 `missing=[]`（wave/m01/缓存/1.92 检查生效），仅旧栈端口 `warn`；`verify` 5 个端点全 200，`voice=zh_meet_m01`、`cache=18 clips`。另一台服务器实机 `up` 未跑。
  一键入口：`./deploy/agent/deploy.sh bootstrap --profile full --assets /srv/kunyu/bundle`；先 `--dry-run` 只预览。
- **不要在当前 150 直接 `up`**：8010/8002/18010/18800/18830 被现网 systemd/容器占用；`up` 前必须人工确认停旧栈，见 `AGENT-DEPLOY.md` §5。
- **Docker 目标**：`deploy/docker/compose.yaml`（profiles `full/core/tts/llm`），app/asr/render 由 Dockerfile 构建；权重挂载不烘镜像。
- **Compose 预演（2026-12-04 17:20）**：Compose v5.8.1 已装；`config` full/core 通过；`kunyu-app:demo`（25.5GB）、`kunyu-asr:demo`（24.4GB）、`kunyu-render:demo`（24.8GB）已构建。`compose.rehearsal.yaml` 在 18001/18000 用过**生产 tag** 拉起 app+asr，均 healthy；browser E2E 512 帧/max gap 32ms；UI 通过。ASR 曾因 otel-api 1.46 与 FastAPI 冲突，pin 1.45.3 修复。镜像构建已改为**包内 wheelhouse + `--no-index`**，Compose 二进制也已打包（不再现场下载）。render 容器已在**卡 7 蓝绿实跑**（18930，warm 10.56s→3.2s；必须挂可写 kernel_meta）；app+asr+render 三容器 E2E 通过。tts/llm 容器仍受卡 2/4/5 限制，full `up` 未执行。不要切换现网 8010。

- **模型**：`deploy/models/export-current.sh` 默认 copy（Docker bind mount 不能用 symlink）；LLM 权重单独挂 `KUNYU_LLM_MODELS_DIR`。
- **冻结**：演示前不要跑 `sync-150.sh`、不要开第二个页面/回归测试；快照 `/root/kunyu-backups/kunyu-demo-snapshot-20261204-1612.tar.gz`。

## 8. 性能基线门禁（强制）

> 细则见 `deploy/docs/BASELINE-POLICY.md`；本节只写必须遵守的结论。

- **受管改动**：`host/`、`tts/`、`avatars/`、`server/host_routes.py`、`server/routes.py`（`/human`）、`config.yaml`/`.env` 的 TTS/LLM/render/host 键、`meeting_host/cache/` 的 clip/key、渲染/TTS/LLM/ASR 服务的模型/镜像/vLLM flags/systemd/drop-in，以及任何主持文本/音色/avatar 变更。
- **唯一基线（2026-12-08 起）**：`tests/baseline/20261208_t16_30fps/{asr,tts,llm,render,e2e}.json`。render 为当前生产形象 `tpl_meeting_room_man`（T16）**30fps** 实测：4.0s 输入 120 帧，`latency_s.p50` **2.1759–2.1932s**，单帧 **18.1–18.3ms**（旧 25fps 基线 1.8985s/100 帧/18.99ms）；asr/tts/llm/e2e 复制自已批准的 `20261206_m01`。E2E 阈值不变：A 全缓存 final→audio 0.5s、opening 0.5s；B 缓存 miss final→audio 3.2s、opening 0.5s。2026-12-08 实测：A final→audio p50 **0.437s**、opening **0.276s**；B live miss **2.329s**、opening **0.300s**；miss 为指定 KB 答案 `联调验收定在周三。`。旧 `20261206_m01` 保留为 **25fps 历史对照/回滚基线**；`20261208_t16_30fps` 的采用见 `deploy/docs/BASELINE-CHANGE-20261208-RENDER-30FPS.md`（APPROVED 2026-12-08）。跑 gate 传 `--baseline tests/baseline/20261208_t16_30fps`。
  - **30fps / T16 基线为何变更（2026-12-08）**：旧 render 基线是 `wave_stage_man` 25fps（4s/100 帧，p50 1.8985s）；当前产品 T16 30fps（4s/120 帧，p50 2.1759–2.1932s）。同一段音频多 20% 帧，总延迟 +15%，但单帧 18.1ms **快于** 旧 19.0ms。用旧基线会因 `render.fps_tolerance`（30 vs 25）和总延迟 FAIL；新基线下 `COMPONENTS-T16-30FPS-20261208` 全套 PASS（tts WARN）。T16 固定缓存已于 2026-12-08 重建 10 条 30fps/m01 clip（否则 E2E-A 必 miss）。
- **必须过五道门**（缺一不可，任何一项 FAIL 不得提交/同步/上线）：
  1. `scripts/optimization_gate.py --dry-run --baseline tests/baseline/20261208_t16_30fps`
  2. `--unit-only --baseline tests/baseline/20261208_t16_30fps`
  3. `--components asr,tts,llm,render --baseline tests/baseline/20261208_t16_30fps`
  4. E2E-A 全缓存：`--e2e --target-final-audio 0.5 --target-opening-audio 0.5 --baseline tests/baseline/20261208_t16_30fps`
  5. E2E-B 缓存 miss（隔离实例，移除指定 KB clip）：`--e2e --target-final-audio 3.2 --target-opening-audio 0.5 --baseline tests/baseline/20261208_t16_30fps`
- **证据**：每次改动必须附 `tests/baseline/gates/<id>.GATE.md`（0 FAIL；SKIP 必须写明原因）；没有 gate artifact 的改动视为未验证。
- **禁止**用预计/TP1 推算 TP2/模拟管线/单次最快值更新基线；只接受直接实测。环境被 live meeting 或他人 NPU 占用时，报告 blocker，不得用推算值。
- **换音色/换模型**：额外跑 `--tts-profile matcha_zh_baker`（当前 gate 只支持 `prod_qwen`/`matcha_zh_baker`；f03 等新音色需先扩展 profile 或走 BASELINE-CHANGE），并需要 `optimization/voice_ab/voice_ab_signoff.json`（用户批准 + A/B WAV sha256）；signoff 只豁免旧音色相似度，**不豁免 CER/时长/gap**。m01 已按 `BASELINE-CHANGE-20261206-V020` 迁移 TTS 基线，signoff 见 `optimization/voice_ab/voice_ab_signoff.json`，不启用 matcha voice-change 模式；f03 旧基线保留历史对照。
- **阈值/基线变更**：必须单独提交 `deploy/docs/BASELINE-CHANGE-<date>.md`（旧/新阈值、方法、样本量、证据、影响、批准人）；禁止改松阈值让改动通过。旧基线保留。
- **演示冻结**：演示前不跑 sync、不重启 8002/18010/8010、不开第二页面、不跑回归；演示后按 `deploy/docs/OPTIMIZATION-DECISIONS-20261205.md` 决策矩阵统一判断。

