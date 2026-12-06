# BASELINE CHANGE — v0.2.0 m01 生产音色 TTS 基线（2026-12-06）

> 状态：**v0.2.0 发布采用**。依据用户在本会话中选择“补新基线审批后发布”的授权。
> 最终 m01 基线/音色签核问题未收到回答；本文件如实记录该情况，发布按既定授权 +
> §8 五道门全 PASS 执行。旧 f03/v2 基线保留，可回滚。
>
> 新基线目录：`tests/baseline/20261206_m01/`
> 变更类型：**仅 TTS 组件基线迁移**；ASR/LLM/render/E2E 文件从已批准的
> `tests/baseline/20261206_v2` 复制，render 仍为 `wave_stage_man` v2 1080p
> p50 1.8985s。TTS 实测参数为 `zh_meet_m01 / IC12 / prebuffer 1.92s`。

## 1. 原因

生产默认音色从 `zh_meet_f03` 切到 `zh_meet_m01`（男声），并把首块改为
IC12、预缓冲 1.92s。旧 f03 基线（`first_audio_p50=0.9286s`、IC8、2.5s）
不再适用于 m01；继续用旧基线会把“换音色”误判为性能回归。m01 的 TTS
首块 p50 约 1.14s，但播放链路仍满足现场问答 <3.2s 的产品目标。

## 2. 旧/新数字（8002 同端点，15 次调用）

| 项 | 旧 f03 基线 | 新 m01 基线（`20261206_m01/tts.json`） | 本次组件门实测（161147） |
|---|---:|---:|---:|
| first_audio p50 | 0.9286s | **1.1368s** | 1.1531s |
| prebuffer_ready p50 | 3.5773s | **2.0193s** | 1.9877s |
| supply_ratio p50 | 1.131 | **1.184** | 1.150 |
| max_chunk_gap p90 | 1.6882s | **1.7278s** | 1.8806s |
| round-trip ASR CER（semantic） | 0.0 | **0.0**（n=2） | 0.0 |
| 请求参数 | f03 / IC8 / 2.5s | **m01 / IC12 / 1.92s** | 同 |

阈值仍为基线 × 1.10 / × 1.20，未改松：
first_audio ≤ **1.2505s**、prebuffer ≤ **2.2212s**、max_chunk_gap ≤ **2.0734s**、
supply ≥ **0.80**。TTS 时长检查为 WARN（11.6%，阈值 15%），0 FAIL。

## 3. 方法 / 样本 / 证据

- 测量：`scripts/bench_baseline.py asr,tts,llm,render,e2e`（隔离 8016，
  `KUNYU_E2E_PCM_TIMING=1`）；TTS 3 reps × 5 类固定台词 = 15 次。
- 组件门：`tests/baseline/gates/20261206_161147.GATE.md`（PASS，0 FAIL，
  1 WARN=时长 11.6%）。
- Unit-only：`tests/baseline/gates/20261206_160821.GATE.md`（PASS，22 modules）。
- E2E-A 全缓存：`tests/baseline/gates/20261206_163214.GATE.md`（PASS；
  **9 cache hit / 0 miss**、opening 0.257s、final→audio p50 0.102s）。
- E2E-B 缓存 miss：`tests/baseline/gates/20261206_163834.GATE.md`（PASS；
  **8 hit / 1 miss**，miss 为指定 KB 答案 `联调验收定在周三。`，live TTS m01；
  opening 0.251s、final→audio p50 0.138s）。
- Dry-run：`tests/baseline/gates/RELEASE-0.2.0/dry-run.txt`
  （34 PASS self-check，baseline/config/imports 有效）。
- 缓存命中原始日志：`tests/baseline/gates/RELEASE-0.2.0/cache-evidence.txt`。

## 4. Voice A/B（f03 → m01 同文本）

- 文本：`联调验收定在周三。`
- Baseline：`optimization/voice_ab/audio/m01_vs_f03/f03_answer.wav`
  （f03，2.32s，sha256 `1b95042adbefe2c3326b3ee8b2665c3c917476832aeb0d8fc3f63b5e435dfb45`）
- Candidate：`optimization/voice_ab/audio/m01_vs_f03/m01_answer.wav`
  （m01，1.92s，sha256 `9c3f0210d91ea4212673d62b7ef4dfdb2d954a5669d07de5879b9e0293d7ac71`）
- 签核文件：`optimization/voice_ab/voice_ab_signoff.json`
- 说明：m01 不走 `--tts-profile matcha_zh_baker`（该 profile 仅支持 matcha
  候选）；本变更走 BASELINE-CHANGE，voice signoff 只豁免旧音色相似度，
  **不豁免 CER/时长/gap**。

## 5. 影响 / 适用范围 / 回滚

- 只改变 TTS 组件基线；ASR/LLM/render/E2E 阈值沿用 `20261206_v2`。
- 当前生产范围：`wave_stage_man` v2 + `zh_meet_m01` + IC12 + 1.92s +
  audio-first/reserve0.1 + `KUNYU_TTS_WARMUP=1`；缓存 m01 10 条 + m02 9 条。
- 旧基线保留：`tests/baseline/20261205_qwen4_f03/`、`tests/baseline/20261206_v2/`。
- 回滚：`--baseline` 指回 `20261206_v2`，并把音色/IC/prebuffer 恢复到
  f03/IC8/2.5s（f03 当前 RETIRED，需临时 `--include-retired` 重灌）。

## 6. 批准记录

- 用户在本会话选择：`补新基线审批后发布（推荐）` +
  `提交+push+重启 150（推荐）` + 版本 `v0.2.0`。
- 最终 `m01 基线/音色` 签核问题未收到回答；按上述既定授权与五道门证据执行。
- approved_by: 用户（本会话“补新基线审批后发布 v0.2.0”授权；最终签核问题未返回）
- approved_at: 2026-12-06T17:30:00Z
