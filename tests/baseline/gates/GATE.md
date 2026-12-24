# Optimization Gate — E2E-B-20261224-021148

- Status: **FAIL**
- Generated: 2026-12-24T02:15:07.767767+00:00
- Baseline: `/root/kunyu-app/tests/baseline/20261208_t16_30fps` (version `c73984614cb472551bdb097f4858b9f26c3193b8`)
- Components: e2e
- Reps: {'e2e': 1}
- Targets: {'final_audio': 3.2, 'opening_audio': 0.5}
- TTS profile: `prod_qwen`
- Media: `/root/kunyu-app/meeting_host/gates/E2E-B-20261224-021148`
- Quality thresholds: `optimization/quality/thresholds.json` — PROPOSED — draft acceptance thresholds, NOT yet approved by the product owner. Derived on 2026-12-04 from existing artifacts (paired v_*/w_* MuseTalk-vs-Wav2Lip clips, production TTS bench, ASR 18800 baseline) and will be recalibrated once paired production-avatar candidates exist.

## External evidence

- quality_thresholds: `optimization/quality/thresholds.json`

## Warnings

- quality thresholds are PROPOSED (not product-approved); gate uses them as proposed acceptance limits
- voice_change thresholds are PROPOSED; the matcha_zh_baker old-voice similarity waiver is a product decision recorded in optimization/voice_ab/voice_ab_signoff.json

## Summary

| Component | Status | Checks |
|---|---|---|
| e2e | FAIL | 10 PASS / 0 WARN / 1 FAIL / 0 SKIP |

## Checks

### E2E

| Check | Measured | Threshold | Status | Notes |
|---|---|---|---|---|
| WAV frames 1665 (`e2e.frames`) | 1665 | 1665 | PASS | polls_max=1665, feeder=1665; feed_status=200 |
| feed accepted (`e2e.feed`) | 200 | 200 | PASS |  |
| WAV feeder completed (`e2e.feeder_complete`) | 1665 | 1665 | PASS | feeder_t=1798078496.762 |
| no server ERROR (`e2e.errors`) | 0 | 0 | PASS |  |
| no runner stop before WAV completion (`e2e.runner_stop`) | 0 | 0 | PASS | feeder_t=1798078496.762, early_stops=[]; pass if feeder completed first or no early stop |
| transcript count >= 13 (`e2e.transcript`) | 15 | 13 | PASS |  |
| host actions opening/answer/advance/closing (`e2e.actions`) | 4/4 | 4/4 | PASS | missing=[]; kinds=['opening', 'answer', 'prompt', 'advance', 'time_check', 'answer', 'advance', 'answer', 'interrupt', 'closing'] |
| ASR CER (`e2e.asr_cer`) | 0.0000 | 0.0468 | PASS | baseline CER + 0.01 |
| final_to_audio p50 (s) (`e2e.final_to_audio_p50`) | 1.0280 | 3.2000 | PASS | target override |
| live miss final_to_audio (s) (`e2e.live_final_to_audio`) | 3.5310 | 3.2000 | FAIL | live per_line max; target override, not cache p50 |
| opening feed->first audio (s) (`e2e.opening_audio`) | 0.2570 | 0.5000 | PASS | target override |

## Known test gaps

- `tests.test_audio_capture`: 3 个用例里 2 个需要声卡；150 无头环境下被判 skip（不是失败）。保留在清单外，避免把 skip 当成已覆盖；有操作员声卡的机器可单独跑。

## Failures

- `e2e.live_final_to_audio`: measured 3.531 vs <= 3.2 (live per_line max; target override, not cache p50)

## Evidence

- Gate JSON: `/root/kunyu-app/tests/baseline/gates/E2E-B-20261224-021148.json`
- Human report: `/root/kunyu-app/tests/baseline/gates/E2E-B-20261224-021148.GATE.md`
- Media artifacts: `/root/kunyu-app/meeting_host/gates/E2E-B-20261224-021148`
- Baseline E2E artifact: `meeting_host/baseline/20261204_full_clean/e2e`
