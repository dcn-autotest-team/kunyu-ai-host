# kunyu-app 模块地图（L2）

```
level: L2
parent: /root/kunyu-app/AGENTS.md
覆盖: 顶层模块 + host/server/tts/avatars/event_host/streamout/capture_app/utils 成员
最后核对: 2026-12-11 · VERSION v0.2.0
```

面向接手本项目的 agent：读这一份即可建立局部心智地图。只写此刻真实结构；部署、同步、门禁与回滚在 `AGENTS.md`。

## 主链路（一次会议的数据流向）

```
浏览器麦克风/系统音频
  └─WS /api/host/audio→ server/host_routes.py
                          └→ host/runner.py
                              ├→ host/hybrid_asr.py → 8001 Qwen3-ASR
                              │    失败→ host/failover_asr.py → 18800 SenseVoice → 商汤 → host/local_asr
                              ├→ host/brain.py（议程状态机 + 主持话术）
                              │    ├→ host/llm_pool.py → 18010 qwen4-35b
                              │    ├→ host/kb/（知识库检索）
                              │    ├→ host/floor.py（话权）+ host/bargein.py（打断）
                              │    └→ host/minutes/（纪要生成与落盘）
                              ├→ tts/omnitts.py（8002 主音色）
                              │    降级→ tts/kuntai.py（18802 → 商汤 → Edge）
                              │    └→ tts/voice_switch.py（换音色需操作者确认）
                              └→ avatars/remote_m150_avatar.py（18830 MuseTalk，固定话术走 fixed_cache）
                                    └→ server/webrtc.py → 浏览器 /offer /whep
```

## 模块一览

| 模块 | 职责 | 上游调用者 |
|---|---|---|
| `app.py` / `registry.py` / `config.py` / `llm.py` | 应用组装、插件注册表、配置加载、LLM 客户端 | systemd ExecStart |
| `host/` | 主持运行时：收音→转写→主持决策→出话→出纪要 | `server/host_routes.py` |
| `server/` | HTTP/WS 路由、WebRTC 会话、控制面、监控与后台接口 | `app.py` |
| `tts/` | 语音合成插件族与降级链、语音化文本规范化 | `host/brain.py`、`avatars/remote_m150_avatar.py` |
| `avatars/` | 数字人渲染接入、固定话术音视频缓存 | `host/runner.py`、`app.py` |
| `event_host/` | 大会事件包（附加式：事件、观众问答、复盘） | `server/*`、`host/brain.py` |
| `streamout/` | 输出目标：WebRTC / RTMP / 虚拟摄像头 | `app.py` |
| `capture_app/` | Windows 外挂采集客户端（麦克风 + WASAPI 回环 + AEC） | 独立进程，推 `/api/host/audio` |
| `utils/` | 日志、商汤客户端、LLM 兼容件、会议追踪、音频与图像工具 | 全仓（71 处 logger、17 处 registry） |
| `web/` | 页面与前端脚本 | 用户浏览器 |
| `scripts/` | 性能门禁、基准测量、音色种子、150 同步、本机启动、磁盘归档/清理（`archive-optimization-cleanup.sh`、`storage_ops.py`） | 人 / CI |
| `tests/` | 单测与门禁工具（240+ 个顶层测试文件 + `tests/tools/` 10 个门禁脚本） | 人 / CI |
| `deploy/`、`deploy150/`、`optimization/` | 一键部署包、150 一次性改造脚本、优化实验资产 | 人 |
| `data/`、`meeting_host/`、`logs/`、`certs/` | 运行数据：admin.db、纪要、缓存、KB、自签证书 | 运行时写入 |

## 成员清单（一文件一行）

### 顶层入口

```
app.py                       aiohttp 组装：路由、静态、transport/avatar/model 选择
registry.py                  插件注册表：按名字注册 TTS / avatar / output
config.py                    config.yaml 读取与默认值
llm.py                       LLM 客户端（OpenAI 兼容）
```

### host/ · 主持运行时

```
runner.py                    会话生命周期：收音→ASR→brain→avatar，WAV/回环两种源
asr_errors.py                开局 ASR 不可达的分类错误与中文提示（#934）
brain.py                     议程驱动主持大脑：转写进、主持话术出（最大单文件 89KB）
closing_lines.py             收尾话术模板唯一源（#425）：分支口径 + 固定台词种子覆盖
hybrid_asr.py                Qwen3-ASR 主 + 既有降级链的包装，含主恢复探测
failover_asr.py              150 SenseVoice → 商汤 VAD → 本地 funasr 三层降级
qwen_asr.py                  Qwen3-ASR 后端：与 KuntaiASR 同切句，OpenAI 式 HTTP
kuntai_asr.py                150 ASR 客户端：本地能量 VAD + /asr（sensevoice-int8）
local_asr.py                 进程内 funasr，走 /api/asr WebSocket
vocab.py                     会议术语表（#324）：全局 + 会级 JSON，ASR 请求字段 hotwords 与 KB 查询同义词
translate.py                 双语字幕增量翻译（#328）：复用 3425 LLM、术语表锁定译法、词表版本缓存、200 句/场、3 次失败熔断 60s
sensetime_asr.py             商汤 VAD 分段识别 WebSocket（seed-asr-2.0）
recovery_probe.py            单向降级后的周期性恢复探测（主链路回切用）
engine_health.py             引擎可达性：按 HOST_ASR_BACKEND 探生效后端（#233 共用实现）
tts_probe.py                 会前出声探针：真合成一小段，端口通但引擎已死时判失败
floor.py                     纯状态机：主持人话权判定
bargein.py                   停顿探针打断：区分回声与人声
diarize.py                   在线说话人分离（一次一句的主持音频）
turn_detector.py             Smart Turn v3.2 判句尾
smart_turn_features.py       纯 numpy 的 Whisper 式 log-mel 特征
audio_capture.py             Windows WASAPI 回环 / WAV 喂入
llm_pool.py                  LLM 端点池：两级熔断、调用内跨端点切换、惰性重探
last_chat.py                 最近一次编导台 chat 回答的落盘缓存
speech_first.py              语音优先摘要：先说结论再给细节
kb/answer.py                 KB 命中后的应答组织
kb/base.py                   知识库抽象基类
kb/local_pack.py             本地知识包检索
kb/openviking.py             OpenViking 检索接入
kb/pack_db.py                知识包索引库（kb_chunks 的 pack/memory 两分区）
kb/memory.py                 会议记忆（#332）：会后沉淀、两路召回、软删/恢复
kb/refusals.py               拒答问题台账（#344）：按 meeting_id 去重落库与只读查询
kb/relevance.py              编导查资料与主持问答共用的证据筛选
minutes/engine.py            纪要生成编排
minutes/director.py          会议内编导检查点：不启动主持、不抢租约、不回放
minutes/extractor.py         从转写抽摘要与待办
minutes/prompts.py           纪要提示词
minutes/schema.py            纪要结构校验
minutes/store.py             纪要落盘与检索（meeting_host/minutes）
minutes/timebase.py          会议时间口径（#435）：库内 UTC 写入、历史 CST/UTC 混排一次性推断
minutes/meeting_titles.py    只读读取会议注册表标题（#380：目录/分享按 meeting_id 合成）
minutes/actions.py           纪要待办的人工负责人/截止/状态覆写 + CSV 导出（#326）
minutes/doc_ref.py           场次标识：actions 的 `file=` 校验（#390，纯 stdlib）
minutes/summarizer.py        摘要器
minutes/wav_rehearsal.py     显式授权的本机 WAV 试跑：同一音频按样本时间绑定转写与匿名分组（#330）
```

### server/ · 路由与媒体层

```
host_routes.py               主持控制 API：start/stop/status/speak/interrupt/audio WS/feed/minutes/voices
wav_rehearsal_routes.py      默认关闭的私有 WAV 试跑分支：现有控制授权、使用声明、文件/并发限制
wav_rehearsal_worker.py      本机 WAV 试跑独立子进程：有界协议、模型预检、父进程控制超时与回收
                             以及换音色确认 POST /api/host/tts-voice-switch
routes.py                    基础路由：/offer、/whep、/sse、/human、/record、/is_speaking 等 + 静态
static_artifacts.py          静态文件保护：主站/活动页/彩排不发布备份和临时文件（盘点：python scripts/rules_gate.py --only static_artifacts）
static_dir_routes.py         目录入口：有 index 的目录（/tts、/tts/）301 到 index.html，否则仍 403
webrtc.py                    PeerConnection 与轨道收发
rtc_manager.py               RTC 实例管理
session_manager.py           会话表：同一时间一个活跃页面
show_state.py                演出控制面 v1 权威状态机：revision/租约/幂等/审计（55KB）
render_health.py             渲染健康归一化：合并 ProgramSupervisor 探活与会话 render_status，供预检/快照/status 透出（#924）
speech_health.py             语音/合成健康归一化：进行中会议读取 tts.status，供预检/快照/status 透出（#923）
frame_source.py              服务端帧源兜底：渲染线程旁路最新帧 + 形象包待机静帧（舞台无回传时喂 /api/show/frame）
frame_ws.py                  低带宽推流：/api/show/frame/ws 以最高 30fps 推 640×360 JPEG（按帧 ts 去重、编码共享；无帧源 4404 no_frame_source）
show_audio.py                无 TURN 兜底：/api/show/audio WS 推送本场 20ms PCM（渲染旁路，非二次合成；不替代 WebRTC）
rundown_start.py             显式开场：核对当前租约、彩排版本、现役大屏和节目会话；单次确认、只读核对
rundown_advance.py           节目单单步串场：精确会议与环节、主舞台画面回执、主持推进防重播
show_routes.py               控制面 HTTP 与 WS 路由
stage_client_header.py       舞台脚本客户端的来源声明：X-Kunyu-Stage 判据（#428，纯 stdlib）
auth_middleware.py           统一鉴权：/api/host/* 与 /api/admin/* 的令牌中间件
director_resume_routes.py    编导台返回通道：与通用 show 命令缓存分开
director_resume_store.py     运行级编导返回凭证（存 KUNYU minutes SQLite）
control_routes.py            编导台 /console.html 的服务端控制通道
meeting_registry.py          会议实例注册表
meeting_routes.py            会议实例生命周期 API（/api/meeting/*）
meeting_reconcile.py         登记记录孤儿对账：runner 已停/换场/进程启动时收盘（#261）
share_token.py               单场纪要分享令牌：HMAC 签发/校验、过期、expires_days 预设（1/7 天，上限 7 天）
share_registry.py            分享注册表（#323）：token hash 登记、单条撤销、访问计数；独立 SQLite meeting_host/minutes/share_links.db
meeting_session.py           活跃会议的编导私有数据；不控制舞台
rehearsal_plan.py            彩排节目单持久化（按 rundown_id 存取 plan/version）
template_store.py            会议模板持久化（#338）：data/templates/<uuid4>.json，只存环节/时长/要点
template_routes.py           会议模板 API（#338）：GET/POST /api/templates、GET /api/templates/{id}
history_routes.py            会议历史只读 API（/api/history/meetings、单场纪要）
minutes_actions_routes.py     纪要待办 API：GET/PATCH /api/host/minutes/actions + CSV（#326）
archive_routes.py             会议归档包（#340）：GET /api/host/minutes/archive，zip 流式下载 + README 缺件说明
archive_ids.py               归档 meeting_id 解析（#427，纯逻辑免 aiohttp）：语法净化 + 拒绝共享键 default（400 meeting_id_default）
cue_voice.py                 环节音色选择、授权校验与主题匹配
programme_routes.py          节目设置 API
studio_routes.py             HTTPS 音色管理同源接口，固定连接本机 Base 服务
voice_design.py              独立模型生成试听样音，入口 /api/tts/design，不写节目或音色库
fixed_cache_routes.py        固定台词缓存状态与异步手动预热 API（#346，/api/show/fixed-cache*）
prewarm_agenda_routes.py     开始听会/彩排时预热接下来 N 项固定台词（#615，/api/show/prewarm-agenda）
tts_ab_routes.py             音色 A/B 样本刷新持久化（#446）：POST /api/tts/ab/refresh + 轮询，只调 8002
programme_state.py           节目级设置：下一次打开/重连画面生效
program_supervisor.py        节目渲染健康巡检：渲染恢复时重建舞台媒体会话
admin_metrics.py             管理后台监控采集：主机/NPU/五条链路
metrics_store.py             监控历史与时序存储
metrics_params.py            metrics/history 查询参数校验：非法即 400，不回默认窗口
monitor_routes.py            监控 API + 后台采样
client_abort.py              客户端断开日志降噪：断开类 WARNING，真错误仍 ERROR
parse_errors.py              解析层畸形请求（#524）：400 JSON + 单行 WARNING，不回显解析器原文
probe_manager.py             后台链路探针
kb_routes.py                 会议知识库 HTTP API
kb_brief_routes.py           会前 Brief 只读 API：GET /api/kb/brief（资料简报 + 文档清单，不写盘）
kb_memory_routes.py          会议记忆管理 API（#332）：GET /api/kb/memory、软删/恢复、结构化写入
kb_open_question_routes.py   拒答问题清单只读 API（#344）：GET /api/kb/open-questions
vocab_routes.py              术语表 API（#324）：GET/PUT/DELETE /api/vocab（全局 + 会级覆盖）
translate_routes.py          双语字幕翻译 API：POST /api/host/caption/translate（#328）
minutes_lang_routes.py       会后双语纪要：GET /api/host/minutes?lang= 的最内层中间件（#328 后半）
public_minutes_lang_routes.py 公开分享纪要译文：GET /api/public/minutes/{token}?lang= 中间件（#328）
deck_routes.py               PPT/演示文稿转换：只有展平页离开任务沙箱
show_materials.py            编导私有只读资料查询；不触发任何演出效果
stage_audio.py               舞台独立 PCM 提醒音轨（不依赖数字人）
stage_cover_routes.py        待机轮播图：观众只读，编导可上传/排序/恢复
stage_media.py               WebRTC 不通时的同源舞台媒体传输
copy_assist.py               草稿式写作助手：不碰会议/媒体/播控
home_voice_chat.py           首页语音对话的开麦权限与限流模型问答；不写会议、不发舞台指令
home_turn_endpoint.py        首页对话「说完了吗」判定：调本机 Jev-Tiny 句尾服务，未配置/失败放行
home_chat_entry.py           首页语音对话入口判据：Sec-Fetch-Site/Referer/Origin；仅标准库，静态门覆盖
voiceprint_routes.py         声纹与说话人标签 HTTP API
voiceprint_store.py          声纹与标签服务端持久化
avatar_routes.py             形象管理 API
avatar_paths.py              形象 ID 的路径安全校验
avatar_posters.py            形象展示图生成
profile_routes.py            管理后台 Profile 切换（stable / c2w）
task_manager.py              异步任务（形象生成等）
asr_server.py                进程内 ASR WebSocket 服务
asr_server_qwen3.py          Qwen3-ASR WebSocket 适配器的兼容导入
sensetime_routes.py          本地 OpenAI 兼容适配器：商汤 TTS/ASR
tts_params.py                商汤 TTS 数值参数解析与区间校验（仅标准库，静态门覆盖）
webrtc_stats.py              浏览器侧链路统计短缓存
admin_db.py                  管理后台库（data/admin.db）
app_logging.py               应用日志初始化：ISO 毫秒时间戳、50MB×7 轮转、stderr 只留 WARNING
```

### tts/ · 语音合成

```
omnitts.py                   主链路：vLLM Omni /v1/audio/speech 流式；失败转贡献链
kuntai.py                    150 TTS（18802）→ 商汤 → Edge 三级链 + 熔断 + 首片流式
voice_switch.py              换音色闸：ask/auto/never，等待 8s，超时动作可配
voice_guard.py               TTS 音色守卫：占位音色黑名单 + 本地早失败（防空 voice 打崩 8002）
sensetime.py                 商汤 seed-tts-2.0 插件
edge.py                      EdgeTTS 末级兜底
azure.py / doubao.py / tencent.py / qwentts.py / sovits.py / xtts.py   其他后端插件
speech_text.py               富文本回答的语音化与字幕规范化
status.py                    播报结果共享状态（错误/静音判定）
activity.py                  实时 TTS 活动闸（后台固定台词预生成等实时播报结束再合成）
line_policy.py               TTS 台词分级（短句直出/长句后台预生成）、首声 ETA 与边播安全门槛
zipvoice.py                  ZipVoice CPU sidecar 客户端：慢供给时同声线按句回退（16k）
base_tts.py                  TTS 基类、State、字幕与可念性判定
voice_guard.py               音色守卫：拒绝空 voice/服务端默认占位音色（2026-12-13 草稿，尚未接入 omnitts）
```

### avatars/ · 数字人

```
remote_m150_avatar.py        远程 MuseTalk 形象接入：流式喂片、audio-first、首片策略（66KB）
fixed_cache_store.py         固定话术音视频缓存：key 方案、原子写入、校验、LRU
fixed_cache_player.py        命中的缓存片段直接播放
fixed_cache_build.py         单条缓存片段构建（TTS WAV + MuseTalk MP4）
fixed_cache_pipeline.py      流式 TTS ∥ 分片渲染 + 视频直拼（固定缓存构建，2026-12-23）
fixed_cache_prebuild.py      批量重建某形象+音色的全部缓存
fixed_cache_admin.py         固定话术缓存状态（已预热/期望/失败原因）与异步手动预热（#346）
audio_first.py               音画优先与计时纯函数
base_avatar.py               形象基类
musetalk_avatar.py / wav2lip_avatar.py / ultralight_avatar.py   其他渲染后端
musetalk/ 、wav2lip/ 、ultralight/ 、audio_features/            各后端实现与特征提取
```

### event_host/ · 大会事件包（附加式，可整块关闭）

```
schema.py                    事件包 schema 校验（kunyu.event_pack.v1）
store.py                     事件包文件存储
routes.py                    事件包 HTTP API（/api/event/*）
control.py                   实时状态、控制动作、依赖健康检查
qa.py                        观众问答文件存储
qa_routes.py                 Q&A HTTP API（/api/event/qa/*）
recap.py                     复盘简报、备份台词、会前日程分析（纯函数，不联网）
recap_routes.py              复盘 / 备份台词 / 会前预检只读接口
```

### 其余

```
streamout/webrtc.py          输出到 WebRTC
streamout/rtmp.py            输出到 RTMP
streamout/virtualcam.py      输出到虚拟摄像头
streamout/base_output.py     输出基类
capture_app/capture_app.py   Windows 外挂采集（59KB，麦克风 + WASAPI + 自动重连）
capture_app/aec.py           纯 numpy 回声消除与语音活动检测
utils/logger.py              统一日志
utils/presenter_identity.py  数字人小泰的称谓、兼容唤醒词和旧字幕角色（不改用户原文或产品名）
utils/recording.py           录制错误、帧率、临时空间与只读查找
utils/storage.py             部署数据根与独立录像目录（见 deploy/docs/STORAGE-ROOTS.md）
utils/sensetime.py           商汤 TTS/ASR 客户端 + 本地加密凭据
utils/llm_compat.py          关思考、截断超长上下文
utils/trace.py               会议级轻量追踪
utils/audio.py / device.py / image.py   音频、设备、图像小工具
deploy/tts/voice_proxy.py    8002 前的音色闸代理（草稿，未装 unit）
deploy/tts/tts_supervisor.py 8002 守护：探 /health + 容器内 vllm 进程（草稿，未装 unit）
deploy/tts/zipvoice_sidecar.py  ZipVoice CPU sidecar（/health + /synthesize；慢供给兜底）
```

### web/ · 页面

```
host.html                   主持页：收音、画面、议程、转写、纪要、换音色提示条
manage.html                 管理工作台：形象 / TTS 语音 / 管理后台 / 设置 / 实验区
index.html                  舞台页：观众端画面、大屏侧栏
console.html                跳转页：强制 rehearsal=1&remote=1 打开 console-next.html
console-next.html           新版编导台（正式控制面）
console-legacy.html         旧编导台（回滚入口，用例保留）
avatars.html / avatar.html / admin.html / docs.html / minutes.html
history.html               会议历史：完整列表（分页）/ 日期·标题·主持人筛选 / CSV 导出 / 单场只读纪要
templates.html / virtualcam.html / voice_ab.html / index-en.html / *-en.html
assets/js/       caption-text / show-agent / stage-control / stage-sidebar / voiceprint / voiceprint-enroll
```

### 小泰默认形象与音色

- 形象标识保留 `a924-glide-b`；`web/assets/js/a924-geometry.js` 用原品牌图绘制极简银翼及单道银光环，画面层不读取麦克风、不创建音频回路。
- `a924-stage-presenter.js` 只在可见的节目媒体上合成，资料全屏和黑场优先；取不到安全音量时回到静止图，不拿字幕冒充发声。首页私聊由 `home-voice-wings.js` 独立读本机语音播放电平。
- 新建未绑定的节目单在音色库明确提供苏清和、且没有显式节目音色时，写入本场推荐音色 `zh_meet_f01`（不覆盖旧场、已选的形象或音色）。演出仍走原确认与媒体回执；不因创建、彩排、刷新自动上屏。

## 环境与运行事实

```
解释器        /root/kunyu-app/venv/bin/python（3.10.12）
启动          systemd kunyu-app.service：app.py --transport webrtc --model remote_m150
              --avatar_id wave_stage_man --listenport 8010 --config config.yaml
监听          8010（HTTPS，自签证书 certs/）
渲染          18830（musetalk-render.service，卡 6）
依赖服务      8001 Qwen3-ASR · 8002 vLLM-Omni TTS · 18010 qwen4-35b LLM
              · 18802 150 TTS 兜底 · 18800 SenseVoice ASR 兜底 · 18090 仅供 141.87 反向隧道入口（不在 150 监听）
配置          config.yaml（部署专属，同步不覆盖）+ .env
数据          data/admin.db · data/avatars · meeting_host/{cache,minutes,kb,show} · logs/
接口规模      HTTP/WS 路由前缀：/api（67 处）、/v1（6）、/offer、/sse、/human*、/record 等
测试          100 个顶层测试文件 + 7 个 tools 门禁脚本；全量 956 条，按本次核对为
              2 failures + 2 errors（均为环境/版本既有项：torch 扩展、speechbrain 嵌入、界面版本号）
发布代理      scripts/release_agent.py + kunyu-release-agent.timer（每 10 分钟扫描 pr/*
              与本地分支；逐个 merge+门禁；22:00 Asia/Shanghai 后队列空/静默/干净才发布）
              状态 /root/kunyu-release/；文档 deploy/docs/NIGHTLY-RELEASE-AGENT-20261207.md
```

## 写入这份文件的边界

- 记录此刻的职责、成员、上下游；不记录禁令、不记录改动史、不记录待办。
- 成员增删或职责变更时更新对应小节；顶层拓扑变化时同步 `AGENTS.md`。
- 文件头契约（可选、渐进）：业务文件顶部四行 `[INPUT] 依赖什么 / [OUTPUT] 提供什么 / [POS] 它是什么 / [PROTOCOL] 变更时更新此头部`。
