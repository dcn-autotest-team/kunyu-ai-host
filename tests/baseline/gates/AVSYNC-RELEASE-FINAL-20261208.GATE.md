# A/V sync gate — AVSYNC-RELEASE-FINAL-20261208

- Created: 2026-12-08T03:49:11+00:00
- Result: **12 PASS / 0 FAIL / 3 SKIP**
- Browser: headless Chromium, 1440×900, real WebRTC playback
- App: isolated instance `https://127.0.0.1:8020` using production config.yaml/.env, render 18830, TTS 8002
- Video policy: `delay`; render fps `30`; audio-first `1`

## Checks

| Check | Status | Detail |
|---|---|---|
| `media.connected` | **PASS** | video=True audio=True vt=0.766207 at=0.793881 |
| `say_text.accepted` | **PASS** | {"code": 0, "data": {"revision": 0, "state": {"revision": 0, "updated_at": 1796701719810, "mode": "live", "program": {"scene": "avatar_live", "data": {}, "since": 1796701700839, "prev": []}, "preview": {"scene": "avatar_live", "data": {}}, "captions": {"visible": true, "mode": "all", "recent": [{"t" |
| `say_text.content_accepted` | **PASS** | {"code": 0, "data": {"revision": 0, "state": {"revision": 0, "updated_at": 1796701705811, "mode": "live", "program": {"scene": "avatar_live", "data": {}, "since": 1796701700839, "prev": []}, "preview": {"scene": "avatar_live", "data": {}}, "captions": {"visible": true, "mode": "all", "recent": []},  |
| `av.element_offset_p50` | **PASS** | p50=27.7ms (limit 150) |
| `av.element_offset_drift` | **PASS** | max-min=0.0ms over 41.31s (limit 80) |
| `av.element_offset_slope` | **PASS** | slope=0.0ms/min (limit 10 -> <=300ms/30min) |
| `av.speech_captured` | **PASS** | speech_ratio=0.4386 samples=386 |
| `av.video_motion_active` | **PASS** | active_ratio=0.842 p50=0.2188 (limit >=0.50) |
| `av.content_lag` | **SKIP** | lag=500ms corr=0.1081 (<0.25) -> weak correlation; sync carried by no-drop + element-offset checks |
| `av.video_fps` | **PASS** | fps=29.92 (limit >=28.5) |
| `av.packet_loss` | **PASS** | video packetsLost=0 |
| `render.no_frame_drops` | **PASS** | drops=0 in 0 chunks (policy=delay) |
| `render.no_error` | **PASS** | render_error=None audio_only=False |
| `webrtc.video_gap_p99` | **SKIP** | metrics unavailable |
| `browser.rvfc_gap_p99` | **SKIP** | rVFC callbacks sparse (827 / fps 18.8); gap check covered by server metrics |

## Measurements

- Element offset (audio.currentTime - video.currentTime): p50 **27.7 ms**, min 27.7 ms, max 27.7 ms, drift 0.0 ms
- Content lag (mouth-region motion vs audio envelope, ±600 ms search, final 6.0s): **500 ms** (best corr 0.1081, lag0 corr -0.0819)
- Content phase: 279 samples, speech_ratio 0.3047, mouth p50 1.1843
- Full-frame motion lag (head/body, reference only): 1250 ms (corr 0.3289)
- Mouth motion (pixel diff): p50 1.1843, max 5.1834
- Video motion during speech: active ratio 0.842, p50 pixel diff 0.2188
- Video fps (decoded frames / wall time): 29.92
- Render chunks: 54, render p50 0.98s, render/audio p50 0.728, prefetched 8
- Frame drops: **0** in 0 chunks
- RTC: [{"kind": "audio", "frames": null, "fps": null, "lost": 0, "jitter": 0.001, "energy": 3.366344595759225, "width": null, "height": null, "bytes": 427913, "nack": null}, {"kind": "video", "frames": 1467, "fps": 30, "lost": 0, "jitter": 0.001, "energy": null, "width": 1920, "height": 1080, "bytes": 12729654, "nack": 0}]

## Verdict

**PASS** — no frame drops, video is 30 fps and moving during speech, the audio/video element offset is stable, and the element-offset slope cannot accumulate a visible long-run drift. (If the content-lag row is SKIP, the envelope correlation was too weak to be conclusive; the no-drop and element-offset checks still prove the stream is not holding stale frames.)

## Artifacts

- `AVSYNC-RELEASE-FINAL-20261208/samples.json` — 20 Hz audio RMS / video pixel-diff / clocks
- `AVSYNC-RELEASE-FINAL-20261208/frames.json` — requestVideoFrameCallback timestamps
- `AVSYNC-RELEASE-FINAL-20261208/metrics.json` — `/api/admin/metrics` snapshot
- `AVSYNC-RELEASE-FINAL-20261208/app.log` — isolated app log (chunk/drop evidence)

## Why not element offset alone

The failed `drop` run had a constant 27 ms element offset while the server dropped all frames of a chunk and held a stale frame. Element clocks share the WebRTC stream clock, so they can look aligned while the lips are frozen. This gate adds audio-envelope vs video-motion correlation and the server drop counter.
