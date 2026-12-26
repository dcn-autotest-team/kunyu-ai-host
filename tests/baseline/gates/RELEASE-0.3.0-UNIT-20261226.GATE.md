# Optimization Gate — RELEASE-0.3.0-UNIT-20261226

- Status: **PASS**
- Generated: 2026-12-26T15:04:55.148619+00:00
- Baseline: `/root/kunyu-app/tests/baseline/20261208_t16_30fps` (version `v0.3.0`)
- Components: none
- Reps: {}
- Targets: none
- TTS profile: `prod_qwen`
- Media: `/root/kunyu-app/meeting_host/gates/RELEASE-0.3.0-UNIT-20261226`
- Quality thresholds: `optimization/quality/thresholds.json` — PROPOSED — draft acceptance thresholds, NOT yet approved by the product owner. Derived on 2026-12-04 from existing artifacts (paired v_*/w_* MuseTalk-vs-Wav2Lip clips, production TTS bench, ASR 18800 baseline) and will be recalibrated once paired production-avatar candidates exist.

## External evidence

- quality_thresholds: `optimization/quality/thresholds.json`

## Warnings

- quality thresholds are PROPOSED (not product-approved); gate uses them as proposed acceptance limits
- voice_change thresholds are PROPOSED; the matcha_zh_baker old-voice similarity waiver is a product decision recorded in optimization/voice_ab/voice_ab_signoff.json

## Summary

| Component | Status | Checks |
|---|---|---|
| unit tests | PASS | 46 modules |

## Checks

## Unit tests

Command: `/root/kunyu-app/venv/bin/python -m unittest tests.test_brain_rules tests.test_tts_markdown_clean tests.test_tts_first_piece tests.test_tts_gap tests.test_omnitts_buffer tests.test_close_meeting_order tests.test_turn_detector tests.test_minutes_engine tests.test_wav_rehearsal tests.test_wav_rehearsal_routes tests.test_wav_rehearsal_worker tests.test_minutes_list_items tests.test_brain_kb_wiring tests.test_meeting_id_isolation tests.test_host_agenda tests.test_brain_floor_integration tests.test_voice_failover tests.test_backend_validation tests.test_caption_static tests.test_speech_gate tests.test_speech_first tests.test_speech_mixed_ascii tests.test_llm_fragments tests.test_llm_budget_integration tests.test_host_last_chat tests.test_programme_routes tests.test_console_programme tests.test_rtc_program_voice tests.test_monitor_live_signals tests.test_theme_static tests.test_voiceprint_js tests.test_voiceprint_static tests.test_voiceprint_store tests.test_voiceprint_host_client tests.optimization.test_optimization_gate tests.test_stage_sidebar_static tests.test_record_endpoint tests.test_agent_text_refs tests.test_release_agent tests.test_stage_acceptance_gate tests.test_deploy_150_safe tests.test_deploy_agent_safety tests.test_restart_gate tests.test_host_resilience tests.test_rtc_lifecycle tests.test_tts_edge_loop`

| Module | Status | Ran | Skipped | Time (s) | Note |
|---|---|---|---|---|---|
| tests.test_brain_rules | PASS | 17 | 0 | 0.48 |  |
| tests.test_tts_markdown_clean | PASS | 13 | 0 | 0.08 |  |
| tests.test_tts_first_piece | PASS | 5 | 0 | 2.39 |  |
| tests.test_tts_gap | PASS | 7 | 0 | 3.32 |  |
| tests.test_omnitts_buffer | PASS | 18 | 0 | 11.36 |  |
| tests.test_close_meeting_order | PASS | 16 | 0 | 6.34 |  |
| tests.test_turn_detector | PASS | 6 | 1 | 0.22 |  |
| tests.test_minutes_engine | PASS | 18 | 0 | 0.73 |  |
| tests.test_wav_rehearsal | PASS | 10 | 0 | 0.35 |  |
| tests.test_wav_rehearsal_routes | PASS | 6 | 0 | 0.35 |  |
| tests.test_wav_rehearsal_worker | PASS | 5 | 0 | 2.60 |  |
| tests.test_minutes_list_items | PASS | 8 | 0 | 0.65 |  |
| tests.test_brain_kb_wiring | PASS | 5 | 0 | 0.21 |  |
| tests.test_meeting_id_isolation | PASS | 15 | 0 | 0.86 |  |
| tests.test_host_agenda | PASS | 5 | 0 | 0.22 |  |
| tests.test_brain_floor_integration | PASS | 16 | 0 | 0.54 |  |
| tests.test_voice_failover | PASS | 10 | 0 | 9.19 |  |
| tests.test_backend_validation | PASS | 7 | 0 | 1.00 |  |
| tests.test_caption_static | PASS | 13 | 0 | 0.06 |  |
| tests.test_speech_gate | PASS | 24 | 0 | 0.24 |  |
| tests.test_speech_first | PASS | 7 | 0 | 0.18 |  |
| tests.test_speech_mixed_ascii | PASS | 7 | 0 | 0.07 |  |
| tests.test_llm_fragments | PASS | 11 | 0 | 0.07 |  |
| tests.test_llm_budget_integration | PASS | 2 | 0 | 0.10 |  |
| tests.test_host_last_chat | PASS | 2 | 0 | 0.08 |  |
| tests.test_programme_routes | PASS | 41 | 0 | 1.55 |  |
| tests.test_console_programme | PASS | 4 | 0 | 7.08 |  |
| tests.test_rtc_program_voice | PASS | 5 | 0 | 1.13 |  |
| tests.test_monitor_live_signals | PASS | 25 | 0 | 0.33 |  |
| tests.test_theme_static | PASS | 14 | 0 | 0.10 |  |
| tests.test_voiceprint_js | PASS | 3 | 0 | 0.11 |  |
| tests.test_voiceprint_static | PASS | 5 | 0 | 0.06 |  |
| tests.test_voiceprint_store | PASS | 5 | 0 | 0.35 |  |
| tests.test_voiceprint_host_client | PASS | 1 | 0 | 1.73 |  |
| tests.optimization.test_optimization_gate | PASS | 41 | 0 | 0.26 |  |
| tests.test_stage_sidebar_static | PASS | 9 | 0 | 0.07 |  |
| tests.test_record_endpoint | PASS | 6 | 0 | 2.05 |  |
| tests.test_agent_text_refs | PASS | 14 | 0 | 0.22 |  |
| tests.test_release_agent | PASS | 47 | 0 | 0.78 |  |
| tests.test_stage_acceptance_gate | PASS | 13 | 0 | 0.20 |  |
| tests.test_deploy_150_safe | PASS | 30 | 0 | 1.34 |  |
| tests.test_deploy_agent_safety | PASS | 5 | 0 | 1.69 |  |
| tests.test_restart_gate | PASS | 14 | 0 | 0.57 |  |
| tests.test_host_resilience | PASS | 7 | 0 | 2.94 |  |
| tests.test_rtc_lifecycle | PASS | 24 | 0 | 2.89 |  |
| tests.test_tts_edge_loop | PASS | 2 | 0 | 0.50 |  |

## Known test gaps

- `tests.test_audio_capture`: 3 个用例里 2 个需要声卡；150 无头环境下被判 skip（不是失败）。保留在清单外，避免把 skip 当成已覆盖；有操作员声卡的机器可单独跑。

## Evidence

- Gate JSON: `/root/kunyu-app/tests/baseline/gates/RELEASE-0.3.0-UNIT-20261226.json`
- Human report: `/root/kunyu-app/tests/baseline/gates/RELEASE-0.3.0-UNIT-20261226.GATE.md`
- Media artifacts: `/root/kunyu-app/meeting_host/gates/RELEASE-0.3.0-UNIT-20261226`
- Baseline E2E artifact: `meeting_host/baseline/20261204_full_clean/e2e`
