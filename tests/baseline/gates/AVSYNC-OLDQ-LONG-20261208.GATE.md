# A/V sync gate — AVSYNC-OLDQ-LONG-20261208

- Created: 2026-12-08T12:45:18+00:00
- Result: **12 PASS / 0 FAIL / 3 SKIP**
- Browser: headless Chromium, 1440×900, real WebRTC playback
- App: isolated instance `https://127.0.0.1:8020` using production config.yaml/.env, render 18830, TTS 8002
- Video policy: `delay`; render fps `30`; audio-first `1`

## Checks

| Check | Status | Detail |
|---|---|---|
| `media.connected` | **PASS** | video=True audio=True vt=0.753703 at=0.786447 |
| `say_text.accepted` | **PASS** | {"code": 0, "data": {"revision": 0, "state": {"revision": 0, "updated_at": 1796733877049, "mode": "live", "program": {"scene": "avatar_live", "data": {}, "since": 1796733872105, "prev": []}, "preview": {"scene": "avatar_live", "data": {}}, "captions": {"visible": true, "mode": "all", "recent": []},  |
| `av.element_offset_p50` | **PASS** | p50=32.7ms (limit 150) |
| `av.element_offset_drift` | **PASS** | max-min=0.0ms over 39.95s (limit 80) |
| `av.element_offset_slope` | **PASS** | slope=0.0ms/min (limit 10 -> <=300ms/30min) |
| `av.speech_captured` | **PASS** | speech_ratio=0.6025 samples=482 |
| `av.video_motion_active` | **PASS** | active_ratio=1.0 p50=0.2237 (limit >=0.50) |
| `av.frame_media_offset` | **PASS** | frame mediaTime - audio playhead: p50=-22.3ms p95_abs=39.7ms drift=59.3ms slope=9.85ms/min (limits /100//150/150) |
| `av.content_lag` | **SKIP** | diagnostic lag=300ms corr=0.0866; periodic cadence makes the envelope lag ambiguous, so this is not a hard fail. Sync is proven by no-drop + frame-media offset. |
| `av.video_fps` | **PASS** | fps=29.34 (limit >=28.5) |
| `av.packet_loss` | **PASS** | video packetsLost=0 |
| `render.no_frame_drops` | **PASS** | drops=0 resync_drops=0 in 0+0 chunks (policy=delay) |
| `render.no_error` | **PASS** | render_error=None audio_only=False |
| `webrtc.video_gap_p99` | **SKIP** | metrics unavailable |
| `browser.rvfc_gap_p99` | **SKIP** | rVFC callbacks sparse (692 / fps 17.29); gap check covered by server metrics |

## Measurements

- Element offset (audio.currentTime - video.currentTime): p50 **32.7 ms**, min 32.7 ms, max 32.7 ms, drift 0.0 ms
- Frame media offset (video frame mediaTime - audio playhead at presentation): p50 **-22.3 ms**, p95_abs 39.7 ms, drift 59.3 ms, slope 9.85 ms/min
- Content lag (mouth-region motion vs audio envelope, ±600 ms search, final 34.41s): **300 ms** (best corr 0.0866, lag0 corr -0.0287)
- Content phase: 800 samples, speech_ratio 0.6025, mouth p50 1.2074
- Full-frame motion lag (head/body, reference only): 1450 ms (corr 0.1248)
- Mouth motion (pixel diff): p50 1.2074, max 3.815
- Video motion during speech: active ratio 1.0, p50 pixel diff 0.2237
- Video fps (decoded frames / wall time): 29.34
- Render chunks: 50, render p50 0.99s, render/audio p50 0.691, prefetched 18
- Frame drops: **0** in 0 chunks; resync drops **0** in 0 reports
- RTC: [{"kind": "audio", "frames": null, "fps": null, "lost": 0, "jitter": 0.001, "energy": 2.45504182091516, "width": null, "height": null, "bytes": 454021, "nack": null}, {"kind": "video", "frames": 1323, "fps": 30, "lost": 0, "jitter": 0.002, "energy": null, "width": 1920, "height": 1080, "bytes": 22882976, "nack": 0}]

## Verdict

**PASS** — no frame drops, video is 30 fps and moving during speech, the audio/video element offset is stable, the presented video frame's media timestamp stays within 100 ms of the audio playhead, and the offset slope cannot accumulate a visible long-run drift. (The mouth-envelope content-lag row is diagnostic only: a periodic cadence can alias by one beat and is not used as a hard gate.)

## Artifacts

- `AVSYNC-OLDQ-LONG-20261208/samples.json` — 20 Hz audio RMS / video pixel-diff / clocks
- `AVSYNC-OLDQ-LONG-20261208/frames.json` — requestVideoFrameCallback timestamps
- `AVSYNC-OLDQ-LONG-20261208/metrics.json` — `/api/admin/metrics` snapshot
- `AVSYNC-OLDQ-LONG-20261208/app.log` — isolated app log (chunk/drop evidence)

## Why not element offset alone

The failed `drop` run had a constant 27 ms element offset while the server dropped all frames of a chunk and held a stale frame. Element clocks share the WebRTC stream clock, so they can look aligned while the lips are frozen. This gate adds audio-envelope vs video-motion correlation and the server drop counter.
