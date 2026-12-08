# Optimization Gate — TTS-RECHECK-20261208

- Status: **PASS**
- Generated: 2026-12-08T13:24:44.827863+00:00
- Baseline: `/root/kunyu-app/tests/baseline/20261208_t16_30fps` (version `80487f9`)
- Components: tts
- Reps: {'tts': 3}
- Targets: none
- TTS profile: `prod_qwen`
- Media: `/root/kunyu-app/meeting_host/gates/TTS-RECHECK-20261208`
- Quality thresholds: `optimization/quality/thresholds.json` — PROPOSED — draft acceptance thresholds, NOT yet approved by the product owner. Derived on 2026-12-04 from existing artifacts (paired v_*/w_* MuseTalk-vs-Wav2Lip clips, production TTS bench, ASR 18800 baseline) and will be recalibrated once paired production-avatar candidates exist.

## External evidence

- quality_thresholds: `optimization/quality/thresholds.json`
- tts_roundtrip_baseline: `optimization/quality/results/tts_bench_prod.json`

## Warnings

- quality thresholds are PROPOSED (not product-approved); gate uses them as proposed acceptance limits
- voice_change thresholds are PROPOSED; the matcha_zh_baker old-voice similarity waiver is a product decision recorded in optimization/voice_ab/voice_ab_signoff.json

## Summary

| Component | Status | Checks |
|---|---|---|
| tts | WARN | 5 PASS / 1 WARN / 0 FAIL / 0 SKIP |
| unit tests | PASS | 31 modules |

## Checks

### TTS

| Check | Measured | Threshold | Status | Notes |
|---|---|---|---|---|
| first_audio p50 (s) (`tts.first_audio_p50`) | 1.1145 | 1.2505 | PASS | baseline p50 * 1.10 |
| prebuffer_ready p50 (s) (`tts.prebuffer_p50`) | 2.0028 | 2.2212 | PASS | baseline p50 * 1.10 |
| supply_ratio p50 (audio s / wall s) (`tts.supply_ratio_p50`) | 1.2060 | 0.8000 | PASS | min(0.80, baseline p50 * 0.95) |
| max_chunk_gap p90 (s) (`tts.max_chunk_gap_p90`) | 1.7118 | 2.0734 | PASS | baseline p90 * 1.20 |
| round-trip ASR CER (semantic) (`tts.roundtrip_cer`) | 0.0000 | 0.0130 | PASS | n=2; baseline source: optimization/quality/results/tts_bench_prod.json; baseline + 0.01 |
| audio duration within ±15.0% (soft WARN) (`tts.duration`) | 0.0574 | 0.1500 | WARN | thresholds.json duration_delta_pct_max=0.15 (15.0%, PROPOSED); green <=5.0%, WARN <=15.0%, FAIL >15.0%; same-text c1 CV evidence: s02 15.5%, s01 14.1%, s05 13.4%; opening: 10.320s vs 9.760s (+5.7%); answer: 5.680s vs 5.760s (+1.4%); advance: 5.280s vs 5.520s (+4.3%); time_check: 2.880s vs 2.880s (+0.0%); closing: 5.680s vs 5.760s (+1.4%) |

## Unit tests

Command: `/root/kunyu-app/venv/bin/python -m unittest tests.test_brain_rules tests.test_tts_markdown_clean tests.test_tts_first_piece tests.test_tts_gap tests.test_omnitts_buffer tests.test_close_meeting_order tests.test_turn_detector tests.test_minutes_engine tests.test_brain_kb_wiring tests.test_meeting_id_isolation tests.test_host_agenda tests.test_brain_floor_integration tests.test_voice_failover tests.test_backend_validation tests.test_caption_static tests.test_speech_gate tests.test_speech_first tests.test_speech_mixed_ascii tests.test_llm_fragments tests.test_llm_budget_integration tests.test_host_last_chat tests.test_programme_routes tests.test_console_programme tests.test_rtc_program_voice tests.test_monitor_live_signals tests.test_theme_static tests.test_voiceprint_js tests.test_voiceprint_static tests.test_voiceprint_store tests.test_voiceprint_host_client tests.optimization.test_optimization_gate`

| Module | Status | Ran | Skipped | Time (s) | Note |
|---|---|---|---|---|---|
| tests.test_brain_rules | PASS | 15 | 0 | 0.42 |  |
| tests.test_tts_markdown_clean | PASS | 12 | 0 | 0.07 |  |
| tests.test_tts_first_piece | PASS | 5 | 0 | 2.37 |  |
| tests.test_tts_gap | PASS | 7 | 0 | 3.27 |  |
| tests.test_omnitts_buffer | PASS | 18 | 0 | 11.56 |  |
| tests.test_close_meeting_order | PASS | 5 | 0 | 4.19 |  |
| tests.test_turn_detector | PASS | 5 | 1 | 0.20 |  |
| tests.test_minutes_engine | PASS | 17 | 0 | 0.65 |  |
| tests.test_brain_kb_wiring | PASS | 5 | 0 | 0.19 |  |
| tests.test_meeting_id_isolation | PASS | 11 | 0 | 0.65 |  |
| tests.test_host_agenda | PASS | 5 | 0 | 0.20 |  |
| tests.test_brain_floor_integration | PASS | 16 | 0 | 0.51 |  |
| tests.test_voice_failover | PASS | 10 | 0 | 9.15 |  |
| tests.test_backend_validation | PASS | 7 | 0 | 1.00 |  |
| tests.test_caption_static | PASS | 13 | 0 | 0.05 |  |
| tests.test_speech_gate | PASS | 24 | 0 | 0.23 |  |
| tests.test_speech_first | PASS | 7 | 0 | 0.16 |  |
| tests.test_speech_mixed_ascii | PASS | 7 | 0 | 0.06 |  |
| tests.test_llm_fragments | PASS | 11 | 0 | 0.06 |  |
| tests.test_llm_budget_integration | PASS | 1 | 0 | 0.08 |  |
| tests.test_host_last_chat | PASS | 2 | 0 | 0.08 |  |
| tests.test_programme_routes | PASS | 6 | 0 | 0.25 |  |
| tests.test_console_programme | PASS | 2 | 0 | 2.41 |  |
| tests.test_rtc_program_voice | PASS | 4 | 0 | 1.02 |  |
| tests.test_monitor_live_signals | PASS | 5 | 0 | 0.06 |  |
| tests.test_theme_static | PASS | 3 | 0 | 0.05 |  |
| tests.test_voiceprint_js | PASS | 3 | 0 | 0.10 |  |
| tests.test_voiceprint_static | PASS | 5 | 0 | 0.05 |  |
| tests.test_voiceprint_store | PASS | 5 | 0 | 0.31 |  |
| tests.test_voiceprint_host_client | PASS | 1 | 0 | 1.64 |  |
| tests.optimization.test_optimization_gate | PASS | 31 | 0 | 0.25 |  |

## Known test gaps

- `tests.test_host_resilience`: 1 error: the test stub fail_after_open(*args) predates the `capture` kwarg now passed by HostRunner._start_input.
- `tests.test_rtc_lifecycle`: 6 errors in the 150 venv: aioice/aiortc teardown raises AttributeError 'NoneType' object has no attribute 'call_exception_handler'. Note: the task text said test_rtf_lifecycle; the real module is test_rtc_lifecycle.
- `tests.test_tts_edge_loop`: Import failure: optional edge_tts dependency is not installed.
- `tests.test_audio_capture`: Requires a soundcard microphone/speaker; the 150 server is headless.

## Evidence

- Gate JSON: `/root/kunyu-app/tests/baseline/gates/TTS-RECHECK-20261208.json`
- Human report: `/root/kunyu-app/tests/baseline/gates/TTS-RECHECK-20261208.GATE.md`
- Media artifacts: `/root/kunyu-app/meeting_host/gates/TTS-RECHECK-20261208`
- Baseline E2E artifact: `meeting_host/baseline/20261204_full_clean/e2e`
