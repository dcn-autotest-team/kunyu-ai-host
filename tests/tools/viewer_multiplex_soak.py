#!/usr/bin/env python3
"""Soak two stage viewers through refresh + console navigation on an isolated app.

This is the acceptance probe for the program/viewer model:

- A and B must share one program/sessionid and one avatar build.
- Both must keep receiving decoded video/audio.
- Refreshing A must not freeze B (viewer-scoped resume).
- Navigating A through console-legacy.html and back must reuse the same program.
- Server must show no avatar rebuild/render stop for those operations.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import time
from pathlib import Path
from typing import Any

from playwright.async_api import async_playwright

ROOT = Path(__file__).resolve().parents[2]

PROBE = """
async () => {
  const out = {
    sessionid: (typeof sessionid !== 'undefined') ? sessionid : null,
    connState: (typeof connState !== 'undefined') ? connState : null,
    pcState: (typeof pc !== 'undefined' && pc) ? pc.connectionState : null,
    lastVideoFrameAt: (typeof lastVideoFrameAt !== 'undefined') ? lastVideoFrameAt : null,
    frameAgeMs: (typeof lastVideoFrameAt !== 'undefined' && lastVideoFrameAt)
      ? Date.now() - lastVideoFrameAt : null,
    videoTime: null, audioTime: null, audioMuted: null,
    video: null, audio: null, starts: window.__starts || 0,
    reconnects: (window.__reconnects || []).slice(-20),
    error: (() => {
      const e = document.getElementById('offerError');
      return e && e.style.display !== 'none' ? e.textContent : null;
    })(),
  };
  try {
    const v = document.getElementById('video');
    out.videoTime = v ? v.currentTime : null;
    out.video = v && v.getVideoPlaybackQuality ? v.getVideoPlaybackQuality() : null;
    const a = document.getElementById('audio');
    out.audioTime = a ? a.currentTime : null;
    out.audioMuted = a ? a.muted : null;
  } catch (e) {}
  try {
    if (typeof pc !== 'undefined' && pc) {
      const stats = await pc.getStats();
      stats.forEach(s => {
        if (s.type === 'inbound-rtp' && s.kind === 'video') {
          out.video = out.video || {};
          out.video.framesDecoded = s.framesDecoded;
          out.video.framesPerSecond = s.framesPerSecond;
          out.video.packetsLost = s.packetsLost;
          out.video.jitter = s.jitter;
        }
        if (s.type === 'inbound-rtp' && s.kind === 'audio') {
          out.audio = out.audio || {};
          out.audio.bytesReceived = s.bytesReceived;
          out.audio.packetsLost = s.packetsLost;
          out.audio.jitter = s.jitter;
        }
      });
    }
  } catch (e) { out.statsError = String(e); }
  return out;
}
"""

INSTRUMENT = """
() => {
  window.__starts = 0;
  window.__reconnects = [];
  if (window.start && !window.__startWrapped) {
    const orig = window.start; window.__startWrapped = true;
    window.start = function () {
      window.__starts += 1; return orig.apply(this, arguments);
    };
  }
  if (window.scheduleAutoReconnect && !window.__reconnectWrapped) {
    const orig = window.scheduleAutoReconnect; window.__reconnectWrapped = true;
    window.scheduleAutoReconnect = function (kind) {
      window.__reconnects.push({at: Date.now(), kind: String(kind || '')});
      return orig.apply(this, arguments);
    };
  }
}
"""


async def snap(page) -> dict[str, Any]:
    try:
        data = await page.evaluate(PROBE)
        data["page_url"] = page.url
        return data
    except Exception as exc:  # noqa: BLE001
        return {"error": f"{type(exc).__name__}: {exc}", "page_url": page.url}


async def wait_ready(page, timeout: float = 20.0) -> dict[str, Any]:
    end = time.monotonic() + timeout
    last = {}
    while time.monotonic() < end:
        last = await snap(page)
        frames = int((last.get("video") or {}).get("framesDecoded") or 0)
        if last.get("connState") == "connected" and last.get("sessionid") and frames > 0:
            return last
        await asyncio.sleep(0.2)
    return last


async def open_stage(context, origin: str):
    page = await context.new_page()
    await page.goto(f"{origin}/index.html?show_control=0", wait_until="domcontentloaded", timeout=30000)
    await page.evaluate(INSTRUMENT)
    await page.evaluate("() => start()")
    return page, await wait_ready(page)


def log_markers(path: Path, offset: int) -> dict[str, Any]:
    if not path.exists():
        return {}
    text = path.read_bytes()[offset:].decode("utf-8", errors="replace")
    lines = text.splitlines()
    return {
        "created": [line for line in lines if "Creating sessionid=" in line],
        "render_stops": [line for line in lines if "render loop stop" in line],
        "viewer_joins": [line for line in lines if "viewer joins program" in line],
        "single_session_closes": [line for line in lines if "Single-session policy" in line],
        "rejects": [line for line in lines if "Rejecting offer" in line],
        "closed_pcs": [line for line in lines if "Connection state is closed" in line],
    }


async def run(origin: str, out: Path, server_log: Path | None, seconds: float) -> dict[str, Any]:
    offset = server_log.stat().st_size if server_log and server_log.exists() else 0
    ev: dict[str, Any] = {"origin": origin, "seconds": seconds,
                          "started_at": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(
            headless=True,
            args=["--no-sandbox", "--disable-dev-shm-usage", "--autoplay-policy=no-user-gesture-required"],
        )
        context = await browser.new_context(ignore_https_errors=True, viewport={"width": 1280, "height": 720})
        await context.add_init_script(INSTRUMENT)

        a, a0 = await open_stage(context, origin)
        b, b0 = await open_stage(context, origin)
        ev["A_first"] = a0
        ev["B_first"] = b0

        samples = []
        t0 = time.monotonic()
        events = {}
        refreshed = switched = False
        while time.monotonic() - t0 < seconds:
            elapsed = time.monotonic() - t0
            a_state, b_state = await snap(a), await snap(b)
            samples.append({"t": round(elapsed, 2), "A": a_state, "B": b_state})
            if not refreshed and elapsed >= seconds / 3:
                events["refresh_start"] = round(elapsed, 2)
                before = a_state
                await a.reload(wait_until="domcontentloaded", timeout=30000)
                await a.evaluate(INSTRUMENT)
                await a.evaluate("() => start()")
                a_after = await wait_ready(a)
                events["refresh"] = {"before": before, "after": a_after,
                                     "session_kept": before.get("sessionid") == a_after.get("sessionid")}
                refreshed = True
            if not switched and elapsed >= 2 * seconds / 3:
                events["console_start"] = round(elapsed, 2)
                before = await snap(a)
                await a.goto(f"{origin}/console-legacy.html", wait_until="domcontentloaded", timeout=30000)
                await asyncio.sleep(2.0)
                await a.goto(f"{origin}/index.html?show_control=0", wait_until="domcontentloaded", timeout=30000)
                await a.evaluate(INSTRUMENT)
                await a.evaluate("() => start()")
                a_after = await wait_ready(a)
                events["console"] = {"before": before, "after": a_after,
                                     "session_kept": before.get("sessionid") == a_after.get("sessionid")}
                switched = True
            await asyncio.sleep(0.5)

        ev["samples"] = samples
        ev["events"] = events
        ev["A_last"] = await snap(a)
        ev["B_last"] = await snap(b)
        await browser.close()

    if server_log and server_log.exists():
        ev["server_markers"] = log_markers(server_log, offset)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(ev, ensure_ascii=False, indent=2), encoding="utf-8")
    return ev


def summarize(ev: dict[str, Any]) -> dict[str, Any]:
    samples = ev["samples"]
    def first_last(page):
        rows = [s[page] for s in samples]
        return rows[0], rows[-1]
    a_first, a_last = first_last("A")
    b_first, b_last = first_last("B")
    def delta(first, last):
        f0 = int((first.get("video") or {}).get("framesDecoded") or 0)
        f1 = int((last.get("video") or {}).get("framesDecoded") or 0)
        return {"frames_delta": f1 - f0,
                "audio_bytes_delta": int((last.get("audio") or {}).get("bytesReceived") or 0)
                - int((first.get("audio") or {}).get("bytesReceived") or 0)}
    return {
        "A_session": a_first.get("sessionid"),
        "B_session": b_first.get("sessionid"),
        "same_session": a_first.get("sessionid") == b_first.get("sessionid"),
        "refresh": ev["events"].get("refresh"),
        "console": ev["events"].get("console"),
        "A_progress": delta(a_first, a_last),
        "B_progress": delta(b_first, b_last),
        "A_last": {k: a_last.get(k) for k in ("connState", "frameAgeMs", "videoTime", "audioTime", "audioMuted")},
        "B_last": {k: b_last.get(k) for k in ("connState", "frameAgeMs", "videoTime", "audioTime", "audioMuted")},
        "markers": {k: len(v) for k, v in (ev.get("server_markers") or {}).items()},
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--origin", default="https://127.0.0.1:8016")
    parser.add_argument("--out", default=str(ROOT / "tests/baseline/gates/VIEWER-CHURN-20261207/multiplex-soak.json"))
    parser.add_argument("--server-log", default="")
    parser.add_argument("--seconds", type=float, default=30.0)
    args = parser.parse_args()
    ev = asyncio.run(run(args.origin.rstrip("/"), Path(args.out),
                         Path(args.server_log) if args.server_log else None, args.seconds))
    print(json.dumps(summarize(ev), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
