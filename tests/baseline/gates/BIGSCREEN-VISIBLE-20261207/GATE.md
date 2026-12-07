# 大屏可见视频修复 — GATE（2026-12-07）

## 变更

大屏覆盖层（`.bigscreen-stage`，`z-index:1000`）会完整盖住主 `#video`。
Chrome 对不可见视频会大量丢帧并停止 `requestVideoFrameCallback`，导致：

1. 编导台预览/`videoStats` 读到 99.9% dropped 和上百秒 `frame_age`；
2. 舞台“假在线”看门狗把被遮住的 `#video` 误判为断流，反复重建 WebRTC 会话。

修复内容：

- `web/assets/js/show-agent.js`：`videoStats()` / `captureFrame()` 使用
  `activeVideo()`，大屏时读 `#bigscreenVideo`；`syncBigscreenClock()` 给可见的
  `#bigscreenVideo` 单独挂帧时钟，大屏期间刷新全局 `lastVideoFrameAt`，
  避免舞台看门狗把被遮住的 `#video` 误判为断流。
- `web/index.html`（仅入库的防御层）：`activeStageVideo()` / `markVideoFrame()`
  在大屏时只认 `#bigscreenVideo`；进入/退出大屏和页面回到前台时重置
  `lastVideoFrameAt` 宽限期。
- `scripts/optimization_gate.py`：E2E-A 全缓存时 `host_speech` 为空（缓存行
  不发 OmniTTS 事件），改为回退到接收端 `host_audio.first_audio_after_action_s`
  和 `opening_first_audio.first_audio_s`；不放松任何阈值。

## 门禁（全部只读/隔离）

| 门 | 结果 | 证据 |
|---|---|---|
| dry-run | OK | `dry-run.txt` |
| unit（默认 23 模块） | PASS | `tests/baseline/gates/20261207_121319.GATE.md` |
| unit（本次客户端 6 测试） | PASS | `unit-client.GATE.md`（gate 20261207_130337） |
| components asr/tts/llm/render | PASS（TTS 1 WARN） | `components.GATE.md`（gate 20261207_121844） |
| E2E-A 全缓存（隔离 8016） | PASS 9/9 | `e2e-a.GATE.md`（gate 20261207_123237） |
| E2E-B 缓存 miss（隔离 8017） | PASS 8 缓存 + 1 live | `e2e-b.GATE.md`（gate 20261207_123605） |

关键数值：

- E2E-A n=5：opening **0.213–0.244s（med 0.224）**、final→audio p50
  **0.185–0.269s（med 0.242）**、15 转写、4/4 动作、CER 0。
- E2E-B n=5：opening **0.210–0.228s（med 0.214）**、live miss final→audio
  **2.113–2.250s（med 2.158）**、15 转写、4/4 动作、CER 3.68%。
- components：ASR 0.0798s/0.0368 CER；LLM TTFT 0.2160s；render p50 1.8965s、25fps。
  TTS first_audio 1.096–1.113s 的两轮 PASS，但 6-rep 30 次调用复测漂到
  **1.317–1.391s**（阈值 1.2505），见 `SAMPLES.md`；components 3 轮 2 PASS / 1 FAIL。

说明：E2E-A/B 使用隔离 app（8016 全缓存、8017 删指定 KB answer clip），
复用生产 8002/18010/18800/18830；没有在生产 8010 上建立会议。

## 极限测试（真实大屏）

`soak-bigscreen-real.json`：真实 8016 app + 真实 Qwen3-TTS/MuseTalk，Chromium
舞台页；**先通过 `/api/show/command display_set {bigscreen:true}` 把 show state
置真**（早期 2min/8min smoke 未置该状态，只算普通舞台，已不作为大屏证据）。

- **109 采样 / 604.5s / 6 段 live TTS / 100 次进出大屏 / 后台 12s**
- `samples[*].bigscreen` 和 `browser.bigscreen` **全部 true**
- 可见 video：max frame age **62ms**、max dropped **7**、fps p50 **24.4fps**
- `pc_count=1`、`stall_calls=0`、`stalled=0`、session stable、stage online end
- 后台/回前台：`pc=1`、`stall=0`、lastAge 11ms
- 页面 JS 异常 **0**

## 未覆盖/残留

- 本机 Chromium 为 headless，不能完整复现桌面 Chrome 的窗口遮挡；遮挡条件由
  浏览器单元测试 `test_only_visible_video_frame_updates_watchdog_clock` 直接模拟。
- 60min 长稳、真实 Windows 麦克风/系统音频、Wi‑Fi 抖动仍未测。
- 每句 TTS 预缓冲约 2.2s（`omni_tts_prebuffer_sec=1.92`）没有改；这是独立的
  首声延迟优化，降回 1.28 会重新引入 157/275ms 空洞，需单独基线变更。
- **TTS 共享 8002**：重启前 30 次 first_audio p50 1.317–1.391s；2026-12-07
  15:21 重启服务后 30 次 p50 **1.110s**、gap p90 **1.771s**（恢复）；
  但随后 components 两轮仍因尾部尖峰 FAIL（gap p90 **2.534/2.269**）。
  15:41 现场 5 项议程/`zh_spark_yanglan` 无缓存，opening live
  `first_sound=5.30s`。客户端修复不碰 TTS；全门禁仍不能宣称 0 FAIL。
  详见 `TTS-RESTART-20261207.md`。
