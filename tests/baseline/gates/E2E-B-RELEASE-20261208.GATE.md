# Optimization Gate — E2E-B-RELEASE-20261208

- Status: **FAIL**
- Generated: 2026-12-08T03:32:09.353460+00:00
- Baseline: `/root/kunyu-app/tests/baseline/20261206_m01` (version `v0.2.0`)
- Components: e2e
- Reps: {'e2e': 1}
- Targets: {'final_audio': 3.2, 'opening_audio': 0.5}
- TTS profile: `prod_qwen`
- Media: `/root/kunyu-app/meeting_host/gates/E2E-B-RELEASE-20261208`
- Quality thresholds: `optimization/quality/thresholds.json` — PROPOSED — draft acceptance thresholds, NOT yet approved by the product owner. Derived on 2026-12-04 from existing artifacts (paired v_*/w_* MuseTalk-vs-Wav2Lip clips, production TTS bench, ASR 18800 baseline) and will be recalibrated once paired production-avatar candidates exist.

## External evidence

- quality_thresholds: `optimization/quality/thresholds.json`

## Warnings

- quality thresholds are PROPOSED (not product-approved); gate uses them as proposed acceptance limits
- voice_change thresholds are PROPOSED; the matcha_zh_baker old-voice similarity waiver is a product decision recorded in optimization/voice_ab/voice_ab_signoff.json

## Summary

| Component | Status | Checks |
|---|---|---|
| e2e | FAIL | 0 PASS / 0 WARN / 1 FAIL / 0 SKIP |

## Checks

### E2E

| Check | Measured | Threshold | Status | Notes |
|---|---|---|---|---|
| benchmark completed (`e2e.run`) | - | - | FAIL | e2e tool failed rc=2; see /root/kunyu-app/meeting_host/gates/E2E-B-RELEASE-20261208/e2e/run.log |

## Known test gaps

- `tests.test_host_resilience`: 1 error: the test stub fail_after_open(*args) predates the `capture` kwarg now passed by HostRunner._start_input.
- `tests.test_rtc_lifecycle`: 6 errors in the 150 venv: aioice/aiortc teardown raises AttributeError 'NoneType' object has no attribute 'call_exception_handler'. Note: the task text said test_rtf_lifecycle; the real module is test_rtc_lifecycle.
- `tests.test_tts_edge_loop`: Import failure: optional edge_tts dependency is not installed.
- `tests.test_audio_capture`: Requires a soundcard microphone/speaker; the 150 server is headless.

## Failures

- `e2e.run`: measured None vs == None (e2e tool failed rc=2; see /root/kunyu-app/meeting_host/gates/E2E-B-RELEASE-20261208/e2e/run.log)

## Evidence

- Gate JSON: `/root/kunyu-app/tests/baseline/gates/E2E-B-RELEASE-20261208.json`
- Human report: `/root/kunyu-app/tests/baseline/gates/E2E-B-RELEASE-20261208.GATE.md`
- Media artifacts: `/root/kunyu-app/meeting_host/gates/E2E-B-RELEASE-20261208`
- Baseline E2E artifact: `meeting_host/baseline/20261204_full_clean/e2e`
