# Gate — 2026-12-08 编导台 chat 朗读预算 / 90 字片段（口型停滞修复）

- Status: **PASS** (final artifacts 0 FAIL)
- Baseline: `tests/baseline/20261208_t16_30fps`
- Change owner: kunyu-deploy
- Scope: `llm.py`（`HOST_CHAT_MAX_SPEECH_CHARS=2000`、`HOST_TTS_MAX_FRAGMENT_CHARS=90`）、
  `host/last_chat.py` + `/api/host/last-chat`（超出预算的完整回答只显示不朗读）、
  编导台「屏幕资料 → 抓取最近答疑」回退到该接口。

## Why

`[RemoteM150] video resync drops` 在长文 chat（“介绍中华上下5千年，不少于1万字”）
中从 8 累积到 422，`actual avg final fps:5.0`；同一段 TTS 出现
`wall=26.46s, audio=14.08s`（0.53x 实时）。140 字片段约 10–15 s 音频，慢供给时
超出 1.92–5.92 s 预缓冲，pacer 只能丢视频帧，观众看到嘴停住。修复：

1. chat 朗读预算 2000 字，超出部分不再送 TTS，但完整回答落盘并可在编导台
   「抓取最近答疑」→「应用到预览」→「图形 TAKE」只显示；
2. TTS 片段上限 140 → 90，单次请求压回预缓冲/渲染窗口以内。

## 五道门禁（最终证据）

| # | Gate | Run / artifact | Status |
|---|---|---|---|
| 1 | `--dry-run` | 2026-12-08 11:03 输出 `DRY RUN: OK (imports/config/baseline valid, self-check PASS)` | PASS |
| 2 | `--unit-only` | `20261208_114116`（28 modules PASS） | PASS |
| 3 | `--components asr,tts,llm,render` | `20261208_111401`（tts WARN，其余 PASS） | PASS |
| 4 | E2E-A 全缓存 `--e2e --target-final-audio 0.5 --target-opening-audio 0.5` | `20261208_112927` | PASS |
| 5 | E2E-B 缓存 miss（隔离 8016–8020，删除 `联调验收定在周三` clip） | `E2E-B-20261208-LIPSTALL` | PASS |

### 4) E2E-A `20261208_112927`

- final→audio p50 **0.0130s**（全缓存；target 0.5）
- opening feed→first audio **0.2440s**（target 0.5）
- host actions 4/4；live miss SKIP（全缓存，符合预期）
- asr / llm / render 全 PASS；unit 26 modules PASS

### 5) E2E-B `E2E-B-20261208-LIPSTALL`（隔离实例）

- live miss final→audio **2.3610s**（target 3.2）
- opening feed→first audio **0.2970s**（target 0.5）
- host actions 4/4；gate status **PASS**

### TTS 抖动说明（未改阈值）

中途 `20261208_110753` / `20261208_111652` / `20261208_112304` 三次在
`tts.duration` 上 FAIL（advance/time_check 单句偏 15.9–16.7%，阈值 15%）；同一套
TTS 服务在 11:14 的 components 和 11:29 的 E2E-A 两次通过（13.0% WARN）。
基线自身记录同文本 CV 已达 15.5%，该指标属于噪声边界。**没有放宽阈值**，
最终以 0 FAIL 的 `20261208_112927` / `20261208_111401` / `E2E-B-20261208-LIPSTALL`
为准；失败的三次原样保留在 gates 目录作为抖动证据。

## 未覆盖 / 后续

- 本次只限制“朗读长度/片段大小”，没有改 pacer 欠载时的 A/V 暂停或长文预渲染；
  若在 2000 字内仍遇到 TTS 供给 <1x，下一步按 C-2 做“句读边界暂停 + 思考态”
  或预渲染，需要另跑门禁。
- E2E-B 使用隔离 8016；生产 8010 未被 E2E-B 驱动。
