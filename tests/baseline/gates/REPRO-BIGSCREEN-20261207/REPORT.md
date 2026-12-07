# 大屏卡顿复现与修复验证（2026-12-07）

## 1. 现场数据（修复前）

生产 8010 旧页面只读快照 `prod-before.json`：

| 时间 | stage | frames | dropped | dropped 比例 | last frame age |
|---|---|---:|---:|---:|---:|
| 11:27:33 | online | 16775 | 16768 | 99.96% | 354694ms |
| 13:08:07 | offline（last seen 827s） | 2810 | 2809 | 99.96% | 123117ms |

结论：浏览器**解码了**成千上万帧，但几乎全部没有呈现；rVFC 停止。
这不是网络丢包（丢包不会让“已解码帧”接近 100% 被 dropped）。

## 2. 受控复现（同一套脚本，旧代码 vs 修复后）

工具：`tests/tools/repro_bigscreen_video.py`

- 旧代码：`ccc49b4` 的 `web/index.html` + `web/assets/js/show-agent.js`
- 修复后：`0963014` 的同两个文件
- 条件：真实 25fps canvas 流；假 RTCPeerConnection；强制大屏覆盖层；
  停止 `#video` 的 rVFC 模拟 Chrome 遮挡；`#bigscreenVideo` 持续播放。

| 指标 | 旧代码 | 修复后 |
|---|---:|---:|
| `ShowAgent.status().video.frames`（统计读到的元素） | **111**（被遮住的 #video） | **222**（可见的 #bigscreenVideo） |
| 统计中的 dropped | 11 | 2 |
| 可见 `#bigscreenVideo` quality | 222 / 2 | 222 / 2 |
| 遮挡 13s 后 last frame age | null（被重连重置） | **45ms** |
| `RTCPeerConnection` 数 | 1 → **2** | 1 → **1** |
| `scheduleAutoReconnect` 次数 | **1** | **0** |
| `stalled` | false（旧 show-agent 无大屏判断） | false |

证据：`old.json` / `new.json` / `old.png` / `new.png`。

## 3. 修复后验证（已跑）

- 客户端 6 个浏览器/静态回归：`20261207_130337.GATE.md` PASS。
- 真实 8016 app + 真实 TTS/LLM/MuseTalk，3 段实时回答 + 60 次进出大屏：
  `live-stress.json`，48 采样，`pc_count=1`、`stall_calls=0`、`stalled=0`、
  max dropped 9、近似 25.5fps。
- §8 门禁：dry-run OK；unit 23 PASS；components PASS（TTS WARN）；
  E2E-A 9/9 PASS（0.228s / 0.185s）；E2E-B 8+1 live PASS（0.211s / 2.158s）。
  证据目录：`tests/baseline/gates/BIGSCREEN-VISIBLE-20261207/`。

## 4. 结论

复现成功：旧代码在“大屏遮住 #video、但 #bigscreenVideo 仍在播”的条件下，
统计读到被遮住的元素，且看门狗误判为断流并重建会话。修复后同一复现步骤
统计切到可见元素，13s 遮挡期间 0 次重连。门禁和极限测试均通过。

## 5. 注意

- 本复现使用 headless Chromium + 人工停止 #video rVFC 来稳定模拟桌面 Chrome
  的遮挡行为；现场快照是真实 Chrome 页面。
- 60min 长稳、真实 Windows 麦克风/系统音频仍未测。
- 每句 TTS 预缓冲约 2.2s 仍在（`omni_tts_prebuffer_sec=1.92`），本次未改。
