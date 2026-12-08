# 发布前准备与话音同步验收 — 2026-12-08

> 范围：发布前回归 + 重点话音同步（A/V）实测。环境：150 生产机（`kuntai`），
> 8010 T16 `tpl_meeting_room_man`，渲染 18830，TTS 8002，ASR 8001，LLM 18010。
> 结论：**发现并修复 1 个 A/V 发布阻断 + 1 个缓存发布阻断；30fps/T16
> render 基线已批准并迁移；五道门禁全部 PASS（components 使用新官方基线，
> TTS 为 WARN 非 FAIL）。**

## 1. 结论速览

| 项目 | 结果 | 证据 |
|---|---|---|
| 话音同步（长句 30s + 节拍段） | **PASS** | `tests/baseline/gates/AVSYNC-RELEASE-FINAL-20261208.GATE.md` |
| 话音同步（部署后烟测） | **PASS**（frame media offset p50 **-20.3ms** / p95_abs **38.9ms**；0 丢帧；30fps） | `tests/baseline/gates/AVSYNC-POSTDEPLOY3-20261208.GATE.md` |
| 话音同步（故障对照 `drop`） | **FAIL（已修复）** | `tests/baseline/gates/AVSYNC-DROP-BASELINE-20261208.GATE.md` |
| 内容级口型同步（节拍段） | **PASS**（lag 100ms / corr 0.33） | `tests/baseline/gates/AVSYNC-PLOSIVE-TEST-20261208.GATE.md` |
| 门禁 1 dry-run | PASS（终端 `DRY RUN: OK`，self-check 34 PASS/0 FAIL；dry-run 不落 artifact） | `scripts/optimization_gate.py --dry-run` 输出 |
| 门禁 2 unit-only | PASS（23 modules） | `tests/baseline/gates/UNIT-RELEASE-20261208.GATE.md` |
| 门禁 3 components | **PASS（官方 30fps 基线）**：ASR/LLM/render PASS，TTS WARN，unit PASS | `tests/baseline/gates/COMPONENTS-RELEASE-20261208.GATE.md` |
| 门禁 4 E2E-A 全缓存 | **PASS**：final→audio p50 **0.470s**、opening **0.278s** | `tests/baseline/gates/E2E-A-RELEASE-20261208.GATE.md` |
| 门禁 5 E2E-B 缓存 miss | **PASS**：live miss **2.331s / 3.2s**、cache p50 0.218s、opening **0.299s** | `tests/baseline/gates/E2E-B-RELEASE-20261208F.GATE.md` |

> 口径说明：以上五道门均使用新官方基线
> `tests/baseline/20261208_t16_30fps`。旧 25fps 基线下的 components FAIL
> （`render.latency_p50`/`render.fps_tolerance`）只保留为迁移前对照
> （`20261208_031832`、`COMPONENTS-T16-30FPS-20261208`），不再是当前门禁结论。

## 2. 发现 1（发布阻断，已修复）：A/V 丢帧导致“嘴型追不上”

### 现象

150 的 `.env` 里 `REMOTE_RENDER_AUDIO_FIRST_VIDEO=drop`，而
`deploy/docs/PLAYBACK-AVSYNC-30FPS-20261207.md` §7.2 明确要求 `delay`。
`drop` 在分片迟到时按“解码时刻”丢帧：

- 冷 TTS（首句 4.41s 才攒够 1.92s）时，整段每片 `video frame drops=42/42`、
  `36/36`……全部帧被丢，浏览器 30fps 实际是重复/保持帧（嘴唇冻结）。
- 热 TTS 时仍有 9–20/42 的早期丢帧；一次 30s 长句累计 **150 帧 / 8 片**。
- 关键陷阱：浏览器 `audio.currentTime - video.currentTime` 始终稳定在
  **27–29ms**（两个媒体元素共享 WebRTC 时钟），只看元素偏移会误判“同步良好”。

### 修复

```bash
# /root/kunyu-app/.env
REMOTE_RENDER_AUDIO_FIRST_VIDEO=delay
```

备份：`/root/kunyu-backups/env-before-avsync-20261208-030515.bak`。改后
`systemctl restart kunyu-app`（当时 `running=false`，无会议）。

### 修复后实测（隔离实例，同生产 config/.env/render/TTS）

| 指标 | drop（修复前） | delay（修复后） |
|---|---:|---:|
| 丢帧 | 150 帧 / 8 片 | **0** |
| 元素偏移 p50 | 29.2ms | **28.0ms** |
| 偏移漂移（40s） | 0.0ms | **0.0ms** |
| 斜率 | 0.0ms/min | **0.0ms/min** |
| 视频 fps | 29.97 | **29.84–29.95** |
| 丢包 | 0 | 0 |
| 内容级口型 lag（节拍段） | 200ms（弱相关） | **100ms（corr 0.33）** |

### 更强判据（部署后实测）

嘴部包络互相关在节拍段存在周期性歧义：同一段配置可给出 100ms、−250ms、450ms
等峰值，不能作为硬门禁。新增直接判据 `av.frame_media_offset`：在
`requestVideoFrameCallback` 里记录视频帧 `mediaTime` 与同一时刻音频播放头
`audio.currentTime`，比较二者：

- 部署后烟测（`AVSYNC-POSTDEPLOY3-20261208`）：p50 **-20.3ms**、
  p95_abs **38.9ms**、drift 77.5ms、slope **1.94ms/min**，0 丢帧、29.87fps；
- 结论：视频帧呈现时间与音频播放头相差约 20–39ms（一帧以内），实际口型同步；
- 嘴部包络 `av.content_lag` 保留为诊断（SKIP），不再硬判。

新增门禁 `tests/tools/av_sync_gate.py`：真实 Chromium WebRTC 播放，20Hz
采样音频包络（AnalyserNode）+ 视频嘴部区域帧间差 + 元素时钟 +
`getVideoPlaybackQuality` + `getStats` + 服务端 `video frame drops` 日志。
默认先播 14s 节拍段做内容诊断，再播 30s 自然长句做稳定性/丢帧/fps/漂移。

复现：

```bash
cd /root/kunyu-app
venv/bin/python tests/tools/av_sync_gate.py --id AVSYNC-RELEASE-20261208 --duration 30
venv/bin/python tests/tools/av_sync_gate.py --id AVSYNC-DROP-BASELINE --video-policy drop  # 对照，应 FAIL
```

## 3. 发现 2（发布阻断，已修复）：T16 没有固定话术缓存

生产 `config.yaml` / render 当前形象是 `tpl_meeting_room_man`（T16），但
`meeting_host/cache/clips/` 下只有 `wave_stage_man`、`tpl_warm_*`、`a36`，
**没有 T16**。后果：

- 开场/串场/固定问答全部走 live TTS+render，E2E-A 全缓存门禁必失败；
- 现场首声变慢、口型链路压力变大。

已按 AGENTS §4.1 重建：

```bash
KUNYU_RENDER_FPS=30 venv/bin/python -m avatars.fixed_cache_prebuild \
  --from seed --seed-file deploy/cache/seed_wave_m01.json \
  --avatar tpl_meeting_room_man --voice zh_meet_m01 \
  --cache-dir /root/kunyu-app/meeting_host/cache \
  --app-url https://127.0.0.1:8010 --render-url http://127.0.0.1:18830 \
  --tts-server http://127.0.0.1:8002 --no-prune
```

结果：10/10 条，全部 `fps=30`、`voice=zh_meet_m01`，7.1MB；重启 8010 后
E2E-A 由“缓存 miss”转为 **PASS**（final→audio p50 0.437s，opening 0.276s）。

## 4. 门禁基线：30fps/T16 已批准迁移（2026-12-08）

旧基线 `tests/baseline/20261206_m01/render.json` 是历史 `wave_stage_man`
**25fps**（4s 输入 100 帧，p50 1.8985s）。当前产品是 **T16 30fps**（4s 输入
120 帧）。同一段音频多 20% 帧，总延迟自然 +15%，但**单帧更快**：

| 基线 | 形象 | fps | 4s 帧数 | p50 | 单帧 |
|---|---|---:|---:|---:|---:|
| 旧 20261206_m01 | wave_stage_man | 25 | 100 | 1.8985s | 18.99ms |
| 新 20261208_t16_30fps | tpl_meeting_room_man | 30 | 120 | 2.1759–2.1932s | 18.1–18.3ms |

官方目录：`tests/baseline/20261208_t16_30fps/`（render.json 为实测 n=3，
asr/tts/llm/e2e 复制旧基线）。批准后实测：

- `RENDER-30FPS-CANDIDATE-20261208`：PASS（p50 2.1759s ≤ 2.4125，
  fps 30，120 帧精确）；
- `COMPONENTS-T16-30FPS-20261208`：PASS（asr PASS / tts WARN / llm PASS /
  render PASS / unit PASS）。

**已按用户 2026-12-08 发布准备指令采用**：AGENTS §8、`scripts/release_agent.py`
默认基线均改为 `tests/baseline/20261208_t16_30fps`；旧 `20261206_m01`
保留为 25fps 历史对照/回滚。批准记录见
`deploy/docs/BASELINE-CHANGE-20261208-RENDER-30FPS.md`（APPROVED 2026-12-08）。
迁移后官方五道门禁的 components 不再因 `render.latency_p50` +
`render.fps_tolerance` FAIL；此前的 25fps FAIL 是基线口径问题，不是运行时回归。

## 5. 其它门禁与已知项

- TTS 组件：WARN，`tts.duration` 14.49% vs 15% 上限（同文本 c1 CV 15.5%
  等历史证据）；非阻断。
- ASR：PASS（22s）；LLM：PASS（7.9s）；unit：23 modules PASS。
- 既有已知测试缺口不变：`test_host_resilience` 1 error（stub 未跟上
  `capture` 参数）、`test_rtc_lifecycle` 6 errors（aiortc 卸载）、
  `test_tts_edge_loop` 缺 edge_tts、`test_audio_capture` 无声卡。
- 隔离实例端口：E2E-B 必须在 8016–8020（`run_host_scenario.py --pcm-timing`
  的 allow-list），否则 rc=2。

## 6. 发布前剩余动作

1. **提交/推送/部署**：`ee8c316` 已 push 到 `backup` 的 `main`；门禁修正
   （frame-media 判据）随后续 commit 推送并在 150 本机重新部署。当前
   `/root/kunyu-app/VERSION` 与 `web/VERSION` 记录部署 commit（见文件）。
2. **sync-150.sh 说明**：本沙箱的 `ssh kuntai` 公钥被拒，且脚本是 CRLF
   行尾（Linux 下 `set -o pipefail` 报错），无法按原脚本执行；已按脚本
   同款步骤在 150 本机执行 `git archive HEAD | tar -x`（排除
   `config.yaml/.env/certs/data/meeting_host/venv/logs`）+ 写 VERSION +
   重启 + 健康检查。`.env` 的 `delay` 与 T16 缓存均保留。
3. 生产 `.env` 已是 `delay`；若重建/换机，记得同步该键。
4. T16 缓存是 150 数据，不进 git；换形象/音色需重建（命令见 §3）。
5. 真实会议烟测：浏览器 `host.html` 收音/共享音频 → 说话看口型/字幕 →
   结束出纪要；录屏在 `data/record/`。

## 7. 证据索引

- A/V 门禁：`tests/tools/av_sync_gate.py`
- E2E-B 隔离门禁：`tests/tools/e2e_b_gate.py`（复制 T16 缓存、删除 miss clip、8016–8020 隔离实例）
- A/V 通过：`tests/baseline/gates/AVSYNC-RELEASE-FINAL-20261208.GATE.md`（+ 同名目录 samples/frames/metrics/app.log）
- A/V 部署后烟测：`tests/baseline/gates/AVSYNC-POSTDEPLOY3-20261208.GATE.md`（frame media offset p50 -20.3ms / p95 38.9ms）
- A/V 故障对照：`tests/baseline/gates/AVSYNC-DROP-BASELINE-20261208.GATE.md`
- 节拍段内容 lag：`tests/baseline/gates/AVSYNC-PLOSIVE-TEST-20261208.GATE.md`
- 五道门禁（新基线）：`tests/baseline/gates/UNIT-RELEASE-20261208`（unit）、
  `COMPONENTS-RELEASE-20261208`（components）、`E2E-A-RELEASE-20261208`（E2E-A）、
  `E2E-B-RELEASE-20261208F`（E2E-B）
- 旧 25fps 对照：`tests/baseline/gates/20261208_031832`（components FAIL）、
  `COMPONENTS-T16-30FPS-20261208`（迁移预演 PASS）
- 官方基线：`tests/baseline/20261208_t16_30fps/`（旧 `20261206_m01` 保留回滚）
- 基线变更记录：`deploy/docs/BASELINE-CHANGE-20261208-RENDER-30FPS.md`（APPROVED 2026-12-08）
- 缓存构建：`meeting_host/cache/clips/tpl_meeting_room_man/`（10 条，30fps）
- `.env` 备份：`/root/kunyu-backups/env-before-avsync-20261208-030515.bak`
