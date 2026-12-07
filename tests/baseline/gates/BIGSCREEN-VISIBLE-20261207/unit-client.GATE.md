# Optimization Gate — 20261207_130337

- Status: **PASS**
- Generated: 2026-12-07T13:03:46.668327+00:00
- Baseline: `/root/kunyu-app/tests/baseline/20261206_m01` (version `v0.2.0`)
- Components: none
- Reps: {}
- Targets: none
- TTS profile: `prod_qwen`
- Media: `/root/kunyu-app/meeting_host/gates/20261207_130337`
- Quality thresholds: `optimization/quality/thresholds.json` — PROPOSED — draft acceptance thresholds, NOT yet approved by the product owner. Derived on 2026-12-04 from existing artifacts (paired v_*/w_* MuseTalk-vs-Wav2Lip clips, production TTS bench, ASR 18800 baseline) and will be recalibrated once paired production-avatar candidates exist.

## External evidence

- quality_thresholds: `optimization/quality/thresholds.json`

## Warnings

- quality thresholds are PROPOSED (not product-approved); gate uses them as proposed acceptance limits
- voice_change thresholds are PROPOSED; the matcha_zh_baker old-voice similarity waiver is a product decision recorded in optimization/voice_ab/voice_ab_signoff.json

## Summary

| Component | Status | Checks |
|---|---|---|
| unit tests | PASS | 1 modules |

## Checks

## Unit tests

Command: `/root/kunyu-app/venv/bin/python -m unittest tests.test_index_client_experience`

| Module | Status | Ran | Skipped | Time (s) | Note |
|---|---|---|---|---|---|
| tests.test_index_client_experience | PASS | 6 | 0 | 9.43 |  |

## Known test gaps

- `tests.test_host_resilience`: 1 error: the test stub fail_after_open(*args) predates the `capture` kwarg now passed by HostRunner._start_input.
- `tests.test_rtc_lifecycle`: 6 errors in the 150 venv: aioice/aiortc teardown raises AttributeError 'NoneType' object has no attribute 'call_exception_handler'. Note: the task text said test_rtf_lifecycle; the real module is test_rtc_lifecycle.
- `tests.test_tts_edge_loop`: Import failure: optional edge_tts dependency is not installed.
- `tests.test_audio_capture`: Requires a soundcard microphone/speaker; the 150 server is headless.

## Evidence

- Gate JSON: `/root/kunyu-app/tests/baseline/gates/20261207_130337.json`
- Human report: `/root/kunyu-app/tests/baseline/gates/20261207_130337.GATE.md`
- Media artifacts: `/root/kunyu-app/meeting_host/gates/20261207_130337`
- Baseline E2E artifact: `meeting_host/baseline/20261204_full_clean/e2e`
