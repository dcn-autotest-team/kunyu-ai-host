#!/usr/bin/env python3
"""``/api/show/frame/ws`` 30fps 推流的可复现基准（隔离实例，不碰 150 生产）。

用法（在 150 的只读副本上用应用 venv 跑）::

    /root/kunyu-app/venv/bin/python scripts/bench_frame_ws.py --clients 1 --seconds 10
    /root/kunyu-app/venv/bin/python scripts/bench_frame_ws.py --clients 10 --seconds 10

脚本自己起一个子进程服务器（127.0.0.1 随机端口），同进程只做客户端收发（不
解码 JPEG），因此 CPU 采样只覆盖服务端进程：``StageFrameSource.observe`` 的
30fps 编码 + WS 分发，和 150 渲染线程旁路一致。帧由平滑渐变生成（640×360），
不加载图片、不连渲染服务，也不触发任何推理。

输出：每客户端帧间隔 p50/p99、服务端「帧 ts→send」p50/p99、服务端进程 CPU
（核数占比）、每客户端与总带宽。Windows 没有 /proc，CPU 字段为 null。
"""
from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import statistics
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _percentiles(values):
    if not values:
        return {"p50": None, "p99": None, "max": None}
    ordered = sorted(values)
    return {
        "p50": round(ordered[int(0.50 * (len(ordered) - 1))], 2),
        "p99": round(ordered[min(len(ordered) - 1, int(math.ceil(0.99 * len(ordered)) - 1))], 2),
        "max": round(ordered[-1], 2),
    }


def _frames(count: int = 30):
    import numpy as np
    rows, cols = np.indices((360, 640))
    base = np.stack(((rows * 0.5) % 255, (cols * 0.4) % 255, ((rows + cols) * 0.3) % 255), axis=-1)
    # 细噪声把 q72 JPEG 拉到 ≈15KB，接近生产旁路实测 14.7KB。
    noise = (np.random.default_rng(7).random((360, 640, 3)) - 0.5) * 15.0
    out = []
    for i in range(count):
        phase = i / count * 2 * math.pi
        wave = (np.sin((cols / 640.0) * 6.28 + phase) * 40.0)[:, :, None]
        frame = np.clip(base + wave + noise, 0, 255).astype(np.uint8)
        out.append(frame)
    return out


async def _serve(args):
    from aiohttp import web
    from server import frame_source, frame_ws

    source = frame_source.StageFrameSource(fps=30)
    # 只替换本基准子进程的进程级 SOURCE，用于 pick / 编码率计数。
    frame_source.SOURCE = source
    frames = _frames()

    def pick():
        live = source.live()
        if live is None:
            return None
        return live[0], live[1], live[2], "render"

    async def stats(_request):
        return web.json_response({
            "frames_sent": server.frames_sent,
            "ts_sent": getattr(server, "ts_sent", 0),
            "deduped": server.deduped,
            "encoded": source.encoded,
            "normalized": server.fanout.normalized,
            "send_ms": _percentiles(list(server.latencies)),
        })

    app = web.Application()
    server = frame_ws.setup(app, lambda request, ws=False: True, pick,
                            on_client=source.stream)
    app.router.add_get("/bench/stats", stats)
    app.router.add_get("/health", lambda _r: web.json_response({"ok": True}))

    stop = threading.Event()

    def produce():
        i, target = 0, time.monotonic()
        while not stop.is_set():
            target += 1.0 / 30
            delay = target - time.monotonic()
            if delay > 0:
                time.sleep(delay)
            source.observe(frames[i % len(frames)])
            i += 1

    producer = threading.Thread(target=produce, daemon=True)
    producer.start()
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", args.port)
    await site.start()
    Path(args.pidfile).write_text(str(os.getpid()), encoding="ascii")
    try:
        while True:
            await asyncio.sleep(3600)
    finally:
        stop.set()
        producer.join(1)
        await runner.cleanup()


async def _client(url, ready, stop, out):
    import aiohttp
    from aiohttp import WSMsgType
    async with aiohttp.ClientSession() as session:
        ws = await session.ws_connect(url, compress=False)
        out["hello"] = await ws.receive_json()
        ready.set()
        stamps, lags, nbytes, text_bytes = [], [], 0, 0
        text_frames, pending, last_ts, pair_mismatch, ts_regress = 0, [], None, 0, 0
        while not stop.is_set():
            try:
                msg = await asyncio.wait_for(ws.receive(), 0.5)
            except asyncio.TimeoutError:
                continue
            if msg.type == WSMsgType.TEXT:
                text_frames += 1
                text_bytes += len(msg.data.encode("utf-8"))
                try:
                    meta = json.loads(msg.data)
                except Exception:  # noqa: BLE001 - 非 JSON 文本不算帧
                    continue
                ts = meta.get("ts")
                if isinstance(ts, int):
                    if last_ts is not None and ts <= last_ts:
                        ts_regress += 1
                    last_ts = ts
                    pending.append(ts)
                continue
            if msg.type != WSMsgType.BINARY:
                break
            if not pending:
                if text_frames:  # 旧协议没有 ts 帧，不算 1:1 违例
                    pair_mismatch += 1
            else:
                lags.append(time.time() * 1000 - pending.pop(0))
            stamps.append(time.perf_counter())
            nbytes += len(msg.data)
        out["frames"] = len(stamps)
        out["bytes"] = nbytes
        out["text_frames"] = text_frames
        out["text_bytes"] = text_bytes
        out["pair_mismatch"] = pair_mismatch
        out["ts_regress"] = ts_regress
        out["pending_at_stop"] = len(pending)
        out["ts_lag_ms"] = _percentiles(lags)
        out["ts_lag"] = lags
        gaps = [(b - a) * 1000 for a, b in zip(stamps, stamps[1:])]
        out["gaps"] = gaps
        out["inter_ms"] = _percentiles(gaps)
        await ws.close()


def _cpu_seconds(pid):
    try:
        raw = Path("/proc/%d/stat" % int(pid)).read_text(encoding="ascii")
        after_comm = raw.rpartition(")")[2].split()
        ticks = int(after_comm[11]) + int(after_comm[12])  # utime + stime
        return ticks / os.sysconf("SC_CLK_TCK")
    except Exception:  # noqa: BLE001 - 非 Linux / 进程已退出
        return None


async def _wait_health(port, timeout=20.0):
    import aiohttp
    deadline = time.monotonic() + timeout
    async with aiohttp.ClientSession() as session:
        while time.monotonic() < deadline:
            try:
                async with session.get("http://127.0.0.1:%d/health" % port) as resp:
                    if resp.status == 200:
                        return
            except Exception:  # noqa: BLE001
                pass
            await asyncio.sleep(0.1)
    raise RuntimeError("server did not become ready")


async def _run(args):
    import aiohttp
    import subprocess

    tmp = Path(tempfile.mkdtemp(prefix="frame-ws-bench-"))
    pidfile = tmp / "pid"
    port = args.port or int(os.environ.get("FRAME_WS_BENCH_PORT") or 0) or 18129
    env = dict(os.environ, KUNYU_LOG_DIR=str(tmp))
    child = subprocess.Popen(
        [sys.executable, __file__, "--serve", "--port", str(port),
         "--pidfile", str(pidfile)], env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        await _wait_health(port)
        pid = int(pidfile.read_text(encoding="ascii"))
        url = "http://127.0.0.1:%d/api/show/frame/ws" % port
        await asyncio.sleep(args.warmup)
        cpu_before = _cpu_seconds(pid)
        stop = asyncio.Event()
        ready = asyncio.Event()
        outs = [{} for _ in range(args.clients)]
        tasks = [asyncio.create_task(_client(url, ready, stop, out))
                 for out in outs]
        await asyncio.wait_for(ready.wait(), 10)
        started = time.monotonic()
        await asyncio.sleep(args.seconds)
        elapsed = time.monotonic() - started
        stop.set()
        await asyncio.gather(*tasks, return_exceptions=True)
        cpu_after = _cpu_seconds(pid)
        async with aiohttp.ClientSession() as session:
            async with session.get("http://127.0.0.1:%d/bench/stats" % port) as resp:
                server_stats = await resp.json()
        hellos = {json.dumps(out.get("hello"), sort_keys=True) for out in outs}
        frames = [out.get("frames", 0) for out in outs]
        mbps = [out.get("bytes", 0) * 8 / max(elapsed, 0.001) / 1e6 for out in outs]
        text_bytes_total = sum(out.get("text_bytes", 0) for out in outs)
        text_frames_total = sum(out.get("text_frames", 0) for out in outs)
        total_frames = sum(frames)
        lags = [lag for out in outs for lag in out.get("ts_lag", [])]
        result = {
            "clients": args.clients,
            "seconds": round(elapsed, 3),
            "fps_target": 30,
            "hello": sorted(hellos),
            "per_client": {
                "fps": {"p50": round(statistics.median(frames) / elapsed, 2),
                        "min": round(min(frames) / elapsed, 2),
                        "max": round(max(frames) / elapsed, 2)},
                "inter_ms": _percentiles([gap for out in outs
                                          for gap in out.get("gaps", [])]),
                "mbps": {"p50": round(statistics.median(mbps), 3),
                         "min": round(min(mbps), 3), "max": round(max(mbps), 3)},
            },
            "inter_ms_per_client": [out.get("inter_ms") for out in outs],
            "bandwidth_total_mbps": round(sum(mbps), 3),
            "ts": {
                "frames_total": text_frames_total,
                "bytes_total": text_bytes_total,
                "bytes_per_frame": (round(text_bytes_total / total_frames, 1)
                                    if total_frames else None),
                "kbps_total": round(text_bytes_total * 8 / max(elapsed, 0.001) / 1e3, 2),
                "pairs_sent_total": total_frames,
                "pending_at_stop": sum(out.get("pending_at_stop", 0) for out in outs),
                "pair_mismatch": sum(out.get("pair_mismatch", 0) for out in outs),
                "ts_regress": sum(out.get("ts_regress", 0) for out in outs),
                "client_ts_to_recv_ms": _percentiles(lags),
            },
            "server": server_stats,
            "cpu": {
                "cores_pct": (round((cpu_after - cpu_before) / elapsed * 100, 1)
                              if cpu_before is not None and cpu_after is not None
                              else None),
                "machine_pct": (round((cpu_after - cpu_before) / elapsed
                                      / (os.cpu_count() or 1) * 100, 2)
                                if cpu_before is not None and cpu_after is not None
                                else None),
                "cpu_seconds": (round(cpu_after - cpu_before, 2)
                                if cpu_before is not None and cpu_after is not None
                                else None),
            },
        }
    finally:
        child.terminate()
        try:
            child.wait(timeout=5)
        except Exception:  # noqa: BLE001
            child.kill()
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if args.json:
        Path(args.json).write_text(json.dumps(result, ensure_ascii=False, indent=2),
                                   encoding="utf-8")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--serve", action="store_true")
    parser.add_argument("--port", type=int, default=18129)
    parser.add_argument("--clients", type=int, default=1)
    parser.add_argument("--seconds", type=float, default=10)
    parser.add_argument("--warmup", type=float, default=2)
    parser.add_argument("--pidfile", default="")
    parser.add_argument("--json", default="")
    args = parser.parse_args()
    if args.serve:
        asyncio.run(_serve(args))
    else:
        asyncio.run(_run(args))


if __name__ == "__main__":
    main()
