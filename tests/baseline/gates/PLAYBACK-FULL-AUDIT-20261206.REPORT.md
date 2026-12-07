# 播控全接口 / 全端口 / 全 UI 极限测试报告（2026-12-06）

> 执行环境：150（192.168.41.150），现网 8010 + 8002 / 18800 / 18830 / 18010 全部 active。
> 原则：现网只做只读扫描与无副作用错误路径；破坏性/极限用例全部在隔离实例执行（18052 / 18057 / 8019 / 8020），结束后已全部停止。
> 未重启现网服务、未启动现网会议、未接管在线舞台页。

## 1. 结论

- **播控控制面（Show Control Plane）核心逻辑：通过。** 205 项隔离极限用例 0 FAIL；项目自带验收门禁 26 PASS / 3 SKIP。
- **真实播控链路：通过。** TTS→render 三档文本首声估算 1.97–2.16s；E2E-A 全缓存 PASS（1665 帧、开场 0.253s、缓存问答 p50 0.119s）；E2E-B 缓存 miss PASS（8 hit/1 miss、唯一 live miss final→audio **2.183s**、PCM 2.008s，目标 3.2s）。
- **两个真实 UI 缺陷（未修复，已留证）：** 编导台“监听节目音频”在真实 `index.html` + `show-agent` 下不生效/关闭不停止。原因：服务端 `monitor_active` 变化只推 state，不 bump revision；`show-agent.applyState` 对同 revision 直接丢弃。表现为：打开监听后舞台不启动音频 tap（监看无声），关闭监听后舞台继续采集并发送 PCM。
- **健壮性告警（非拒绝服务，服务均存活）：** ASR 18800 非法音频返回 500/连接重置；render 18830 非法 WAV 返回 500；备用 TTS 18802 空文本返回 200 静音、speed=0 返回 500。
- **质量稳定性观察：** E2E-A 同轮 TTS 组件 `tts.duration` 17.39% > 15%（proposed 阈值）导致总门禁 FAIL；单独重跑 TTS 组件 PASS（11.59% WARN）。E2E 本身 PASS，属音色时长抖动接近阈值，不是播控逻辑失败。

**一句话：播控的接口、端口、界面功能全部实际跑过；核心链路通过；监看音频同步与若干非法输入健壮性仍有未闭环项。**

## 2. 证据清单

| 套件 | 结果 | 证据 |
|---|---|---|
| 项目自带 Show Control 验收门禁 | PASS_WITH_SKIPS：26 PASS / 3 SKIP / 0 FAIL | `tests/baseline/gates/PLAYBACK-AUDIT-20261206.GATE.md` |
| 播控状态机极限（隔离 18052） | **205 PASS / 0 FAIL** | `tests/baseline/gates/PLAYBACK-STATE-20261206.GATE.md` |
| 现网 8010 全路由 + 后端端口 | **156 PASS / 6 WARN / 1 SKIP / 0 FAIL** | `tests/baseline/gates/PLAYBACK-LIVE-20261206.GATE.md` |
| TTS→render 链路 + 固定缓存 | **15 PASS / 1 WARN / 0 FAIL** | `tests/baseline/gates/PLAYBACK-CHAIN-20261206.GATE.md` |
| Playwright UI 全功能 | **93 PASS / 2 FAIL / 1 SKIP** | `tests/baseline/gates/PLAYBACK-UI-20261206.GATE.md` |
| E2E-A 全缓存（隔离 8019） | e2e PASS；总门禁 FAIL 仅 `tts.duration` | `tests/baseline/gates/PLAYBACK-E2E-A2-20261206.GATE.md` |
| E2E-B 缓存 miss（隔离 8020） | **PASS** | `tests/baseline/gates/PLAYBACK-E2E-B-20261206.GATE.md` |
| TTS 组件复跑 | PASS（duration WARN） | `tests/baseline/gates/PLAYBACK-TTS-RETRY-20261206.GATE.md` |

测试脚本（可复跑）：
`tests/tools/playback_audit_20261206/`
- `audit_show_state.py`（隔离控制面全动作/边界/并发/持久化）
- `audit_live_and_backends.py`（现网只读 + 后端端口）
- `audit_playback_chain.py`（真实 TTS→render + 缓存）
- `audit_ui.py`（Playwright console/show-agent/现网页面）

## 3. 覆盖明细

### 3.1 播控接口（8010，现网只读 + 隔离全写）

现网只读扫描 41 个 GET 路由：`/api/show/state|preflight|audit|frame`、`/api/control/state|frame`、`/api/host/*`、`/api/admin/*`、`/api/kb/*`、`/api/event/*`、`/api/avatar/*`、`/api/tts/*` 等；15 个静态页面；`OPTIONS` CORS、405、404、全局错误路径。
现网无副作用 POST：`webrtc-stats`（合法/非法 sessionid/NaN 清洗）、`host/start|stop|rebind|speak|agenda|feed|interrupt` 错误路径、`show/command` 非法 JSON/缺参/未知动作、`show/audio` 缺 revision/空文件、`control/send|command|audio` 非法路径、`/human|/humanaudio|/is_speaking|/interrupt_talk|/record|/set_audiotype` 无会话路径、`tts/transcribe` 空文件与 1s WAV。

隔离实例（18052，全写）逐项验证：
- 命令信封：缺/空/非字符串/64/65 字符 command_id；缺/未知/大小写 action；`audio_upload` 内部动作禁止公开调用；args 非对象；expected_revision 缺失/null/bool/string/float/负数/超前。
- 租约：ttl 0/-1/abc/bool/0.1/300/1e9；获取/续约/释放；过期后 renew/release 403；第二 actor 409；10 并发 acquire 仅 1 成功。
- 节目：6 场景 preview_set；data 白名单/截断/空值归一；take/rollback/prev 20 上限；program_set `confirm` 矩阵；panic/recover；captions visible/mode 矩阵；audio/display 布尔矩阵；avatar start/stop/reconnect；record start/stop；captions_clear。
- 服务端动作：say_text 空/6000/6001/type echo-chat/非法 interrupt；chat LLM 调度；interrupt flush；audio_upload 50MB 上限/重复 command_id/越界 header。
- 舞台 WS：接管 4009、旧页关闭、在途命令失败、2s ack 超时、ack error/异常 effect_ms、断线/重连全量 state、role 4400、token 4401、1.5MB 消息关闭、200 条字幕洪峰、非法帧/超大帧/越界尺寸、状态数值钳制、双监看广播。
- 并发/持久化：10 并发同 command_id（1 执行/9 duplicate）；20 并发同 revision（1 成功/19 conflict）；100 条顺序命令 p95 **3.8ms**；state.json 原子写/重启恢复/损坏恢复/不可写路径；audit.jsonl 286 行可解析。

### 3.2 端口与后端

| 端口 | 覆盖 | 结果 |
|---|---|---|
| 8010 HTTPS | 41 GET + 15 页面 + 无副作用 POST + CORS/405/404 | 0 5xx；无副作用 |
| 18830 render | `/health`、`/render` 0.2s/2s/0.6s continuity、非法 header（-1/41/4001/abc）、空/垃圾音频、3 并发 | 正常 200；非法输入 500（WARN）；服务存活 |
| 8002 TTS | voices、短句非流式/流式首块、空/缺 input、未知音色、非法 format/task/speed、360 字、6000+ 字流式首块、2 并发、2MB JSON | 全部符合预期；360 字 37.4s；首块 ~1.1s |
| 18800 ASR | `/healthz`、2s/1s/1.5s、空文件、非音频、`lang=en`、`warm=true`、`/asr/chunked`、2 并发 | 正常音频 200；非法输入 500/连接重置（WARN）；服务存活 |
| 18010 LLM | models、短问答非流式/流式、空/缺 messages、非法 model、max_tokens 0/-1、200k 字长 prompt、3 并发 | 正常全 200；200k 字被静默截断到 100,023 tokens（应用侧 12k 截断保护） |
| 8001 Qwen3-ASR | `/health`、`/v1/models` | 200（可选后端只读探活） |
| 18802 备用 TTS | `/healthz`、`/tts/wav` 短句/空文本/speed=0 | 正常短句 200；空文本 200 静音、speed=0 500（WARN） |

### 3.3 UI（Playwright）

console.html 逐控件：
- 租约获取/续约/释放/只读回退；6 场景 preview_set；TAKE；rollback；PANIC 两次确认；RECOVER；连接/断开/重连；录制开始/停止/下载按钮状态；大屏进/出；字幕隐藏/显示/清空；静音/恢复；Echo/Chat 播报；Ctrl+Enter；打断；上传音频；监听开关与 20 块 PCM；主题切换；4 个标签页。
- 34 条命令全部进入审计，动作覆盖 19 类；页面 0 JS 异常。

index.html + 真实 show-agent：
- 6 个场景遮罩 DOM 全部正确；字幕 MutationObserver 回退在 8.5s 内上报；双舞台接管后旧页不抢回（4009 停止重连）。
- **监看同步 2 项 FAIL（见缺陷 D1）。**

现网只读页面 14 个（host/console/manage/minutes/docs/admin/avatars/avatar/voice_ab/virtualcam + 英文页）全部加载、0 JS 异常；host 未触发 `/offer` 或 `host/start`，console 未发播控命令，manage 未触发写操作。现网 `index.html` 刻意不加载，避免接管用户舞台 WS。

### 3.4 真实播放链路

- TTS 三档文本（10/30/50 字）首声估算：**1.967s / 2.164s / 2.155s**，p50 **2.155s**（目标 3.2s）。
- 首片 1.28s render：**760 / 754 / 754ms**，p50 **754ms**（v2 4s 组件基线 1.90s）。
- 固定缓存：19 clips（m01 10 + m02 9），manifest/hash/1920×1080/时长全部一致；KB 答案 `联调验收定在周三。` 在列；总体积 16.5MB；抽查缓存音频送 render 200。
- E2E-A（166s 真实会议 WAV，aiortc WebRTC）：1665/1665 帧、feeder complete、opening **0.253s**、缓存问答 p50 **0.119s**、ASR CER 0.0；e2e PASS。
- E2E-B（复制缓存删除 KB 答案 clip）：**8 hit / 1 miss**，opening **0.256s**，唯一 live miss final→audio **2.183s**（PCM 2.008s），阈值 3.2s PASS。

## 4. 缺陷与告警

### D1（功能缺陷，建议尽快修）监看状态被 revision 去重丢弃

- 证据：`PLAYBACK-UI-20261206.GATE.md`
  - 打开 `/api/show/monitor` 后服务端 `stage.monitor_active=true`，真实 `show-agent` 的 `ShowAgent.status().monitor_active` 仍为 **false**。
  - 关闭监看后服务端 `monitor_active=false`，页面仍为 **true**（舞台继续采集/发送 PCM）。
  - 任意一次写命令 bump revision 后，页面才变为 true（恢复路径已验证）。
- 根因：
  - `server/show_routes.py:210-220` `add_monitor/remove_monitor` 只 `push_state()`，不改变 revision。
  - `web/assets/js/show-agent.js:694-707` `applyState()` 对 `revision === lastAppliedRevision` 直接 `return false`，整份 state 被丢弃，包括 `stage.monitor_active`。
- 影响：编导台“监听节目音频”在真实舞台页上可能一直无声；关闭后舞台保持音频 tap，继续编码/上行 PCM（无监看端时服务端丢弃，但舞台侧 CPU/带宽仍消耗）。
- 建议修法（任选其一，需走回归）：
  1. 服务端对 monitor 变化发独立 WS 消息 `{"type":"monitor","active":true/false}`，`show-agent` 直接 `setMonitorActive`，不参与 revision 去重；
  2. 或在 state 增加 `monitor_seq`，`show-agent` 单独比较该字段；
  3. 或 `applyState` 在 revision 相等时仅强制应用 `stage.monitor_active`（不要应用同 revision 的 program/captions 旧值）。
- 回归：`tests/tools/show_control_gate.py` 增加“真实 show-agent 打开/关闭监看”的 browser 用例；当前门禁用假舞台，覆盖不到该路径。

### D2–D4（健壮性告警，低危，服务均存活）

| id | 现象 | 证据 | 建议 |
|---|---|---|---|
| D2 | ASR 18800 空文件返回 500；非音频连接被重置 | `PLAYBACK-LIVE` WARN | `/asr` 增加解码异常捕获，返回 400/422 |
| D3 | render 18830 空/垃圾 WAV 返回 500 | `PLAYBACK-LIVE` / `PLAYBACK-CHAIN` WARN | 输入校验，返回 400 |
| D4 | 18802 空文本 200（静音 WAV）；speed=0 500 | `PLAYBACK-LIVE` WARN | 空文本 400；参数范围校验 |

### D5（质量稳定性，非播控失败）

- E2E-A 同轮 `tts.duration` = **17.39%** > proposed 15%：opening +14.8%、advance +17.4%。
- 单独复跑 TTS 组件 PASS：duration 11.59% WARN（advance +11.6%）。
- 结论：m01 音色时长存在接近阈值的抖动；E2E 与播控链路均 PASS。建议在发布前复跑五道门，或按 `BASELINE-CHANGE` 评估 duration 阈值/样本量，不要直接改松阈值。

### 观察项（不影响本次通过）

- LLM 18010 对 20 万汉字 prompt 返回 200，`usage.prompt_tokens=100023`，属服务端静默截断；主持问答已按 12000 字符截断，生产链路不受影响。
- show-agent 字幕上报在 v1 下依赖 5s 后安装的 MutationObserver + 1.8s debounce；本次 8.5s 内通过。
- 现网舞台页在审计开始后由在线变为离线（外部页面可能关闭）；测试未打开现网 `index.html`、未发有效播控命令，未接管该页。
- `index.html` 中 `vcSpeaker` / `statAvatar` / `statVoice` / `statConn` / `statRec` 是空引用，均有 null 保护，无 JS 异常，属死代码。

## 5. 未覆盖 / 限制

- 未做 90 分钟真实彩排；E2E 为 166s 基线与 60 分钟级长稳证据来自既有发布材料。
- 浏览器真实摄像头/麦克风/系统音频未在 150 上实测；UI 用 headless Chromium，媒体用 aiortc + WAV。
- 现网有效播控写命令未执行（避免改变用户舞台）；等价写路径已在隔离实例全量覆盖。
- 未修改任何产品代码；D1 及 D2–D4 需修复后重跑相应门禁。
- 首轮隔离 E2E-A 未设置 `KUNYU_LOG_DIR`，部分隔离实例日志曾写入共享 `/var/log/kunyu-ai-host/livetalking.log`；发现后已改为 `/tmp/kunyu-e2e-audit/log-*` 隔离并重跑（E2E-A2）。该共享日志混入了隔离会话行，不影响现网服务，但排查现网日志时需注意时间窗。

## 6. 复跑命令

```bash
cd /root/kunyu-app

# 1) 项目播控门禁（隔离，含浏览器）
venv/bin/python tests/tools/show_control_gate.py --id PLAYBACK-AUDIT-RERUN

# 2) 状态机极限（隔离 18052）
venv/bin/python tests/tools/playback_audit_20261206/audit_show_state.py --id PLAYBACK-STATE-RERUN

# 3) 现网只读 + 后端端口
venv/bin/python tests/tools/playback_audit_20261206/audit_live_and_backends.py --id PLAYBACK-LIVE-RERUN

# 4) TTS→render + 缓存
venv/bin/python tests/tools/playback_audit_20261206/audit_playback_chain.py --id PLAYBACK-CHAIN-RERUN

# 5) UI 全功能（隔离 18057 + 现网只读页面）
venv/bin/python tests/tools/playback_audit_20261206/audit_ui.py --id PLAYBACK-UI-RERUN

# 6) 真实 E2E（先起隔离实例；详见本次 /tmp/kunyu-e2e-audit 的启动环境）
BENCH_API=https://127.0.0.1:8019 KUNYU_LOG_FILE=<隔离日志> KUNYU_E2E_PCM_TIMING=1 \
venv/bin/python scripts/optimization_gate.py --e2e --baseline tests/baseline/20261206_m01 \
  --target-final-audio 0.5 --target-opening-audio 0.5 --timestamp <id>
```

> E2E 隔离实例必须设置 `KUNYU_LOG_DIR`（否则 app 日志写进 `/var/log/kunyu-ai-host`，门禁读不到服务端事件，会把 frames/opening 误判为 FAIL）。
