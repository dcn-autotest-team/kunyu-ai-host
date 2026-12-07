# 音画对齐 + 30fps（2026-12-07）

> 解决的问题：明明声音已经出来，嘴型还在后面追；固定 25fps 观感偏慢。
> 生产：150 的 8010 / 卡 6 MuseTalk；代码 `avatars/remote_m150_avatar.py`、
> `avatars/audio_first.py`、`server/webrtc.py`、`musetalk_api.py`、`musetalk_server.py`。
> 验收：单元/集成 + 150 真实播放会议 + trace 首音/首帧时间戳。

## 1. 根因

旧 audio-first 在 `_fetch_one` 里先把 PCM 放进 pacer，再 POST `/render`：

```text
PCM 入 pacer -> 音频时钟启动 -> /render 0.7–1.0s -> 首帧视频才到
```

短回答（没命中首片预渲染）时，`AUDIO_FIRST_STARTUP_RESERVE` 只有 0.1s，
音频先出、视频后到；`_af_feed_video` 还会把已经晚于音频时钟的帧丢掉。
150 的 trace 实测出现过：

| 场景 | audio_pacer_start → render_first_video | 结果 |
|---|---:|---|
| 正常预渲染首片 | 101 ms | video 比 audio 早 1–4 ms |
| 短回答/未预渲染 | 853 ms | audio 比 video 早 **750 ms** |
| 渲染排队 | 1946 ms | audio 比 video 早 **1843 ms** |

这是“声音很快、嘴型跟不上”的直接证据，不是错觉。

## 2. 修复

1. **首片屏障**：`is_start` 的 PCM 不再提前入 pacer。`/render` 返回（或明确
   判定 audio-only）后，才把 PCM 交给 pacer；pacer 设置 `t0` 并唤醒 video
   线程，video 线程才开始解码/入队。
2. **统一时钟**：pacer 的首帧不早于 `t0`；video 首帧 due 也是 `t0`。trace
   现在稳定为 `pacer→video 201ms`、`video→audio 1–3ms`（201ms 是
   `REMOTE_RENDER_AUDIO_FIRST_DECODE_LEAD=0.2` 的解码/入队余量）。
3. **不提前渲染音频**：预渲染命中的长句（开场/串场）仍然在 TTS 缓冲期就
   完成首片，屏障不增加首声延迟；只有没预渲染的短回答会等首片 render
   （通常 0.4–0.9s），换来嘴型从第一个音就和音频对齐。
4. **30fps 输出**：
   - `KUNYU_RENDER_FPS=30`（应用/播放器/缓存播放共用）
   - 渲染服务 `MUSETALK_FPS=30`，素材仍 `MUSETALK_SOURCE_FPS=25`
   - MuseTalk 按输出帧时间映射素材帧：`src_idx = start_frame + round(j*25/30)`，
     待机动作不会被 30fps 拉快
   - 固定缓存 mp4 仍是 25fps，播放器按 30fps 时间轴发帧（重复帧），
     音画时长不变，不需要重建缓存
   - `server/webrtc.py` 的视频 PTS 周期改为 `1/30`（原 40ms）

## 3. 150 实测（2026-12-07）

渲染（卡 6，`MUSETALK_BATCH=32`）：

| 分片 | 30fps 帧数 | warm render | 音频时长 | 余量 |
|---|---:|---:|---:|---:|
| 1.28s 首片 | 38 | 0.96s（冷启动 2.23s） | 1.28s | 0.32s |
| 1.6s 后片 | 48 | 1.08s | 1.60s | 0.52s |

播放（真实浏览器，1080p）：

| 指标 | 结果 |
|---|---|
| 服务端发送 | **30.2 fps**（`admin/metrics` `webrtc.peers[0].video.fps`） |
| 浏览器接收/解码 | **30.0 fps**（10s 内 304 帧，1920×1080，丢包 0） |
| 首帧/首音 trace | `render_first_video` → `webrtc_audio_start` **1–3ms** |
| 旧问题 trace | 修复前 audio 早于 video 750–1843ms |
| 长句内 A/V 偏移 | 浏览器 `audio.currentTime - video.currentTime` 稳定 **约 27–41ms**（12s 采样不漂移） |
| 视频调度 | 首帧后允许提前 2 帧入队（`REMOTE_RENDER_VIDEO_QUEUE_LEAD=0.066`）；`gap_p99` 79→70ms，`max_gap` 116→72ms |

**长会漂移修复**：WebRTC video RTP 每帧 ticks 改为精确 `90000/30=3000`。
旧代码 `int(1/30*90000)=2999`，每秒少 0.33ms，30 分钟可累积约 0.6s；
现在 `VIDEO_TICKS` 精确，长会不会再出现“越说嘴越慢”。

**渲染卡死兜底**：首片 `/render` 等待上限 `REMOTE_RENDER_READ_TIMEOUT_FIRST=4s`；
超时按 audio-only 放行，避免屏障把整句音频一起卡 60s。

首片屏障对未预渲染短回答增加约 0.4–0.9s 的首声等待；预渲染长句/固定话术
不受影响（仍走缓存 0.24–0.26s）。如果现场更在意首声、可以接受一点嘴型
领先，把 `REMOTE_RENDER_AUDIO_FIRST_DECODE_LEAD` 降到 0.1，但不建议低于
首片解码耗时。

## 4. 配置

```bash
# 应用（.env）
KUNYU_RENDER_FPS=30
REMOTE_RENDER_AUDIO_FIRST_DECODE_LEAD=0.2
REMOTE_RENDER_VIDEO_QUEUE_LEAD=0.066
REMOTE_RENDER_READ_TIMEOUT_FIRST=4
REMOTE_RENDER_AUDIO_FIRST=1
# 渲染 systemd drop-in
Environment=MUSETALK_FPS=30
Environment=MUSETALK_SOURCE_FPS=25
```

`KUNYU_RENDER_FPS` 必须同时出现在应用和渲染服务；只改一边会导致视频被
加速/减速（应用时钟和 MP4 帧率不一致）。

## 5. 回滚

- 应用 `.env`：`KUNYU_RENDER_FPS=25`、删除/设 `REMOTE_RENDER_AUDIO_FIRST_DECODE_LEAD=0`
  （回到旧 audio-first 行为）。
- 渲染 systemd：`MUSETALK_FPS=25`；`systemctl daemon-reload && systemctl restart musetalk-render`。
- 先停应用/渲染再一起重启；会议中不要切换，否则会出现 25/30 时钟错配。

## 6. 边界

- 30fps 让渲染负载增加约 20%；当前 1.6s 分片仍有约 0.5s 余量，若并发观众
  很多或卡 6 被其他任务占用，可能出现分片迟到。日志看
  `chunk audio=... render=...`，`render` 持续接近/超过 `audio` 就退回 25。
- 固定缓存是 25fps 源 + 30fps 重复帧，运动细腻度仍受源片限制；要真正
  30fps 缓存需重建（`HOST_FIXED_CACHE_PIPELINE` bump），本次未做。
- 首片屏障以“首声晚 0.4–0.9s”换“从第一个音就对齐”；这是产品取舍。
