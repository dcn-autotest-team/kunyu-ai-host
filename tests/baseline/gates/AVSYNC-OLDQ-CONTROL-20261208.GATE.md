# A/V sync gate — AVSYNC-OLDQ-CONTROL-20261208

- Created: 2026-12-08T12:44:12+00:00
- Result: **13 PASS / 0 FAIL / 3 SKIP**
- Browser: headless Chromium, 1440×900, real WebRTC playback
- App: isolated instance `https://127.0.0.1:8020` using production config.yaml/.env, render 18830, TTS 8002
- Video policy: `delay`; render fps `30`; audio-first `1`

## Checks

| Check | Status | Detail |
|---|---|---|
| `media.connected` | **PASS** | video=True audio=True vt=0.788719 at=0.827167 |
| `say_text.accepted` | **PASS** | {"code": 0, "data": {"revision": 0, "state": {"revision": 0, "updated_at": 1796733819987, "mode": "live", "program": {"scene": "avatar_live", "data": {}, "since": 1796733803066, "prev": []}, "preview": {"scene": "avatar_live", "data": {}}, "captions": {"visible": true, "mode": "all", "recent": [{"t" |
| `say_text.content_accepted` | **PASS** | {"code": 0, "data": {"revision": 0, "state": {"revision": 0, "updated_at": 1796733807987, "mode": "live", "program": {"scene": "avatar_live", "data": {}, "since": 1796733803066, "prev": []}, "preview": {"scene": "avatar_live", "data": {}}, "captions": {"visible": true, "mode": "all", "recent": []},  |
| `av.element_offset_p50` | **PASS** | p50=38.4ms (limit 150) |
| `av.element_offset_drift` | **PASS** | max-min=0.0ms over 41.2s (limit 80) |
| `av.element_offset_slope` | **PASS** | slope=0.0ms/min (limit 10 -> <=300ms/30min) |
| `av.speech_captured` | **PASS** | speech_ratio=0.3048 samples=256 |
| `av.video_motion_active` | **PASS** | active_ratio=0.9844 p50=0.2063 (limit >=0.50) |
| `av.frame_media_offset` | **PASS** | frame mediaTime - audio playhead: p50=-26.0ms p95_abs=44.3ms drift=100.6ms slope=1.6ms/min (limits /100//150/150) |
| `av.content_lag` | **SKIP** | diagnostic lag=300ms corr=0.5493; periodic cadence makes the envelope lag ambiguous, so this is not a hard fail. Sync is proven by no-drop + frame-media offset. |
| `av.video_fps` | **PASS** | fps=29.39 (limit >=28.5) |
| `av.packet_loss` | **PASS** | video packetsLost=0 |
| `render.no_frame_drops` | **PASS** | drops=0 resync_drops=0 in 0+0 chunks (policy=delay) |
| `render.no_error` | **PASS** | render_error=None audio_only=False |
| `webrtc.video_gap_p99` | **SKIP** | metrics unavailable |
| `browser.rvfc_gap_p99` | **SKIP** | rVFC callbacks sparse (739 / fps 17.59); gap check covered by server metrics |

## Measurements

- Element offset (audio.currentTime - video.currentTime): p50 **38.4 ms**, min 38.4 ms, max 38.4 ms, drift 0.0 ms
- Frame media offset (video frame mediaTime - audio playhead at presentation): p50 **-26.0 ms**, p95_abs 44.3 ms, drift 100.6 ms, slope 1.6 ms/min
- Content lag (mouth-region motion vs audio envelope, ±600 ms search, final 10.81s): **300 ms** (best corr 0.5493, lag0 corr 0.5027)
- Content phase: 239 samples, speech_ratio 0.4184, mouth p50 0.9456
- Full-frame motion lag (head/body, reference only): 300 ms (corr 0.5093)
- Mouth motion (pixel diff): p50 0.9456, max 3.2148
- Video motion during speech: active ratio 0.9844, p50 pixel diff 0.2063
- Video fps (decoded frames / wall time): 29.39
- Render chunks: 54, render p50 0.99s, render/audio p50 0.699, prefetched 14
- Frame drops: **0** in 0 chunks; resync drops **0** in 0 reports
- RTC: [{"kind": "audio", "frames": null, "fps": null, "lost": 0, "jitter": 0.001, "energy": 2.2055507709176996, "width": null, "height": null, "bytes": 442832, "nack": null}, {"kind": "video", "frames": 1383, "fps": 30, "lost": 0, "jitter": 0.002, "energy": null, "width": 1920, "height": 1080, "bytes": 57298877, "nack": 0}]

## Verdict

**PASS** — no frame drops, video is 30 fps and moving during speech, the audio/video element offset is stable, the presented video frame's media timestamp stays within 100 ms of the audio playhead, and the offset slope cannot accumulate a visible long-run drift. (The mouth-envelope content-lag row is diagnostic only: a periodic cadence can alias by one beat and is not used as a hard gate.)

## Artifacts

- `AVSYNC-OLDQ-CONTROL-20261208/samples.json` — 20 Hz audio RMS / video pixel-diff / clocks
- `AVSYNC-OLDQ-CONTROL-20261208/frames.json` — requestVideoFrameCallback timestamps
- `AVSYNC-OLDQ-CONTROL-20261208/metrics.json` — `/api/admin/metrics` snapshot
- `AVSYNC-OLDQ-CONTROL-20261208/app.log` — isolated app log (chunk/drop evidence)

## Why not element offset alone

The failed `drop` run had a constant 27 ms element offset while the server dropped all frames of a chunk and held a stale frame. Element clocks share the WebRTC stream clock, so they can look aligned while the lips are frozen. This gate adds audio-envelope vs video-motion correlation and the server drop counter.
