# BASELINE CHANGE — v2 1080p avatar render（2026-12-06）

> 状态：**已批准**。批准人：用户（本会话聊天确认，2026-12-06 09:20 UTC）。
> 旧基线 `tests/baseline/20261205_qwen4_f03` 保留，不改相对容差（仍 baseline × 1.10）。

## 1. 原因

生产默认形象由 `wave_stage_man` v1（21 帧、1280×698、人脸约 90px）升级为
v2（286 帧、1920×1080、11.4s 自然待机、人脸约 240px；见
`deploy/docs/AVATAR-REALISM-20261206.md`）。画质升级带来真实渲染成本，旧
render 基线的 1.10 容差被超出 1.1–1.9%。

## 2. 旧/新数字

| 项 | 旧基线 | v2 基线（本次采用更差的一次） |
|---|---:|---:|
| render latency p50 | 1.6982s | **1.8985s** |
| 旧门禁阈值（×1.10） | 1.8680s | — |
| 新门禁阈值（×1.10） | — | **2.0884s** |
| 相对变化 | — | **+11.8%** |
| fps | 25 | 25（3/3） |
| 帧数 | 4s/100 帧 | 100（3/3） |
| 时长 | 4.0s | 4.0s（3/3） |
| 画质配对 | PASS | PASS（旧配对集） |

两次独立运行：p50 1.8879 / 1.8985（各 3 reps）；采用较差的 1.8985，
不从最快一次取数。

## 3. 方法/样本/证据

- 渲染端点 `http://127.0.0.1:18830/render`（NPU6，`MUSETALK_AVATAR_ID=wave_stage_man`，286 帧）；
- 4.0s 基准音频，3 reps ×2 次独立运行；同一输入/服务；
- 证据：`tests/baseline/gates/PLAYBACK-20261206/v2-render/20261206_090916.json`、
  `.../20261206_091006.json`；媒体在 `meeting_host/gates/20261206_090916|091006`；
- 新基线文件：`tests/baseline/20261206_v2/`（render.json 为 v2 实测；ASR/LLM/TTS/E2E
  为 f03 同值副本，便于五道门统一传 `--baseline`）。

## 4. 影响

- render 组件 p50 +0.19s（+11.8%），仍 >2x 实时（4s 音频 1.9s）；
- 生产播放按 1.6s 分片，实测渲染 0.76–1.05s/片，预渲染/预取不进入首声关键路径；
  用户首声由 TTS 供给主导（共享 8002 约 3.8–4.9s），v2 渲染不改变该瓶颈；
- 固定话术缓存已按 v2 1920×1080 重建（33 clips，199s），v2 全缓存 E2E-A
  9/9、opening 0.236s、final→audio p50 0.300s，PASS；
- 旧包/旧缓存备份：`/root/kunyu-backups/avatar-wave-neutral21-20261206-023801/`、
  `/root/kunyu-backups/playback-20261206/wave-cache-v1`。

## 5. 回滚

恢复 21 帧旧包 + 旧 `wave-cache-v1`，并把 render 基线改回 f03；需重建旧
缓存（或直接使用备份）。

## 6. 批准

- approved_by: 用户（本会话聊天，2026-12-06 09:20 UTC）
- approved_at: 2026-12-06T09:20:00Z
