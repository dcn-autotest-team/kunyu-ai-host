# Optimization Gate — 20261206_093012

- Status: **PASS**
- Generated: 2026-12-06T09:30:24.865766+00:00
- Baseline: `/root/kunyu-playback-V8uZLP/src/tests/baseline/20261206_v2` (version `v0.1.0`)
- Components: render
- Reps: {'render': 3}
- Targets: none
- TTS profile: `prod_qwen`
- Media: `/root/kunyu-playback-V8uZLP/src/meeting_host/gates/20261206_093012`
- Quality thresholds: `optimization/quality/thresholds.json` — PROPOSED — draft acceptance thresholds, NOT yet approved by the product owner. Derived on 2026-12-04 from existing artifacts (paired v_*/w_* MuseTalk-vs-Wav2Lip clips, production TTS bench, ASR 18800 baseline) and will be recalibrated once paired production-avatar candidates exist.

## External evidence

- quality_thresholds: `optimization/quality/thresholds.json`

## Warnings

- quality thresholds are PROPOSED (not product-approved); gate uses them as proposed acceptance limits
- voice_change thresholds are PROPOSED; the matcha_zh_baker old-voice similarity waiver is a product decision recorded in optimization/voice_ab/voice_ab_signoff.json

## Summary

| Component | Status | Checks |
|---|---|---|
| render | PASS | 12 PASS / 0 WARN / 0 FAIL / 0 SKIP |

## Checks

### RENDER

| Check | Measured | Threshold | Status | Notes |
|---|---|---|---|---|
| latency p50 (s) (`render.latency_p50`) | 1.9066 | 2.0884 | PASS | baseline p50 * 1.10 |
| fps >= 24 (`render.fps`) | 25.0000 | 24 | PASS | fps per rep=[25.0, 25.0, 25.0] |
| fps within ±0.01 of 25.0 (`render.fps_tolerance`) | 0.0000 | 0.0100 | PASS | thresholds.json fps_tolerance (PROPOSED) |
| video duration within ±0.1s (`render.duration`) | 0.0000 | 0.1000 | PASS | thresholds.json duration_tolerance_s (PROPOSED); 4.0s vs 4.0s; 4.0s vs 4.0s; 4.0s vs 4.0s |
| frame count exact vs input audio/fps (`render.frame_count`) | 0 | 0 | PASS | thresholds.json frame_count_exact (PROPOSED); 100 frames @ 25.0 fps for 4.0s; 100 frames @ 25.0 fps for 4.0s; 100 frames @ 25.0 fps for 4.0s |
| paired video quality evidence (`quality.video_pairs`) | 3/3 | 3/3 | PASS | video_paired_biden.json, video_paired_lena.json, video_paired_obama.json; each file must pass its own required checks |
| paired full PSNR mean (dB) (`quality.video_psnr_full`) | 35.0606 | 28.0000 | PASS | thresholds.json psnr_full_db_min (PROPOSED); files=3; invalid/missing threshold fails closed |
| paired full SSIM mean (`quality.video_ssim_full`) | 0.9889 | 0.9500 | PASS | thresholds.json ssim_full_min (PROPOSED); files=3; invalid/missing threshold fails closed |
| paired face PSNR mean (dB) (`quality.video_psnr_face`) | 29.9873 | 28.0000 | PASS | thresholds.json psnr_face_db_min (PROPOSED); files=3; invalid/missing threshold fails closed |
| paired face SSIM mean (`quality.video_ssim_face`) | 0.9656 | 0.9200 | PASS | thresholds.json ssim_face_min (PROPOSED); files=3; invalid/missing threshold fails closed |
| paired mouth SSIM mean (`quality.video_ssim_mouth`) | 0.9811 | 0.8500 | PASS | thresholds.json ssim_mouth_min (PROPOSED); files=3; invalid/missing threshold fails closed |
| paired frame count exact (`quality.video_frame_count`) | yes | yes | PASS | thresholds.json frame_count_exact (PROPOSED); paired=[74, 74, 74] |

## Known test gaps

- `tests.test_host_resilience`: 1 error: the test stub fail_after_open(*args) predates the `capture` kwarg now passed by HostRunner._start_input.
- `tests.test_rtc_lifecycle`: 6 errors in the 150 venv: aioice/aiortc teardown raises AttributeError 'NoneType' object has no attribute 'call_exception_handler'. Note: the task text said test_rtf_lifecycle; the real module is test_rtc_lifecycle.
- `tests.test_tts_edge_loop`: Import failure: optional edge_tts dependency is not installed.
- `tests.test_audio_capture`: Requires a soundcard microphone/speaker; the 150 server is headless.

## Evidence

- Gate JSON: `/root/kunyu-playback-V8uZLP/evidence/v2-gate-render-accepted/20261206_093012.json`
- Human report: `/root/kunyu-playback-V8uZLP/evidence/v2-gate-render-accepted/20261206_093012.GATE.md`
- Media artifacts: `/root/kunyu-playback-V8uZLP/src/meeting_host/gates/20261206_093012`
- Baseline E2E artifact: `meeting_host/baseline/20261204_full_clean/e2e`
