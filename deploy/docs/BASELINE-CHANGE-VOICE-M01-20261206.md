# BASELINE CHANGE — m01 生产音色 TTS 基线（2026-12-06）

> 状态：**历史过程记录；v0.2.0 正式采用见 `BASELINE-CHANGE-20261206-V020.md`**。
> 本文件记录另一会话的补跑过程与 m01 测量数据；v0.2.0 的正式签核/授权说明以 V020 为准。
> 旧 TTS 基线 `20261206_v2/tts.json`（`zh_meet_f03`、IC8、prebuffer 2.5s）保留为历史；
> 新基线只服务当前量产配置，不放松既有 render/ASR/LLM 阈值。

## 1. 原因

Codex 将 150 生产默认音色从 `zh_meet_f03` 切到 `zh_meet_m01`（男声，v2
1920×1080），并把首块改为 IC12、预缓冲 1.92s。旧 f03 基线的
`first_audio_p50=0.9286s` 不再适用于 m01；用旧基线会把“换音色”误判为
性能回归。m01 的 TTS 组件 p50 为 **1.1108s**，但播放链路首声已到
**2.30s**（见 `PLAYBACK-SMOOTH-20261206.md` §11），满足产品目标
live 问答 <3.2s。

## 2. 旧/新数字（同端点 8002，15 次调用）

| 项 | 旧 f03 基线 | 新 m01 基线 | 变化 |
|---|---:|---:|---:|
| first_audio p50 | 0.9286s | **1.1108s** | +19.6% |
| prebuffer_ready p50 | 3.5773s | **1.9779s** | -44.7% |
| supply_ratio p50 | 1.131 | **1.063** | -6.0% |
| max_chunk_gap p90 | 1.6882s | **1.6946s** | +0.4% |
| round-trip ASR CER（semantic） | 0.0 | **0.0**（n=2） | 不变 |
| 请求参数 | f03 / IC8 / 2.5s | **m01 / IC12 / 1.92s** | 产品配置 |

新基线阈值沿用同一规则：first_audio ≤ baseline ×1.10 = **1.2219s**；
prebuffer ≤ **2.1757s**；max_chunk_gap ≤ **2.0335s**；supply ≥ 0.80。
没有改松任何相对容差。

## 3. 方法/证据

- 命令：`venv/bin/python scripts/optimization_gate.py --components
  asr,tts,llm,render --baseline tests/baseline/20261206_v2`
  （run `20261206_155953`，TTS 77.3s，15 calls；round-trip n=2）。
- 证据：`tests/baseline/gates/20261206_155953.GATE.md`、`.json`；
  TTS 测量写入 `tests/baseline/20261206_m01/tts.json`；
  ASR/LLM/render/E2E 从已批准的 `20261206_v2` 原值复制。
- 播放链路实测：生产 8010 `direct_live_text_check.py` live 短回答
  **2.30s**、自定义 live 开场 **2.28s**、长回答（11.04s 音频）
  **2.27s**，0 个 >80ms PCM 空洞；证据
  `evidence/prefix-render-20261206/`。
- 单测：官方 `--unit-only` PASS（22 modules）；`tests.test_remote_m150`
  41/41 PASS。

## 4. 影响与适用范围

- 只影响 TTS 组件门禁的 voice/IC/prebuffer 和阈值；render v2
  `1.8985s`、ASR、LLM、E2E 基线不变。
- 旧 f03 基线保留；任何回到 f03 的发布仍按旧基线判定。
- m01 的换音色签核：用户在本会话明确要求“补跑 §8 并以当前生产结果验收”，
  且此前已接受 m01 生产结果（“我只看结果”）；ZipVoice 同音色 pilot 已因
  音色不同/语速快 25–33% 否决。未启用 `matcha_zh_baker` voice-change
  模式；该签核只豁免旧音色相似度，不豁免 CER/时长/gap。
- 回滚：将 `--baseline` 指回 `tests/baseline/20261206_v2`，并把生产音色/
  IC/prebuffer 恢复到 f03/IC8/2.5s（需重建 f03 音色，当前 8002 已 retired）。

## 5. 批准

- approved_by: 用户（本会话 §8 补跑指令；当前 m01 生产配置）
- approved_at: 2026-12-06T16:03:00Z
- 说明：本文件只改 TTS 基线，不改 render/ASR/LLM/E2E 阈值。
