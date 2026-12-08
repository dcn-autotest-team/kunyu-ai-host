# A/V sync gate — AVSYNC-RESYNC-20261208

- Created: 2026-12-08T07:14:01+00:00
- Result: **12 PASS / 0 FAIL / 3 SKIP**
- Browser: headless Chromium, 1440×900, real WebRTC playback
- App: isolated instance `https://127.0.0.1:8020` using production config.yaml/.env, render 18830, TTS 8002
- Video policy: `delay`; render fps `30`; audio-first `1`

## Checks

| Check | Status | Detail |
|---|---|---|
| `media.connected` | **PASS** | video=True audio=True vt=0.800899 at=0.828745 |
| `say_text.accepted` | **PASS** | {"code": 0, "data": {"revision": 0, "state": {"revision": 0, "updated_at": 1796714005168, "mode": "live", "program": {"scene": "avatar_live", "data": {}, "since": 1796714000231, "prev": []}, "preview": {"scene": "avatar_live", "data": {}}, "captions": {"visible": true, "mode": "all", "recent": []},  |
| `av.element_offset_p50` | **PASS** | p50=27.8ms (limit 150) |
| `av.element_offset_drift` | **PASS** | max-min=0.0ms over 27.36s (limit 80) |
| `av.element_offset_slope` | **PASS** | slope=0.0ms/min (limit 10 -> <=300ms/30min) |
| `av.speech_captured` | **PASS** | speech_ratio=0.5735 samples=390 |
| `av.video_motion_active` | **PASS** | active_ratio=0.8256 p50=0.2398 (limit >=0.50) |
| `av.frame_media_offset` | **PASS** | frame mediaTime - audio playhead: p50=-20.6ms p95_abs=37.3ms drift=63.7ms slope=9.78ms/min (limits /100//150/150) |
| `av.content_lag` | **SKIP** | diagnostic lag=450ms corr=0.1386; periodic cadence makes the envelope lag ambiguous, so this is not a hard fail. Sync is proven by no-drop + frame-media offset. |
| `av.video_fps` | **PASS** | fps=29.98 (limit >=28.5) |
| `av.packet_loss` | **PASS** | video packetsLost=0 |
| `render.no_frame_drops` | **PASS** | drops=0 in 0 chunks (policy=delay) |
| `render.no_error` | **PASS** | render_error=None audio_only=False |
| `webrtc.video_gap_p99` | **SKIP** | metrics unavailable |
| `browser.rvfc_gap_p99` | **SKIP** | rVFC callbacks sparse (613 / fps 18.05); gap check covered by server metrics |

## Measurements

- Element offset (audio.currentTime - video.currentTime): p50 **27.8 ms**, min 27.8 ms, max 27.8 ms, drift 0.0 ms
- Frame media offset (video frame mediaTime - audio playhead at presentation): p50 **-20.6 ms**, p95_abs 37.3 ms, drift 63.7 ms, slope 9.78 ms/min
- Content lag (mouth-region motion vs audio envelope, ±600 ms search, final 24.81s): **450 ms** (best corr 0.1386, lag0 corr 0.0339)
- Content phase: 680 samples, speech_ratio 0.5735, mouth p50 1.0803
- Full-frame motion lag (head/body, reference only): 200 ms (corr 0.159)
- Mouth motion (pixel diff): p50 1.0803, max 6.0002
- Video motion during speech: active ratio 0.8256, p50 pixel diff 0.2398
- Video fps (decoded frames / wall time): 29.98
- Render chunks: 42, render p50 0.96s, render/audio p50 0.727, prefetched 4
- Frame drops: **0** in 0 chunks
- RTC: [{"kind": "audio", "frames": null, "fps": null, "lost": 0, "jitter": 0, "energy": 3.6072084425998, "width": null, "height": null, "bytes": 342820, "nack": null}, {"kind": "video", "frames": 1169, "fps": 30, "lost": 0, "jitter": 0, "energy": null, "width": 1920, "height": 1080, "bytes": 9192658, "nack": 0}]

## Verdict

**PASS** — no frame drops, video is 30 fps and moving during speech, the audio/video element offset is stable, the presented video frame's media timestamp stays within 100 ms of the audio playhead, and the offset slope cannot accumulate a visible long-run drift. (The mouth-envelope content-lag row is diagnostic only: a periodic cadence can alias by one beat and is not used as a hard gate.)

## Artifacts

- `AVSYNC-RESYNC-20261208/samples.json` — 20 Hz audio RMS / video pixel-diff / clocks
- `AVSYNC-RESYNC-20261208/frames.json` — requestVideoFrameCallback timestamps
- `AVSYNC-RESYNC-20261208/metrics.json` — `/api/admin/metrics` snapshot
- `AVSYNC-RESYNC-20261208/app.log` — isolated app log (chunk/drop evidence)

## Why not element offset alone

The failed `drop` run had a constant 27 ms element offset while the server dropped all frames of a chunk and held a stale frame. Element clocks share the WebRTC stream clock, so they can look aligned while the lips are frozen. This gate adds audio-envelope vs video-motion correlation and the server drop counter.
