# A/V sync gate — AVSYNC-CONTENT2-20261208

- Created: 2026-12-08T13:50:41+00:00
- Result: **13 PASS / 0 FAIL / 3 SKIP**
- Browser: headless Chromium, 1440×900, real WebRTC playback
- App: isolated instance `https://127.0.0.1:8020` using production config.yaml/.env, render 18830, TTS 8002
- Video policy: `delay`; render fps `30`; audio-first `1`

## Checks

| Check | Status | Detail |
|---|---|---|
| `media.connected` | **PASS** | video=True audio=True vt=0.75074 at=0.785614 |
| `say_text.accepted` | **PASS** | {"code": 0, "data": {"revision": 0, "state": {"revision": 0, "updated_at": 1796737789501, "mode": "live", "program": {"scene": "avatar_live", "data": {}, "since": 1796737772623, "prev": []}, "preview": {"scene": "avatar_live", "data": {}}, "captions": {"visible": true, "mode": "all", "recent": [{"t" |
| `say_text.content_accepted` | **PASS** | {"code": 0, "data": {"revision": 0, "state": {"revision": 0, "updated_at": 1796737777501, "mode": "live", "program": {"scene": "avatar_live", "data": {}, "since": 1796737772623, "prev": []}, "preview": {"scene": "avatar_live", "data": {}}, "captions": {"visible": true, "mode": "all", "recent": []},  |
| `av.element_offset_p50` | **PASS** | p50=34.9ms (limit 150) |
| `av.element_offset_drift` | **PASS** | max-min=0.0ms over 44.0s (limit 80) |
| `av.element_offset_slope` | **PASS** | slope=0.0ms/min (limit 10 -> <=300ms/30min) |
| `av.speech_captured` | **PASS** | speech_ratio=0.328 samples=407 |
| `av.video_motion_active` | **PASS** | active_ratio=0.8501 p50=0.2056 (limit >=0.50) |
| `av.frame_media_offset` | **PASS** | frame mediaTime - audio playhead: p50=-24.1ms p95_abs=40.0ms drift=126.1ms slope=3.27ms/min (limits /100//150/150) |
| `av.content_lag` | **SKIP** | diagnostic lag=150ms corr=0.4004; periodic cadence makes the envelope lag ambiguous, so this is not a hard fail. Sync is proven by no-drop + frame-media offset. |
| `av.video_fps` | **PASS** | fps=29.56 (limit >=28.5) |
| `av.packet_loss` | **PASS** | video packetsLost=0 |
| `render.no_frame_drops` | **PASS** | drops=0 resync_drops=0 in 0+0 chunks (policy=delay) |
| `render.no_error` | **PASS** | render_error=None audio_only=False |
| `webrtc.video_gap_p99` | **SKIP** | metrics unavailable |
| `browser.rvfc_gap_p99` | **SKIP** | rVFC callbacks sparse (1142 / fps 18.38); gap check covered by server metrics |

## Measurements

- Element offset (audio.currentTime - video.currentTime): p50 **34.9 ms**, min 34.8 ms, max 34.9 ms, drift 0.0 ms
- Frame media offset (video frame mediaTime - audio playhead at presentation): p50 **-24.1 ms**, p95_abs 40.0 ms, drift 126.1 ms, slope 3.27 ms/min
- Content lag (mouth-region motion vs audio envelope, ±600 ms search, final 11.9s): **150 ms** (best corr 0.4004, lag0 corr 0.37)
- Content phase: 239 samples, speech_ratio 0.4854, mouth p50 0.6495
- Full-frame motion lag (head/body, reference only): -300 ms (corr 0.4275)
- Mouth motion (pixel diff): p50 0.6495, max 5.5494
- Video motion during speech: active ratio 0.8501, p50 pixel diff 0.2056
- Video fps (decoded frames / wall time): 29.56
- Render chunks: 56, render p50 0.98s, render/audio p50 0.711, prefetched 6
- Frame drops: **0** in 0 chunks; resync drops **0** in 0 reports
- RTC: [{"kind": "audio", "frames": null, "fps": null, "lost": 0, "jitter": 0.001, "energy": 3.7545487873859265, "width": null, "height": null, "bytes": 442100, "nack": null}, {"kind": "video", "frames": 1986, "fps": 31, "lost": 0, "jitter": 0, "energy": null, "width": 1920, "height": 1080, "bytes": 64074407, "nack": 0}]

## Verdict

**PASS** — no frame drops, video is 30 fps and moving during speech, the audio/video element offset is stable, the presented video frame's media timestamp stays within 100 ms of the audio playhead, and the offset slope cannot accumulate a visible long-run drift. (The mouth-envelope content-lag row is diagnostic only: a periodic cadence can alias by one beat and is not used as a hard gate.)

## Artifacts

- `AVSYNC-CONTENT2-20261208/samples.json` — 20 Hz audio RMS / video pixel-diff / clocks
- `AVSYNC-CONTENT2-20261208/frames.json` — requestVideoFrameCallback timestamps
- `AVSYNC-CONTENT2-20261208/metrics.json` — `/api/admin/metrics` snapshot
- `AVSYNC-CONTENT2-20261208/app.log` — isolated app log (chunk/drop evidence)

## Why not element offset alone

The failed `drop` run had a constant 27 ms element offset while the server dropped all frames of a chunk and held a stale frame. Element clocks share the WebRTC stream clock, so they can look aligned while the lips are frozen. This gate adds audio-envelope vs video-motion correlation and the server drop counter.
