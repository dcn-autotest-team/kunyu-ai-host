# A/V sync gate — AVSYNC-FINAL2-20261208

- Created: 2026-12-08T03:15:20+00:00
- Result: **12 PASS / 1 FAIL / 2 SKIP**
- Browser: headless Chromium, 1440×900, real WebRTC playback
- App: isolated instance `https://127.0.0.1:8020` using production config.yaml/.env, render 18830, TTS 8002
- Video policy: `delay`; render fps `30`; audio-first `1`

## Checks

| Check | Status | Detail |
|---|---|---|
| `media.connected` | **PASS** | video=True audio=True vt=0.759645 at=0.790103 |
| `say_text.accepted` | **PASS** | {"code": 0, "data": {"revision": 0, "state": {"revision": 0, "updated_at": 1796699688849, "mode": "live", "program": {"scene": "avatar_live", "data": {}, "since": 1796699671847, "prev": []}, "preview": {"scene": "avatar_live", "data": {}}, "captions": {"visible": true, "mode": "all", "recent": [{"t" |
| `say_text.content_accepted` | **PASS** | {"code": 0, "data": {"revision": 0, "state": {"revision": 0, "updated_at": 1796699676849, "mode": "live", "program": {"scene": "avatar_live", "data": {}, "since": 1796699671847, "prev": []}, "preview": {"scene": "avatar_live", "data": {}}, "captions": {"visible": true, "mode": "all", "recent": []},  |
| `av.element_offset_p50` | **PASS** | p50=30.5ms (limit 150) |
| `av.element_offset_drift` | **PASS** | max-min=0.0ms over 40.81s (limit 80) |
| `av.element_offset_slope` | **PASS** | slope=0.0ms/min (limit 10 -> <=300ms/30min) |
| `av.speech_captured` | **PASS** | speech_ratio=0.6348 samples=266 |
| `av.video_motion_active` | **PASS** | active_ratio=0.9737 p50=0.4343 (limit >=0.50) |
| `av.content_lag` | **FAIL** | video content lag=-300ms (limit /150/), corr=0.1158 |
| `av.video_fps` | **PASS** | fps=29.87 (limit >=28.5) |
| `av.packet_loss` | **PASS** | video packetsLost=0 |
| `render.no_frame_drops` | **PASS** | drops=0 in 0 chunks (policy=delay) |
| `render.no_error` | **PASS** | render_error=None audio_only=False |
| `webrtc.video_gap_p99` | **SKIP** | metrics unavailable |
| `browser.rvfc_gap_p99` | **SKIP** | rVFC callbacks sparse (755 / fps 17.96); gap check covered by server metrics |

## Measurements

- Element offset (audio.currentTime - video.currentTime): p50 **30.5 ms**, min 30.4 ms, max 30.5 ms, drift 0.0 ms
- Content lag (mouth-region motion vs audio envelope, ±600 ms search, final 7.29s): **-300 ms** (best corr 0.1158, lag0 corr 0.0282)
- Content phase: 119 samples, speech_ratio 0.5042, mouth p50 1.9328
- Full-frame motion lag (head/body, reference only): -300 ms (corr 0.3455)
- Mouth motion (pixel diff): p50 None, max None
- Video motion during speech: active ratio 0.9737, p50 pixel diff 0.4343
- Video fps (decoded frames / wall time): 29.87
- Render chunks: 54, render p50 0.96s, render/audio p50 0.713, prefetched 8
- Frame drops: **0** in 0 chunks
- RTC: [{"kind": "audio", "frames": null, "fps": null, "lost": 0, "jitter": 0.001, "energy": 4.432707191943951, "width": null, "height": null, "bytes": 440281, "nack": null}, {"kind": "video", "frames": 1403, "fps": 30, "lost": 0, "jitter": 0.001, "energy": null, "width": 1920, "height": 1080, "bytes": 12500883, "nack": 0}]

## Verdict

**FAIL** — see failed checks above. Do not release/sync until fixed.

## Artifacts

- `AVSYNC-FINAL2-20261208/samples.json` — 10 Hz audio RMS / video pixel-diff / clocks
- `AVSYNC-FINAL2-20261208/frames.json` — requestVideoFrameCallback timestamps
- `AVSYNC-FINAL2-20261208/metrics.json` — `/api/admin/metrics` snapshot
- `AVSYNC-FINAL2-20261208/app.log` — isolated app log (chunk/drop evidence)

## Why not element offset alone

The failed `drop` run had a constant 27 ms element offset while the server dropped all frames of a chunk and held a stale frame. Element clocks share the WebRTC stream clock, so they can look aligned while the lips are frozen. This gate adds audio-envelope vs video-motion correlation and the server drop counter.
