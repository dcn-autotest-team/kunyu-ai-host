# Gate — AV 嘴型/清晰度修复（2026-12-08）

- Status: **PASS**
- Baseline: `tests/baseline/20261208_t16_30fps`
- Change owner: kunyu-deploy
- Scope: `avatars/remote_m150_avatar.py`、`avatars/audio_first.py`、`tts/omnitts.py`、
  `server/rtc_manager.py`、`tests/tools/av_sync_gate.py`
- Root cause doc: `deploy/docs/AVSYNC-BLUR-ROOTCAUSE-20261208.md`

## 结论

修复前的真实失败不是“预计值”，而是生产/隔离日志里的累计丢帧：

- 旧队列 8 帧 + 0.2s 首片 lead：长句 `video resync drops` **1342**，
  `AVSYNC-OLD-ALL-CONTROL-20261208` → 2 FAIL（`av.video_motion_active`、
  `render.no_frame_drops`）。
- 旧门禁只统计 `video frame drops`（delay 策略恒 0），漏掉了 resync 丢帧；
  `AVSYNC-ROOTCAUSE-20261208` 在嘴型冻结时仍 13 PASS。
- 新配置 `AVSYNC-FIX-20261208`：13 PASS / 0 FAIL / 3 SKIP，
  `drops=0 resync_drops=0`，30fps，frame media offset p50 −28.7ms / p95_abs 49.5ms。
- 慢 TTS 确定性 0.5x 测试：target 8s，整句 0 starvation / 0 resync（旧 2s 目标会反复欠载）。
- WebRTC 1080p30 入站由 0.4–1.6 Mbps 提升到 2.6–10 Mbps（H264 6 Mbps 预算）。

## 五道门禁

| # | Gate | Artifact | Status |
|---|---|---|---|
| 1 | `--dry-run` | 2026-12-08 13:38 控制台 `DRY RUN: OK` | PASS |
| 2 | `--unit-only` | `20261208_133803.GATE.md` | PASS（31 modules） |
| 3 | `--components asr,tts,llm,render` | `20261208_133514.GATE.md` | PASS（tts WARN） |
| 4 | E2E-A 全缓存 0.5/0.5 | `20261208_133855.GATE.md` | PASS（final→audio 0.184s、opening 0.293s） |
| 5 | E2E-B 缓存 miss 3.2/0.5 | `E2E-B-20261208-AVFIX2.GATE.md` | PASS |

## AV 专用证据

- `AVSYNC-FIX2-20261208.GATE.md`：最终代码（TTS cap 8s + clock shift 后）
  13 PASS / 0 FAIL / 3 SKIP，resync=0，frame media offset p50 −23.2ms / p95_abs 39.7ms。
- `AVSYNC-CONTENT2-20261208.GATE.md`：非周期嘴部内容测试，mouth best lag 150ms
  （诊断项），resync=0；full-frame lag −300ms（包络相关，参考）。
- `AVSYNC-FIX-20261208.GATE.md`：首次修复后 13 PASS / 0 FAIL / 3 SKIP，resync=0。
- `AVSYNC-OLD-ALL-CONTROL-20261208.GATE.md`：2 FAIL，resync=1342（故障对照）。
- `AVSYNC-ROOTCAUSE-20261208.GATE.md`：旧门禁盲区证据（13 PASS 但内容 lag 异常）。
- 单测：`tests.test_audio_first`、`tests.test_remote_m150`、`tests.test_omnitts_buffer`
  共 69 项 OK。

## 缓存

- 当前 production voice `zh_spark_yanglan` + `tpl_meeting_room_man`：2026-12-08 13:19
  重建 10 条 30fps clip；`ClipStore.lookup(opening)` 命中。m01 10 条保留。
- 换形象/音色必须重跑 `fixed_cache_prebuild`，否则固定话术会回到现场 TTS。

## 未覆盖 / SKIP 原因

- 真实会议 60 分钟长稳、Windows 麦克风/系统音频、多人抢话未在本次门禁覆盖。
- `av.content_lag` 仍为诊断项（周期节拍相关会错一拍）；硬判据是
  `av.frame_media_offset` + `render.no_frame_drops`（含 resync）+ fps/motion。
- `webrtc.video_gap_p99` 在隔离实例 metrics 不可用时 SKIP。
