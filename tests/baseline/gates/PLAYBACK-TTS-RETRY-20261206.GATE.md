# Optimization Gate — PLAYBACK-TTS-RETRY-20261206

- Status: **PASS**
- Generated: 2026-12-06T23:04:39.056422+00:00
- Baseline: `/root/kunyu-app/tests/baseline/20261206_m01` (version `v0.2.0`)
- Components: tts
- Reps: {'tts': 3}
- Targets: none
- TTS profile: `prod_qwen`
- Media: `/root/kunyu-app/meeting_host/gates/PLAYBACK-TTS-RETRY-20261206`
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

## Checks

### TTS

| Check | Measured | Threshold | Status | Notes |
|---|---|---|---|---|
| first_audio p50 (s) (`tts.first_audio_p50`) | 1.1033 | 1.2505 | PASS | baseline p50 * 1.10 |
| prebuffer_ready p50 (s) (`tts.prebuffer_p50`) | 1.9845 | 2.2212 | PASS | baseline p50 * 1.10 |
| supply_ratio p50 (audio s / wall s) (`tts.supply_ratio_p50`) | 1.1570 | 0.8000 | PASS | min(0.80, baseline p50 * 0.95) |
| max_chunk_gap p90 (s) (`tts.max_chunk_gap_p90`) | 1.6752 | 2.0734 | PASS | baseline p90 * 1.20 |
| round-trip ASR CER (semantic) (`tts.roundtrip_cer`) | 0.0000 | 0.0130 | PASS | n=2; baseline source: optimization/quality/results/tts_bench_prod.json; baseline + 0.01 |
| audio duration within ±15.0% (soft WARN) (`tts.duration`) | 0.1159 | 0.1500 | WARN | thresholds.json duration_delta_pct_max=0.15 (15.0%, PROPOSED); green <=5.0%, WARN <=15.0%, FAIL >15.0%; same-text c1 CV evidence: s02 15.5%, s01 14.1%, s05 13.4%; opening: 9.760s vs 9.760s (+0.0%); answer: 5.680s vs 5.760s (+1.4%); advance: 4.880s vs 5.520s (+11.6%); time_check: 3.040s vs 2.880s (+5.6%); closing: 5.600s vs 5.760s (+2.8%) |

## Known test gaps

- `tests.test_host_resilience`: 1 error: the test stub fail_after_open(*args) predates the `capture` kwarg now passed by HostRunner._start_input.
- `tests.test_rtc_lifecycle`: 6 errors in the 150 venv: aioice/aiortc teardown raises AttributeError 'NoneType' object has no attribute 'call_exception_handler'. Note: the task text said test_rtf_lifecycle; the real module is test_rtc_lifecycle.
- `tests.test_tts_edge_loop`: Import failure: optional edge_tts dependency is not installed.
- `tests.test_audio_capture`: Requires a soundcard microphone/speaker; the 150 server is headless.

## Evidence

- Gate JSON: `/root/kunyu-app/tests/baseline/gates/PLAYBACK-TTS-RETRY-20261206.json`
- Human report: `/root/kunyu-app/tests/baseline/gates/PLAYBACK-TTS-RETRY-20261206.GATE.md`
- Media artifacts: `/root/kunyu-app/meeting_host/gates/PLAYBACK-TTS-RETRY-20261206`
- Baseline E2E artifact: `meeting_host/baseline/20261204_full_clean/e2e`
