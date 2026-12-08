# Optimization Gate — 20261208_133855

- Status: **PASS**
- Generated: 2026-12-08T13:44:39.183081+00:00
- Baseline: `/root/kunyu-app/tests/baseline/20261208_t16_30fps` (version `80487f9`)
- Components: asr, tts, llm, render, e2e
- Reps: {'asr': 2, 'tts': 3, 'llm': 2, 'render': 3, 'e2e': 1}
- Targets: {'final_audio': 0.5, 'opening_audio': 0.5}
- TTS profile: `prod_qwen`
- Media: `/root/kunyu-app/meeting_host/gates/20261208_133855`
- Quality thresholds: `optimization/quality/thresholds.json` — PROPOSED — draft acceptance thresholds, NOT yet approved by the product owner. Derived on 2026-12-04 from existing artifacts (paired v_*/w_* MuseTalk-vs-Wav2Lip clips, production TTS bench, ASR 18800 baseline) and will be recalibrated once paired production-avatar candidates exist.

## External evidence

- quality_thresholds: `optimization/quality/thresholds.json`
- tts_roundtrip_baseline: `optimization/quality/results/tts_bench_prod.json`
- llm_minutes_baseline: `optimization/llm/results/prod_qwen35b.json`

## Warnings

- quality thresholds are PROPOSED (not product-approved); gate uses them as proposed acceptance limits
- voice_change thresholds are PROPOSED; the matcha_zh_baker old-voice similarity waiver is a product decision recorded in optimization/voice_ab/voice_ab_signoff.json

## Summary

| Component | Status | Checks |
|---|---|---|
| asr | PASS | 5 PASS / 0 WARN / 0 FAIL / 0 SKIP |
| tts | WARN | 5 PASS / 1 WARN / 0 FAIL / 0 SKIP |
| llm | PASS | 11 PASS / 0 WARN / 0 FAIL / 0 SKIP |
| render | PASS | 12 PASS / 0 WARN / 0 FAIL / 0 SKIP |
| e2e | PASS | 10 PASS / 0 WARN / 0 FAIL / 1 SKIP |
| unit tests | PASS | 31 modules |

## Checks

### ASR

| Check | Measured | Threshold | Status | Notes |
|---|---|---|---|---|
| latency p50 (s) (`asr.latency_p50`) | 0.0810 | 0.0880 | PASS | baseline p50 * 1.15 |
| CER (strict) (`asr.cer`) | 0.0368 | 0.0468 | PASS | baseline CER + 0.01 |
| segments 14/14 (`asr.segments`) | 14/14 | 14/14 | PASS | reported=14, successful=14, errored_reps=0 |
| CER (semantic) (`asr.cer_semantic`) | 0.0000 | 0.0100 | PASS | thresholds.json: baseline semantic CER + 1pp (PROPOSED); invalid/missing thresholds fail closed |
| per-segment CER (semantic) (`asr.per_segment_cer_semantic`) | 0.0000 | 0.0500 | PASS | thresholds.json per_segment_cer_max (PROPOSED) |

### TTS

| Check | Measured | Threshold | Status | Notes |
|---|---|---|---|---|
| first_audio p50 (s) (`tts.first_audio_p50`) | 1.1196 | 1.2505 | PASS | baseline p50 * 1.10 |
| prebuffer_ready p50 (s) (`tts.prebuffer_p50`) | 2.0029 | 2.2212 | PASS | baseline p50 * 1.10 |
| supply_ratio p50 (audio s / wall s) (`tts.supply_ratio_p50`) | 1.2130 | 0.8000 | PASS | min(0.80, baseline p50 * 0.95) |
| max_chunk_gap p90 (s) (`tts.max_chunk_gap_p90`) | 1.6790 | 2.0734 | PASS | baseline p90 * 1.20 |
| round-trip ASR CER (semantic) (`tts.roundtrip_cer`) | 0.0000 | 0.0130 | PASS | n=2; baseline source: optimization/quality/results/tts_bench_prod.json; baseline + 0.01 |
| audio duration within ±15.0% (soft WARN) (`tts.duration`) | 0.1014 | 0.1500 | WARN | thresholds.json duration_delta_pct_max=0.15 (15.0%, PROPOSED); green <=5.0%, WARN <=15.0%, FAIL >15.0%; same-text c1 CV evidence: s02 15.5%, s01 14.1%, s05 13.4%; opening: 9.840s vs 9.760s (+0.8%); answer: 5.360s vs 5.760s (+6.9%); advance: 4.960s vs 5.520s (+10.1%); time_check: 2.880s vs 2.880s (+0.0%); closing: 5.680s vs 5.760s (+1.4%) |

### LLM

| Check | Measured | Threshold | Status | Notes |
|---|---|---|---|---|
| TTFT p50 (s) (`llm.ttft_p50`) | 0.2153 | 0.3105 | PASS | baseline p50 * 1.15 |
| total p50 (s) (`llm.total_p50`) | 0.4016 | 0.6325 | PASS | baseline p50 * 1.15 |
| keywords[agenda] pass rate (`llm.keywords.agenda`) | 1.0000 | 1.0000 | PASS | keywords=['议程']; measured 2/2, baseline 2/2 |
| keywords[citation] pass rate (`llm.keywords.citation`) | 1.0000 | 1.0000 | PASS | keywords=['周三']; measured 2/2, baseline 2/2 |
| keywords[risk] pass rate (`llm.keywords.risk`) | 1.0000 | 1.0000 | PASS | keywords=['风险']; measured 2/2, baseline 2/2 |
| minutes JSON validity (`llm.json_validity`) | 1.0000 | 1.0000 | PASS | production baseline 39 minutes: json=1.0, schema=1.0, keyword=1.0, owner=1.0, due=1.0; source=optimization/llm/results/prod_qwen35b.json |
| minutes JSON schema validity (`llm.minutes_schema_validity`) | 1.0000 | 1.0000 | PASS | production baseline 39 minutes: json=1.0, schema=1.0, keyword=1.0, owner=1.0, due=1.0; source=optimization/llm/results/prod_qwen35b.json |
| minutes keyword recall (`llm.minutes_keywords`) | 1.0000 | 1.0000 | PASS | production baseline 39 minutes: json=1.0, schema=1.0, keyword=1.0, owner=1.0, due=1.0; source=optimization/llm/results/prod_qwen35b.json |
| minutes structured owner (`llm.minutes_owner`) | 1.0000 | 1.0000 | PASS | production baseline 39 minutes: json=1.0, schema=1.0, keyword=1.0, owner=1.0, due=1.0; source=optimization/llm/results/prod_qwen35b.json |
| minutes structured due (`llm.minutes_due`) | 1.0000 | 1.0000 | PASS | production baseline 39 minutes: json=1.0, schema=1.0, keyword=1.0, owner=1.0, due=1.0; source=optimization/llm/results/prod_qwen35b.json |
| minutes finish_reason length (`llm.finish_reason`) | 0 | 0 | PASS | finish_reasons=['stop', 'stop']; production baseline 39 minutes: json=1.0, schema=1.0, keyword=1.0, owner=1.0, due=1.0; source=optimization/llm/results/prod_qwen35b.json |

### RENDER

| Check | Measured | Threshold | Status | Notes |
|---|---|---|---|---|
| latency p50 (s) (`render.latency_p50`) | 2.1548 | 2.4125 | PASS | baseline p50 * 1.10 |
| fps >= 24 (`render.fps`) | 30.0000 | 24 | PASS | fps per rep=[30.0, 30.0, 30.0] |
| fps within ±0.01 of 30.0 (`render.fps_tolerance`) | 0.0000 | 0.0100 | PASS | thresholds.json fps_tolerance (PROPOSED) |
| video duration within ±0.1s (`render.duration`) | 0.0000 | 0.1000 | PASS | thresholds.json duration_tolerance_s (PROPOSED); 4.0s vs 4.0s; 4.0s vs 4.0s; 4.0s vs 4.0s |
| frame count exact vs input audio/fps (`render.frame_count`) | 0 | 0 | PASS | thresholds.json frame_count_exact (PROPOSED); 120 frames @ 30.0 fps for 4.0s; 120 frames @ 30.0 fps for 4.0s; 120 frames @ 30.0 fps for 4.0s |
| paired video quality evidence (`quality.video_pairs`) | 3/3 | 3/3 | PASS | video_paired_biden.json, video_paired_lena.json, video_paired_obama.json; each file must pass its own required checks |
| paired full PSNR mean (dB) (`quality.video_psnr_full`) | 35.0606 | 28.0000 | PASS | thresholds.json psnr_full_db_min (PROPOSED); files=3; invalid/missing threshold fails closed |
| paired full SSIM mean (`quality.video_ssim_full`) | 0.9889 | 0.9500 | PASS | thresholds.json ssim_full_min (PROPOSED); files=3; invalid/missing threshold fails closed |
| paired face PSNR mean (dB) (`quality.video_psnr_face`) | 29.9873 | 28.0000 | PASS | thresholds.json psnr_face_db_min (PROPOSED); files=3; invalid/missing threshold fails closed |
| paired face SSIM mean (`quality.video_ssim_face`) | 0.9656 | 0.9200 | PASS | thresholds.json ssim_face_min (PROPOSED); files=3; invalid/missing threshold fails closed |
| paired mouth SSIM mean (`quality.video_ssim_mouth`) | 0.9811 | 0.8500 | PASS | thresholds.json ssim_mouth_min (PROPOSED); files=3; invalid/missing threshold fails closed |
| paired frame count exact (`quality.video_frame_count`) | yes | yes | PASS | thresholds.json frame_count_exact (PROPOSED); paired=[74, 74, 74] |

### E2E

| Check | Measured | Threshold | Status | Notes |
|---|---|---|---|---|
| WAV frames 1665 (`e2e.frames`) | 1665 | 1665 | PASS | polls_max=1600, feeder=1665; feed_status=200 |
| feed accepted (`e2e.feed`) | 200 | 200 | PASS |  |
| WAV feeder completed (`e2e.feeder_complete`) | 1665 | 1665 | PASS | feeder_t=1796737475.471 |
| no server ERROR (`e2e.errors`) | 0 | 0 | PASS |  |
| no runner stop before WAV completion (`e2e.runner_stop`) | 0 | 0 | PASS | feeder_t=1796737475.471, early_stops=[]; pass if feeder completed first or no early stop |
| transcript count >= 13 (`e2e.transcript`) | 15 | 13 | PASS |  |
| host actions opening/answer/advance/closing (`e2e.actions`) | 4/4 | 4/4 | PASS | missing=[]; kinds=['opening', 'answer', 'prompt', 'advance', 'time_check', 'answer', 'advance', 'answer', 'closing'] |
| ASR CER (`e2e.asr_cer`) | 0.0000 | 0.0468 | PASS | baseline CER + 0.01 |
| final_to_audio p50 (s) (`e2e.final_to_audio_p50`) | 0.1770 | 0.5000 | PASS | target override; all-cache: host_audio action->first_audio |
| live miss final_to_audio (s) (`e2e.live_final_to_audio`) | - | - | SKIP | no live miss (all cache hits) |
| opening feed->first audio (s) (`e2e.opening_audio`) | 0.2930 | 0.5000 | PASS | target override |

## Unit tests

Command: `/root/kunyu-app/venv/bin/python -m unittest tests.test_brain_rules tests.test_tts_markdown_clean tests.test_tts_first_piece tests.test_tts_gap tests.test_omnitts_buffer tests.test_close_meeting_order tests.test_turn_detector tests.test_minutes_engine tests.test_brain_kb_wiring tests.test_meeting_id_isolation tests.test_host_agenda tests.test_brain_floor_integration tests.test_voice_failover tests.test_backend_validation tests.test_caption_static tests.test_speech_gate tests.test_speech_first tests.test_speech_mixed_ascii tests.test_llm_fragments tests.test_llm_budget_integration tests.test_host_last_chat tests.test_programme_routes tests.test_console_programme tests.test_rtc_program_voice tests.test_monitor_live_signals tests.test_theme_static tests.test_voiceprint_js tests.test_voiceprint_static tests.test_voiceprint_store tests.test_voiceprint_host_client tests.optimization.test_optimization_gate`

| Module | Status | Ran | Skipped | Time (s) | Note |
|---|---|---|---|---|---|
| tests.test_brain_rules | PASS | 15 | 0 | 0.43 |  |
| tests.test_tts_markdown_clean | PASS | 12 | 0 | 0.07 |  |
| tests.test_tts_first_piece | PASS | 5 | 0 | 2.37 |  |
| tests.test_tts_gap | PASS | 7 | 0 | 3.28 |  |
| tests.test_omnitts_buffer | PASS | 18 | 0 | 11.73 |  |
| tests.test_close_meeting_order | PASS | 5 | 0 | 4.10 |  |
| tests.test_turn_detector | PASS | 5 | 1 | 0.20 |  |
| tests.test_minutes_engine | PASS | 17 | 0 | 0.64 |  |
| tests.test_brain_kb_wiring | PASS | 5 | 0 | 0.19 |  |
| tests.test_meeting_id_isolation | PASS | 11 | 0 | 0.63 |  |
| tests.test_host_agenda | PASS | 5 | 0 | 0.20 |  |
| tests.test_brain_floor_integration | PASS | 16 | 0 | 0.50 |  |
| tests.test_voice_failover | PASS | 10 | 0 | 9.12 |  |
| tests.test_backend_validation | PASS | 7 | 0 | 1.00 |  |
| tests.test_caption_static | PASS | 13 | 0 | 0.05 |  |
| tests.test_speech_gate | PASS | 24 | 0 | 0.24 |  |
| tests.test_speech_first | PASS | 7 | 0 | 0.16 |  |
| tests.test_speech_mixed_ascii | PASS | 7 | 0 | 0.06 |  |
| tests.test_llm_fragments | PASS | 11 | 0 | 0.06 |  |
| tests.test_llm_budget_integration | PASS | 1 | 0 | 0.08 |  |
| tests.test_host_last_chat | PASS | 2 | 0 | 0.08 |  |
| tests.test_programme_routes | PASS | 6 | 0 | 0.25 |  |
| tests.test_console_programme | PASS | 2 | 0 | 2.41 |  |
| tests.test_rtc_program_voice | PASS | 4 | 0 | 1.00 |  |
| tests.test_monitor_live_signals | PASS | 5 | 0 | 0.06 |  |
| tests.test_theme_static | PASS | 3 | 0 | 0.05 |  |
| tests.test_voiceprint_js | PASS | 3 | 0 | 0.11 |  |
| tests.test_voiceprint_static | PASS | 5 | 0 | 0.05 |  |
| tests.test_voiceprint_store | PASS | 5 | 0 | 0.30 |  |
| tests.test_voiceprint_host_client | PASS | 1 | 0 | 1.60 |  |
| tests.optimization.test_optimization_gate | PASS | 31 | 0 | 0.25 |  |

## Known test gaps

- `tests.test_host_resilience`: 1 error: the test stub fail_after_open(*args) predates the `capture` kwarg now passed by HostRunner._start_input.
- `tests.test_rtc_lifecycle`: 6 errors in the 150 venv: aioice/aiortc teardown raises AttributeError 'NoneType' object has no attribute 'call_exception_handler'. Note: the task text said test_rtf_lifecycle; the real module is test_rtc_lifecycle.
- `tests.test_tts_edge_loop`: Import failure: optional edge_tts dependency is not installed.
- `tests.test_audio_capture`: Requires a soundcard microphone/speaker; the 150 server is headless.

## Evidence

- Gate JSON: `/root/kunyu-app/tests/baseline/gates/20261208_133855.json`
- Human report: `/root/kunyu-app/tests/baseline/gates/20261208_133855.GATE.md`
- Media artifacts: `/root/kunyu-app/meeting_host/gates/20261208_133855`
- Baseline E2E artifact: `meeting_host/baseline/20261204_full_clean/e2e`
