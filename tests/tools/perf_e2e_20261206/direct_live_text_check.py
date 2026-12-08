"""Direct live-TTS check: create a WebRTC session, POST one text to /human,
record the avatar PCM, and measure first audible / PCM gaps.

This is the targeted check for a fixed text that is guaranteed to miss the
fixed-line cache (kind=answer + text not present under that voice key).
"""
from __future__ import annotations

import argparse
import asyncio
import json
import time
from pathlib import Path

import aiohttp
import numpy as np
from aiortc import RTCPeerConnection, RTCSessionDescription

THRESHOLD = 0.005


class Recorder:
    def __init__(self):
        self.frames = []
        self.sample_rate = None

    def add(self, frame) -> None:
        samples = frame.to_ndarray()
        received_ns = time.monotonic_ns()
        channels = len(frame.layout.channels)
        by_sample = samples.T if frame.format.is_planar else samples.reshape(frame.samples, channels)
        amp = by_sample.astype(np.float64)
        if samples.dtype.kind in "iu":
            scale = np.iinfo(samples.dtype).max + 1.0
            if samples.dtype.kind == "u":
                scale /= 2
                amp -= scale
            amp /= scale
        strength = np.max(np.abs(amp), axis=1)
        crossing = np.flatnonzero(strength >= THRESHOLD)
        self.frames.append({
            "received_ns": received_ns,
            "pts": frame.pts,
            "samples": frame.samples,
            "sample_rate": frame.sample_rate,
            "first_above": int(crossing[0]) if crossing.size else None,
            "rms": float(np.sqrt(np.mean(amp ** 2))) if amp.size else 0.0,
        })
        self.sample_rate = frame.sample_rate


async def run(args) -> int:
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    rec = Recorder()
    pc = RTCPeerConnection()
    pc.addTransceiver("video", direction="recvonly")
    pc.addTransceiver("audio", direction="recvonly")
    done = asyncio.Event()

    @pc.on("track")
    def on_track(track):
        if track.kind != "audio":
            return

        async def consume():
            while True:
                try:
                    frame = await track.recv()
                except Exception:
                    return
                rec.add(frame)

        asyncio.create_task(consume())

    @pc.on("connectionstatechange")
    def on_state():
        if pc.connectionState in ("failed", "closed"):
            done.set()

    connector = aiohttp.TCPConnector(ssl=False) if args.server.startswith("https") else None
    async with aiohttp.ClientSession(connector=connector) as session:
        offer = await pc.createOffer()
        await pc.setLocalDescription(offer)
        for _ in range(80):
            if pc.iceGatheringState == "complete":
                break
            await asyncio.sleep(0.05)
        body = {"sdp": pc.localDescription.sdp, "type": "offer", "refaudio": args.voice}
        if args.new_session:
            body["new_session"] = True
        async with session.post(args.server + "/offer", json=body) as r:
            answer = await r.json(content_type=None)
        if answer.get("code") not in (0, None):
            print("offer failed:", answer)
            return 2
        sid = answer["sessionid"]
        await pc.setRemoteDescription(RTCSessionDescription(sdp=answer["sdp"], type="answer"))
        await asyncio.sleep(0.5)

        payload = {
            "sessionid": sid, "text": args.text, "type": args.type,
            "interrupt": True, "trace_id": args.trace_id, "kind": args.kind,
        }
        t_post = time.time()
        post_ns = time.monotonic_ns()
        t0 = time.perf_counter()
        async with session.post(args.server + "/human", json=payload) as r:
            ack = await r.json(content_type=None)
        ack_ms = (time.perf_counter() - t0) * 1000
        # Record until 2 s of silence after audio, at least args.max_wait seconds.
        await asyncio.sleep(args.max_wait)
        await pc.close()

        frames = sorted(rec.frames, key=lambda f: f["received_ns"])
        audible = []
        for f in frames:
            if f["first_above"] is not None:
                audible.append(f["received_ns"] + round(f["first_above"] / (f["sample_rate"] or 16000) * 1e9))
        first_frame_s = (frames[0]["received_ns"] - post_ns) / 1e9 if frames else None
        first_audible_s = (audible[0] - post_ns) / 1e9 if audible else None
        last_frame_s = (frames[-1]["received_ns"] - post_ns) / 1e9 if frames else None
        gaps = []
        if audible:
            after = [f for f in frames if f["received_ns"] >= audible[0]]
            diffs = [y["received_ns"] - x["received_ns"] for x, y in zip(after, after[1:])]
            gaps = [round(d / 1e6, 1) for d in diffs if d > 80_000_000]
            max_gap = round(max(diffs) / 1e6, 1) if diffs else 0.0
        else:
            max_gap = None
        result = {
            "server": args.server, "voice": args.voice, "sessionid": sid,
            "text": args.text, "chars": len(args.text), "kind": args.kind,
            "trace_id": args.trace_id, "post_epoch": t_post,
            "human_ack_ms": round(ack_ms, 1), "human_response": ack,
            "pcm_frames": len(frames),
            "pcm_audio_s": round(len(frames) * 0.02, 2) if frames else 0,
            "first_frame_after_post_s": round(first_frame_s, 3) if first_frame_s is not None else None,
            "first_audible_after_post_s": round(first_audible_s, 3) if first_audible_s is not None else None,
            "last_frame_after_post_s": round(last_frame_s, 3) if last_frame_s is not None else None,
            "pcm_gap_max_after_onset_ms": max_gap,
            "pcm_gaps_over_80ms": len(gaps),
            "pcm_gap_over_80ms_ms": gaps,
        }
        (out / "direct_live_result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        (out / "pcm_timing.json").write_text(json.dumps(frames, ensure_ascii=False), encoding="utf-8")
        print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--server", default="https://127.0.0.1:8028")
    ap.add_argument("--text", required=True)
    ap.add_argument("--voice", default="zh_meet_m01")
    ap.add_argument("--kind", default="answer")
    ap.add_argument("--type", dest="type", choices=["echo", "chat"], default="echo",
                    help="echo=直接播报这段文字；chat=走 LLM 回答（验证分句/朗读预算）")
    ap.add_argument("--new-session", action="store_true",
                    help="新建会话，不加入舞台页现有节目")
    ap.add_argument("--trace-id", default=f"direct-live-{int(time.time())}")
    ap.add_argument("--max-wait", type=float, default=12.0)
    ap.add_argument("--out", default="/tmp/perf-e2e/postfix/m01-p192/direct-live")
    args = ap.parse_args()
    return asyncio.run(run(args))


if __name__ == "__main__":
    raise SystemExit(main())
