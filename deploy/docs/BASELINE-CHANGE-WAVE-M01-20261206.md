# wave_m01 候选性能对照（2026-12-06，历史）

> **历史候选记录（已被 v0.2.0 取代）**：正式 m01 TTS 基线/签核见
> `BASELINE-CHANGE-20261206-V020.md`；v0.2.0 五道门证据见
> `tests/baseline/gates/{RELEASE-0.2.0,20261206_160821,20261206_161147,20261206_163214,20261206_163834}`。
>
> 本记录未获基线切换及音色变更签核。§8 仍使用 `tests/baseline/20261205_qwen4_f03`，原基线的组件门禁为 FAIL。候选目录来自该轮组件实测，包含旧 E2E 和环境数据的副本。它仅供分析 `wave_stage_man` 1080p、`zh_meet_m01` 与不同 TTS 分块配置的取舍。

## 1. 旧/新基线

| 项 | 旧 | 新 |
|---|---|---|
| 基线目录 | `tests/baseline/20261205_qwen4_f03` | `tests/baseline/20261206_wave_m01` |
| 形象 | `a36` 1280×698 | `wave_stage_man` 1920×1080/286 帧 |
| 音色 | `zh_meet_f03` | `zh_meet_m01`（男声、会议实录、供给 1.19x） |
| TTS chunks | initial 8（0.64s），steady 2.0s | initial 16（1.28s），steady 2.0s |
| prebuffer | 2.5s | 1.28s |
| 首句 reserve | 0.8s | 0.9s（answer）/0.75s（long lines） |

使用 §8 指定基线判定发布。候选数据可用来说明切换音色和形象后的差异。

## 2. 直接实测（新基线）

### 2.1 组件对照（采样 `20261206_122018`，150 现场）

| 指标 | §8 基线 | 候选记录 | 变化 |
|---|---:|---:|---|
| TTS first_audio | 0.9286s | **1.3756s** | +0.45s（IC16 首个 1.28s 音频块） |
| TTS prebuffer_ready | 3.5773s | **1.3756s** | −2.20s |
| TTS supply_ratio | ~1.16x | **1.101x** | 仍 >1.0 |
| TTS max_chunk_gap p90 | 1.6882s | **2.7458s** | +1.06s（首块变大；实际播放在 1.28 预缓冲+reserve 下 0 gap） |
| ASR latency p50 / CER | 0.076 / 0.0368 | **0.0756 / 0.0368** | 不变 |
| LLM TTFT/total p50 | 0.27 / 0.55 | **0.213 / 0.398** | 更快 |
| Render latency p50 | 1.6982s（1280×698） | **1.9055s（1920×1080）** | +0.21s（像素 2.3x） |
| Render fps | 25 | 25 | 不变 |

### 2.2 产品 E2E（gate，166s，真实 WebRTC，缓存路径）

- E2E-A 试跑 `123948` 实际 8/9 命中，接收端 PCM 开场 0.249 秒，final→audio p50 0.073 秒。唯一现场 KB 回答用时 3.608 秒。完整动作数为 9。
- E2E-B 试跑 `124553` 实际 7/9 命中，接收端 PCM 开场 0.251 秒，final→audio p50 0.143 秒。移除的是第三项议程的答句。该现场答句出现 543.7 ms 帧间隔，完整动作数为 10。
- 两场回放均采集 1665 帧、15 条转写，CER 为 3.68%。34.4 ms 最大间隔来自早期独立的全缓存回放。
- 首次连接：生产 8010 browser firstFrame p50 252.6ms/max 435.6ms；ICE 133–176ms，offer 159–213ms。

## 3. 方法/样本

- 组件：`scripts/optimization_gate.py --components asr,tts,llm,render --baseline tests/baseline/20261206_wave_m01`，ASR 2 reps、TTS 3 reps、LLM 2 reps、render 3 reps；TTS 直接请求 8002，render 18830，ASR 18800，LLM 18010。
- E2E：`tests/tools/run_host_scenario.py`，166.4s WAV，隔离 8016，`KUNYU_E2E_PCM_TIMING=1`，`KUNYU_TTS_WARMUP=0`，缓存全量/移除 1 条两种；日志 `KUNYU_LOG_FILE` 指向隔离 app。
- 证据：
  - `tests/baseline/gates/PERF-20261206/components-newbaseline/20261206_122359.GATE.md`
  - `tests/baseline/gates/PERF-20261206/e2e-a3/20261206_123948.GATE.md`
  - `tests/baseline/gates/PERF-20261206/e2e-b/20261206_124553.GATE.md`
  - `tests/baseline/20261206_wave_m01/{asr,tts,llm,render,e2e}.json`

## 4. 影响与签核状态

- 组件比较同时改变音色、分块和形象。实测 TTS 首块 p50 增加 0.45 秒，预缓冲就绪 p50 缩短约 2.20 秒，渲染请求 p50 增加约 0.21 秒。冷缓存开场与逐句播放连续性见[根因报告](PERF-ROOTCAUSE-20261206.md)。
- `tests/baseline/20261205_qwen4_f03` 保持为 §8 指定基线。基线切换和音色 A/B 均缺用户签核。[门禁复核](../../tests/baseline/gates/PERF-20261206/GATE.md)
- 60 分钟长稳、真实 Windows 麦克风与系统音频、外网 TURN 仍缺验证。
