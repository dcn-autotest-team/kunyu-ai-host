# A/V sync gate — AVSYNC-COMMERCIAL-20261210

- Created: 2026-12-10T11:01:01+00:00
- Result: **8 PASS / 4 FAIL / 4 REVIEW / 1 SKIP**
- Browser: headless Chromium, 1440×900, real WebRTC playback
- App: isolated instance `https://127.0.0.1:8020` using production config.yaml/.env, render 18830, TTS 8002
- Video policy: `delay`; render fps `30`; audio-first `1`

## Checks

| Check | Status | Detail |
|---|---|---|
| `media.connected` | **PASS** | video=True audio=True vt=0.742117 at=0.768787 |
| `say_text.accepted` | **FAIL** | {"code": "unavailable", "message": "舞台页尚未声明会话：请先在舞台页开始连接"} |
| `say_text.content_accepted` | **FAIL** | {"code": "unavailable", "message": "舞台页尚未声明会话：请先在舞台页开始连接"} |
| `av.element_offset_p50` | **PASS** | p50=26.7ms (limit 150) |
| `av.element_offset_drift` | **PASS** | max-min=0.0ms over 60.05s (limit 80) |
| `av.element_offset_slope` | **PASS** | slope=0.0ms/min (limit 10 -> <=300ms/30min) |
| `av.speech_captured` | **FAIL** | speech_ratio=0.0 samples=0 |
| `av.video_motion_active` | **FAIL** | active_ratio=0.0 p50=None (limit >=0.50) |
| `av.frame_media_offset` | **PASS** | frame mediaTime - audio playhead: p50=-16.4ms p95_abs=31.9ms drift=49.8ms slope=0.42ms/min (limits /100//150/150) |
| `av.mouth_envelope` | **REVIEW** | less than one second of measurable speech; lag=None ms, peak=None, margin=None |
| `av.prose_mouth_activity` | **REVIEW** | less than one second of measurable natural speech |
| `av.video_fps` | **PASS** | fps=29.99 (limit >=28.5) |
| `av.packet_loss` | **PASS** | video packetsLost=0 |
| `render.no_frame_drops` | **REVIEW** | no renderer chunk or drop telemetry |
| `render.no_error` | **PASS** | render_error=None audio_only=False |
| `webrtc.video_gap_p99` | **SKIP** | metrics unavailable |
| `browser.rvfc_gap_p99` | **REVIEW** | sparse browser callbacks and no server gap measurement |

## Measurements

- Element offset (audio.currentTime - video.currentTime): p50 **26.7 ms**, min 26.7 ms, max 26.7 ms, drift 0.0 ms
- Frame media offset (video frame mediaTime - audio playhead at presentation): p50 **-16.4 ms**, p95_abs 31.9 ms, drift 49.8 ms, slope 0.42 ms/min
- Legacy diagnostic lag (fixed-cadence estimate, ±600 ms search, final 16.95s): **None ms** (best corr 0.0, lag0 corr 0.0)
- Content phase: 340 samples, speech_ratio 0.0, mouth p50 0.0147
- Full-frame motion lag (head/body, reference only): None ms (corr 0.0)
- Mouth motion (pixel diff): p50 0.0147, max 0.6597
- Video motion during speech: active ratio 0.0, p50 pixel diff None
- Video fps (decoded frames / wall time): 29.99
- Render chunks: None, render p50 Nones, render/audio p50 None, prefetched None
- Frame drops: **0** in 0 chunks; resync drops **0** in 0 reports
- RTC: [{"kind": "video", "frames": 2108, "fps": 30, "lost": 0, "jitter": 0, "energy": null, "width": 1920, "height": 1080, "bytes": 29532099, "nack": 0}]

## Verdict

**FAIL** — see failed checks above.

## Artifacts

- `AVSYNC-COMMERCIAL-20261210/samples.json` — 20 Hz audio RMS / video pixel-diff / clocks
- `AVSYNC-COMMERCIAL-20261210/frames.json` — requestVideoFrameCallback timestamps
- `AVSYNC-COMMERCIAL-20261210/metrics.json` — `/api/admin/metrics` snapshot
- `AVSYNC-COMMERCIAL-20261210/app.log` — isolated app log (chunk/drop evidence)

## Why not element offset alone

The failed `drop` run had a constant 27 ms element offset while the server dropped all frames of a chunk and held a stale frame. Element clocks share the WebRTC stream clock, so they can look aligned while the lips are frozen. This gate adds audio-envelope vs video-motion correlation and the server drop counter.
