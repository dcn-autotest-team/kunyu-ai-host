# 舞台播报中切轮播 / 女主播 / 小泰 与无声（P0，2026-12-24）

## 现场证据（150，只读，未重启、未改配置、未解除 HOLD）

- 2026-12-23 23:54:39.931 CST：`fixed-cache` 为 cue-10 生成纯音频缓存
  `key=4de664f9065b141059f1`，`audio_only=True`，232 字，44.72s，
  avatar `tpl_warm_studio_woman`，voice `zh_xt_f_doubao`。
- 23:54:40.652：`rundown_take` cue-10 `acked=true`（audit rev 1144）。
- 23:54:40.672：`[RemoteM150] cache hit kind=advance chars=232`，开始播报。
- 23:54:53.048/051：`send_msg was cancelled`、`Connection state is closed`。
- 23:54:54.200：`POST /api/rtc/stage-resume` 重连成功；23:54:55.343 connected。
- 23:55:03.7：舞台页整页重载（`GET /assets/js/kickoff-core.js`、
  `home-voice-chat.js`），此时默认轮播成为可见画面。
- 23:55:04/06/13：连续 `POST /offer` 重建接收端，画面经女主播原始帧回到小泰。
- 23:55:16 起 cue-11 连续三次 `acked=false`（`主舞台未确认当前画面`）。
- `logs/monitor.log`：23:54:57 最低 7.2fps、23:56:57 最低 2.1fps。
- 台词音频与 44.72s 缓存原文见 `test-artifacts/live-incident-20261223/`
  （`show-state-235753.json`、`live-evidence.txt`、`incident-livetalking-2354.txt`、
  `audio16k.wav` sha256 `31a4321212aa170fdb8a0bf96a76f50bc3deb4c4ab6cf737832cf7e68416e1bc`）。

## 根因

`avatars/remote_m150_avatar.py` 的 `_render_audio_first_loop` 与
`_render_legacy_loop` 只在 `_frame_queue` 取空时才补发 idle/hold 视频帧。
`audio_only=True` 的 fixed-cache 台词（及渲染失败纯音频回退）持续把 PCM 塞进
`_frame_queue`，循环全程走不到空队列分支，WebRTC 视频轨 44.72s 没有任何帧。

`web/index.html` 的 2s 看门狗（10s 无可解码新帧 → `scheduleAutoReconnect('stalled')`）
因此判定假在线并重建接收端：先露待机轮播，重连/刷新后露原始视频帧（女主播），
随后小泰画布恢复；重建同时打断音频轨道，表现为主页/大屏无声。

## 修复

- 新增 `RemoteMuseAvatar._push_stall_video_frame()`：按现有节流参数
  （`AF_STALL_AFTER` / `AF_IDLE_MIN_STEP` 与队列深度上限）向同一发送端补发 hold 帧；
  两个渲染循环都在音频处理路径上调用，不再依赖“队列为空”。
- legacy 循环对真实视频帧更新 `_af_last_video_at`，只有 ≥0.5s 无真实帧才补帧，
  避免把正常 25fps 帧间抖动当成缺帧。

## 回归断言

- `tests/test_remote_m150.py::AudioOnlyVideoContinuityTest`：两种渲染循环在
  1s 纯音频持续喂料下，视频帧 ≥15 帧、最大帧间隔 <0.35s，音频 `start`/`end`
  各一次且不丢样本。
- `tests/test_stage_audio_only_continuity_browser.py`：真实 `web/index.html` +
  RTC 接收端播放 13s audio-only 台词；rAF 逐帧断言轮播层始终隐藏、小泰画布始终可见、
  `connState=connected`、`drivingState=live`；全程单次 `/offer`、无 `stage-resume`、
  无重载、音频未暂停/未静音、`audioTrack.state=live`、RTP 音频字节/能量递增、
  analyser RMS>0.005，覆盖 1440×900 与 390×844。

## 验证结果

- `PYTHONPATH=<stub> python -m unittest tests.test_remote_m150 -v`：48 tests OK。
- `python -m unittest tests.test_stage_audio_only_continuity_browser -v`：
  2 tests OK（1440×900 / 390×844）。
- 44.72s 原始 cue-10 音频（真实 Chromium 1440×900、390×844，逐帧监控）：
  - 每个视口仅 1 次 `/offer`，0 次 `stage-resume`，0 次重载。
  - 覆盖层样本 0、画布缺失样本 0、rAF 违规 0（tick 2739 / 2757）。
  - 视频帧 62→781 / 53→777；音频字节 5190→309514 / 3990→309514；
    音频能量 0.010→1.468 / 0.009→1.470；analyser RMS 峰值 0.156 / 0.160；
    音频轨静音样本 0；页面错误 0。
  - 录屏/截图/时间线：`test-artifacts/live-incident-20261223/after/`
    （`stage-1440x900.webm`、`stage-390x844.webm`、各时间点 PNG、
    `timeline-1440x900.json`、`timeline-390x844.json`）。
