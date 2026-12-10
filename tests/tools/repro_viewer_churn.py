#!/usr/bin/env python3
"""Reproduce page churn against one app: second Index, refresh, console switch.

Read-only with respect to code: it only opens browser pages and reads client
state.  Point it at an isolated app (8017/8016), never at a live 8010 meeting.

    venv/bin/python tests/tools/repro_viewer_churn.py \
        --origin https://127.0.0.1:8017 --out tests/baseline/gates/VIEWER-CHURN-20261207/old.json

The value of this probe is the session identity, not wall-clock speed: in the
old model every new page gets a new `sessionid` because /offer recreates the
avatar.  A fixed model keeps the same `sessionid` and only swaps the viewer.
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

PAGE_PROBE = """
() => {
  const video = document.getElementById('video');
  const quality = video && video.getVideoPlaybackQuality
    ? video.getVideoPlaybackQuality() : {};
  let ice = null;
  try {
    ice = pc ? pc.iceConnectionState : null;
  } catch (e) {}
    return {
    t: Date.now(),
    sessionid: (typeof sessionid !== 'undefined') ? sessionid : null,
    connState: (typeof connState !== 'undefined') ? connState : null,
    pcState: (typeof pc !== 'undefined' && pc) ? pc.connectionState : null,
    iceState: ice,
    lastVideoFrameAt: (typeof lastVideoFrameAt !== 'undefined') ? lastVideoFrameAt : null,
    video: quality,
    starts: window.__reproStarts || 0,
    reconnects: (window.__reproReconnects || []).slice(-20),
    videoTime: (() => { try { return video ? video.currentTime : null; } catch (e) { return null; } })(),
    audioTime: (() => { try { return document.getElementById('audio').currentTime; } catch (e) { return null; } })(),
  };
}
"""

INSTRUMENT = """
() => {
  window.__reproStarts = 0;
  window.__reproReconnects = [];
  if (window.start && !window.__reproStartWrapped) {
    const orig = window.start;
    window.__reproStartWrapped = true;
    window.start = function () {
      window.__reproStarts = (window.__reproStarts || 0) + 1;
      return orig.apply(this, arguments);
    };
  }
  if (window.scheduleAutoReconnect && !window.__reproReconnectWrapped) {
    const orig = window.scheduleAutoReconnect;
    window.__reproReconnectWrapped = true;
    window.scheduleAutoReconnect = function (kind) {
      (window.__reproReconnects || []).push({ at: Date.now(), kind: String(kind || '') });
      return orig.apply(this, arguments);
    };
  }
}
"""


async def snapshot(page) -> dict[str, Any]:
    try:
        data = await page.evaluate(PAGE_PROBE)
        data["page_url"] = page.url
        return data
    except Exception as exc:  # noqa: BLE001
        return {"error": f"{type(exc).__name__}: {exc}", "page_url": page.url}


async def wait_connected(page, timeout: float = 30.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    last = {}
    while time.monotonic() < deadline:
        last = await snapshot(page)
        if last.get("connState") == "connected" and last.get("sessionid"):
            frames = int((last.get("video") or {}).get("totalVideoFrames") or 0)
            if frames > 0 or last.get("lastVideoFrameAt"):
                return last
        await asyncio.sleep(0.2)
    return last


async def connect(page) -> dict[str, Any]:
    await page.evaluate(INSTRUMENT)
    await page.evaluate("() => { try { start(); } catch (e) { throw e; } }")
    return await wait_connected(page)


def server_log_counts(path: Path | None, offset: int) -> dict[str, Any]:
    """Count build/close markers in the log bytes written after `offset`."""
    if path is None:
        return {}
    if not path.exists():
        return {"path": str(path), "missing": True}
    created, closes, rejected = [], [], []
    try:
        text = path.read_bytes()[offset:].decode("utf-8", errors="replace")
        for line in text.splitlines():
            if "Creating sessionid=" in line:
                created.append(line.split("Creating sessionid=", 1)[1].split(",", 1)[0])
            elif "Single-session policy" in line:
                closes.append(line)
            elif "Rejecting offer" in line or "Rejecting whep" in line:
                rejected.append(line)
    except Exception as exc:  # noqa: BLE001
        return {"path": str(path), "error": f"{type(exc).__name__}: {exc}"}
    return {"path": str(path), "created": created, "single_session_closes": len(closes),
            "rejected": len(rejected), "created_count": len(created)}


async def run(origin: str, out: Path, hold_seconds: float, server_log: Path | None) -> dict[str, Any]:
    started_wall = time.time()
    log_offset = server_log.stat().st_size if server_log and server_log.exists() else 0
    evidence: dict[str, Any] = {
        "origin": origin,
        "started_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "notes": "old model: new page/refresh rebuilds avatar; sessionid changes",
        "server_log": str(server_log) if server_log else None,
    }
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(
            headless=True,
            args=["--no-sandbox", "--disable-dev-shm-usage", "--autoplay-policy=no-user-gesture-required"],
        )
        context = await browser.new_context(ignore_https_errors=True, viewport={"width": 1280, "height": 720})
        await context.add_init_script(INSTRUMENT)

        a = await context.new_page()
        await a.goto(f"{origin}/index.html?show_control=0", wait_until="domcontentloaded", timeout=30000)
        evidence["A_first"] = await connect(a)
        evidence["A_first"]["label"] = "A after first connect"

        # 1) second Index page: old policy closes A's session / A auto-reconnects.
        b = await context.new_page()
        await b.goto(f"{origin}/index.html?show_control=0", wait_until="domcontentloaded", timeout=30000)
        evidence["B_connect"] = await connect(b)
        evidence["B_connect"]["label"] = "B first connect"
        await asyncio.sleep(2.0)
        evidence["A_after_second_page_2s"] = await snapshot(a)
        evidence["A_after_second_page_2s"]["label"] = "A 2s after second page"
        evidence["B_after_second_page_2s"] = await snapshot(b)

        # Watch the ping-pong for a while: both pages keep trying to own one session.
        samples = []
        for _ in range(int(hold_seconds * 2)):
            samples.append({
                "t": round(time.monotonic(), 3),
                "A": await snapshot(a),
                "B": await snapshot(b),
            })
            await asyncio.sleep(0.5)
        evidence["ping_pong_samples"] = samples

        # 2) refresh A: how long until the picture returns and does sessionid survive?
        a_before = await snapshot(a)
        t0 = time.monotonic()
        await a.reload(wait_until="domcontentloaded", timeout=30000)
        first_ready = await connect(a)
        evidence["A_refresh"] = {
            "before": a_before,
            "first_ready": first_ready,
            "seconds_to_connected": round(time.monotonic() - t0, 3),
            "session_kept": a_before.get("sessionid") == first_ready.get("sessionid"),
        }

        # 3) switch to console in the same tab, then back to the stage page.
        a_before_console = await snapshot(a)
        t0 = time.monotonic()
        await a.goto(f"{origin}/console-legacy.html", wait_until="domcontentloaded", timeout=30000)
        await asyncio.sleep(2.0)
        await a.goto(f"{origin}/index.html?show_control=0", wait_until="domcontentloaded", timeout=30000)
        after_console = await connect(a)
        evidence["A_console_switch"] = {
            "before": a_before_console,
            "after": after_console,
            "seconds_to_connected": round(time.monotonic() - t0, 3),
            "session_kept": a_before_console.get("sessionid") == after_console.get("sessionid"),
        }

        # Let the browser close its PeerConnections and the app write cleanup
        # lines before counting server-side rebuilds.
        await asyncio.sleep(1.0)
        await browser.close()

    await asyncio.sleep(1.0)
    evidence["server_counts"] = server_log_counts(server_log, log_offset)
    evidence["wall_seconds"] = round(time.time() - started_wall, 3)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
    return evidence


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--origin", default="https://127.0.0.1:8017")
    parser.add_argument("--out", default=str(ROOT / "tests/baseline/gates/VIEWER-CHURN-20261207/old.json"))
    parser.add_argument("--hold-seconds", type=float, default=8.0)
    parser.add_argument("--server-log", default="")
    args = parser.parse_args()
    log = Path(args.server_log) if args.server_log else None
    evidence = asyncio.run(run(args.origin.rstrip("/"), Path(args.out), args.hold_seconds, log))
    print(json.dumps({
        "origin": evidence["origin"],
        "A_session": evidence["A_first"].get("sessionid"),
        "B_session": evidence["B_connect"].get("sessionid"),
        "A_after_second_page": evidence["A_after_second_page_2s"].get("connState"),
        "A_refresh_seconds": evidence["A_refresh"]["seconds_to_connected"],
        "A_refresh_session_kept": evidence["A_refresh"]["session_kept"],
        "A_console_seconds": evidence["A_console_switch"]["seconds_to_connected"],
        "A_console_session_kept": evidence["A_console_switch"]["session_kept"],
        "server_counts": {k: v for k, v in (evidence.get("server_counts") or {}).items()
                          if k in ("created_count", "single_session_closes", "rejected")},
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
