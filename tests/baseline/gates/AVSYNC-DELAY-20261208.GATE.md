# A/V sync gate — AVSYNC-DELAY-20261208

- Created: 2026-12-08T03:06:21+00:00
- Result: **11 PASS / 1 FAIL / 2 SKIP**
- Browser: headless Chromium, 1440×900, real WebRTC playback
- App: isolated instance `https://127.0.0.1:8020` using production config.yaml/.env, render 18830, TTS 8002
- Video policy: `delay`; render fps `30`; audio-first `1`

## Checks

| Check | Status | Detail |
|---|---|---|
| `media.connected` | **PASS** | video=True audio=True vt=0.771341 at=0.799257 |
| `say_text.accepted` | **PASS** | {"code": 0, "data": {"revision": 0, "state": {"revision": 0, "updated_at": 1796699147803, "mode": "live", "program": {"scene": "avatar_live", "data": {}, "since": 1796699142892, "prev": []}, "preview": {"scene": "avatar_live", "data": {}}, "captions": {"visible": true, "mode": "all", "recent": []},  |
| `av.element_offset_p50` | **PASS** | p50=27.9ms (limit 150) |
| `av.element_offset_drift` | **PASS** | max-min=0.0ms over 27.09s (limit 80) |
| `av.element_offset_slope` | **PASS** | slope=0.0ms/min (limit 10 -> <=300ms/30min) |
| `av.speech_captured` | **PASS** | speech_ratio=0.6019 samples=192 |
| `av.video_motion_active` | **PASS** | active_ratio=0.9792 p50=0.4195 (limit >=0.50) |
| `av.content_lag` | **FAIL** | video content lag=-1800ms (limit /150/), corr=0.2863 |
| `av.video_fps` | **PASS** | fps=29.91 (limit >=28.5) |
| `av.packet_loss` | **PASS** | video packetsLost=0 |
| `render.no_frame_drops` | **PASS** | drops=0 in 0 chunks (policy=delay) |
| `render.no_error` | **PASS** | render_error=None audio_only=False |
| `webrtc.video_gap_p99` | **SKIP** | metrics unavailable |
| `browser.rvfc_gap_p99` | **SKIP** | rVFC callbacks sparse (574 / fps 17.96); gap check covered by server metrics |

## Measurements

- Element offset (audio.currentTime - video.currentTime): p50 **27.9 ms**, min 27.9 ms, max 27.9 ms, drift 0.0 ms
- Content lag (cross-correlation of audio envelope vs video motion): **-1800 ms** (best corr 0.2863, lag0 corr 0.0557)
- Video motion during speech: active ratio 0.9792, p50 pixel diff 0.4195
- Video fps (decoded frames / wall time): 29.91
- Render chunks: 42, render p50 0.93s, render/audio p50 0.727, prefetched 4
- Frame drops: **0** in 0 chunks
- RTC: [{"kind": "audio", "frames": null, "fps": null, "lost": 0, "jitter": 0.001, "energy": 4.630268785576175, "width": null, "height": null, "bytes": 347243, "nack": null}, {"kind": "video", "frames": 1104, "fps": 30, "lost": 0, "jitter": 0, "energy": null, "width": 1920, "height": 1080, "bytes": 8578573, "nack": 0}]

## Verdict

**FAIL** — see failed checks above. Do not release/sync until fixed.

## Artifacts

- `AVSYNC-DELAY-20261208/samples.json` — 10 Hz audio RMS / video pixel-diff / clocks
- `AVSYNC-DELAY-20261208/frames.json` — requestVideoFrameCallback timestamps
- `AVSYNC-DELAY-20261208/metrics.json` — `/api/admin/metrics` snapshot
- `AVSYNC-DELAY-20261208/app.log` — isolated app log (chunk/drop evidence)

## Why not element offset alone

The failed `drop` run had a constant 27 ms element offset while the server dropped all frames of a chunk and held a stale frame. Element clocks share the WebRTC stream clock, so they can look aligned while the lips are frozen. This gate adds audio-envelope vs video-motion correlation and the server drop counter.
