# Optimization Gate — 20261205_multiagent_final2

- Status: **PASS**
- Generated: 2026-12-05T04:26:32.637113+00:00
- Baseline: `/root/kunyu-app/tests/baseline/20261204_full_clean` (version `620b943bae3077838766cba00d7197860caeac7d-audiohotfix-ttshotfix-improvements-prefetch`)
- Components: none
- Reps: {}
- Targets: none
- TTS profile: `prod_qwen`
- Media: `/root/kunyu-app/meeting_host/gates/20261205_multiagent_final2`
- Quality thresholds: `optimization/quality/thresholds.json` — PROPOSED — draft acceptance thresholds, NOT yet approved by the product owner. Derived on 2026-12-04 from existing artifacts (paired v_*/w_* MuseTalk-vs-Wav2Lip clips, production TTS bench, ASR 18800 baseline) and will be recalibrated once paired production-avatar candidates exist.

## External evidence

- quality_thresholds: `optimization/quality/thresholds.json`

## Warnings

- quality thresholds are PROPOSED (not product-approved); gate uses them as proposed acceptance limits
- voice_change thresholds are PROPOSED; the matcha_zh_baker old-voice similarity waiver is a product decision recorded in optimization/voice_ab/voice_ab_signoff.json

## Summary

| Component | Status | Checks |
|---|---|---|
| unit tests | PASS | 15 modules |

## Checks

## Unit tests

Command: `/root/kunyu-app/venv/bin/python -m unittest tests.test_brain_rules tests.test_tts_markdown_clean tests.test_tts_first_piece tests.test_tts_gap tests.test_omnitts_buffer tests.test_close_meeting_order tests.test_turn_detector tests.test_minutes_engine tests.test_brain_kb_wiring tests.test_meeting_id_isolation tests.test_host_agenda tests.test_brain_floor_integration tests.test_voice_failover tests.test_caption_static tests.optimization.test_optimization_gate`

| Module | Status | Ran | Skipped | Time (s) | Note |
|---|---|---|---|---|---|
| tests.test_brain_rules | PASS | 14 | 0 | 1.26 |  |
| tests.test_tts_markdown_clean | PASS | 6 | 0 | 0.06 |  |
| tests.test_tts_first_piece | PASS | 5 | 0 | 2.34 |  |
| tests.test_tts_gap | PASS | 7 | 0 | 3.26 |  |
| tests.test_omnitts_buffer | PASS | 13 | 0 | 5.45 |  |
| tests.test_close_meeting_order | PASS | 5 | 0 | 4.46 |  |
| tests.test_turn_detector | PASS | 5 | 1 | 0.20 |  |
| tests.test_minutes_engine | PASS | 17 | 0 | 1.13 |  |
| tests.test_brain_kb_wiring | PASS | 5 | 0 | 0.66 |  |
| tests.test_meeting_id_isolation | PASS | 11 | 0 | 1.06 |  |
| tests.test_host_agenda | PASS | 5 | 0 | 0.74 |  |
| tests.test_brain_floor_integration | PASS | 16 | 0 | 0.98 |  |
| tests.test_voice_failover | PASS | 10 | 0 | 1.04 |  |
| tests.test_caption_static | PASS | 10 | 0 | 0.05 |  |
| tests.optimization.test_optimization_gate | PASS | 27 | 0 | 0.26 |  |

## Known test gaps

- `tests.test_host_resilience`: 1 error: the test stub fail_after_open(*args) predates the `capture` kwarg now passed by HostRunner._start_input.
- `tests.test_rtc_lifecycle`: 6 errors in the 150 venv: aioice/aiortc teardown raises AttributeError 'NoneType' object has no attribute 'call_exception_handler'. Note: the task text said test_rtf_lifecycle; the real module is test_rtc_lifecycle.
- `tests.test_tts_edge_loop`: Import failure: optional edge_tts dependency is not installed.
- `tests.test_audio_capture`: Requires a soundcard microphone/speaker; the 150 server is headless.

## Evidence

- Gate JSON: `/root/kunyu-app/tests/baseline/gates/20261205_multiagent_final2.json`
- Human report: `/root/kunyu-app/tests/baseline/gates/20261205_multiagent_final2.GATE.md`
- Media artifacts: `/root/kunyu-app/meeting_host/gates/20261205_multiagent_final2`
- Baseline E2E artifact: `meeting_host/baseline/20261204_full_clean/e2e`
