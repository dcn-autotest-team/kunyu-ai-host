# A/V sync gate — AVSYNC-DROP-BASELINE-20261208

- Created: 2026-12-08T03:04:31+00:00
- Result: **11 PASS / 1 FAIL / 2 SKIP**
- Browser: headless Chromium, 1440×900, real WebRTC playback
- App: isolated instance `https://127.0.0.1:8020` using production config.yaml/.env, render 18830, TTS 8002
- Video policy: `drop`; render fps `30`; audio-first `1`

## Checks

| Check | Status | Detail |
|---|---|---|
| `media.connected` | **PASS** | video=True audio=True vt=0.769355 at=0.798572 |
| `say_text.accepted` | **PASS** | {"code": 0, "data": {"revision": 0, "state": {"revision": 0, "updated_at": 1796699037783, "mode": "live", "program": {"scene": "avatar_live", "data": {}, "since": 1796699032835, "prev": []}, "preview": {"scene": "avatar_live", "data": {}}, "captions": {"visible": true, "mode": "all", "recent": []},  |
| `av.element_offset_p50` | **PASS** | p50=29.2ms (limit 150) |
| `av.element_offset_drift` | **PASS** | max-min=0.0ms over 27.2s (limit 80) |
| `av.element_offset_slope` | **PASS** | slope=0.0ms/min (limit 10 -> <=300ms/30min) |
| `av.speech_captured` | **PASS** | speech_ratio=0.6176 samples=197 |
| `av.video_motion_active` | **PASS** | active_ratio=0.9543 p50=0.4353 (limit >=0.50) |
| `av.content_lag` | **PASS** | video content lag=200ms (limit /200/), corr=0.1901 |
| `av.video_fps` | **PASS** | fps=29.97 (limit >=28.5) |
| `av.packet_loss` | **PASS** | video packetsLost=0 |
| `render.no_frame_drops` | **FAIL** | drops=150 in 8 chunks (policy=drop) |
| `render.no_error` | **PASS** | render_error=None audio_only=False |
| `webrtc.video_gap_p99` | **SKIP** | metrics unavailable |
| `browser.rvfc_gap_p99` | **SKIP** | rVFC callbacks sparse (573 / fps 17.94); gap check covered by server metrics |

## Measurements

- Element offset (audio.currentTime - video.currentTime): p50 **29.2 ms**, min 29.2 ms, max 29.2 ms, drift 0.0 ms
- Content lag (cross-correlation of audio envelope vs video motion): **200 ms** (best corr 0.1901, lag0 corr 0.094)
- Video motion during speech: active ratio 0.9543, p50 pixel diff 0.4353
- Video fps (decoded frames / wall time): 29.97
- Render chunks: 40, render p50 1.02s, render/audio p50 0.708, prefetched 4
- Frame drops: **150** in 8 chunks
- RTC: [{"kind": "audio", "frames": null, "fps": null, "lost": 0, "jitter": 0, "energy": 4.3978363134831495, "width": null, "height": null, "bytes": 336550, "nack": null}, {"kind": "video", "frames": 1104, "fps": 30, "lost": 0, "jitter": 0, "energy": null, "width": 1920, "height": 1080, "bytes": 8556729, "nack": 0}]

## Verdict

**FAIL** — see failed checks above. Do not release/sync until fixed.

## Artifacts

- `AVSYNC-DROP-BASELINE-20261208/samples.json` — 10 Hz audio RMS / video pixel-diff / clocks
- `AVSYNC-DROP-BASELINE-20261208/frames.json` — requestVideoFrameCallback timestamps
- `AVSYNC-DROP-BASELINE-20261208/metrics.json` — `/api/admin/metrics` snapshot
- `AVSYNC-DROP-BASELINE-20261208/app.log` — isolated app log (chunk/drop evidence)

## Why not element offset alone

The failed `drop` run had a constant 27 ms element offset while the server dropped all frames of a chunk and held a stale frame. Element clocks share the WebRTC stream clock, so they can look aligned while the lips are frozen. This gate adds audio-envelope vs video-motion correlation and the server drop counter.
