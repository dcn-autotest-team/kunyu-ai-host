# Optimization Gate — 20261208_072856

- Status: **PASS**
- Generated: 2026-12-08T07:34:00.900469+00:00
- Baseline: `/root/kunyu-app/tests/baseline/20261208_t16_30fps` (version `6702cd894fd4a6c97c599a6545613f95f36ac09d`)
- Components: asr, tts, llm, render, e2e
- Reps: {'asr': 2, 'tts': 3, 'llm': 2, 'render': 3, 'e2e': 1}
- Targets: {'final_audio': 3.2, 'opening_audio': 0.5}
- TTS profile: `prod_qwen`
- Media: `/root/kunyu-app/meeting_host/gates/20261208_072856`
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
| e2e | PASS | 11 PASS / 0 WARN / 0 FAIL / 0 SKIP |

## Checks

### ASR

| Check | Measured | Threshold | Status | Notes |
|---|---|---|---|---|
| latency p50 (s) (`asr.latency_p50`) | 0.0765 | 0.0880 | PASS | baseline p50 * 1.15 |
| CER (strict) (`asr.cer`) | 0.0368 | 0.0468 | PASS | baseline CER + 0.01 |
| segments 14/14 (`asr.segments`) | 14/14 | 14/14 | PASS | reported=14, successful=14, errored_reps=0 |
| CER (semantic) (`asr.cer_semantic`) | 0.0000 | 0.0100 | PASS | thresholds.json: baseline semantic CER + 1pp (PROPOSED); invalid/missing thresholds fail closed |
| per-segment CER (semantic) (`asr.per_segment_cer_semantic`) | 0.0000 | 0.0500 | PASS | thresholds.json per_segment_cer_max (PROPOSED) |

### TTS

| Check | Measured | Threshold | Status | Notes |
|---|---|---|---|---|
| first_audio p50 (s) (`tts.first_audio_p50`) | 1.1162 | 1.2505 | PASS | baseline p50 * 1.10 |
| prebuffer_ready p50 (s) (`tts.prebuffer_p50`) | 1.9572 | 2.2212 | PASS | baseline p50 * 1.10 |
| supply_ratio p50 (audio s / wall s) (`tts.supply_ratio_p50`) | 1.1800 | 0.8000 | PASS | min(0.80, baseline p50 * 0.95) |
| max_chunk_gap p90 (s) (`tts.max_chunk_gap_p90`) | 1.6348 | 2.0734 | PASS | baseline p90 * 1.20 |
| round-trip ASR CER (semantic) (`tts.roundtrip_cer`) | 0.0000 | 0.0130 | PASS | n=2; baseline source: optimization/quality/results/tts_bench_prod.json; baseline + 0.01 |
| audio duration within ±15.0% (soft WARN) (`tts.duration`) | 0.1159 | 0.1500 | WARN | thresholds.json duration_delta_pct_max=0.15 (15.0%, PROPOSED); green <=5.0%, WARN <=15.0%, FAIL >15.0%; same-text c1 CV evidence: s02 15.5%, s01 14.1%, s05 13.4%; opening: 10.160s vs 9.760s (+4.1%); answer: 5.280s vs 5.760s (+8.3%); advance: 4.880s vs 5.520s (+11.6%); time_check: 2.560s vs 2.880s (+11.1%); closing: 5.760s vs 5.760s (+0.0%) |

### LLM

| Check | Measured | Threshold | Status | Notes |
|---|---|---|---|---|
| TTFT p50 (s) (`llm.ttft_p50`) | 0.2119 | 0.3105 | PASS | baseline p50 * 1.15 |
| total p50 (s) (`llm.total_p50`) | 0.3971 | 0.6325 | PASS | baseline p50 * 1.15 |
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
| latency p50 (s) (`render.latency_p50`) | 2.2294 | 2.4125 | PASS | baseline p50 * 1.10 |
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
| WAV frames 1665 (`e2e.frames`) | 1665 | 1665 | PASS | polls_max=1603, feeder=1665; feed_status=200 |
| feed accepted (`e2e.feed`) | 200 | 200 | PASS |  |
| WAV feeder completed (`e2e.feeder_complete`) | 1665 | 1665 | PASS | feeder_t=1796744036.959 |
| no server ERROR (`e2e.errors`) | 0 | 0 | PASS |  |
| no runner stop before WAV completion (`e2e.runner_stop`) | 0 | 0 | PASS | feeder_t=1796744036.959, early_stops=[]; pass if feeder completed first or no early stop |
| transcript count >= 13 (`e2e.transcript`) | 15 | 13 | PASS |  |
| host actions opening/answer/advance/closing (`e2e.actions`) | 4/4 | 4/4 | PASS | missing=[]; kinds=['opening', 'answer', 'prompt', 'advance', 'time_check', 'answer', 'advance', 'answer', 'closing'] |
| ASR CER (`e2e.asr_cer`) | 0.0000 | 0.0468 | PASS | baseline CER + 0.01 |
| final_to_audio p50 (s) (`e2e.final_to_audio_p50`) | 2.2440 | 3.2000 | PASS | target override |
| live miss final_to_audio (s) (`e2e.live_final_to_audio`) | 2.2440 | 3.2000 | PASS | live per_line max; target override, not cache p50 |
| opening feed->first audio (s) (`e2e.opening_audio`) | 0.2810 | 0.5000 | PASS | target override |

## Known test gaps

- `tests.test_host_resilience`: 1 error: the test stub fail_after_open(*args) predates the `capture` kwarg now passed by HostRunner._start_input.
- `tests.test_rtc_lifecycle`: 6 errors in the 150 venv: aioice/aiortc teardown raises AttributeError 'NoneType' object has no attribute 'call_exception_handler'. Note: the task text said test_rtf_lifecycle; the real module is test_rtc_lifecycle.
- `tests.test_tts_edge_loop`: Import failure: optional edge_tts dependency is not installed.
- `tests.test_audio_capture`: Requires a soundcard microphone/speaker; the 150 server is headless.

## Evidence

- Gate JSON: `/root/kunyu-app/tests/baseline/gates/20261208_072856.json`
- Human report: `/root/kunyu-app/tests/baseline/gates/20261208_072856.GATE.md`
- Media artifacts: `/root/kunyu-app/meeting_host/gates/20261208_072856`
- Baseline E2E artifact: `meeting_host/baseline/20261204_full_clean/e2e`
