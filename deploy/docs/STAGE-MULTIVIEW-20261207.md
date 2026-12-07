# 舞台多屏 / 刷新续接（2026-12-07）

> 解决的问题：刷新后数字人消失、切页面闪断、多开一个画面就卡顿。
> 生产：150 的 8010；代码 `server/rtc_manager.py`、`web/host.html`、`web/index.html`。
> 验证：RTC 单元/集成 22 项 + 客户端契约 5 项 + 隔离 8016/8018/8019 生产代码浏览器验收。

## 1. 结论：旧行为不合理

旧实现把“一个页面”当成“一路数字人”：

- WebRTC 的 PeerConnection 只活在页面内存里，刷新/切页就断；
- 服务端 `max_session=4`，第二个页面会新建一套 avatar session + 渲染循环，
  两路同时向卡 6 的 MuseTalk 要帧 → 帧率掉到 3–6fps；
- 会议进行中第二个页面被“单会话闸门”拒绝（旧提示：同一时间只允许一个页面）；
- host.html 的“刷新自动接回”要求采集仍在跑，刷新后采集必断，条件永远不成立。

## 2. 现在的模型：一个节目、多观众

- **节目（program）**：每个会议/舞台只有一套 `avatar + HumanPlayer + 渲染线程`。
- **观众（viewer）**：每个页面一条 `PeerConnection`，通过 `aiortc MediaRelay`
  订阅节目的音视频轨道；多开页面只增加编码/发送，不重复渲染。
- **续接**：页面把 `sessionid` 存 `sessionStorage`，重连时带 `resume`；
  每个标签页另有 `viewer_id`，服务端只关闭同一个 `viewer_id` 的旧连接，
  不会把另一个屏幕踢黑。
- **宽限**：最后一个观众离开后，会议中保留 10 分钟（`KUNYU_RTC_MEETING_GRACE_SEC`），
  空闲保留 30 秒（`KUNYU_RTC_DETACH_GRACE_SEC`）；到期才释放节目和渲染线程。
  会议开始/结束时 `notice_meeting_change()` 会重算宽限，避免会后空转 10 分钟。

浏览器 `/offer` 不再走单会话拒绝；WHEP/外部集成仍保留显式 `sessionid` 独占语义。

## 3. 声音归属与主动离场（2026-12-07 增量）

- 一个节目只有一路声音：`stage` 优先，其次 `host`，再其次首个 viewer；
  服务端在 `/offer` 返回 `audio_owner`，并通过 DataChannel 推送
  `{"type":"viewer_state","audio_owner":…}`。副屏默认静音但保留画面/字幕，
  `index.html`/`host.html` 的「开启声音」可本地覆盖。
- `viewer_id` 的首次出现序号决定优先级；同一标签刷新后保持原优先级，
  不会因为投影页刷新而把声音永久让给第二个页面。
- `pagehide` 用 `navigator.sendBeacon('/api/rtc/viewer-leave')` 主动释放自己的
  viewer 连接，另一个页面立即接管声音，不必等 ICE 超时。
- 新增单测：`tests/test_rtc_viewer_resume.py`（刷新只替换自己、legacy 不踢别人、
  viewer-leave 后声音交接）。

## 4. 客户端行为

| 场景 | 行为 |
|---|---|
| `host.html` 刷新 | 有 `SS_ATTACHED` 或持久化 session 时自动 `connect(true)`，不再要求采集在跑 |
| `index.html` 打开/刷新 | 检测到会议 `discussing/closing` 自动接回；新标签页作为观众加入 |
| 切到别的页面再回来 | `sessionStorage` 仍在，自动续接同一节目；节目在宽限内没有销毁 |
| 多开一个画面 | 第二个页面成为观众，共享同一路节目，不再建第二套渲染 |
| 换音色后重开 | 客户端置 `new_session`，服务端重建节目，避免续接旧音色 |

## 5. 验证（2026-12-07，150 隔离 8016/8018/8019 + 生产代码）

单元/集成：`tests/test_rtc_lifecycle.py` 与 `tests/test_rtc_viewer_resume.py` 22 项通过，新增：

- 两个浏览器页面共用一个节目、一个 `_programs`；
- `resume` 复用同一会话，不重跑 builder；
- 刷新只替换同一个 `viewer_id`，另一个观众仍在 `pcs_by_session`；
- 最后观众离开后的宽限回收；
- 双观众真实 aiortc 客户端各收到约 25fps 视频/20ms 音频（本地 fixture）。

150 生产（真实浏览器 + 真实 MuseTalk，不启动麦克风）：

| 检查 | 结果 |
|---|---|
| 两个 `index.html` 页面 | 同一 `sessionid`；两路 1920×1080 视频都有帧 |
| 刷新其中一页 | 自动接回同一 `sessionid`；另一页 `currentTime` 持续前进（3.19s→6.46s） |
| 会议自动接回 | 会议 `discussing` 时新开舞台页无需点击，自动连接并出画/出声 |
| 仅播放会议刷新 | `host.html` 刷新后自动接回，`stagePhase=live`，音视频继续 |
| 双观众 10min soak | 两页持续 25fps、无 10s 看门狗、刷新/切导播台均保持同一 session；详见 `tests/baseline/gates/VIEWER-CHURN-20261207/prod-multiplex-soak-10min.json` |
| host + stage 声音 | 投影出声、host 静音；投影刷新仍出声；投影关闭后 host 自动接管 |
| 大屏可见视频 | `pcCount=1`、`stallCalls=0`、frames 222、dropped 2 |
| 生产 8010 重启后 | 两页同 session，refresh 0.250s/console 切回均 `session_kept=true`，`created=1`、`rejected=0` |

单元/集成：`tests.test_rtc_lifecycle` + `tests.test_rtc_viewer_resume` 共 **22** 项通过；
`tests.test_index_client_experience` **9** 项通过。E2E-A 3/3 PASS（opening 0.220–0.241s，
final 0.246–0.469s，target 0.5）；E2E-B 2/2 PASS（opening 0.223/0.233s，live 2.268/2.335s，target 3.2）。
完整证据与旧/新对比见 `tests/baseline/gates/VIEWER-CHURN-20261207/REPORT.md`。

## 6. 回滚

- 单文件回滚：`server/rtc_manager.py`、`web/host.html`、`web/index.html`；
  备份在 `/root/kunyu-backups/rtc-multiview-20261207/`（改动后快照）。
- 行为回滚可把 `/offer` 恢复为 `_enforce_single_active_session()` 路径，并删除
  客户端 `resume`/`viewer_id`；不涉及模型、音色、渲染参数。
- 回滚后需重启 `kunyu-app`；会议中不要重启。

## 7. 边界

- 多观众共享的是同一路**已渲染**输出；每个观众各自做 H.264/Opus 编码，
  8–10 个以上 1080p 观众需要评估 app CPU/带宽（当前未压测）。
- 观众网络长时间卡住时 MediaRelay 的缓冲没有上限；生产建议不超过 2–4 个屏幕。
- 仍不支持“不同页面看不同形象/不同音色”：一个节目只有一套形象/音色。
- 刷新时 ICE 重新协商有约 0.1–0.5s 黑帧，这是 WebRTC 会话重建，不是数字人重渲染。
- 第二个 Index 页面仍会接管 Show Control v1 的舞台 WS（媒体/口型不受影响）；
  若投影页必须独占场景控制，需要再把 show WS 拆成“一个 writer + 多个只读 observer”。
- TTS 8002 的 `duration`/`max_chunk_gap_p90` 偶发尾部未修，阈值未动；与本次 viewer 模型无关。
