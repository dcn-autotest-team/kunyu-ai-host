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
   - 固定缓存：`fixed_cache_store.FPS` 跟随 `KUNYU_RENDER_FPS`；30fps 缓存
     由 `/render` 直接生成 30 帧/秒，播放器按 `clip.meta.fps=30` 1:1 播放，
     不再用 25fps 源重复帧。旧 25fps clip 的 key/meta 是 fps25，不会被误用；
     当前形象已重建 **10 条 30fps clip**（如 5.92s=178 帧，178/178 唯一帧）。
     缓存播放另加 `HOST_FIXED_CACHE_VIDEO_LEAD_FRAMES=3`，实测 30.0fps。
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
| 视频调度 | 首帧后允许提前 2 帧入队（`REMOTE_RENDER_VIDEO_QUEUE_LEAD=0.066`）；单观众 `gap_p99` 79→70ms，`max_gap` 116→72ms |
| 双观众 | 两个 1080p 页面同一 sessionid，均 29.5fps；A/V 偏移分别 45.8ms / 70.8ms，10s 内不漂移；`gap_p99` 63ms，`max_gap` 203ms（长句末尾/句间，非持续语音中段） |
| 刷新接回 | 同一标签页 reload 后自动接回同一 sessionid；A/V 偏移 45.6→64.1ms，4s 内稳定；无重渲染 |
| 长句持续语音 | 4/8/12s 采样 A/V 偏移恒为 **25.8ms**；12s 窗口 `gap_p99 64.2ms`、`max_gap 75.5ms`；4s 窗口的 185.8ms 峰值为句首/切换过渡，不是持续语音中段 |
| 真 30fps 缓存 | 当前形象 10 条 clip：meta `fps=30`，5.92s=178 帧且 **178/178 唯一帧**；缓存播放浏览器 **30.0fps**，A/V 偏移 40ms，`gap_p99 44.6ms` |
| 真 30fps 直播（最终状态） | 浏览器 **30/29.8fps**，1080p；A/V 偏移 **18.1–18.2ms**；`gap_p99 44.3–44.5ms`，`max_gap 190.6ms` 为句首/切换过渡 |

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
HOST_FIXED_CACHE_VIDEO_LEAD_FRAMES=3
REMOTE_RENDER_AUDIO_FIRST=1
# 渲染 systemd drop-in
Environment=MUSETALK_FPS=30
Environment=MUSETALK_SOURCE_FPS=25
```

`KUNYU_RENDER_FPS` 必须同时出现在应用和渲染服务；只改一边会导致视频被
加速/减速（应用时钟和 MP4 帧率不一致）。

### 4.1 真 30fps 缓存重建（当前形象）

```bash
KUNYU_RENDER_FPS=30 venv/bin/python -m avatars.fixed_cache_prebuild \
  --from seed --seed-file deploy/cache/seed_wave_m01.json \
  --avatar <当前 renderable 形象> --voice zh_meet_m01 \
  --cache-dir /root/kunyu-app/meeting_host/cache \
  --app-url https://127.0.0.1:8010 \
  --render-url http://127.0.0.1:18830 --tts-server http://127.0.0.1:8002 \
  --no-prune
```

重建前删掉该 avatar 的旧 25fps clip（如果 meta `fps=25`）；新 clip 写入后
`meta.fps=30`，应用重启后 `fixed_cache_store.FPS=30` 才会命中。当前生产
`tpl_warm_illustrated_woman` 与 `tpl_warm_studio_woman` 各已重建 10 条；其他形象切换后需按同命令重建自己的
缓存。旧的 25fps clip 不会被 30fps 应用播放（key 含 fps）。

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

## 7. 2026-12-08 现场“跳帧/僵硬”排查

### 7.1 发现

- 150 上除生产 8010 外，还残留两个旧 app 实例：8015（a36）、8017（wave_stage_man，E2E 配置）。它们与生产共用 `logs/app.log`，并占用 CPU/渲染请求，干扰日志和排障。已终止，8015/8017 端口关闭，目前只保留 8010。
- `REMOTE_RENDER_AUDIO_FIRST_VIDEO=drop` 在分片迟到时会丢视频帧；实测 1.6s 分片 render 约 1.0s 时，单分片丢帧可达 16–18/40，用户观感就是“跳帧”。
- 模板本身也有观感差异：T04/T10 是 95 帧/3.8s 动作片段，循环频繁；T04/T25 是插画风格，运动幅度有限，容易显得“僵”。

### 7.2 调整

```bash
# .env
REMOTE_RENDER_AUDIO_FIRST=1
REMOTE_RENDER_AUDIO_FIRST_LOOKAHEAD=0.25
REMOTE_RENDER_AUDIO_FIRST_VIDEO=delay   # 不再丢迟到帧
REMOTE_RENDER_VIDEO_QUEUE_LEAD=0.066
REMOTE_RENDER_VIDEO_DROP_TOLERANCE=0.08 # 仅 drop 模式生效，2 帧容差
```

- `remote_m150_avatar.py` 增加 `VIDEO_DROP_TOLERANCE`（默认 0.08s，2 帧@25），并记录每片 `video frame drops=x/y`，便于判断是分片迟到还是源素材问题。
- `delay` 模式不丢帧；代价是视频可能最多滞后约 65ms。实测 `audio.currentTime - video.currentTime` 在 10s 内稳定 **63–65ms**，不漂移；把 video queue lead 加到 0.5s 会增到 82ms 且不改善起播，已回退 0.066。
- 停止旧 8015/8017 后，干净播放 10s 没再出现 `video frame drops` 日志；暖机后 `actual avg final fps` 到 **30.0**（开头 100 帧仍可能 24–29，属于首片/起播）。

### 7.3 模板建议

- 照片级、380 帧/15.2s：T16、T13、T01、T19、T22、T28。优先 T16/T13。
- 95 帧/3.8s：T04、T10，动作短、循环频繁，适合动作演示，不适合长时间待机。
- 插画：T04、T25，运动幅度和真实感有限，观感比照片级更僵。

## 8. 2026-12-08 发布前话音同步门禁（已修复一处回归）

### 8.1 生产 `.env` 与 §7.2 不一致

发布前核查发现 150 的 `/root/kunyu-app/.env` 仍是：

```bash
REMOTE_RENDER_AUDIO_FIRST_VIDEO=drop
```

而 §7.2 的修复结论是 `delay`。`drop` 按“解码时刻”丢帧，分片迟到时
会把整片视频帧丢光，浏览器 30fps 实际是重复/保持帧（嘴唇冻结），但
`audio.currentTime - video.currentTime` 仍稳定在 27–29ms，**只看元素偏移
会误判同步良好**。实测：

| 场景 | 丢帧 | 元素偏移 | 内容级口型 lag |
|---|---:|---:|---:|
| `drop`，冷 TTS（1.92s 预缓冲等了 4.41s） | 每片 36/36–48/48，全丢 | 27ms 恒定 | 600ms（30s 长句） |
| `drop`，热 TTS | 30s 累计 **150 帧 / 8 片** | 29.2ms 恒定 | 200ms（弱相关） |
| `delay`（修复后） | **0** | 28.0–30.8ms 恒定 | **100ms（corr 0.33，节拍段）** |

修复：`.env` 改为 `REMOTE_RENDER_AUDIO_FIRST_VIDEO=delay`，备份
`/root/kunyu-backups/env-before-avsync-20261208-030515.bak`；无会议时
`systemctl restart kunyu-app`。

### 8.2 新门禁 `tests/tools/av_sync_gate.py`

真实 Chromium WebRTC 播放（隔离实例，同生产 config/.env/render/TTS），
20Hz 采样：

- 音频包络：`AnalyserNode` on the WebRTC audio track；
- 视频嘴部区域帧间像素差（crop 0.44–0.66 × 0.20–0.42）+ 全帧运动；
- `audio.currentTime - video.currentTime`、`getVideoPlaybackQuality`、
  `getStats`；
- 服务端日志 `video frame drops=x/y`。

两阶段：先 14s 节拍段（`吧嗒啪哒…`）做包络互相关**诊断**（±600ms），再
30s 自然长句做稳定性/丢帧/fps/斜率。硬门禁：

- `render.no_frame_drops == 0`；
- `av.element_offset_p50 <= 150ms`、`drift <= 80ms`、
  `|slope| <= 10ms/min`（30 分钟 ≤300ms）；
- `av.frame_media_offset`：rVFC 视频帧 `mediaTime` 与同一时刻音频播放头
  `audio.currentTime` 的差，`|p50| ≤100ms`、`p95_abs ≤150ms`、
  `drift ≤150ms`；这是直接呈现时间判据，不受节拍周期影响；
- `av.video_fps >= 28.5`、`packetsLost == 0`；
- `av.video_motion_active >= 0.50`（语音期间画面确实在动）；
- 嘴部包络 `av.content_lag` 只作诊断（SKIP）：节拍段会周期性错一拍
  （同配置可见 100/−250/450ms 峰值），不能硬判。

通过 artifact：`tests/baseline/gates/AVSYNC-RELEASE-FINAL-20261208.GATE.md`
（12 PASS / 0 FAIL / 3 SKIP）；部署后
`tests/baseline/gates/AVSYNC-POSTDEPLOY3-20261208.GATE.md`
（13 PASS / 0 FAIL / 3 SKIP，frame media offset p50 **-20.3ms**、
p95_abs **38.9ms**、slope 1.94ms/min）；故障对照：
`AVSYNC-DROP-BASELINE-20261208.GATE.md`（FAIL，150 帧丢帧）。

### 8.3 同批发布阻断

- T16 `tpl_meeting_room_man` 原本没有固定话术缓存，已重建 10 条 30fps/m01
  clip（`meeting_host/cache/clips/tpl_meeting_room_man/`），E2E-A 由 miss
  转 PASS。
- render 基线仍是 25fps/wave，30fps/T16 的候选基线待批准；详见
  `deploy/docs/BASELINE-CHANGE-20261208-RENDER-30FPS.md` 与
  `deploy/docs/RELEASE-PREP-20261208.md`。
