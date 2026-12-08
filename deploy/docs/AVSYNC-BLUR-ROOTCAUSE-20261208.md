# 嘴型/清晰度问题根因与修复 — 2026-12-08

> 适用：150 生产（T16 `tpl_meeting_room_man`，30fps，8010/18830/8002）。
> 相关提交：`7883e40`、`f5c6bea`、`4eb3d3e`。基线：`tests/baseline/20261208_t16_30fps`。

## 1. 用户症状对应的真实证据

| 症状 | 证据（修复前） |
|---|---|
| 嘴型停住/跳帧，与声音对不上 | `[RemoteM150] video resync drops` 单句累计 **533** 帧（echo 长句）；生产窗口 **375 / 450 / 530** 帧；`actual avg final fps` 掉到 **5.4–6.7fps** |
| 长回答开头嘴型追不上 | 300 字 chat 每句 chunk 2/3 在音频已经起播后才 decode，`resync drops=35–104` |
| 慢 TTS 时段声画错位 | 生产 20:46 窗口：TTS `supply=0.59x`、`target=4.11s`，播放中途欠载 **1.54s**，随后仍 `resync drops=167` |
| 画面发虚 | 1920×1080@30 浏览器入站 H264 实测 **0.4–1.6 Mbps**（aiortc 默认 H264=1 Mbps）；render 缓存帧的清晰度与 1920×1080 源图一致，损失发生在第二次 WebRTC 编码 |
| 固定话术也变慢/更容易卡 | `fixed cache has no clips for voice='...' (cached voices={})`：换形象/音色后缓存 key 全部 miss，opening/closing 等改为现场 TTS（首声 +3–4s，慢供给时更易欠载） |

## 2. 根因（按影响排序）

### R1. 解码队列 8 帧 = 把整条渲染管线钉在播放速度上
`RemoteMuseAvatar._video_queue` 只有 8 帧（267ms@30fps），`_af_video_sources` 只有 4。
`_af_feed_video()` 解码到第 8 帧就阻塞 → `/render` 结果无法继续被消费 → fetch 线程又被
`_af_video_sources` 卡住。render 本身约 0.7–0.8× 音频时长，但管线实际只能跟着播放走，
后面的 chunk 到 decode 时片头已过期，`resync` 开始成串丢帧。

- 修复：`REMOTE_RENDER_RAW_QUEUE=64`（约 2.1s 帧）、`REMOTE_RENDER_SOURCE_QUEUE=16`。
- 实测：旧 8 帧长句 533 drops；64 帧同一场景 0 drops（`AVSYNC-OLD-ALL-CONTROL-20261208` vs `AVSYNC-FIX-20261208`）。

### R2. 长句首片只等 0.2s，第 2/3 片必然迟到
首片 render 完成后音频立即起播；chunk 2/3 的 render 各约 1.0s，若没有额外 lead，
它们的片头在 decode 时已经过去 0.3–1.0s。

- 修复：长句（kind=opening/closing/advance/time_check/prompt 或 text≥60 字）首片前等
  `REMOTE_RENDER_LONG_DECODE_LEAD=1.0s`；短回答仍用 `AUDIO_FIRST_DECODE_LEAD=0.2s`，
  保住 E2E-B final→audio 3.2s 目标。
- 实测：长 chat 35–104 drops → 0；短回答 0 drops 不变。

### R3. 慢 TTS 供给 + 自适应预缓冲低估
Qwen3-TTS 实测可掉到 0.53–0.59x。旧自适应只按首块后的速率估算，目标 4.11s，
实际播放中供给继续下降 → 音轨排空、暂停，render 又追不上已过期的 chunk。

- 修复：低于 0.9x 时按“实测率 −0.15”保守估算缺口；`ADAPTIVE_PREBUFFER_MAX_SEC` 6→8s。
  0.5x 确定性假 TTS 测试：target=8s，整句 0 gap / 0 drops（旧 2s 目标会反复欠载）。
- 代价：极慢供给时首声会更晚（8s 音频缓冲）；90 字片段上限仍把最坏情况限制在约 10–15s。

### R4. 欠载时钟只修了视频，音频 pacer 仍按原 t0 补发
`delay` 策略只把视频 due 后移；音频 pacer 仍按原 t0 目标，停顿后会一次性补发整段，
audio 冲到 video 前面，`resync` 继续丢帧。

- 修复：同一 `_af_anchor_shift` 同时加到视频 due 和音频 pacer target；多次停顿用累加（`+=`），
  不再 `max`。画面和声音一起冻结/恢复，不再补发。

### R5. 门禁盲区：只统计 `video frame drops`，没统计 `video resync drops`
`delay` 策略下 `should_drop_due()` 永远 false，`video frame drops` 恒为 0；
旧 `av_sync_gate.py` 因此能在嘴型冻结时 PASS（`AVSYNC-ROOTCAUSE-20261208`：0 drops、13 PASS）。
新的累计丢帧走的是另一条日志 `video resync drops=N/M`。

- 修复：`av_sync_gate.py` 解析 resync 增量并纳入 `render.no_frame_drops`；报告同时显示两项。
- 实测：旧配置 `AVSYNC-OLD-ALL-CONTROL-20261208` → **1342 resync drops、2 FAIL**；
  新配置 `AVSYNC-FIX-20261208` → **0 resync drops、13 PASS / 0 FAIL**。

### R6. WebRTC H264 默认 1 Mbps → 1080p 发虚
aiortc `H264Encoder.DEFAULT_BITRATE=1000000`、`VP8=500000`，与分辨率无关。
150 实测入站 1080p30 只有 0.4–1.6 Mbps；render MP4 本身（CRF23）清晰度与源图一致。

- 修复：`server/rtc_manager.py` 启动时调高 aiortc codec 默认值：
  `KUNYU_WEBRTC_VIDEO_BITRATE=6000000`、`MAX=10000000`；VP8 fallback 3/6 Mbps。
- 实测：同一隔离页面 1080p30 入站 **2.6–10 Mbps**（说话段约 5–6 Mbps）。

### R7. 换形象/音色后未重建固定缓存（当前部署还踩到）
缓存 key 含 avatar+voice；`programme.json` 选 `zh_spark_yanglan` 时，
`tpl_meeting_room_man` 只有 m01 clip → 所有固定话术现场 TTS。慢供给叠加 R1–R3，
就是“最近突然嘴型/画面都变差”的触发条件之一。

- 已处理：2026-12-08 13:19 为 `tpl_meeting_room_man + zh_spark_yanglan` 重建 10 条 30fps clip，
  `ClipStore.lookup(kind=opening, voice=zh_spark_yanglan)` 命中；m01 10 条保留。
- 运维要求：每次换形象/音色必须 `fixed_cache_prebuild`，否则状态里会一直出现
  `fixed cache has no clips for voice=...`。

## 3. 改动文件

- `avatars/remote_m150_avatar.py`：raw/source 队列、长句 lead、音频欠载时钟 shift、trace。
- `avatars/audio_first.py`：`startup_reserve_sec()` 纯函数 + 单测。
- `tts/omnitts.py`：慢供给保守预缓冲（速率安全量、cap 8s）。
- `server/rtc_manager.py`：aiortc H264/VP8 码率预算。
- `tests/tools/av_sync_gate.py`：resync drops 纳入硬门禁。
- `tests/test_audio_first.py`、`tests/test_omnitts_buffer.py`：对应单测。

## 4. 验收证据（2026-12-08）

| 门禁 | 结果 | Artifact |
|---|---|---|
| dry-run | PASS | 2026-12-08 13:38 输出 `DRY RUN: OK` |
| unit-only（31 modules） | PASS | `20261208_133803.GATE.md` |
| components asr/tts/llm/render | PASS（tts WARN） | `20261208_133514.GATE.md` |
| E2E-A 全缓存 0.5/0.5 | PASS（final→audio 0.184s、opening 0.293s） | `20261208_133855.GATE.md` |
| E2E-B 缓存 miss 3.2/0.5 | PASS | `E2E-B-20261208-AVFIX2.GATE.md` |
| AV 同步内容门禁 | 13 PASS / 0 FAIL / 3 SKIP，resync=0 | `AVSYNC-FIX-20261208.GATE.md` |
| AV 旧配置对照 | 2 FAIL（1342 resync drops） | `AVSYNC-OLD-ALL-CONTROL-20261208.GATE.md` |

单测直接结果：`tests.test_audio_first`、`tests.test_remote_m150`、`tests.test_omnitts_buffer` 共 69 项 OK。

## 5. 回滚

- 代码：`git revert 4eb3d3e f5c6bea 7883e40`（按依赖顺序从新到旧）→ 同步/重启。
- 码率：临时 `KUNYU_WEBRTC_VIDEO_BITRATE=1000000` 可回到旧模糊画面（不推荐）。
- 队列/长句 lead：`REMOTE_RENDER_RAW_QUEUE=8`、`REMOTE_RENDER_SOURCE_QUEUE=4`、
  `REMOTE_RENDER_LONG_DECODE_LEAD=0.2` 可回到旧行为（会重现 resync drops）。
- 缓存：spark 10 条为新增，不影响 m01；需要回退形象/音色时按 `programme.json` 切换后再 prebuild。

## 6. 未闭环

- 0.5x 以下 TTS 供给仍靠 8s 预缓冲兜底；更慢时仍可能有一次欠载（门禁会记为 resync drops）。
- 固定缓存仍有 10 条 25fps 的 spark 旧 clip（`fps!=30` 会被过滤，不参与播放）；未删除。
- AV 内容包络 `av.content_lag` 仍只作诊断（周期节拍会错一拍）；硬判据是
  `frame_media_offset` + resync=0 + 视频 motion/fps。
