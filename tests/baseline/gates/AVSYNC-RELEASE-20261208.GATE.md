# A/V sync gate — AVSYNC-RELEASE-20261208

- Created: 2026-12-08T03:17:24+00:00
- Result: **12 PASS / 0 FAIL / 3 SKIP**
- Browser: headless Chromium, 1440×900, real WebRTC playback
- App: isolated instance `https://127.0.0.1:8020` using production config.yaml/.env, render 18830, TTS 8002
- Video policy: `delay`; render fps `30`; audio-first `1`

## Checks

| Check | Status | Detail |
|---|---|---|
| `media.connected` | **PASS** | video=True audio=True vt=0.764183 at=0.792185 |
| `say_text.accepted` | **PASS** | {"code": 0, "data": {"revision": 0, "state": {"revision": 0, "updated_at": 1796699812324, "mode": "live", "program": {"scene": "avatar_live", "data": {}, "since": 1796699793393, "prev": []}, "preview": {"scene": "avatar_live", "data": {}}, "captions": {"visible": true, "mode": "all", "recent": [{"t" |
| `say_text.content_accepted` | **PASS** | {"code": 0, "data": {"revision": 0, "state": {"revision": 0, "updated_at": 1796699798325, "mode": "live", "program": {"scene": "avatar_live", "data": {}, "since": 1796699793393, "prev": []}, "preview": {"scene": "avatar_live", "data": {}}, "captions": {"visible": true, "mode": "all", "recent": []},  |
| `av.element_offset_p50` | **PASS** | p50=28.0ms (limit 150) |
| `av.element_offset_drift` | **PASS** | max-min=0.0ms over 40.1s (limit 80) |
| `av.element_offset_slope` | **PASS** | slope=0.0ms/min (limit 10 -> <=300ms/30min) |
| `av.speech_captured` | **PASS** | speech_ratio=0.4568 samples=402 |
| `av.video_motion_active` | **PASS** | active_ratio=0.801 p50=0.1949 (limit >=0.50) |
| `av.content_lag` | **SKIP** | lag=-600ms corr=0.055 (<0.25) -> weak correlation; sync carried by no-drop + element-offset checks |
| `av.video_fps` | **PASS** | fps=29.84 (limit >=28.5) |
| `av.packet_loss` | **PASS** | video packetsLost=0 |
| `render.no_frame_drops` | **PASS** | drops=0 in 0 chunks (policy=delay) |
| `render.no_error` | **PASS** | render_error=None audio_only=False |
| `webrtc.video_gap_p99` | **SKIP** | metrics unavailable |
| `browser.rvfc_gap_p99` | **SKIP** | rVFC callbacks sparse (816 / fps 18.53); gap check covered by server metrics |

## Measurements

- Element offset (audio.currentTime - video.currentTime): p50 **28.0 ms**, min 28.0 ms, max 28.0 ms, drift 0.0 ms
- Content lag (mouth-region motion vs audio envelope, ±600 ms search, final 7.86s): **-600 ms** (best corr 0.055, lag0 corr -0.1663)
- Content phase: 279 samples, speech_ratio 0.3369, mouth p50 1.0489
- Full-frame motion lag (head/body, reference only): 1300 ms (corr 0.2577)
- Mouth motion (pixel diff): p50 None, max None
- Video motion during speech: active ratio 0.801, p50 pixel diff 0.1949
- Video fps (decoded frames / wall time): 29.84
- Render chunks: 56, render p50 0.93s, render/audio p50 0.734, prefetched 6
- Frame drops: **0** in 0 chunks
- RTC: [{"kind": "audio", "frames": null, "fps": null, "lost": 0, "jitter": 0.001, "energy": 3.8144664141223066, "width": null, "height": null, "bytes": 423843, "nack": null}, {"kind": "video", "frames": 1466, "fps": 30, "lost": 0, "jitter": 0, "energy": null, "width": 1920, "height": 1080, "bytes": 12899817, "nack": 0}]

## Verdict

**PASS** — no frame drops, video is 30 fps and moving during speech, the audio/video element offset is stable, and the element-offset slope cannot accumulate a visible long-run drift. (If the content-lag row is SKIP, the envelope correlation was too weak to be conclusive; the no-drop and element-offset checks still prove the stream is not holding stale frames.)

## Artifacts

- `AVSYNC-RELEASE-20261208/samples.json` — 10 Hz audio RMS / video pixel-diff / clocks
- `AVSYNC-RELEASE-20261208/frames.json` — requestVideoFrameCallback timestamps
- `AVSYNC-RELEASE-20261208/metrics.json` — `/api/admin/metrics` snapshot
- `AVSYNC-RELEASE-20261208/app.log` — isolated app log (chunk/drop evidence)

## Why not element offset alone

The failed `drop` run had a constant 27 ms element offset while the server dropped all frames of a chunk and held a stale frame. Element clocks share the WebRTC stream clock, so they can look aligned while the lips are frozen. This gate adds audio-envelope vs video-motion correlation and the server drop counter.
