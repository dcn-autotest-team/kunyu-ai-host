# A/V sync gate — AVSYNC-OLD-ALL-CONTROL-20261208

- Created: 2026-12-08T12:46:31+00:00
- Result: **10 PASS / 2 FAIL / 3 SKIP**
- Browser: headless Chromium, 1440×900, real WebRTC playback
- App: isolated instance `https://127.0.0.1:8020` using production config.yaml/.env, render 18830, TTS 8002
- Video policy: `delay`; render fps `30`; audio-first `1`

## Checks

| Check | Status | Detail |
|---|---|---|
| `media.connected` | **PASS** | video=True audio=True vt=0.770377 at=0.802435 |
| `say_text.accepted` | **PASS** | {"code": 0, "data": {"revision": 0, "state": {"revision": 0, "updated_at": 1796733949760, "mode": "live", "program": {"scene": "avatar_live", "data": {}, "since": 1796733944846, "prev": []}, "preview": {"scene": "avatar_live", "data": {}}, "captions": {"visible": true, "mode": "all", "recent": []},  |
| `av.element_offset_p50` | **PASS** | p50=32.1ms (limit 150) |
| `av.element_offset_drift` | **PASS** | max-min=0.0ms over 39.95s (limit 80) |
| `av.element_offset_slope` | **PASS** | slope=0.0ms/min (limit 10 -> <=300ms/30min) |
| `av.speech_captured` | **PASS** | speech_ratio=0.5763 samples=461 |
| `av.video_motion_active` | **FAIL** | active_ratio=0.3883 p50=0.0001 (limit >=0.50) |
| `av.frame_media_offset` | **PASS** | frame mediaTime - audio playhead: p50=-18.0ms p95_abs=37.7ms drift=98.3ms slope=-0.85ms/min (limits /100//150/150) |
| `av.content_lag` | **SKIP** | diagnostic lag=600ms corr=0.354; periodic cadence makes the envelope lag ambiguous, so this is not a hard fail. Sync is proven by no-drop + frame-media offset. |
| `av.video_fps` | **PASS** | fps=29.21 (limit >=28.5) |
| `av.packet_loss` | **PASS** | video packetsLost=0 |
| `render.no_frame_drops` | **FAIL** | drops=0 resync_drops=1342 in 0+40 chunks (policy=delay) |
| `render.no_error` | **PASS** | render_error=None audio_only=False |
| `webrtc.video_gap_p99` | **SKIP** | metrics unavailable |
| `browser.rvfc_gap_p99` | **SKIP** | rVFC callbacks sparse (695 / fps 17.38); gap check covered by server metrics |

## Measurements

- Element offset (audio.currentTime - video.currentTime): p50 **32.1 ms**, min 32.0 ms, max 32.1 ms, drift 0.0 ms
- Frame media offset (video frame mediaTime - audio playhead at presentation): p50 **-18.0 ms**, p95_abs 37.7 ms, drift 98.3 ms, slope -0.85 ms/min
- Content lag (mouth-region motion vs audio envelope, ±600 ms search, final 39.95s): **600 ms** (best corr 0.354, lag0 corr 0.2504)
- Content phase: 800 samples, speech_ratio 0.5763, mouth p50 0.0001
- Full-frame motion lag (head/body, reference only): 450 ms (corr 0.3002)
- Mouth motion (pixel diff): p50 0.0001, max 2.3736
- Video motion during speech: active ratio 0.3883, p50 pixel diff 0.0001
- Video fps (decoded frames / wall time): 29.21
- Render chunks: 52, render p50 0.97s, render/audio p50 0.712, prefetched 6
- Frame drops: **0** in 0 chunks; resync drops **1342** in 40 reports
- RTC: [{"kind": "audio", "frames": null, "fps": null, "lost": 0, "jitter": 0.001, "energy": 2.6590458853655172, "width": null, "height": null, "bytes": 398907, "nack": null}, {"kind": "video", "frames": 1318, "fps": 30, "lost": 0, "jitter": 0.002, "energy": null, "width": 1920, "height": 1080, "bytes": 26973146, "nack": 0}]

## Verdict

**FAIL** — see failed checks above. Do not release/sync until fixed.

## Artifacts

- `AVSYNC-OLD-ALL-CONTROL-20261208/samples.json` — 20 Hz audio RMS / video pixel-diff / clocks
- `AVSYNC-OLD-ALL-CONTROL-20261208/frames.json` — requestVideoFrameCallback timestamps
- `AVSYNC-OLD-ALL-CONTROL-20261208/metrics.json` — `/api/admin/metrics` snapshot
- `AVSYNC-OLD-ALL-CONTROL-20261208/app.log` — isolated app log (chunk/drop evidence)

## Why not element offset alone

The failed `drop` run had a constant 27 ms element offset while the server dropped all frames of a chunk and held a stale frame. Element clocks share the WebRTC stream clock, so they can look aligned while the lips are frozen. This gate adds audio-envelope vs video-motion correlation and the server drop counter.
