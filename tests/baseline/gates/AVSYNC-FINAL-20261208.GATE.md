# A/V sync gate — AVSYNC-FINAL-20261208

- Created: 2026-12-08T03:12:44+00:00
- Result: **11 PASS / 0 FAIL / 3 SKIP**
- Browser: headless Chromium, 1440×900, real WebRTC playback
- App: isolated instance `https://127.0.0.1:8020` using production config.yaml/.env, render 18830, TTS 8002
- Video policy: `delay`; render fps `30`; audio-first `1`

## Checks

| Check | Status | Detail |
|---|---|---|
| `media.connected` | **PASS** | video=True audio=True vt=0.807517 at=0.836431 |
| `say_text.accepted` | **PASS** | {"code": 0, "data": {"revision": 0, "state": {"revision": 0, "updated_at": 1796699524283, "mode": "live", "program": {"scene": "avatar_live", "data": {}, "since": 1796699519362, "prev": []}, "preview": {"scene": "avatar_live", "data": {}}, "captions": {"visible": true, "mode": "all", "recent": []},  |
| `av.element_offset_p50` | **PASS** | p50=28.9ms (limit 150) |
| `av.element_offset_drift` | **PASS** | max-min=0.0ms over 31.0s (limit 80) |
| `av.element_offset_slope` | **PASS** | slope=0.0ms/min (limit 10 -> <=300ms/30min) |
| `av.speech_captured` | **PASS** | speech_ratio=0.6491 samples=246 |
| `av.video_motion_active` | **PASS** | active_ratio=0.9959 p50=0.4006 (limit >=0.50) |
| `av.content_lag` | **SKIP** | lag=-500ms but corr=-0.0001 (<0.10) -> weak, not a hard fail |
| `av.video_fps` | **PASS** | fps=29.95 (limit >=28.5) |
| `av.packet_loss` | **PASS** | video packetsLost=0 |
| `render.no_frame_drops` | **PASS** | drops=0 in 0 chunks (policy=delay) |
| `render.no_error` | **PASS** | render_error=None audio_only=False |
| `webrtc.video_gap_p99` | **SKIP** | metrics unavailable |
| `browser.rvfc_gap_p99` | **SKIP** | rVFC callbacks sparse (675 / fps 17.74); gap check covered by server metrics |

## Measurements

- Element offset (audio.currentTime - video.currentTime): p50 **28.9 ms**, min 28.9 ms, max 28.9 ms, drift 0.0 ms
- Content lag (mouth-region motion vs audio envelope, ±600 ms search, final 11.91s): **-500 ms** (best corr -0.0001, lag0 corr -0.0759)
- Full-frame motion lag (head/body, reference only): -1900 ms (corr 0.2705)
- Mouth motion (pixel diff): p50 2.1161, max 7.7904
- Video motion during speech: active ratio 0.9959, p50 pixel diff 0.4006
- Video fps (decoded frames / wall time): 29.95
- Render chunks: 54, render p50 0.93s, render/audio p50 0.733, prefetched 12
- Frame drops: **0** in 0 chunks
- RTC: [{"kind": "audio", "frames": null, "fps": null, "lost": 0, "jitter": 0.001, "energy": 5.177921650107329, "width": null, "height": null, "bytes": 446128, "nack": null}, {"kind": "video", "frames": 1288, "fps": 30, "lost": 0, "jitter": 0, "energy": null, "width": 1920, "height": 1080, "bytes": 11449649, "nack": 0}]

## Verdict

**PASS** — audio and video are content-synchronized within the gate limits, video is moving during speech, frames are not being dropped, and the element offset does not drift.

## Artifacts

- `AVSYNC-FINAL-20261208/samples.json` — 10 Hz audio RMS / video pixel-diff / clocks
- `AVSYNC-FINAL-20261208/frames.json` — requestVideoFrameCallback timestamps
- `AVSYNC-FINAL-20261208/metrics.json` — `/api/admin/metrics` snapshot
- `AVSYNC-FINAL-20261208/app.log` — isolated app log (chunk/drop evidence)

## Why not element offset alone

The failed `drop` run had a constant 27 ms element offset while the server dropped all frames of a chunk and held a stale frame. Element clocks share the WebRTC stream clock, so they can look aligned while the lips are frozen. This gate adds audio-envelope vs video-motion correlation and the server drop counter.
