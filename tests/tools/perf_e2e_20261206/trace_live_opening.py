"""Trace an uncached meeting opening on a loopback-only app with its own data.

Use the same host and venv for `serve` and `receive`. Their monotonic clocks
share an origin. The probe leaves the TTS/render requests and media untouched.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import io
import json
import os
import sys
import threading
import time
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
ORIGIN = "https://127.0.0.1:8017"
ISOLATED_TTS = "http://127.0.0.1:18818"
WARMUP_TEXT = "今天我们讨论项目交付、风险控制和下一步排期。"
AGENDA = [{"title": title, "minutes": 1} for title in ("项目进展", "联调风险", "行动确认")]


def serve(directory: Path, codec_frames: int | None, reserve: float | None,
          warm_resampler: bool, isolated_tts: bool):
    import shutil

    import numpy as np
    import requests
    import yaml
    from aiohttp import web
    from dotenv import dotenv_values

    runtime = directory / "runtime"
    evidence = directory / "evidence"
    runtime.mkdir(parents=True, exist_ok=True)
    evidence.mkdir(exist_ok=True)
    (runtime / "data/avatars").mkdir(parents=True, exist_ok=True)
    settings = yaml.safe_load((ROOT / "config.yaml").read_text())
    if isolated_tts:
        settings["TTS_SERVER"] = ISOLATED_TTS
    if codec_frames is not None:
        settings["omni_tts_initial_codec_chunk_frames"] = codec_frames
    avatar = settings["avatar_id"]
    for link, target in ((runtime / "web", ROOT / "web"),
                         (runtime / "data/avatars" / avatar, ROOT / "data/avatars" / avatar)):
        if not link.is_symlink():
            link.symlink_to(target, target_is_directory=True)
    cache = runtime / "meeting_host/cache"
    avatar_cache = cache / "clips" / avatar
    if not avatar_cache.exists():
        shutil.copytree(ROOT / "meeting_host/cache/clips" / avatar, avatar_cache)
    cfg = runtime / "config.yaml"
    cfg.write_text(yaml.safe_dump(settings, allow_unicode=True))
    env = {key: val for key, val in dotenv_values(ROOT / ".env").items()
           if val is not None and (key.startswith(("REMOTE_RENDER_", "HOST_", "OMNI_TTS_"))
                                   or key in ("MAGPIE_BASE_URL", "LLM_DISABLE_THINKING"))}
    env.update(HOST_FIXED_CACHE="1", HOST_FIXED_CACHE_DIR=str(cache),
               HOST_FIXED_CACHE_KINDS="closing,advance,time_check,prompt,answer",
               HOST_TRACE_DIR=str(evidence / "traces"), HOST_TRACE_JSONL="1",
               HOST_SERVER_URL=ORIGIN, HOST_MINUTES_DIR="meeting_host/minutes",
               KB_DIR="meeting_host/kb", KUNYU_LOG_DIR=str(evidence / "logs"),
               KUNYU_TTS_WARMUP="0", TORCH_DEVICE_BACKEND_AUTOLOAD="0")
    if reserve is not None:
        env["REMOTE_RENDER_AUDIO_FIRST_STARTUP_RESERVE_LONG"] = str(reserve)
    os.environ.update(env)
    os.chdir(runtime)
    sys.path.insert(0, str(ROOT))
    from utils import trace
    from tts.omnitts import OmniTTS, resampy
    import app

    warmup_ms = None
    if warm_resampler:
        start = time.monotonic_ns()
        resampy.resample(np.zeros(30720, dtype=np.float32), 24000, 16000)
        warmup_ms = (time.monotonic_ns() - start) / 1e6

    provenance = {"boot_id": Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
                  "origin": ORIGIN, "avatar": avatar, "voice": settings["REF_FILE"],
                  "tts_server": settings["TTS_SERVER"], "isolated_tts": isolated_tts,
                  "codec_frames": settings["omni_tts_initial_codec_chunk_frames"],
                  "prebuffer_s": settings["omni_tts_prebuffer_sec"],
                  "cache_kinds": env["HOST_FIXED_CACHE_KINDS"], "local_tts_warmup": False,
                  "local_resampler_warmup_ms": warmup_ms,
                  "render": {k: v for k, v in env.items() if k.startswith("REMOTE_RENDER_")},
                  "sha256": {p: hashlib.sha256((ROOT / p).read_bytes()).hexdigest()
                             for p in ("app.py", "avatars/remote_m150_avatar.py", "tts/omnitts.py", "server/webrtc.py")}}
    (evidence / "provenance.json").write_text(json.dumps(provenance, indent=2) + "\n")

    # Insert clock samples at the call sites. Only record the diagnostic process.
    original_event = trace.event

    def timed_event(name, *args, **fields):
        fields["mono_ns"] = time.monotonic_ns()
        fields["epoch_ns"] = time.time_ns()
        return original_event(name, *args, **fields)

    trace.event = timed_event
    tts_context = threading.local()
    original_speak = OmniTTS.txt_to_audio
    original_decode = OmniTTS._iter_pcm16k
    original_post = requests.post
    original_resample = resampy.resample

    def resample(*args, **kwargs):
        line_id = (getattr(tts_context, "meta", None) or {}).get("_trace_id")
        if not line_id:
            return original_resample(*args, **kwargs)
        trace.event("tts_resample_begin", trace_id=line_id)
        result = original_resample(*args, **kwargs)
        trace.event("tts_resample_end", trace_id=line_id, samples=result.size)
        return result

    def speak(plugin, message):
        tts_context.meta = message[1]
        try:
            return original_speak(plugin, message)
        finally:
            tts_context.meta = None

    def decode(plugin, stream):
        meta = getattr(tts_context, "meta", None) or {}
        samples = 0
        for block in original_decode(plugin, stream):
            onset = np.flatnonzero(np.abs(block) >= .005)
            trace.event("tts_decoded_block", trace_id=meta.get("_trace_id"),
                        samples=block.size, sample_offset=samples,
                        first_above=int(onset[0]) if onset.size else None)
            samples += block.size
            yield block

    def post(url, *args, **kwargs):
        if url == settings["render_url"].rstrip("/") + "/render":
            line_id = trace.current_line()
            start_frame = (kwargs.get("headers") or {}).get("X-Render-Start-Frame")
            trace.event("render_http_sent", trace_id=line_id, start_frame=start_frame)
            response = original_post(url, *args, **kwargs)
            trace.event("render_http_received", trace_id=line_id, start_frame=start_frame,
                        status=response.status_code, size=len(response.content))
            return response
        meta = getattr(tts_context, "meta", None) or {}
        if not meta.get("_trace_id") or url != settings["TTS_SERVER"].rstrip("/") + "/v1/audio/speech":
            return original_post(url, *args, **kwargs)
        line_id = meta["_trace_id"]
        body = kwargs.get("json") or {}
        trace.event("tts_http_sent", trace_id=line_id, voice=body.get("voice"),
                    codec_frames=body.get("initial_codec_chunk_frames"), format=body.get("response_format"))
        response = original_post(url, *args, **kwargs)
        trace.event("tts_http_headers", trace_id=line_id, status=response.status_code,
                    request_id=response.headers.get("x-request-id"),
                    content_type=response.headers.get("content-type"))
        original_iter = response.iter_content

        def chunks(*args, **kwargs):
            try:
                for index, chunk in enumerate(original_iter(*args, **kwargs)):
                    trace.event("tts_http_chunk", trace_id=line_id, index=index,
                                size=len(chunk), riff=chunk.startswith(b"RIFF"))
                    yield chunk
            finally:
                trace.event("tts_http_stream_end", trace_id=line_id)

        response.iter_content = chunks
        return response

    OmniTTS.txt_to_audio = speak
    OmniTTS._iter_pcm16k = decode
    if isolated_tts:
        def report_fallback(plugin, message):
            trace.event("isolated_tts_failed", trace_id=message[1].get("_trace_id"))

        OmniTTS._use_fallback = report_fallback
    resampy.resample = resample
    requests.post = post
    original_site = web.TCPSite
    web.TCPSite = lambda runner, _host, port, **kwargs: original_site(runner, "127.0.0.1", port, **kwargs)
    sys.argv = [str(ROOT / "app.py"), "--config", str(cfg), "--listenport", "8017"]
    app.main()


async def periodic_warmup(session, body, interval, ready, stop, records):
    """Mirror the app's complete-then-sleep cycle on the isolated TTS only."""
    while not stop.is_set():
        request = {"interval_s": interval, "post_ns": time.monotonic_ns(), "chunks": []}
        records.append(request)
        try:
            async with session.post(ISOLATED_TTS + "/v1/audio/speech", json=body) as response:
                request["http_status"] = response.status
                request["headers_ns"] = time.monotonic_ns()
                response.raise_for_status()
                ready.set()
                async for chunk, _ in response.content.iter_chunks():
                    if chunk:
                        request["chunks"].append({"size": len(chunk), "mono_ns": time.monotonic_ns(),
                                                  "riff": chunk.startswith(b"RIFF")})
            if sum(c["size"] for c in request["chunks"]) <= 44:
                raise RuntimeError("Warmup produced no PCM")
        finally:
            request["finish_ns"] = time.monotonic_ns()
        try:
            await asyncio.wait_for(stop.wait(), timeout=interval)
        except asyncio.TimeoutError:
            continue


async def receive(directory: Path, count: int, idle_sec: float, compare_warmup: bool):
    import aiohttp
    from aiortc import RTCConfiguration, RTCPeerConnection, RTCSessionDescription

    sys.path.insert(0, str(ROOT))
    from tests.tools.run_host_scenario import Recorder

    output = directory / "evidence"
    provenance = json.loads((output / "provenance.json").read_text())
    if provenance["boot_id"] != Path("/proc/sys/kernel/random/boot_id").read_text().strip():
        raise RuntimeError("App and receiver must use the same Linux boot")
    if compare_warmup and provenance.get("tts_server") != ISOLATED_TTS:
        raise ValueError("The comparison requires `serve --isolated-tts`")
    if compare_warmup and (count < 4 or count % 4):
        raise ValueError("Use a multiple of four for the alternating comparison")
    warmup_body = dict(input=WARMUP_TEXT, voice=provenance["voice"], response_format="wav",
                       speed=1.0, language="Chinese", task_type="Base", stream=True,
                       stream_format="audio", initial_codec_chunk_frames=provenance["codec_frames"])
    wav = io.BytesIO()
    with wave.open(wav, "wb") as stream:
        stream.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        stream.writeframes(bytes(16000 * 2 * 2))

    async with aiohttp.ClientSession(connector=aiohttp.TCPConnector(ssl=False),
                                     timeout=aiohttp.ClientTimeout(total=40)) as session:
        for idx in range(1, count + 1):
            # Read-only checks on the services that share TTS/render capacity.
            for port in (8010, 8015):
                async with session.get(f"https://127.0.0.1:{port}/api/host/status") as response:
                    status = (await response.json())["data"]
                    if status["running"] or (status.get("brain") or {}).get("state") in ("discussing", "closing"):
                        raise RuntimeError(f"Port {port} has an active meeting")
            meeting_id = f"opening-{int(time.time())}-{idx}"
            rec = Recorder(capture_pcm_timing=True)
            pc = RTCPeerConnection(RTCConfiguration(iceServers=[]))
            pc.addTransceiver("video", direction="recvonly")
            pc.addTransceiver("audio", direction="recvonly")
            channel = pc.createDataChannel("chat")
            channel_ready, video_ready, ended = asyncio.Event(), asyncio.Event(), asyncio.Event()
            consumers = []
            markers = []
            warmups = []
            scheduled = []
            stop_warmup = asyncio.Event()
            workload = ("single", "periodic", "periodic", "single")[(idx - 1) % 4] if compare_warmup else "normal"
            bundle = dict(meeting_id=meeting_id, sample=idx, workload=workload,
                          markers=markers, pcm=rec.pcm_timing, warmups=warmups)
            feed_started = False

            @channel.on("open")
            def on_open():
                channel_ready.set()

            @channel.on("message")
            def on_message(message):
                now = time.monotonic_ns()
                event = json.loads(message)
                if (not isinstance(event, dict) or event.get("kind") != "opening"
                        or event.get("status") not in ("start", "end")):
                    return
                markers.append(dict(status=event["status"], trace_id=event.get("_trace_id"), mono_ns=now))
                if event["status"] == "end":
                    ended.set()

            @pc.on("track")
            def on_track(track):
                async def consume():
                    while True:
                        frame = await track.recv()
                        if track.kind == "audio":
                            rec.add(frame)
                        else:
                            video_ready.set()

                consumers.append(asyncio.create_task(consume()))

            try:
                await pc.setLocalDescription(await pc.createOffer())
                async with session.post(ORIGIN + "/offer", json={"sdp": pc.localDescription.sdp,
                        "type": "offer", "refaudio": provenance["voice"]}) as response:
                    response.raise_for_status()
                    answer = await response.json()
                await pc.setRemoteDescription(RTCSessionDescription(sdp=answer["sdp"], type="answer"))
                await asyncio.wait_for(asyncio.gather(channel_ready.wait(), video_ready.wait()), timeout=10)
                await asyncio.sleep(.3)
                form = aiohttp.FormData()
                form.add_field("sessionid", answer["sessionid"])
                form.add_field("meeting_id", meeting_id)
                form.add_field("agenda", json.dumps(AGENDA, ensure_ascii=False))
                form.add_field("file", wav.getvalue(), filename="silence.wav", content_type="audio/wav")
                if workload == "periodic":
                    for interval in (4, 8):
                        ready = asyncio.Event()
                        task = asyncio.create_task(periodic_warmup(session, warmup_body, interval,
                                                                  ready, stop_warmup, warmups))
                        scheduled.append(task)
                        await asyncio.wait_for(ready.wait(), timeout=5)
                        await asyncio.sleep(.06)
                bundle.update(session_id=answer["sessionid"], feed_ns=time.monotonic_ns(),
                              feed_epoch_ns=time.time_ns())
                feed_started = True
                async with session.post(ORIGIN + "/api/host/feed", data=form) as response:
                    response.raise_for_status()
                    feed = await response.json()
                    if feed.get("code") != 0:
                        raise RuntimeError(f"Feed failed: {feed.get('code')}")
                bundle["feed_ack_ns"] = time.monotonic_ns()
                await asyncio.wait_for(ended.wait(), timeout=30)
                await asyncio.sleep(.22)
                async with session.get(ORIGIN + "/api/host/status") as response:
                    data = (await response.json())["data"]
                bundle["health"] = {k: data.get(k) for k in ("tts_error", "render_error", "render_audio_only", "asr_error")}
            except (aiohttp.ClientError, asyncio.TimeoutError, RuntimeError) as exc:
                bundle["failure"] = f"{type(exc).__name__}: {exc}"
            finally:
                stop_warmup.set()
                bundle["pcm"] = list(rec.pcm_timing)
                try:
                    if feed_started:
                        async with session.post(ORIGIN + "/api/host/stop", json={}) as response:
                            response.raise_for_status()
                            await response.read()
                finally:
                    await pc.close()
                    for task in consumers:
                        task.cancel()
                    await asyncio.gather(*consumers, return_exceptions=True)
                    # Drain active streams before the next single-request sample.
                    warmup_results = await asyncio.gather(*scheduled, return_exceptions=True)
                    bundle["warmup_errors"] = [repr(result) for result in warmup_results
                                               if isinstance(result, Exception)]
                    (output / f"{meeting_id}.json").write_text(json.dumps(bundle, ensure_ascii=False) + "\n")
                    print(meeting_id, workload, bundle.get("failure", "captured"),
                          len(bundle["pcm"]), "PCM frames", flush=True)
            if idx < count:
                await asyncio.sleep(idle_sec)


def summarize(directory: Path):
    evidence = directory / "evidence"
    rows = []
    for path in sorted(evidence.glob("opening-*.json")):
        capture = json.loads(path.read_text())
        labels = dict(meeting_id=capture["meeting_id"], sample=capture.get("sample"),
                      workload=capture.get("workload", "normal"), receiver=path.name)
        if capture.get("failure"):
            rows.append({**labels, "failure": capture["failure"]})
            continue
        start, end = capture["markers"]
        assert start["status"] == "start" and end["status"] == "end"
        assert start["trace_id"] and start["trace_id"] == end["trace_id"]
        trace_path, = (evidence / "traces").glob(f"{capture['meeting_id']}_*.jsonl")
        events = [json.loads(line) for line in trace_path.read_text().splitlines()]
        line = [e for e in events if e.get("trace_id") == start["trace_id"]]
        audio_chunks = [e for e in line if e["name"] == "tts_http_chunk"
                        and (not e["riff"] or e["size"] > 44)]

        def stage(name, required=True):
            event = next((e for e in line if e["name"] == name), None)
            if required and event is None:
                raise ValueError(f"{capture['meeting_id']} missing {name}")
            return event["mono_ns"] if event else None

        feed = capture["feed_ns"]
        sent = stage("tts_http_sent")
        payload = audio_chunks[0]["mono_ns"]
        dec = stage("tts_decoded_block")
        pcm_out = stage("tts_first_sound")
        pacer = stage("audio_pacer_start")
        track = stage("webrtc_audio_start")
        frames = [f for f in capture["pcm"] if track <= f["received_ns"] <= end["mono_ns"] + 220_000_000]
        first = next(f for f in frames if f["first_above_threshold_sample"] is not None)
        consecutive = [(a, b) for a, b in zip(frames, frames[1:])
                       if a["received_ns"] >= first["received_ns"]]
        gaps = [(b["received_ns"] - a["received_ns"]) / 1e6 for a, b in consecutive]
        resample_begin = stage("tts_resample_begin", required=False)
        resample_end = stage("tts_resample_end", required=False)
        assert feed <= sent <= payload <= dec <= pcm_out <= pacer <= track <= first["received_ns"]

        def ms(start_ns, end_ns):
            return round((end_ns - start_ns) / 1e6, 2)

        warmups = capture.get("warmups", [])
        opening_inflight = sum(r["post_ns"] <= sent < r["finish_ns"] for r in warmups)
        if labels["workload"] == "periodic" and opening_inflight != 2:
            raise ValueError(f"{capture['meeting_id']} expected two warmups in flight")
        rows.append({
            **labels, "trace_id": start["trace_id"],
            "tts_start_epoch_ns": next(e["epoch_ns"] for e in line if e["name"] == "tts_http_sent"),
            "warmups_inflight_at_opening": opening_inflight,
            "warmup_requests": len(warmups), "warmup_errors": capture.get("warmup_errors", []),
            "feed_to_tts_post_ms": ms(feed, sent),
            "tts_post_to_http_headers_ms": ms(sent, stage("tts_http_headers")),
            "tts_post_to_first_payload_ms": ms(sent, payload),
            "payload_to_decode_ms": ms(payload, dec),
            "first_resample_ms": ms(resample_begin, resample_end) if resample_end else None,
            "decode_to_first_pcm_queued_ms": ms(dec, pcm_out),
            "pcm_queued_to_pacer_ms": ms(pcm_out, pacer),
            "pacer_to_webrtc_track_ms": ms(pacer, track),
            "first_render_http_ms": ms(stage("render_http_sent"), stage("render_http_received")),
            "video_push_minus_audio_track_ms": ms(track, stage("render_first_video")),
            "track_to_first_audible_frame_ms": ms(track, first["received_ns"]),
            "feed_to_first_audible_frame_ms": ms(feed, first["received_ns"]),
            "first_threshold_sample_in_frame_ms": round(1000 * first["first_above_threshold_sample"] / first["sample_rate"], 2),
            "first_audible_rtp_pts": first["pts"],
            "pcm_max_interframe_ms": round(max(gaps, default=0), 2),
            "pcm_interframe_over_80ms": [round(gap, 2) for gap in gaps if gap > 80],
            "pcm_gaps": [{"from_ms_after_feed": ms(feed, a["received_ns"]),
                          "to_ms_after_feed": ms(feed, b["received_ns"]),
                          "rtp_pts_before": a["pts"], "rtp_pts_after": b["pts"],
                          "received_gap_ms": round(gap, 2)}
                         for (a, b), gap in zip(consecutive, gaps) if gap > 80],
            "chunks": [{"ms_after_tts_post": ms(sent, e["mono_ns"]), "bytes": e["size"],
                        "wav_header": e["riff"]} for e in line if e["name"] == "tts_http_chunk"],
            "trace": str(trace_path.relative_to(evidence)), "health": capture["health"],
        })
    if not rows:
        raise ValueError(f"No opening captures under {evidence}")
    (evidence / "aligned.json").write_text(json.dumps(rows, ensure_ascii=False, indent=2) + "\n")
    for row in rows:
        if row.get("failure"):
            print(row["meeting_id"], row["workload"], row["failure"])
            continue
        print(row["meeting_id"], row["workload"], row["feed_to_first_audible_frame_ms"],
              "ms to audible frame, gaps:", row["pcm_interframe_over_80ms"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("serve", "receive", "summarize"))
    parser.add_argument("directory", type=Path)
    parser.add_argument("--count", type=int, default=6)
    parser.add_argument("--idle-sec", type=float, default=5.0)
    parser.add_argument("--codec-frames", type=int)
    parser.add_argument("--reserve", type=float)
    parser.add_argument("--warm-resampler", action="store_true")
    parser.add_argument("--isolated-tts", action="store_true", help="Route the isolated app to TTS on 18818")
    parser.add_argument("--compare-warmup", action="store_true", help="Alternate single and two-keep-warm workloads")
    args = parser.parse_args()
    directory = args.directory.resolve()
    if args.mode == "serve":
        serve(directory, args.codec_frames, args.reserve, args.warm_resampler, args.isolated_tts)
    elif args.mode == "receive":
        asyncio.run(receive(directory, args.count, args.idle_sec, args.compare_warmup))
    else:
        summarize(directory)


if __name__ == "__main__":
    main()
