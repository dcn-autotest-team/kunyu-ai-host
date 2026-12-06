# Optimization Gate — 20261206_090522

- Status: **PASS**
- Generated: 2026-12-06T09:08:35.574854+00:00
- Baseline: `/root/kunyu-playback-V8uZLP/src/tests/baseline/20261205_qwen4_f03` (version `v0.1.0`)
- Components: e2e
- Reps: {'e2e': 1}
- Targets: {'final_audio': 0.5, 'opening_audio': 0.5}
- TTS profile: `prod_qwen`
- Media: `/root/kunyu-playback-V8uZLP/src/meeting_host/gates/20261206_090522`
- Quality thresholds: `optimization/quality/thresholds.json` — PROPOSED — draft acceptance thresholds, NOT yet approved by the product owner. Derived on 2026-12-04 from existing artifacts (paired v_*/w_* MuseTalk-vs-Wav2Lip clips, production TTS bench, ASR 18800 baseline) and will be recalibrated once paired production-avatar candidates exist.

## External evidence

- quality_thresholds: `optimization/quality/thresholds.json`

## Warnings

- quality thresholds are PROPOSED (not product-approved); gate uses them as proposed acceptance limits
- voice_change thresholds are PROPOSED; the matcha_zh_baker old-voice similarity waiver is a product decision recorded in optimization/voice_ab/voice_ab_signoff.json
- config prebuffer_sec=1.6 differs from baseline 2.5; threshold still uses baseline p50

## Summary

| Component | Status | Checks |
|---|---|---|
| e2e | PASS | 10 PASS / 0 WARN / 0 FAIL / 0 SKIP |

## Checks

### E2E

| Check | Measured | Threshold | Status | Notes |
|---|---|---|---|---|
| WAV frames 1665 (`e2e.frames`) | 1665 | 1665 | PASS | polls_max=1616, feeder=1665; feed_status=200 |
| feed accepted (`e2e.feed`) | 200 | 200 | PASS |  |
| WAV feeder completed (`e2e.feeder_complete`) | 1665 | 1665 | PASS | feeder_t=1796548110.286 |
| no server ERROR (`e2e.errors`) | 0 | 0 | PASS |  |
| no runner stop before WAV completion (`e2e.runner_stop`) | 0 | 0 | PASS | feeder_t=1796548110.286, early_stops=[]; pass if feeder completed first or no early stop |
| transcript count >= 13 (`e2e.transcript`) | 15 | 13 | PASS |  |
| host actions opening/answer/advance/closing (`e2e.actions`) | 4/4 | 4/4 | PASS | missing=[]; kinds=['opening', 'answer', 'prompt', 'advance', 'time_check', 'answer', 'advance', 'answer', 'interrupt', 'closing'] |
| ASR CER (`e2e.asr_cer`) | 0.0368 | 0.0468 | PASS | baseline CER + 0.01 |
| final_to_audio p50 (s) (`e2e.final_to_audio_p50`) | 0.3000 | 0.5000 | PASS | target override |
| opening feed->first audio (s) (`e2e.opening_audio`) | 0.2360 | 0.5000 | PASS | target override |

## Known test gaps

- `tests.test_host_resilience`: 1 error: the test stub fail_after_open(*args) predates the `capture` kwarg now passed by HostRunner._start_input.
- `tests.test_rtc_lifecycle`: 6 errors in the 150 venv: aioice/aiortc teardown raises AttributeError 'NoneType' object has no attribute 'call_exception_handler'. Note: the task text said test_rtf_lifecycle; the real module is test_rtc_lifecycle.
- `tests.test_tts_edge_loop`: Import failure: optional edge_tts dependency is not installed.
- `tests.test_audio_capture`: Requires a soundcard microphone/speaker; the 150 server is headless.

## Evidence

- Gate JSON: `/root/kunyu-playback-V8uZLP/evidence/v2-gate-e2e-a2/20261206_090522.json`
- Human report: `/root/kunyu-playback-V8uZLP/evidence/v2-gate-e2e-a2/20261206_090522.GATE.md`
- Media artifacts: `/root/kunyu-playback-V8uZLP/src/meeting_host/gates/20261206_090522`
- Baseline E2E artifact: `meeting_host/baseline/20261204_full_clean/e2e`
