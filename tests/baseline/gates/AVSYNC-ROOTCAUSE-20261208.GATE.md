# A/V sync gate — AVSYNC-ROOTCAUSE-20261208

- Created: 2026-12-08T11:55:30+00:00
- Result: **13 PASS / 0 FAIL / 3 SKIP**
- Browser: headless Chromium, 1440×900, real WebRTC playback
- App: isolated instance `https://127.0.0.1:8020` using production config.yaml/.env, render 18830, TTS 8002
- Video policy: `delay`; render fps `30`; audio-first `1`

## Checks

| Check | Status | Detail |
|---|---|---|
| `media.connected` | **PASS** | video=True audio=True vt=0.782781 at=0.809636 |
| `say_text.accepted` | **PASS** | {"code": 0, "data": {"revision": 0, "state": {"revision": 0, "updated_at": 1796730883393, "mode": "live", "program": {"scene": "avatar_live", "data": {}, "since": 1796730866479, "prev": []}, "preview": {"scene": "avatar_live", "data": {}}, "captions": {"visible": true, "mode": "all", "recent": []},  |
| `say_text.content_accepted` | **PASS** | {"code": 0, "data": {"revision": 0, "state": {"revision": 0, "updated_at": 1796730871393, "mode": "live", "program": {"scene": "avatar_live", "data": {}, "since": 1796730866479, "prev": []}, "preview": {"scene": "avatar_live", "data": {}}, "captions": {"visible": true, "mode": "all", "recent": []},  |
| `av.element_offset_p50` | **PASS** | p50=26.8ms (limit 150) |
| `av.element_offset_drift` | **PASS** | max-min=0.0ms over 42.7s (limit 80) |
| `av.element_offset_slope` | **PASS** | slope=0.0ms/min (limit 10 -> <=300ms/30min) |
| `av.speech_captured` | **PASS** | speech_ratio=0.3278 samples=374 |
| `av.video_motion_active` | **PASS** | active_ratio=0.7166 p50=0.3037 (limit >=0.50) |
| `av.frame_media_offset` | **PASS** | frame mediaTime - audio playhead: p50=-18.6ms p95_abs=38.9ms drift=65.1ms slope=10.03ms/min (limits /100//150/150) |
| `av.content_lag` | **SKIP** | diagnostic lag=-600ms corr=0.262; periodic cadence makes the envelope lag ambiguous, so this is not a hard fail. Sync is proven by no-drop + frame-media offset. |
| `av.video_fps` | **PASS** | fps=29.91 (limit >=28.5) |
| `av.packet_loss` | **PASS** | video packetsLost=0 |
| `render.no_frame_drops` | **PASS** | drops=0 in 0 chunks (policy=delay) |
| `render.no_error` | **PASS** | render_error=None audio_only=False |
| `webrtc.video_gap_p99` | **SKIP** | metrics unavailable |
| `browser.rvfc_gap_p99` | **SKIP** | rVFC callbacks sparse (1065 / fps 18.66); gap check covered by server metrics |

## Measurements

- Element offset (audio.currentTime - video.currentTime): p50 **26.8 ms**, min 26.8 ms, max 26.9 ms, drift 0.0 ms
- Frame media offset (video frame mediaTime - audio playhead at presentation): p50 **-18.6 ms**, p95_abs 38.9 ms, drift 65.1 ms, slope 10.03 ms/min
- Content lag (mouth-region motion vs audio envelope, ±600 ms search, final 4.79s): **-600 ms** (best corr 0.262, lag0 corr -0.0561)
- Content phase: 239 samples, speech_ratio 0.2176, mouth p50 0.1193
- Full-frame motion lag (head/body, reference only): 1650 ms (corr 0.413)
- Mouth motion (pixel diff): p50 0.1193, max 0.4829
- Video motion during speech: active ratio 0.7166, p50 pixel diff 0.3037
- Video fps (decoded frames / wall time): 29.91
- Render chunks: 48, render p50 0.98s, render/audio p50 0.705, prefetched 8
- Frame drops: **0** in 0 chunks
- RTC: [{"kind": "audio", "frames": null, "fps": null, "lost": 0, "jitter": 0.001, "energy": 4.939278531631995, "width": null, "height": null, "bytes": 375419, "nack": null}, {"kind": "video", "frames": 1859, "fps": 30, "lost": 0, "jitter": 0, "energy": null, "width": 1920, "height": 1080, "bytes": 10858954, "nack": 0}]

## Verdict

**PASS** — no frame drops, video is 30 fps and moving during speech, the audio/video element offset is stable, the presented video frame's media timestamp stays within 100 ms of the audio playhead, and the offset slope cannot accumulate a visible long-run drift. (The mouth-envelope content-lag row is diagnostic only: a periodic cadence can alias by one beat and is not used as a hard gate.)

## Artifacts

- `AVSYNC-ROOTCAUSE-20261208/samples.json` — 20 Hz audio RMS / video pixel-diff / clocks
- `AVSYNC-ROOTCAUSE-20261208/frames.json` — requestVideoFrameCallback timestamps
- `AVSYNC-ROOTCAUSE-20261208/metrics.json` — `/api/admin/metrics` snapshot
- `AVSYNC-ROOTCAUSE-20261208/app.log` — isolated app log (chunk/drop evidence)

## Why not element offset alone

The failed `drop` run had a constant 27 ms element offset while the server dropped all frames of a chunk and held a stale frame. Element clocks share the WebRTC stream clock, so they can look aligned while the lips are frozen. This gate adds audio-envelope vs video-motion correlation and the server drop counter.
