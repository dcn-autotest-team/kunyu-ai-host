# BASELINE CHANGE — render 30fps / T16（2026-12-08，已批准）

> 状态：**APPROVED（2026-12-08）**。官方默认基线改为
> `tests/baseline/20261208_t16_30fps/`；旧 `20261206_m01` 保留为 25fps
> 历史对照/回滚基线。
>
> 批准依据：用户 2026-12-08 发布准备指令——确认采用 30fps/T16 候选基线，
> 批准后落本文件、重跑官方五道门禁，再 commit → push → sync；如不采用可
> 回退 25fps。实测证据见 §3/§4，单帧性能更快，变更可逆。

## 1. 变更对象

`render` 组件基线：`tests/baseline/<dir>/render.json`

- 旧：`tests/baseline/20261206_m01/render.json`
  - 形象 `wave_stage_man`，25fps，4.0s 输入 100 帧
  - `aggregate.latency_s.p50 = 1.8985s`，RTF p50 0.475
  - 单帧 ≈ 18.99ms
- 新（候选）：`tests/baseline/20261208_t16_30fps/render.json`
  - 形象 `tpl_meeting_room_man`（T16），30fps，4.0s 输入 120 帧
  - `aggregate.latency_s.p50 = 2.1932s`（首次实测）；候选门禁复测 2.1759s
  - RTF p50 0.544–0.548
  - 单帧 ≈ 18.1–18.3ms

## 2. 为什么必须变

产品已于 2026-12-07 切到 **30fps**（`KUNYU_RENDER_FPS=30`、
`MUSETALK_FPS=30`），当前生产形象为 T16。旧基线是 25fps + `wave_stage_man`
的历史对照。同一段 4.0s 音频：

- 25fps：100 帧 → 1.8985s
- 30fps：120 帧 → 2.1759–2.1932s（+14.6% ~ +15.5%）
- 单帧：19.0ms → 18.1ms（**更快**）

因此 `render.latency_p50`（基线 p50×1.10）与 `render.fps_tolerance`
（±0.01 of baseline fps）在旧基线下必然 FAIL；这是口径错配，不是运行时回归。

## 3. 方法与样本

- 工具：`scripts/optimization_gate.py --components render`
- 输入：`tests/fixtures/meeting_main.wav` 的 4.0s 片段（与旧基线同源）
- 重复：n=3（gate 默认 `render` reps=3）
- 环境：150 生产机，render 18830，`tpl_meeting_room_man`，`fps=30`，
  `api=2`，caps `start_frame/audio_offset_ms`
- 输出：`tests/baseline/gates/RENDER-30FPS-CANDIDATE-20261208.json` /
  `.GATE.md`；原始 measurements 见
  `tests/baseline/gates/20261208_031832.json` 的 `measurements.render`

## 4. 结果

| 检查 | 实测 | 限值 | 结果 |
|---|---:|---:|---|
| `render.latency_p50` | 2.1759s | 2.4125（新基线×1.10） | PASS |
| `render.fps` | 30.0 | ≥24 | PASS |
| `render.fps_tolerance` | 0.0 | ≤0.01（对 30） | PASS |
| `render.duration` | 0.0 | ≤0.1 | PASS |
| `render.frame_count` | 0 | ==0（120 帧@30fps/4s） | PASS |

组件全套（候选基线）：
`COMPONENTS-T16-30FPS-20261208` → PASS（asr PASS / tts WARN / llm PASS /
render PASS / unit PASS）。

## 5. 影响与回滚

- 影响：仅 render 组件的基线口径；TTS/ASR/LLM/E2E 基线不变。
  - 总 render 延迟上限从 1.8985×1.10=2.088s 变为 2.1932×1.10=2.4125s。
  - 单帧性能要求没有放松，反而更快；30fps 的 20% 帧数是产品既有选择。
- 回滚：保留 `tests/baseline/20261206_m01/` 不动；若回退 25fps，改
  `KUNYU_RENDER_FPS=25` + `MUSETALK_FPS=25` 并重建 25fps 缓存，
  继续用旧基线即可。

## 6. 批准

- 批准人：**用户（2026-12-08 发布准备指令；见会话记录）**
- 批准日期：**2026-12-08**
- 批准动作（已执行）：
  1. `tests/baseline/20261208_t16_30fps/` 作为官方默认基线；旧
     `20261206_m01` 保留为历史对照/回滚；
  2. `AGENTS.md` §8、`scripts/release_agent.py` 的默认基线改为
     `tests/baseline/20261208_t16_30fps`；
  3. 重跑五道门禁并保存 artifact（见 `RELEASE-PREP-20261208.md` §1）。
