# A/V sync gate — AVSYNC-COMMERCIAL-20261210B

- Created: 2026-12-10T11:03:39+00:00
- Result: **14 PASS / 0 FAIL / 2 REVIEW / 1 SKIP**
- Browser: headless Chromium, 1440×900, real WebRTC playback
- App: isolated instance `https://127.0.0.1:8020` using production config.yaml/.env, render 18830, TTS 8002
- Video policy: `delay`; render fps `30`; audio-first `1`

## Checks

| Check | Status | Detail |
|---|---|---|
| `media.connected` | **PASS** | video=True audio=True vt=0.797402 at=0.832393 |
| `say_text.accepted` | **PASS** | {"code": 0, "data": {"revision": 1, "state": {"revision": 1, "updated_at": 1796900580402, "mode": "live", "program": {"scene": "avatar_live", "data": {}, "since": 1796900517453, "prev": []}, "preview": {"scene": "avatar_live", "data": {}}, "captions": {"visible": true, "mode": "all", "recent": [{"t" |
| `say_text.content_accepted` | **PASS** | {"code": 0, "data": {"revision": 1, "state": {"revision": 1, "updated_at": 1796900568402, "mode": "live", "program": {"scene": "avatar_live", "data": {}, "since": 1796900517453, "prev": []}, "preview": {"scene": "avatar_live", "data": {}}, "captions": {"visible": true, "mode": "all", "recent": []},  |
| `av.element_offset_p50` | **PASS** | p50=35.0ms (limit 150) |
| `av.element_offset_drift` | **PASS** | max-min=0.0ms over 40.9s (limit 80) |
| `av.element_offset_slope` | **PASS** | slope=0.0ms/min (limit 10 -> <=300ms/30min) |
| `av.speech_captured` | **PASS** | speech_ratio=0.352 samples=352 |
| `av.video_motion_active` | **PASS** | active_ratio=0.7585 p50=0.2167 (limit >=0.50) |
| `av.frame_media_offset` | **PASS** | frame mediaTime - audio playhead: p50=-22.9ms p95_abs=43.3ms drift=61.9ms slope=-3.3ms/min (limits /100//150/150) |
| `av.mouth_envelope` | **REVIEW** | weak, aliased, or search-boundary peak; lag=-500 ms, peak=0.082, margin=0.016 |
| `av.prose_mouth_activity` | **PASS** | mouth ROI active in natural speech; not a phoneme alignment test |
| `av.video_fps` | **PASS** | fps=29.35 (limit >=28.5) |
| `av.packet_loss` | **PASS** | video packetsLost=0 |
| `render.no_frame_drops` | **PASS** | drops=0 resync_drops=0 in 0+0 chunks (policy=delay) |
| `render.no_error` | **PASS** | render_error=None audio_only=False |
| `webrtc.video_gap_p99` | **SKIP** | metrics unavailable |
| `browser.rvfc_gap_p99` | **REVIEW** | sparse browser callbacks and no server gap measurement |

## Measurements

- Element offset (audio.currentTime - video.currentTime): p50 **35.0 ms**, min 35.0 ms, max 35.0 ms, drift 0.0 ms
- Frame media offset (video frame mediaTime - audio playhead at presentation): p50 **-22.9 ms**, p95_abs 43.3 ms, drift 61.9 ms, slope -3.3 ms/min
- Legacy diagnostic lag (fixed-cadence estimate, ±600 ms search, final 5.75s): **0 ms** (best corr 0.0584, lag0 corr 0.0584)
- Content phase: 239 samples, speech_ratio 0.3138, mouth p50 1.3077
- Full-frame motion lag (head/body, reference only): -1800 ms (corr 0.4937)
- Mouth motion (pixel diff): p50 1.3077, max 5.4128
- Video motion during speech: active ratio 0.7585, p50 pixel diff 0.2167
- Video fps (decoded frames / wall time): 29.35
- Render chunks: 46, render p50 0.99s, render/audio p50 0.772, prefetched 6
- Frame drops: **0** in 0 chunks; resync drops **0** in 0 reports
- RTC: [{"kind": "audio", "frames": null, "fps": null, "lost": 0, "jitter": 0.001, "energy": 3.7414311654134087, "width": null, "height": null, "bytes": 396489, "nack": null}, {"kind": "video", "frames": 1773, "fps": 30, "lost": 0, "jitter": 0, "energy": null, "width": 1920, "height": 1080, "bytes": 41941957, "nack": 0}]

## Verdict

**REVIEW** — required mouth or presentation evidence is inconclusive. Inspect a synchronized recording of the stage; clock checks cannot clear this result.

## Artifacts

- `AVSYNC-COMMERCIAL-20261210B/samples.json` — 20 Hz audio RMS / video pixel-diff / clocks
- `AVSYNC-COMMERCIAL-20261210B/frames.json` — requestVideoFrameCallback timestamps
- `AVSYNC-COMMERCIAL-20261210B/metrics.json` — `/api/admin/metrics` snapshot
- `AVSYNC-COMMERCIAL-20261210B/app.log` — isolated app log (chunk/drop evidence)

## Why not element offset alone

The failed `drop` run had a constant 27 ms element offset while the server dropped all frames of a chunk and held a stale frame. Element clocks share the WebRTC stream clock, so they can look aligned while the lips are frozen. This gate adds audio-envelope vs video-motion correlation and the server drop counter.
