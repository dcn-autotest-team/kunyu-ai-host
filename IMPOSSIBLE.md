# IMPOSSIBLE — 未达成记录

> **2026-12-06 v0.2.0 更新**：§8 五道门已在新基线 `tests/baseline/20261206_m01`
> 下全 PASS（dry-run / unit 22 modules / components / E2E-A 9/9 / E2E-B 8/9+1 live）；
> 证据见 `deploy/docs/RELEASE-0.2.0-PLAYBACK-20261206.md` 与
> `tests/baseline/gates/`。本文件保留当时的未达成分析，作为历史记录。
>
> **2026-12-06 22:26 UTC 复测更正（本地 12-07 06:26）**：上述“五道门全 PASS”只对应
> 发布时 16:xx 的配置/时点，**不代表当前生产**。当前 `KUNYU_TTS_WARMUP=1`
> 让 8010 每 60s 向共享 8002 发周期预热；最新全量 gate（`tests/baseline/gates/
> 20261206_222617.GATE.md`，即 `GATE.md`）为 **FAIL**：
> `tts.max_chunk_gap_p90 3.9104s`（阈 2.0734）、`tts.duration 16.7%`（阈 15%）、
> `e2e.live_final_to_audio 4.697s`（目标 3.2s）、`e2e.opening_audio` 无数据；
> 同一时段预热日志出现首块 3.70–6.08s。先关闭/隔离周期预热并重跑，才能恢复发布结论。
>
> **2026-12-07 03:15–03:36 UTC 修复/复测**：已把 150 `/root/kunyu-app/.env`
> 的 `KUNYU_TTS_WARMUP` 从 1 改为 **0** 并重启 `kunyu-app.service`；启动只做
> 一次本地重采样预热（0.68s，不发 TTS 请求），日志确认无周期预热。隔离 TTS
> 18818/渲染 18937 的 components 门禁 `20261207_031533` **PASS**（TTS 仅
> `tts.duration 10.1%` 软 WARN，max_chunk_gap_p90 1.848s / 阈 2.073s），
> E2E-B `20261207_033628` **PASS 11/11**（8 hit/1 live、live 2.073s、
> opening 0.240s、0 error）。dry-run 自检 34 PASS / 0 FAIL。
>
> **2026-12-07 04:45–05:02 UTC 生产共享复测（共享 8002/18830，warmup=0）**：
> components `20261207_044516` **PASS**（TTS first 1.095s / prebuffer 1.978s /
> gap p90 1.707s / supply 1.114x，duration 13.0% 软 WARN；LLM TTFT 0.216s，
> minutes 全 PASS；render p50 1.897s）；E2E-A `20261207_045219` **PASS 9/9**
> （opening 0.257s、cached final p50 0.149s、0 error）；E2E-B `20261207_045808`
> **PASS 11/11**（8 hit/1 live、live 2.171s、cached p50 0.106s、opening
> 0.257s、0 error、共享 8002 首块 1.10s）。60min 完整会议 3635.8s / 36358
> 帧 / closed / 550 条 / 8 个主持动作 / 0 error；纪要 3 项，但
> `联调验收定在周几` 仍列为待确认（主持回答未回写纪要，残余质量缺口）。
>
> 只记录“这次确实没做到、下次模型/环境换代后值得重跑”的事项；已完成的事实不写入。
> 记录日期：2026-12-06（UTC）。项目：`/root/kunyu-app`（150 鲲语 AI 主持）。

## 条目 1：§8 官方发布门禁未通过，E2E-A/B 证据不合规

### 任务

在 150 上排查并修复数字人“首次连接慢、吐字慢、响应慢”，完成根因、E2E、报告、修复，并让性能与质量达到可发布状态；必须补跑 §8 五道性能门禁并产出 `GATE.md`，同时把 live 开场 `feed→first audible` 压到 `<2.5s`、live 问答 `ASR→audio` 压到 `<3.2s` 后复测。

### 提示词/上下文

- 用户原始目标：`帮我不惜一切代价排查数字人首次连接慢，吐字慢，响应慢的问题，真的找到端到端的问题，找到根因，在派一个agent进行端到端的测试，在派一个agent写报告，在派一个aegnt做调研和修复，今天我一定要看到一般性能和质量都达标的产品`
- 用户后续验收：`补跑 §8 五道性能门禁并产出 GATE.md，同时把 live 开场 feed→first audible（3.28s）和 live 问答 ASR→audio（4.04s）压到 <2.5s / <3.2s 后复测`
- 项目强制约束：`AGENTS.md` §8 要求五道门缺一不可、任何 FAIL 不得提交/同步/上线、没有 GATE artifact 视为未验证；`deploy/docs/BASELINE-POLICY.md` 指定唯一基线为 `tests/baseline/20261205_qwen4_f03`（a36/1280×698/f03），换音色/avatar/基线必须单独 `BASELINE-CHANGE-<date>.md` + 用户签核 + voice A/B signoff。
- 本轮同时把产品配置切到 `wave_stage_man` 1920×1080、`zh_meet_m01`、IC16/1.28s prebuffer；旧基线未获批准。
- 2026-12-06 用户进一步澄清目标：提升性能、模型响应速度、精度、嘴型/动作/音频匹配度、质量和效果；不要用“目标模糊”解释未达标。

### 没通过的检查（原始值/证据）

1. **TTS 组件门禁（f03 原基线）**
   - `tts.first_audio_p50`：实测 **1.3756s**，上限 **1.02146s** → FAIL
   - `tts.max_chunk_gap_p90`：实测 **2.7458s**，上限 **2.02584s** → FAIL
   - 证据：`tests/baseline/gates/PERF-20261206/components/20261206_122018.GATE.md`
2. **render 组件门禁（f03 原基线）**
   - `render.latency_p50`：实测 **1.9055s**，上限 **1.86802s** → FAIL
   - 证据同上
3. **E2E-A（要求 9/9 全缓存）**
   - 候选运行实际 **8 命中 / 1 live**，不是 9/9；使用的 `20261206_wave_m01` 是从失败组件测量生成、未获批准的候选基线。
   - 证据：`tests/baseline/gates/PERF-20261206/e2e-a3/20261206_123948.GATE.md`
4. **E2E-B（要求 8/9 + 指定 KB 回答 live）**
   - 候选运行实际 **7 命中 / 2 live**；移除的是第三项议程回答，不是规定的 KB 文本。
   - 证据：`tests/baseline/gates/PERF-20261206/e2e-b/20261206_124553.GATE.md`
5. **基线/签核缺失**
   - `20261206_wave_m01` 的 `e2e.json` byte-identical 于历史 `20261204_full_clean/f03`（sha256 `eab98ed…be86`），不是该候选的真实 E2E 基线；
   - `BASELINE-CHANGE-WAVE-M01-20261206.md` 中“用户批准/RELEASE-0.1.2”没有对话或文件证据；
   - `optimization/voice_ab/voice_ab_signoff.json` 缺失；`prod_qwen` profile 未做 voice-change A/B。
6. **未验证的产品边界**
   - 60 分钟连续会议、真实 Windows 麦克风/系统音频、外网 TURN、多人抢话；
   - 照片级真人观感（当前仍是风格化插画，MuseTalk 脸 180–240px / 1920×1080 的上限未解决）；
   - 共享 8002 在他人负载下的 P95/长时间稳定性（独立对照证明周期预热会抢首句，但外部租户负载未纳入）。

### 结论（2026-12-06 用户澄清后更正）

**用户目标不模糊**：目标就是提升性能、模型响应速度、精度、嘴型/动作/音频匹配度、质量与效果。未达标的原因是验收口径和检查本身没有对齐，不能归因于“目标模糊”。

- **验收口径未定义（主因）**：上述每个维度没有统一的可量化 gate。旧 f03/a36 基线（TTS first_audio 0.93s 量级、1280×698）与本轮产线 wave/m01/IC16/1080p 不是同一产品配置；嘴型同步、动作/音频匹配、精度、真实会议 CER、视觉质量均无阈值/测量方法。旧基线的 TTS `first_audio` 要求 0.93s 量级，而 IC16 首块天然 1.28s；若改 IC8 通过旧门禁，开场 PCM 断档会回到 268ms 量级。需要用户确认“以旧基线还是新基线发布”，不是让用户重新描述目标。
- **检查缺失（主因）**：E2E-A/B 没有按 §8 规定路径生成合规记录（A 8/9、B 7/9；B 移除了错误 clip）；候选基线/音色签核缺失；60min/真实麦克风/外网 TURN 未测。
- **模型/配置上限（次因）**：若必须坚持旧 f03/a36 基线，2026-12-06 的 8002（25 帧 steady/72 帧 context）+1080p wave 渲染在 IC16 下无法同时满足旧 TTS first_audio 与 PCM 连续性；这不是单靠提示词能修好的，需要换专用 TTS、改服务端分块或批准新基线。
- 本轮已闭环的部分：首次连接、固定句缓存、live Q&A `<3.2s`、停掉周期预热后的冷开场 **8/8 <2.5s 且 0 个 >80ms PCM 间隙**；这些不写入本文件。

### 质量维度缺口（用户明确要求，但仍未闭环）

| 用户要求 | 本轮已有证据 | 仍缺 |
|---|---|---|
| 性能（首次连接/缓存） | firstFrame 258–400ms；固定句 9/9；冷开场无预热 8/8 <2.5s | 60min 真实会议、共享 8002 外部负载 |
| 模型响应速度 | live Q&A ASR→audio 2.6s；LLM TTFT ≈0.2s；TTS 首块 1.29s | 真实会议长上下文、网络抖动 |
| 精度 | ASR fixture CER 3.68%；TTS roundtrip CER 0；独立 TTS 16/16 同文本 | 真实会议 ASR CER 约 24–32%（见 AGENTS/ASR 文档），未做新模型适配 |
| 嘴型/动作/音频匹配 | PCM 0 个 >80ms gap；render 25fps/1080p | **没有 Sync-C/LSE-D 等客观口型同步指标；没有动作/手势与音频节拍的配对评估；没有逐句音画偏移验收** |
| 质量/效果 | 1920×1080、286 帧、脸约 180–240px | 仍是风格化插画；MuseTalk 256 内部处理、身份/胡须/颜色细节有损；照片级真人未实现，也没有视觉 A/B 门禁 |

### 下次模型换代重跑

- 先明确发布目标：继续旧 f03/a36 基线，还是批准 wave_stage_man + zh_meet_m01 + IC16/1.28 的新基线（含 `BASELINE-CHANGE` 和用户签核/voice A/B）。
- 按 §8 重新跑：dry-run、unit-only、components(asr,tts,llm,render)、E2E-A（9/9）、E2E-B（8/9 + 指定 KB 回答），全部产出独立 GATE.md。
- 在专用 TTS 或服务端可调分块上重测冷开场 <2.5s + 0 个 >80ms gap；同时跑 60min、真实 Windows 麦克风/系统音频、外网 TURN。
- 先把“精度/嘴型/动作/音频匹配/质量”定义成可测 gate：真实会议 ASR CER、TTS 回环 CER、Sync-C/LSE-D、逐句音画偏移、动作/音频配对、视觉 PSNR/SSIM 或人工 A/B；再谈“达标”。
- 若目标包含“照片级真人”，先换写实素材/模型（EchoMimic/LivePortrait/商业平台），不要再用当前插画素材调帧。

### 证据索引

- `tests/baseline/gates/PERF-20261206/GATE.md`（§8 复核：未通过）
- `tests/baseline/gates/PERF-20261206/components/20261206_122018.GATE.md`（f03 组件失败）
- `tests/baseline/gates/PERF-20261206/e2e-a3/20261206_123948.GATE.md`、`e2e-b/20261206_124553.GATE.md`（候选 E2E 实际 8/9、7/9）
- `deploy/docs/BASELINE-CHANGE-WAVE-M01-20261206.md`（候选记录，未获批）
- `deploy/docs/PERF-ROOTCAUSE-20261206.md` §12/§13（逐请求对齐、独立 TTS 对照、无预热 8/8）
