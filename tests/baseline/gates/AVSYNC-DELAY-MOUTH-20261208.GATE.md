# A/V sync gate — AVSYNC-DELAY-MOUTH-20261208

- Created: 2026-12-08T03:08:57+00:00
- Result: **5 PASS / 6 FAIL / 3 SKIP**
- Browser: headless Chromium, 1440×900, real WebRTC playback
- App: isolated instance `https://127.0.0.1:8020` using production config.yaml/.env, render 18830, TTS 8002
- Video policy: `None`; render fps `None`; audio-first `1`

## Checks

| Check | Status | Detail |
|---|---|---|
| `media.connected` | **PASS** | video=True audio=True vt=0.765558 at=0.798707 |
| `say_text.accepted` | **PASS** | {"code": 0, "data": {"revision": 0, "state": {"revision": 0, "updated_at": 1796699303670, "mode": "live", "program": {"scene": "avatar_live", "data": {}, "since": 1796699298738, "prev": []}, "preview": {"scene": "avatar_live", "data": {}}, "captions": {"visible": true, "mode": "all", "recent": []},  |
| `av.element_offset_p50` | **FAIL** | p50=Nonems (limit 150) |
| `av.element_offset_drift` | **FAIL** | max-min=Nonems over Nones (limit 80) |
| `av.element_offset_slope` | **FAIL** | slope=Nonems/min (limit 10 -> <=300ms/30min) |
| `av.speech_captured` | **FAIL** | speech_ratio=None samples=None |
| `av.video_motion_active` | **FAIL** | active_ratio=None p50=None (limit >=0.50) |
| `av.content_lag` | **SKIP** | no cross-correlation |
| `av.video_fps` | **FAIL** | fps=0 (limit >=28.5) |
| `av.packet_loss` | **PASS** | video packetsLost=0 |
| `render.no_frame_drops` | **PASS** | drops=None in None chunks (policy=None) |
| `render.no_error` | **PASS** | render_error=None audio_only=False |
| `webrtc.video_gap_p99` | **SKIP** | metrics unavailable |
| `browser.rvfc_gap_p99` | **SKIP** | rVFC callbacks sparse (None / fps None); gap check covered by server metrics |

## Measurements

- Element offset (audio.currentTime - video.currentTime): p50 **None ms**, min None ms, max None ms, drift None ms
- Content lag (mouth-region motion vs audio envelope, ±600 ms search): **None ms** (best corr None, lag0 corr None)
- Full-frame motion lag (head/body, reference only): None ms (corr None)
- Mouth motion (pixel diff): p50 None, max None
- Video motion during speech: active ratio None, p50 pixel diff None
- Video fps (decoded frames / wall time): None
- Render chunks: None, render p50 Nones, render/audio p50 None, prefetched None
- Frame drops: **None** in None chunks
- RTC: [{"kind": "audio", "frames": null, "fps": null, "lost": 0, "jitter": 0, "energy": 2.144003044869347, "width": null, "height": null, "bytes": 332889, "nack": null}, {"kind": "video", "frames": 1105, "fps": 30, "lost": 0, "jitter": 0, "energy": null, "width": 1920, "height": 1080, "bytes": 8809702, "nack": 0}]

## Verdict

**FAIL** — see failed checks above. Do not release/sync until fixed.

## Artifacts

- `AVSYNC-DELAY-MOUTH-20261208/samples.json` — 10 Hz audio RMS / video pixel-diff / clocks
- `AVSYNC-DELAY-MOUTH-20261208/frames.json` — requestVideoFrameCallback timestamps
- `AVSYNC-DELAY-MOUTH-20261208/metrics.json` — `/api/admin/metrics` snapshot
- `AVSYNC-DELAY-MOUTH-20261208/app.log` — isolated app log (chunk/drop evidence)

## Why not element offset alone

The failed `drop` run had a constant 27 ms element offset while the server dropped all frames of a chunk and held a stale frame. Element clocks share the WebRTC stream clock, so they can look aligned while the lips are frozen. This gate adds audio-envelope vs video-motion correlation and the server drop counter.
