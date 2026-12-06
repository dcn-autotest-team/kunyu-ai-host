# Optimization Gate — 20261206_134325

- Status: **FAIL**
- Generated: 2026-12-06T13:44:45.385078+00:00
- Baseline: `/root/kunyu-app/tests/baseline/20261205_qwen4_f03` (version `v0.1.1`)
- Components: tts
- Reps: {'tts': 3}
- Targets: none
- TTS profile: `prod_qwen`
- Media: `/root/kunyu-app/meeting_host/gates/20261206_134325`
- Quality thresholds: `optimization/quality/thresholds.json` — PROPOSED — draft acceptance thresholds, NOT yet approved by the product owner. Derived on 2026-12-04 from existing artifacts (paired v_*/w_* MuseTalk-vs-Wav2Lip clips, production TTS bench, ASR 18800 baseline) and will be recalibrated once paired production-avatar candidates exist.

## External evidence

- quality_thresholds: `optimization/quality/thresholds.json`
- tts_roundtrip_baseline: `optimization/quality/results/tts_bench_prod.json`

## Warnings

- quality thresholds are PROPOSED (not product-approved); gate uses them as proposed acceptance limits
- voice_change thresholds are PROPOSED; the matcha_zh_baker old-voice similarity waiver is a product decision recorded in optimization/voice_ab/voice_ab_signoff.json
- config prebuffer_sec=1.28 differs from baseline 2.5; threshold still uses baseline p50

## Summary

| Component | Status | Checks |
|---|---|---|
| tts | FAIL | 5 PASS / 0 WARN / 1 FAIL / 0 SKIP |

## Checks

### TTS

| Check | Measured | Threshold | Status | Notes |
|---|---|---|---|---|
| first_audio p50 (s) (`tts.first_audio_p50`) | 0.9547 | 1.0215 | PASS | baseline p50 * 1.10 |
| prebuffer_ready p50 (s) (`tts.prebuffer_p50`) | 1.4029 | 3.9350 | PASS | baseline p50 * 1.10 |
| supply_ratio p50 (audio s / wall s) (`tts.supply_ratio_p50`) | 1.1840 | 0.8000 | PASS | min(0.80, baseline p50 * 0.95) |
| max_chunk_gap p90 (s) (`tts.max_chunk_gap_p90`) | 1.6552 | 2.0258 | PASS | baseline p90 * 1.20 |
| round-trip ASR CER (semantic) (`tts.roundtrip_cer`) | 0.0000 | 0.0130 | PASS | n=2; baseline source: optimization/quality/results/tts_bench_prod.json; baseline + 0.01 |
| audio duration within ±15.0% (soft WARN) (`tts.duration`) | 0.1806 | 0.1500 | FAIL | thresholds.json duration_delta_pct_max=0.15 (15.0%, PROPOSED); green <=5.0%, WARN <=15.0%, FAIL >15.0%; same-text c1 CV evidence: s02 15.5%, s01 14.1%, s05 13.4%; opening: 9.840s vs 11.200s (+12.1%); answer: 5.280s vs 6.320s (+16.5%); advance: 4.720s vs 5.760s (+18.1%); time_check: 2.800s vs 3.040s (+7.9%); closing: 5.440s vs 6.240s (+12.8%) |

## Known test gaps

- `tests.test_host_resilience`: 1 error: the test stub fail_after_open(*args) predates the `capture` kwarg now passed by HostRunner._start_input.
- `tests.test_rtc_lifecycle`: 6 errors in the 150 venv: aioice/aiortc teardown raises AttributeError 'NoneType' object has no attribute 'call_exception_handler'. Note: the task text said test_rtf_lifecycle; the real module is test_rtc_lifecycle.
- `tests.test_tts_edge_loop`: Import failure: optional edge_tts dependency is not installed.
- `tests.test_audio_capture`: Requires a soundcard microphone/speaker; the 150 server is headless.

## Failures

- `tts.duration`: measured 0.18055555555555558 vs <= 0.15 (thresholds.json duration_delta_pct_max=0.15 (15.0%, PROPOSED); green <=5.0%, WARN <=15.0%, FAIL >15.0%; same-text c1 CV evidence: s02 15.5%, s01 14.1%, s05 13.4%; opening: 9.840s vs 11.200s (+12.1%); answer: 5.280s vs 6.320s (+16.5%); advance: 4.720s vs 5.760s (+18.1%); time_check: 2.800s vs 3.040s (+7.9%); closing: 5.440s vs 6.240s (+12.8%))

## Evidence

- Gate JSON: `/root/kunyu-app/tests/baseline/gates/PERF-20261206/isolated-tts-ic8/20261206_134325.json`
- Human report: `/root/kunyu-app/tests/baseline/gates/PERF-20261206/isolated-tts-ic8/20261206_134325.GATE.md`
- Media artifacts: `/root/kunyu-app/meeting_host/gates/20261206_134325`
- Baseline E2E artifact: `meeting_host/baseline/20261204_full_clean/e2e`
