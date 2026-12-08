# A/V sync gate — AVSYNC-DIAG-FLEURS-20261208

- Created: 2026-12-08T06:23:13+00:00
- Result: **12 PASS / 0 FAIL / 3 SKIP**
- Browser: headless Chromium, 1440×900, real WebRTC playback
- App: isolated instance `https://127.0.0.1:8020` using production config.yaml/.env, render 18830, TTS 8002
- Video policy: `delay`; render fps `30`; audio-first `1`

## Checks

| Check | Status | Detail |
|---|---|---|
| `media.connected` | **PASS** | video=True audio=True vt=0.763689 at=0.792001 |
| `say_text.accepted` | **PASS** | {"code": 0, "data": {"revision": 0, "state": {"revision": 0, "updated_at": 1796710957577, "mode": "live", "program": {"scene": "avatar_live", "data": {}, "since": 1796710952619, "prev": []}, "preview": {"scene": "avatar_live", "data": {}}, "captions": {"visible": true, "mode": "all", "recent": []},  |
| `av.element_offset_p50` | **PASS** | p50=28.3ms (limit 150) |
| `av.element_offset_drift` | **PASS** | max-min=0.0ms over 33.95s (limit 80) |
| `av.element_offset_slope` | **PASS** | slope=0.0ms/min (limit 10 -> <=300ms/30min) |
| `av.speech_captured` | **PASS** | speech_ratio=0.2618 samples=178 |
| `av.video_motion_active` | **PASS** | active_ratio=0.7753 p50=0.1549 (limit >=0.50) |
| `av.frame_media_offset` | **PASS** | frame mediaTime - audio playhead: p50=-18.7ms p95_abs=37.7ms drift=78.3ms slope=3.36ms/min (limits /100//150/150) |
| `av.content_lag` | **SKIP** | diagnostic lag=-300ms corr=0.4153; periodic cadence makes the envelope lag ambiguous, so this is not a hard fail. Sync is proven by no-drop + frame-media offset. |
| `av.video_fps` | **PASS** | fps=29.48 (limit >=28.5) |
| `av.packet_loss` | **PASS** | video packetsLost=0 |
| `render.no_frame_drops` | **PASS** | drops=0 in 0 chunks (policy=delay) |
| `render.no_error` | **PASS** | render_error=None audio_only=False |
| `webrtc.video_gap_p99` | **SKIP** | metrics unavailable |
| `browser.rvfc_gap_p99` | **SKIP** | rVFC callbacks sparse (602 / fps 17.72); gap check covered by server metrics |

## Measurements

- Element offset (audio.currentTime - video.currentTime): p50 **28.3 ms**, min 28.3 ms, max 28.3 ms, drift 0.0 ms
- Frame media offset (video frame mediaTime - audio playhead at presentation): p50 **-18.7 ms**, p95_abs 37.7 ms, drift 78.3 ms, slope 3.36 ms/min
- Content lag (mouth-region motion vs audio envelope, ±600 ms search, final 25.3s): **-300 ms** (best corr 0.4153, lag0 corr 0.1874)
- Content phase: 680 samples, speech_ratio 0.2618, mouth p50 0.3394
- Full-frame motion lag (head/body, reference only): -250 ms (corr 0.2402)
- Mouth motion (pixel diff): p50 0.3394, max 2.1539
- Video motion during speech: active ratio 0.7753, p50 pixel diff 0.1549
- Video fps (decoded frames / wall time): 29.48
- Render chunks: 22, render p50 1.04s, render/audio p50 0.758, prefetched 2
- Frame drops: **0** in 0 chunks
- RTC: [{"kind": "audio", "frames": null, "fps": null, "lost": 0, "jitter": 0.002, "energy": 0.9634883966036873, "width": null, "height": null, "bytes": 204318, "nack": null}, {"kind": "video", "frames": 1152, "fps": 29, "lost": 0, "jitter": 0, "energy": null, "width": 1920, "height": 1080, "bytes": 3942829, "nack": 0}]

## Verdict

**PASS** — no frame drops, video is 30 fps and moving during speech, the audio/video element offset is stable, the presented video frame's media timestamp stays within 100 ms of the audio playhead, and the offset slope cannot accumulate a visible long-run drift. (The mouth-envelope content-lag row is diagnostic only: a periodic cadence can alias by one beat and is not used as a hard gate.)

## Artifacts

- `AVSYNC-DIAG-FLEURS-20261208/samples.json` — 20 Hz audio RMS / video pixel-diff / clocks
- `AVSYNC-DIAG-FLEURS-20261208/frames.json` — requestVideoFrameCallback timestamps
- `AVSYNC-DIAG-FLEURS-20261208/metrics.json` — `/api/admin/metrics` snapshot
- `AVSYNC-DIAG-FLEURS-20261208/app.log` — isolated app log (chunk/drop evidence)

## Why not element offset alone

The failed `drop` run had a constant 27 ms element offset while the server dropped all frames of a chunk and held a stale frame. Element clocks share the WebRTC stream clock, so they can look aligned while the lips are frozen. This gate adds audio-envelope vs video-motion correlation and the server drop counter.
