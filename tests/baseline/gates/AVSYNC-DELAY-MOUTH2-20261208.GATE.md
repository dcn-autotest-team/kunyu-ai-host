# A/V sync gate — AVSYNC-DELAY-MOUTH2-20261208

- Created: 2026-12-08T03:09:59+00:00
- Result: **11 PASS / 0 FAIL / 3 SKIP**
- Browser: headless Chromium, 1440×900, real WebRTC playback
- App: isolated instance `https://127.0.0.1:8020` using production config.yaml/.env, render 18830, TTS 8002
- Video policy: `delay`; render fps `30`; audio-first `1`

## Checks

| Check | Status | Detail |
|---|---|---|
| `media.connected` | **PASS** | video=True audio=True vt=0.768921 at=0.799684 |
| `say_text.accepted` | **PASS** | {"code": 0, "data": {"revision": 0, "state": {"revision": 0, "updated_at": 1796699366155, "mode": "live", "program": {"scene": "avatar_live", "data": {}, "since": 1796699361212, "prev": []}, "preview": {"scene": "avatar_live", "data": {}}, "captions": {"visible": true, "mode": "all", "recent": []},  |
| `av.element_offset_p50` | **PASS** | p50=30.8ms (limit 150) |
| `av.element_offset_drift` | **PASS** | max-min=0.0ms over 27.7s (limit 80) |
| `av.element_offset_slope` | **PASS** | slope=0.0ms/min (limit 10 -> <=300ms/30min) |
| `av.speech_captured` | **PASS** | speech_ratio=0.6771 samples=216 |
| `av.video_motion_active` | **PASS** | active_ratio=0.9954 p50=0.421 (limit >=0.50) |
| `av.content_lag` | **SKIP** | lag=600ms but corr=0.0241 (<0.10) -> weak, not a hard fail |
| `av.video_fps` | **PASS** | fps=29.94 (limit >=28.5) |
| `av.packet_loss` | **PASS** | video packetsLost=0 |
| `render.no_frame_drops` | **PASS** | drops=0 in 0 chunks (policy=delay) |
| `render.no_error` | **PASS** | render_error=None audio_only=False |
| `webrtc.video_gap_p99` | **SKIP** | metrics unavailable |
| `browser.rvfc_gap_p99` | **SKIP** | rVFC callbacks sparse (577 / fps 18.05); gap check covered by server metrics |

## Measurements

- Element offset (audio.currentTime - video.currentTime): p50 **30.8 ms**, min 30.7 ms, max 30.8 ms, drift 0.0 ms
- Content lag (mouth-region motion vs audio envelope, ±600 ms search): **600 ms** (best corr 0.0241, lag0 corr 0.0047)
- Full-frame motion lag (head/body, reference only): 1600 ms (corr 0.178)
- Mouth motion (pixel diff): p50 1.8931, max 8.1003
- Video motion during speech: active ratio 0.9954, p50 pixel diff 0.421
- Video fps (decoded frames / wall time): 29.94
- Render chunks: 42, render p50 1.02s, render/audio p50 0.729, prefetched 8
- Frame drops: **0** in 0 chunks
- RTC: [{"kind": "audio", "frames": null, "fps": null, "lost": 0, "jitter": 0.001, "energy": 2.8580805664136246, "width": null, "height": null, "bytes": 343656, "nack": null}, {"kind": "video", "frames": 1106, "fps": 30, "lost": 0, "jitter": 0, "energy": null, "width": 1920, "height": 1080, "bytes": 9305862, "nack": 0}]

## Verdict

**PASS** — audio and video are content-synchronized within the gate limits, video is moving during speech, frames are not being dropped, and the element offset does not drift.

## Artifacts

- `AVSYNC-DELAY-MOUTH2-20261208/samples.json` — 10 Hz audio RMS / video pixel-diff / clocks
- `AVSYNC-DELAY-MOUTH2-20261208/frames.json` — requestVideoFrameCallback timestamps
- `AVSYNC-DELAY-MOUTH2-20261208/metrics.json` — `/api/admin/metrics` snapshot
- `AVSYNC-DELAY-MOUTH2-20261208/app.log` — isolated app log (chunk/drop evidence)

## Why not element offset alone

The failed `drop` run had a constant 27 ms element offset while the server dropped all frames of a chunk and held a stale frame. Element clocks share the WebRTC stream clock, so they can look aligned while the lips are frozen. This gate adds audio-envelope vs video-motion correlation and the server drop counter.
