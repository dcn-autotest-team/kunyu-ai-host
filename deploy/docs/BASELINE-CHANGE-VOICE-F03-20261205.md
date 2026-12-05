# 基线变更 — TTS 默认音色 ref1 → f03（2026-12-05）

> 状态：**已执行**。旧基线保留；新基线只用于 `zh_meet_f03` 生产语音。
> 依据：`BASELINE-POLICY.md` §4/§5；用户 2026-12-05 会话授权 agent 决定保留 f03（“你来定”）。
> 变更类型：换音色导致的 TTS 时长基线迁移；ASR/LLM/render 基线不变。

## 1. 旧 → 新

| 项 | 旧 | 新 |
|---|---|---|
| 组件基线路径 | `tests/baseline/20261205_qwen4_full_clean/` | `tests/baseline/20261205_qwen4_f03/` |
| TTS 参考音色 | `zh_female_ref1` | `zh_meet_f03` |
| TTS 请求参数 | Base / Chinese / initial_codec 8 / prebuffer 2.5 | 同上 |
| 服务 | 8002 Qwen3-TTS | 同服务、同参数 |
| 阈值 | `duration_delta_pct_max=0.15`（不变） | `0.15`（不变） |
| ASR/LLM/render | 20261205_qwen4_full_clean | 同文件复制，未改 |

## 2. 测量方法与样本

- 命令：`optimization_gate.py --components tts --baseline tests/baseline/20261205_qwen4_full_clean`（干净窗口，8010 无会议；8002 无其他连接）。
- 样本：5 类固定台词（opening/answer/advance/time_check/closing）× 3 rep = 15 次；文本与旧基线完全一致。
- 证据：`tests/baseline/gates/20261205_v010_components.json` 的 `measurements.tts`；`20261205_v010_components_f03.GATE.md` 用新基线复跑 PASS（TTS WARN，无 FAIL）。
- 直接实测，未使用推算/单次最快值。

## 3. 旧/新时长对照（p50）

| 标签 | 旧 ref1 | 新 f03 | 变化 |
|---|---:|---:|---:|
| opening | 12.240s | 11.200s | −8.5% |
| answer | 7.040s | 6.320s | −10.2% |
| advance | 6.880s | 5.760s | −16.3% |
| time_check | 3.040s | 3.040s | 0.0% |
| closing | 6.720s | 6.240s | −7.1% |

旧基线 `20261205_qwen4_full_clean/tts.json` 的 `by_label.audio_s.p50` 作为旧对照保留；新基线以 f03 实测值作为后续 f03 的对照，避免用 ref1 的时长去评 f03。

## 4. 影响与回滚

- 只影响 TTS 时长/首包/供给/空档的对照值；ASR CER、LLM、render、E2E 的基线不变。
- 旧基线保留，可随时 `--baseline tests/baseline/20261205_qwen4_full_clean` 回退评估 ref1。
- 回滚音色：恢复 `/root/kunyu-backups/config-voice-change-20261205-133630/config.yaml` 并重灌 ref1（仅回退场景）。
- 本变更没有改松 `thresholds.json`；`duration_delta_pct_max` 仍 15%。

## 5. 未闭环项

- `voice_ab_signoff.json` 未生成：gate 的 voice-change A/B 模式只支持 `matcha_zh_baker`，f03 不在该 profile；本次走 BASELINE-CHANGE，不启用 voice-change 模式。
- f03 固定句缓存已重建 33 条（32 条原固定句 + 1 条 E2E 实际答案变体）；生产 cache 为 33 f03 + 32 旧 ref1；E2E-A/B 证据见 `RELEASE-0.1.0-20261205.md` 与 `tests/baseline/gates/20261205_v010_e2e_cache_evidence.md`。
