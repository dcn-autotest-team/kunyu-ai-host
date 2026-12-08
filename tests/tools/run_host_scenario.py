"""Drive one host-flow scenario end to end and record evidence.

Creates a real WebRTC session (aiortc), feeds a WAV through /api/host/feed,
polls /api/host/status, records the avatar's audio track, and saves the
minutes + a JSON evidence bundle.

Run with the LiveTalking venv (needs aiortc + soundfile + aiohttp):
    .venv/Scripts/python.exe tests/tools/run_host_scenario.py \
        --wav tests/fixtures/meeting_main.wav --out tests/baseline/before_main
"""
from __future__ import annotations

import argparse
import asyncio
import json
import time
from pathlib import Path

import aiohttp
import numpy as np
import soundfile as sf
from aiortc import RTCPeerConnection, RTCSessionDescription

DEFAULT_AGENDA = [
    {"title": "开场与议程说明", "minutes": 2},
    {"title": "项目进展同步", "minutes": 5},
    {"title": "风险确认", "minutes": 5},
    {"title": "下一步排期", "minutes": 3},
    {"title": "收尾", "minutes": 2},
]


PCM_THRESHOLD = 0.005  # full scale; raw onset candidate, before speech attribution
ISOLATED_TIMING_SERVERS = {"http://127.0.0.1:8016", "https://127.0.0.1:8016", "http://127.0.0.1:8017", "https://127.0.0.1:8017", "http://127.0.0.1:8018", "https://127.0.0.1:8018", "http://127.0.0.1:8019", "https://127.0.0.1:8019", "http://127.0.0.1:8020", "https://127.0.0.1:8020"}


def _by_sample(frame, arr):
    channels = len(frame.layout.channels)
    return arr.T if frame.format.is_planar else arr.reshape(frame.samples, channels)


def _amplitude(samples):
    amplitude = samples.astype(np.float64)
    if samples.dtype.kind in "iu":
        scale = (np.iinfo(samples.dtype).max + 1.0)
        if samples.dtype.kind == "u":
            scale /= 2
            amplitude -= scale
        amplitude /= scale
    return amplitude


def pcm_frame_observation(frame, samples: np.ndarray, received_ns: int) -> dict:
    """Record receiver timing and energy without guessing which utterance owns a frame."""
    channels = len(frame.layout.channels)
    amplitude = _amplitude(_by_sample(frame, samples))
    strength = np.max(np.abs(amplitude), axis=1)
    crossing = np.flatnonzero(strength >= PCM_THRESHOLD)
    return {
        "received_ns": received_ns,
        "pts": frame.pts,
        "time_base": str(frame.time_base) if frame.time_base is not None else None,
        "sample_rate": frame.sample_rate,
        "samples": frame.samples,
        "channels": channels,
        "first_above_threshold_sample": int(crossing[0]) if crossing.size else None,
        "rms": float(np.sqrt(np.mean(amplitude ** 2))) if amplitude.size else 0.0,
    }


class Recorder:
    def __init__(self, capture_pcm_timing: bool = False) -> None:
        self.frames: list[tuple[float, np.ndarray]] = []
        self.pcm_timing: list[dict] | None = [] if capture_pcm_timing else None
        self.sample_rate: int | None = None
        self.layout: str | None = None

    def add(self, frame) -> None:  # aiortc AudioFrame
        received_ns = time.monotonic_ns()
        arr = frame.to_ndarray()
        self.frames.append((time.time(), _by_sample(frame, arr).copy()))
        if self.pcm_timing is not None:
            self.pcm_timing.append(pcm_frame_observation(frame, arr, received_ns))
        self.sample_rate = frame.sample_rate
        self.layout = frame.layout.name

    def save(self, path: Path) -> dict:
        if not self.frames:
            return {"seconds": 0, "rms": []}
        sr = self.sample_rate or 48000
        data = np.concatenate([a for _, a in self.frames], axis=0)
        sf.write(str(path), _amplitude(data) if data.dtype.kind == "u" else data, sr)
        # RMS per wall-clock second, relative to the first frame
        t_first = self.frames[0][0]
        starts = np.array([t - t_first for t, _ in self.frames])
        durations = np.array([a.shape[0] / sr for _, a in self.frames])
        rms = np.array([float(np.sqrt(np.mean(_amplitude(a) ** 2))) for _, a in self.frames])
        out = []
        for sec in range(int(starts[-1] + durations[-1]) + 1):
            mask = (starts + durations > sec) & (starts < sec + 1)
            if not mask.any():
                out.append({"sec": sec, "rms": 0.0})
                continue
            w = durations[mask]
            out.append({"sec": sec, "rms": float(np.sum(rms[mask] * w) / np.sum(w))})
        return {"seconds": round(float(np.sum(durations)), 2), "sample_rate": sr,
                "layout": self.layout, "rms_per_sec": out, "started_at": round(t_first, 3)}


async def run(args: argparse.Namespace) -> int:
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    wav_path = Path(args.wav)
    recorder = Recorder(capture_pcm_timing=getattr(args, "pcm_timing", False))
    pc = RTCPeerConnection()
    pc.addTransceiver("video", direction="recvonly")
    pc.addTransceiver("audio", direction="recvonly")
    speech_events = []
    if recorder.pcm_timing is not None:
        channel = pc.createDataChannel("chat")

        @channel.on("message")
        def on_speech_event(message):
            received_ns = time.monotonic_ns()
            try:
                event = json.loads(message)
            except (ValueError, TypeError):
                return
            if not isinstance(event, dict) or event.get("status") not in ("start", "end"):
                return
            event_fields = {key: event[key] for key in ("status", "kind", "_trace_id", "_turn_id") if key in event}
            speech_events.append({**event_fields, "received_ns": received_ns})

    @pc.on("track")
    def on_track(track):
        async def consume():
            while True:
                try:
                    frame = await track.recv()
                except Exception:
                    return
                if track.kind == "audio":
                    recorder.add(frame)
        asyncio.create_task(consume())

    # 150 serves HTTPS with a self-signed cert; the benchmark client is loopback-only.
    connector = aiohttp.TCPConnector(ssl=False) if args.server.startswith("https") else None
    async with aiohttp.ClientSession(connector=connector) as session:
        async def api(path: str, payload=None):
            async with session.post(args.server + path, json=payload) as r:
                return r.status, await r.json(content_type=None)

        # Clean up any previous run.
        await api("/api/host/stop", {})

        offer = await pc.createOffer()
        await pc.setLocalDescription(offer)
        for _ in range(80):
            if pc.iceGatheringState == "complete":
                break
            await asyncio.sleep(0.1)

        offer_payload = {"sdp": pc.localDescription.sdp, "type": "offer"}
        if args.refaudio:
            offer_payload["refaudio"] = args.refaudio
        if args.reftext:
            offer_payload["reftext"] = args.reftext
        if args.new_session:
            # 门禁要可复现：不复用舞台页当前的节目会话。固定缓存 key 含音色，
            # 复用页面会话（可能选了别的音色）会让 E2E-A 全缓存必然 miss。
            offer_payload["new_session"] = True
        async with session.post(args.server + "/offer", json=offer_payload) as r:
            answer = await r.json(content_type=None)
        if answer.get("code") not in (0, None):
            print("offer failed:", answer)
            return 2
        sessionid = answer["sessionid"]
        await pc.setRemoteDescription(RTCSessionDescription(sdp=answer["sdp"], type="answer"))
        print("session:", sessionid)
        await asyncio.sleep(2.0)

        agenda = DEFAULT_AGENDA
        if args.agenda:
            agenda = json.loads(Path(args.agenda).read_text(encoding="utf-8"))
        form = aiohttp.FormData()
        form.add_field("sessionid", sessionid)
        form.add_field("agenda", json.dumps(agenda, ensure_ascii=False))
        if args.meeting_id:
            form.add_field("meeting_id", args.meeting_id)
        form.add_field("file", wav_path.read_bytes(), filename=wav_path.name,
                       content_type="audio/wav")
        t0 = time.time()
        feed_start_epoch = t0
        feed_start_ns = time.monotonic_ns()
        async with session.post(args.server + "/api/host/feed", data=form) as r:
            feed_status = r.status
            feed_body = await r.json(content_type=None)
        print("feed:", feed_status, feed_body.get("code") if isinstance(feed_body, dict) else feed_body)
        if feed_status != 200:
            print(json.dumps(feed_body, ensure_ascii=False))
            await pc.close()
            return 3

        polls = []
        final = None
        deadline = t0 + (args.timeout or 0)
        while time.time() < deadline:
            async with session.get(args.server + "/api/host/status") as r:
                data = await r.json(content_type=None)
            status = data.get("data") or {}
            brain = status.get("brain") or {}
            polls.append({
                "t": round(time.time() - t0, 2),
                "state": brain.get("state"),
                "current": brain.get("current"),
                "transcript": len(brain.get("transcript") or []),
                "host_log": len(brain.get("host_log") or []),
                "speaking": brain.get("speaking"),
                "source_frames": status.get("source_frames"),
                "wav_started_at": status.get("wav_started_at"),
                "wav_completed": status.get("wav_completed"),
                "error": status.get("error") or status.get("source_error") or brain.get("error"),
            })
            final = status
            if brain.get("state") == "closed" and brain.get("minutes_path"):
                break
            await asyncio.sleep(0.5)

        # Let the closing line finish before stopping.
        await asyncio.sleep(args.settle)
        await api("/api/host/stop", {})
        await asyncio.sleep(1.0)
        minutes = ""
        async with session.get(args.server + "/api/host/minutes") as r:
            if r.status == 200:
                minutes = await r.text()

        audio_meta = recorder.save(out_dir / "avatar_audio.wav")
        bundle = {
            "scenario": wav_path.stem,
            "started_at": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t0)),
            "feed_start_epoch": round(feed_start_epoch, 3),
            "record_start_epoch": audio_meta.get("started_at"),
            "sessionid": sessionid,
            "wav": str(wav_path),
            "wav_bytes": wav_path.stat().st_size,
            "agenda": agenda,
            "feed_status": feed_status,
            "feed_response": feed_body,
            "polls": polls,
            "final_status": final,
            "minutes": minutes,
            "avatar_audio": {k: v for k, v in audio_meta.items() if k != "rms_per_sec"},
            "avatar_rms_per_sec": audio_meta.get("rms_per_sec", []),
        }
        if recorder.pcm_timing is not None:
            bundle["pcm_capture"] = {
                "clock": "receiver_monotonic_ns",
                "feed_sent_ns": feed_start_ns,
                "threshold": PCM_THRESHOLD,
                "frames": recorder.pcm_timing,
                "speech_events": speech_events,
            }
        (out_dir / "result.json").write_text(json.dumps(bundle, ensure_ascii=False, indent=2), encoding="utf-8")
        if minutes:
            (out_dir / "minutes.md").write_text(minutes, encoding="utf-8")
        brain = (final or {}).get("brain") or {}
        print("state:", brain.get("state"), "transcript:", len(brain.get("transcript") or []),
              "host_actions:", [(x.get("kind"), x.get("text", "")[:24]) for x in (brain.get("host_log") or [])])
        print("audio seconds:", audio_meta.get("seconds"), "minutes bytes:", len(minutes))
        await pc.close()
        return 0


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--wav", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--server", default="http://127.0.0.1:8010")
    parser.add_argument("--agenda", default="")
    parser.add_argument("--refaudio", default="", help="per-session TTS voice name")
    parser.add_argument("--reftext", default="", help="optional reference text")
    parser.add_argument("--new-session", action="store_true",
                        help="不加入舞台页现有节目，按 config 音色新建会话（门禁可复现）")
    parser.add_argument("--meeting-id", default="", help="KB meeting id (baseline: host-baseline-v1)")
    parser.add_argument("--timeout", type=float, default=0,
                        help="seconds after feed; 0 = 2x WAV duration + 60")
    parser.add_argument("--settle", type=float, default=8.0)
    parser.add_argument("--pcm-timing", action="store_true",
                        help="Save per-frame receiver PCM timing for an isolated run on 127.0.0.1:8016")
    args = parser.parse_args()
    if args.pcm_timing and args.server not in ISOLATED_TIMING_SERVERS:
        parser.error("--pcm-timing requires an explicit isolated local test server")
    if not args.timeout:
        import soundfile as _sf
        args.timeout = (_sf.info(args.wav).duration * 2) + 60
    raise SystemExit(await run(args))


if __name__ == "__main__":
    asyncio.run(main())
