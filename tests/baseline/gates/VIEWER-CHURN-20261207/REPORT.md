# 页面闪断 / 刷新丢会话 / 口型停摆 — 根因与修复（2026-12-07）

> 结论：不是网速，也不是 MuseTalk 画质。根因是 **WebRTC 连接生命周期 = 数字人渲染会话生命周期**，
> 以及 **单会话策略把“第二个页面”当成“第二个渲染器”**。修复为
> **一个节目（AvatarRuntime + MediaRelay） + 多个 viewer（每个页面一路 PeerConnection）**。
> 刷新/切导播台只替换 viewer，不再重建数字人；第二个 Index 只加入 viewer，不再踢掉第一个。

## 1. 旧模型复现（8017，旧代码）

工具：`tests/tools/repro_viewer_churn.py`、`tests/tools/repro_meeting_refresh.py`
证据：`old.json`、`meeting-refresh-old.json`

| 场景 | 旧结果 |
|---|---|
| 两个 Index 页 | 各自拿到不同 sessionid；服务端 5 次页面操作创建 **5 个 avatar session**、2 次 `Single-session policy` 回收 |
| 刷新舞台页 | `session_kept=false`，每次刷新重建数字人 |
| 切到 `console.html` 再回来 | `session_kept=false`，重新建数字人 |
| **会议中打开第二个 Index** | 直接拒绝：`已有会议正在使用数字人（同一时间只允许一个页面）` |
| **会议中刷新舞台页** | session `9194531a…` → `d3d3e620…`，服务端 `render loop stop`；`brain.sessionid` 仍是旧 session；刷新后再说一句，`speaking=false`，声音/口型都丢了 |

## 2. 新模型（生产代码，隔离 8016）

- 节目会话：一个 `session_manager` avatar session + 一个 `HumanPlayer` + `MediaRelay`；
- 每个页面：独立 PeerConnection + `viewer_id`；同一标签页刷新用同一 `viewer_id` 只替换自己那一路旧连接；
- 最后一路 viewer 离开后按宽限保留节目（会议中 600s，空闲 30s），刷新可接回；
- `pagehide` 主动 `POST /api/rtc/viewer-leave`，不等 ICE 超时；
- 声音归属：`stage` 优先，其次 `host`，再其次首个 viewer；DataChannel 推送 `viewer_state`，副屏自动静音，可手动覆盖；
- `brain` 的 sessionid 跟着节目走，刷新不换 session。

证据：`prod-new.json`、`prod-meeting-refresh.json`、`prod-multiplex-soak.json`、
`prod-multiplex-soak2.json`、`prod-multiplex-soak-10min.json`（10min 结果见文件）。

| 场景 | 新结果 |
|---|---|
| 两个 Index 页 | 同一 sessionid；服务端只创建 **1** 个 avatar；0 次单会话回收、0 拒绝 |
| 刷新舞台页 | `session_kept=true`，刷新到可播放 **0.255s**（隔离机、真实 render） |
| 切到 `console.html` 再回来 | `session_kept=true`，2.3s 含 2s 等待（实际接回约 0.3s） |
| 会议中打开第二个 Index | 加入同一节目，两个页面都 connected，第一页画面不中断 |
| 会议中刷新舞台页 | 同 session/同 brain；`render_stops=0`；刷新后说新台词 `speaking=true`，两个页面都收到音视频 |
| 双观众 30s | 两页帧数持续增长；任意采样 `frameAgeMs` 最大 114ms；无重连/无 10s 看门狗 |
| **双观众 10min soak** | 1185 采样/600s；两页 max frame age **160/162ms**；A 刷新 + 切 console 均 `session_kept=true`；`created=1`、`render_stops=0`、`reconnects=0`、24fps；A 保持声音 owner，B 静音 |
| 双观众 20s（第二轮） | A（投影）刷新后仍是声音 owner；B 保持静音，画面继续 |
| host + stage | 投影 `stage` 出声，host 自动静音；投影刷新仍出声，关闭后 host 自动接管 |
| 大屏可见视频 | `pcCount=1`、`stallCalls=0`、`frames=222`、`dropped=2` |

## 3. 门禁结果

| 门 | 结果 | 证据 |
|---|---|---|
| dry-run | OK | 本地输出（self-check 34 PASS） |
| unit（23 模块） | PASS | `tests/baseline/gates/20261207_164754.GATE.md` |
| 新增 viewer/resume/leave 单测 | PASS（3 测试） | `tests.test_rtc_viewer_resume`；RTC 全套 22 测试 PASS |
| 客户端静态/浏览器测试 | PASS（9 测试） | `tests.test_index_client_experience` |
| E2E-A 全缓存（隔离 8018，生产代码） | 3/3 PASS | `20261207_165929`、`170713`、`171030` |
| E2E-B 缓存 miss（隔离 8019，复制 cache 移除指定 answer clip） | 2/2 PASS | `20261207_170324`、`171352` |
| components asr/tts/llm/render | **FAIL（TTS 尾部 + 未入基线的 30fps render）** | `20261207_164841`：TTS `max_chunk_gap_p90=2.6464s` vs 2.07336s；`20261207_172823`：TTS 仅 duration WARN，render latency 2.1257s vs 2.08835s、fps=30 vs 25fps baseline；ASR/LLM PASS |
| E2E-A 单次（隔离 8016，T16 无固定缓存） | FAIL（cache miss） | `20261207_165205`；不是 viewer 改动，是 T16 未预建 cache；不能作为 E2E 证据 |

E2E-A：opening **0.220–0.241s**、final→audio p50 **0.246–0.469s**（目标 0.5）；
E2E-B：opening **0.223/0.233s**、live miss **2.268/2.335s**（目标 3.2）。
E2E 复用生产 8002/18010/18800/18830；8018/8019 是隔离 app，不碰 8010 会议。

## 4. 残留/未覆盖

- TTS 8002 的 `duration_delta`/`max_chunk_gap_p90` 偶发尾部仍是独立服务问题；本次没有改阈值、没有改 TTS。
- 60min 会议、真实 Windows Chrome 窗口遮挡、真实 Wi‑Fi/VPN 抖动、真实麦克风/系统音频仍未覆盖。
- `index.html`/`host.html` 的第二个 Index 仍会接管 **Show Control v1 的舞台 WS**（媒体不受影响）。
  若投影页必须独占场景控制，需要再把 show WS 拆成“一个 writer + 多个只读 observer”；
  本次先保证媒体/会话/口型不闪断。
- 旧客户端不带 `viewer_id` 时，服务端不替它猜哪一路连接；旧连接由浏览器卸载或 ICE 超时回收。
