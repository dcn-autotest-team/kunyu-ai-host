# Optimization Gate — PLAYBACK-FIX-E2E-A-20261207

- Status: **PASS**
- Generated: 2026-12-07T00:09:16.252174+00:00
- Baseline: `/tmp/kunyu-playback-fix-20261206/tests/baseline/20261206_m01` (version `v0.1.0`)
- Components: e2e
- Reps: {'e2e': 1}
- Targets: {'final_audio': 0.5, 'opening_audio': 0.5}
- TTS profile: `prod_qwen`
- Media: `/tmp/kunyu-playback-fix-20261206/meeting_host/gates/PLAYBACK-FIX-E2E-A-20261207`
- Quality thresholds: `optimization/quality/thresholds.json` — unknown

## Warnings

- quality thresholds missing/unreadable; gate used its fail-closed code defaults

## Summary

| Component | Status | Checks |
|---|---|---|
| e2e | PASS | 10 PASS / 0 WARN / 0 FAIL / 0 SKIP |

## Checks

### E2E

| Check | Measured | Threshold | Status | Notes |
|---|---|---|---|---|
| WAV frames 1665 (`e2e.frames`) | 1665 | 1665 | PASS | polls_max=1608, feeder=1665; feed_status=200 |
| feed accepted (`e2e.feed`) | 200 | 200 | PASS |  |
| WAV feeder completed (`e2e.feeder_complete`) | 1665 | 1665 | PASS | feeder_t=1796630951.837 |
| no server ERROR (`e2e.errors`) | 0 | 0 | PASS |  |
| no runner stop before WAV completion (`e2e.runner_stop`) | 0 | 0 | PASS | feeder_t=1796630951.837, early_stops=[]; pass if feeder completed first or no early stop |
| transcript count >= 13 (`e2e.transcript`) | 15 | 13 | PASS |  |
| host actions opening/answer/advance/closing (`e2e.actions`) | 4/4 | 4/4 | PASS | missing=[]; kinds=['opening', 'answer', 'prompt', 'advance', 'time_check', 'answer', 'advance', 'answer', 'closing'] |
| ASR CER (`e2e.asr_cer`) | 0.0000 | 0.0468 | PASS | baseline CER + 0.01 |
| final_to_audio p50 (s) (`e2e.final_to_audio_p50`) | 0.1480 | 0.5000 | PASS | target override |
| opening feed->first audio (s) (`e2e.opening_audio`) | 0.2490 | 0.5000 | PASS | target override |

## Known test gaps

- `tests.test_host_resilience`: 1 error: the test stub fail_after_open(*args) predates the `capture` kwarg now passed by HostRunner._start_input.
- `tests.test_rtc_lifecycle`: 6 errors in the 150 venv: aioice/aiortc teardown raises AttributeError 'NoneType' object has no attribute 'call_exception_handler'. Note: the task text said test_rtf_lifecycle; the real module is test_rtc_lifecycle.
- `tests.test_tts_edge_loop`: Import failure: optional edge_tts dependency is not installed.
- `tests.test_audio_capture`: Requires a soundcard microphone/speaker; the 150 server is headless.

## Evidence

- Gate JSON: `/tmp/kunyu-playback-fix-20261206/tests/baseline/gates/PLAYBACK-FIX-E2E-A-20261207.json`
- Human report: `/tmp/kunyu-playback-fix-20261206/tests/baseline/gates/PLAYBACK-FIX-E2E-A-20261207.GATE.md`
- Media artifacts: `/tmp/kunyu-playback-fix-20261206/meeting_host/gates/PLAYBACK-FIX-E2E-A-20261207`
- Baseline E2E artifact: `meeting_host/baseline/20261204_full_clean/e2e`
