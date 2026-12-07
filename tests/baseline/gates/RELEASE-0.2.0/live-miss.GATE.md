# RELEASE-0.2.0 — live miss audit（2026-12-06）

> 目的：核对 E2E-B 的 **唯一 live TTS 行**，避免把 8 条缓存行的 p50 当成现场问答。
> 结论：**PASS**；live miss `final→audio = 2.239s`，目标 `≤3.2s`。

## 1. 证据来源

- E2E-B gate artifact：`tests/baseline/gates/20261206_163834.json`
- `measurements.e2e.host_speech.per_line[0]`：
  - text：`联调验收定在周三。`
  - kind：`answer`
  - `say_to_tts_first_s`：`1.86`
  - `tts_first_sound_s`：`1.86`
  - `final_to_audio_s`：**`2.239`**
  - `render_chunk_s`：`0.64`
- 接收端 PCM：`measurements.e2e.pcm_audio.final_to_audio_s.max = 2.31s`
  （7 个动作；其中 6 个缓存命中，唯一 live 为上述答案）。
- TTS：`first_chunk_s 1.08`、`first_sound_s 1.86`、`supply_ratio 0.9462`。

## 2. 口径纠正

- `host_speech.final_to_audio_s` 的 **p50 0.138s** 由 7 条缓存行贡献；
  **不是** KB 缓存 miss 的现场回答。
- 现场唯一 miss 的 `final→audio` 是 **2.239s**（接收端 2.31s），仍低于
  3.2s 目标；相对优化前 5.314s 下降约 58%。
- 新增 gate check：`e2e.live_final_to_audio`，取 `per_line` 中有
  `final_to_audio_s` 的行的最大值，阈值沿用 `--target-final-audio`（E2E-B 3.2s）；
  E2E-A 无 live miss 时 SKIP 并写明原因。

## 3. 判定

| 检查 | 实测 | 阈值 | 结果 |
|---|---:|---:|---|
| `e2e.live_final_to_audio` | 2.239s | 3.2s | **PASS** |
| `e2e.final_to_audio_p50`（缓存行） | 0.138s | 3.2s | PASS（仅作缓存对照） |
| `e2e.opening_audio` | 0.251s | 0.5s | PASS |

> 发布说明中“问答首声 0.138s”应理解为 8 条缓存行的 p50；现场 live miss
> 是 2.239s。两者都达标，但不能混写。
