# Optimization Gate — 20261205_multiagent_e2e_a_clean

- Status: **FAIL**
- Generated: 2026-12-05T04:21:07.603534+00:00
- Baseline: `/root/kunyu-app/tests/baseline/20261204_full_clean` (version `620b943bae3077838766cba00d7197860caeac7d-audiohotfix-ttshotfix-improvements-prefetch`)
- Components: e2e
- Reps: {'e2e': 1}
- Targets: {'final_audio': 0.5, 'opening_audio': 0.5}
- TTS profile: `prod_qwen`
- Media: `/root/kunyu-app/meeting_host/gates/20261205_multiagent_e2e_a_clean`
- Quality thresholds: `optimization/quality/thresholds.json` — PROPOSED — draft acceptance thresholds, NOT yet approved by the product owner. Derived on 2026-12-04 from existing artifacts (paired v_*/w_* MuseTalk-vs-Wav2Lip clips, production TTS bench, ASR 18800 baseline) and will be recalibrated once paired production-avatar candidates exist.

## External evidence

- quality_thresholds: `optimization/quality/thresholds.json`

## Warnings

- quality thresholds are PROPOSED (not product-approved); gate uses them as proposed acceptance limits
- voice_change thresholds are PROPOSED; the matcha_zh_baker old-voice similarity waiver is a product decision recorded in optimization/voice_ab/voice_ab_signoff.json

## Summary

| Component | Status | Checks |
|---|---|---|
| e2e | FAIL | 8 PASS / 0 WARN / 2 FAIL / 0 SKIP |
| unit tests | PASS | 15 modules |

## Checks

### E2E

| Check | Measured | Threshold | Status | Notes |
|---|---|---|---|---|
| WAV frames 1665 (`e2e.frames`) | 1665 | 1665 | PASS | polls_max=1610, feeder=1665; feed_status=200 |
| feed accepted (`e2e.feed`) | 200 | 200 | PASS |  |
| WAV feeder completed (`e2e.feeder_complete`) | 1665 | 1665 | PASS | feeder_t=1796444462.875 |
| no server ERROR (`e2e.errors`) | 0 | 0 | PASS |  |
| no runner stop before WAV completion (`e2e.runner_stop`) | 0 | 0 | PASS | feeder_t=1796444462.875, early_stops=[]; pass if feeder completed first or no early stop |
| transcript count >= 13 (`e2e.transcript`) | 15 | 13 | PASS |  |
| host actions opening/answer/advance/closing (`e2e.actions`) | 4/4 | 4/4 | PASS | missing=[]; kinds=['opening', 'answer', 'yield', 'prompt', 'advance', 'time_check', 'answer', 'advance', 'answer', 'interrupt', 'closing'] |
| ASR CER (`e2e.asr_cer`) | 0.0368 | 0.0468 | PASS | baseline CER + 0.01 |
| final_to_audio p50 (s) (`e2e.final_to_audio_p50`) | 5.5890 | 0.5000 | FAIL | target override |
| opening feed->first audio (s) (`e2e.opening_audio`) | - | 0.5000 | FAIL | target override |

## Unit tests

Command: `/root/kunyu-app/venv/bin/python -m unittest tests.test_brain_rules tests.test_tts_markdown_clean tests.test_tts_first_piece tests.test_tts_gap tests.test_omnitts_buffer tests.test_close_meeting_order tests.test_turn_detector tests.test_minutes_engine tests.test_brain_kb_wiring tests.test_meeting_id_isolation tests.test_host_agenda tests.test_brain_floor_integration tests.test_voice_failover tests.test_caption_static tests.optimization.test_optimization_gate`

| Module | Status | Ran | Skipped | Time (s) | Note |
|---|---|---|---|---|---|
| tests.test_brain_rules | PASS | 14 | 0 | 1.24 |  |
| tests.test_tts_markdown_clean | PASS | 6 | 0 | 0.06 |  |
| tests.test_tts_first_piece | PASS | 5 | 0 | 2.34 |  |
| tests.test_tts_gap | PASS | 7 | 0 | 3.29 |  |
| tests.test_omnitts_buffer | PASS | 13 | 0 | 5.41 |  |
| tests.test_close_meeting_order | PASS | 5 | 0 | 4.65 |  |
| tests.test_turn_detector | PASS | 5 | 1 | 0.19 |  |
| tests.test_minutes_engine | PASS | 17 | 0 | 1.16 |  |
| tests.test_brain_kb_wiring | PASS | 5 | 0 | 0.74 |  |
| tests.test_meeting_id_isolation | PASS | 11 | 0 | 1.03 |  |
| tests.test_host_agenda | PASS | 5 | 0 | 0.78 |  |
| tests.test_brain_floor_integration | PASS | 16 | 0 | 0.94 |  |
| tests.test_voice_failover | PASS | 10 | 0 | 1.18 |  |
| tests.test_caption_static | PASS | 10 | 0 | 0.05 |  |
| tests.optimization.test_optimization_gate | PASS | 27 | 0 | 0.23 |  |

## Known test gaps

- `tests.test_host_resilience`: 1 error: the test stub fail_after_open(*args) predates the `capture` kwarg now passed by HostRunner._start_input.
- `tests.test_rtc_lifecycle`: 6 errors in the 150 venv: aioice/aiortc teardown raises AttributeError 'NoneType' object has no attribute 'call_exception_handler'. Note: the task text said test_rtf_lifecycle; the real module is test_rtc_lifecycle.
- `tests.test_tts_edge_loop`: Import failure: optional edge_tts dependency is not installed.
- `tests.test_audio_capture`: Requires a soundcard microphone/speaker; the 150 server is headless.

## Failures

- `e2e.final_to_audio_p50`: measured 5.589 vs <= 0.5 (target override)
- `e2e.opening_audio`: measured None vs <= 0.5 (target override)

## Evidence

- Gate JSON: `/root/kunyu-app/tests/baseline/gates/20261205_multiagent_e2e_a_clean.json`
- Human report: `/root/kunyu-app/tests/baseline/gates/20261205_multiagent_e2e_a_clean.GATE.md`
- Media artifacts: `/root/kunyu-app/meeting_host/gates/20261205_multiagent_e2e_a_clean`
- Baseline E2E artifact: `meeting_host/baseline/20261204_full_clean/e2e`
