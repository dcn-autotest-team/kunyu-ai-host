#!/usr/bin/env python3
"""Reproduce a stage-page refresh while a playback-only meeting is speaking.

The meeting is bound to the page's WebRTC sessionid.  In the old model a
refresh destroys that avatar session and creates a new one; the new page does
not rebind the running meeting, so TTS/render no longer has a target.  In the
fixed model the runtime keeps the same sessionid and only the viewer changes.

Run against an isolated app only (8017/8016), never a live 8010 meeting.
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
() => {
  const v = document.getElementById('video');
  const q = v && v.getVideoPlaybackQuality ? v.getVideoPlaybackQuality() : {};
  return {
    sessionid: (typeof sessionid !== 'undefined') ? sessionid : null,
    connState: (typeof connState !== 'undefined') ? connState : null,
    pcState: (typeof pc !== 'undefined' && pc) ? pc.connectionState : null,
    lastVideoFrameAt: (typeof lastVideoFrameAt !== 'undefined') ? lastVideoFrameAt : null,
    video: q,
    audioTime: (() => { try { return document.getElementById('audio').currentTime; } catch (e) { return null; } })(),
    error: (() => { const e = document.getElementById('offerError'); return e && e.style.display !== 'none' ? e.textContent : null; })(),
  };
}
"""

INSTRUMENT = """
() => {
  window.__starts = 0;
  window.__reconnects = [];
  if (window.start && !window.__startWrapped) {
    const orig = window.start; window.__startWrapped = true;
    window.start = function () { window.__starts += 1; return orig.apply(this, arguments); };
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


async def api(page, path: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    text = await page.evaluate(
        """async ({path, payload}) => {
          const r = await fetch(path, {
            method: payload === null ? 'GET' : 'POST',
            cache: 'no-store',
            headers: payload === null ? {} : {'Content-Type': 'application/json'},
            body: payload === null ? undefined : JSON.stringify(payload),
          });
          let body = null;
          try { body = await r.json(); } catch (e) { body = null; }
          return JSON.stringify({status: r.status, body});
        }""",
        {"path": path, "payload": payload},
    )
    return json.loads(text)


async def snapshot(page) -> dict[str, Any]:
    try:
        data = await page.evaluate(PROBE)
        data["starts"] = await page.evaluate("() => window.__starts || 0")
        data["reconnects"] = await page.evaluate("() => (window.__reconnects || []).slice(-20)")
        return data
    except Exception as exc:  # noqa: BLE001
        return {"error": f"{type(exc).__name__}: {exc}"}


async def wait_connected(page, timeout: float = 25.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    last = {}
    while time.monotonic() < deadline:
        last = await snapshot(page)
        if last.get("connState") == "connected" and last.get("sessionid"):
            q = last.get("video") or {}
            if int(q.get("totalVideoFrames") or 0) > 0 or last.get("lastVideoFrameAt"):
                return last
        await asyncio.sleep(0.2)
    return last


async def meeting_status(page) -> dict[str, Any]:
    body = await api(page, "/api/host/status")
    data = (body.get("body") or {}).get("data") or {}
    brain = data.get("brain") or {}
    return {
        "running": data.get("running"),
        "sessionid": data.get("sessionid"),
        "brain_sessionid": brain.get("sessionid"),
        "state": brain.get("state"),
        "speaking": brain.get("speaking"),
        "host_log": len(brain.get("host_log") or []),
        "transcript": len(brain.get("transcript") or []),
        "render_error": data.get("render_error"),
        "tts_error": data.get("tts_error"),
        "source_frames": data.get("source_frames"),
    }


async def run(origin: str, out: Path, server_log: Path | None, refresh_after: float) -> dict[str, Any]:
    log_offset = server_log.stat().st_size if server_log and server_log.exists() else 0
    ev: dict[str, Any] = {"origin": origin, "started_at": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(
            headless=True,
            args=["--no-sandbox", "--disable-dev-shm-usage", "--autoplay-policy=no-user-gesture-required"],
        )
        context = await browser.new_context(ignore_https_errors=True, viewport={"width": 1280, "height": 720})
        await context.add_init_script(INSTRUMENT)
        page = await context.new_page()
        await page.goto(f"{origin}/index.html?show_control=0", wait_until="domcontentloaded", timeout=30000)
        await page.evaluate(INSTRUMENT)
        await page.evaluate("() => start()")
        ev["page_connect"] = await wait_connected(page)
        sessionid = ev["page_connect"].get("sessionid")

        agenda = [{"title": "进展", "minutes": 1}, {"title": "风险", "minutes": 1}, {"title": "确认", "minutes": 1}]
        started = await api(page, "/api/host/start", {
            "sessionid": sessionid, "agenda": agenda, "mode": "loopback", "capture": "none",
            "meeting_id": "viewer-refresh-repro",
        })
        ev["start"] = started
        await asyncio.sleep(4.0)
        ev["before_speak"] = await meeting_status(page)
        # Force a long line so the refresh lands while the avatar is rendering.
        spoke = await api(page, "/api/host/speak", {"text": "这是一段用于复现刷新中断的长主持词，请保持数字人口型和声音连续。"})
        ev["speak"] = spoke
        await asyncio.sleep(refresh_after)
        ev["before_refresh"] = {"page": await snapshot(page), "meeting": await meeting_status(page)}

        # A second Index page while the meeting is live: the old single-session
        # gate is expected to reject it outright.
        second = await context.new_page()
        await second.goto(f"{origin}/index.html?show_control=0", wait_until="domcontentloaded", timeout=30000)
        await second.evaluate(INSTRUMENT)
        try:
            await second.evaluate("() => start()")
        except Exception as exc:  # noqa: BLE001
            ev["second_page_start_error"] = f"{type(exc).__name__}: {exc}"
        await asyncio.sleep(4.0)
        ev["second_page"] = await snapshot(second)
        ev["first_page_during_second"] = await snapshot(page)
        ev["meeting_during_second"] = await meeting_status(page)
        await second.close()
        await asyncio.sleep(1.0)
        ev["first_page_after_second"] = await snapshot(page)

        t0 = time.monotonic()
        await page.reload(wait_until="domcontentloaded", timeout=30000)
        ev["after_reload_before_start"] = await snapshot(page)
        await page.evaluate(INSTRUMENT)
        try:
            await page.evaluate("() => start()")
            started_error = None
        except Exception as exc:  # noqa: BLE001
            started_error = f"{type(exc).__name__}: {exc}"
        ev["after_refresh_page"] = await wait_connected(page, timeout=25.0)
        ev["after_refresh_seconds"] = round(time.monotonic() - t0, 3)
        ev["after_refresh_start_error"] = started_error
        ev["after_refresh_meeting"] = await meeting_status(page)
        ev["session_kept"] = ev["before_refresh"]["page"].get("sessionid") == ev["after_refresh_page"].get("sessionid")
        ev["brain_kept"] = ev["before_refresh"]["meeting"].get("brain_sessionid") == ev["after_refresh_meeting"].get("brain_sessionid")

        # Speak again: if the meeting is still bound to the destroyed old
        # session, the new page cannot receive this line.
        spoke2 = await api(page, "/api/host/speak", {"text": "刷新之后这句话还能被数字人念出来吗？"})
        ev["speak_after_refresh"] = spoke2
        await asyncio.sleep(4.0)
        ev["after_speak_status"] = await meeting_status(page)
        ev["after_speak_page"] = await snapshot(page)

        await api(page, "/api/host/stop", {})
        await asyncio.sleep(1.0)
        await browser.close()

    await asyncio.sleep(1.0)
    if server_log and server_log.exists():
        text = server_log.read_bytes()[log_offset:].decode("utf-8", errors="replace")
        ev["server_markers"] = {
            "created": [line for line in text.splitlines() if "Creating sessionid=" in line],
            "single_session_closes": [line for line in text.splitlines() if "Single-session policy" in line],
            "render_stops": [line for line in text.splitlines() if "render loop stop" in line],
            "rebinds": [line for line in text.splitlines() if "session rebound" in line],
            "rejects": [line for line in text.splitlines() if "Rejecting offer" in line],
        }
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(ev, ensure_ascii=False, indent=2), encoding="utf-8")
    return ev


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--origin", default="https://127.0.0.1:8017")
    parser.add_argument("--out", default=str(ROOT / "tests/baseline/gates/VIEWER-CHURN-20261207/meeting-refresh-old.json"))
    parser.add_argument("--server-log", default="")
    parser.add_argument("--refresh-after", type=float, default=2.0)
    args = parser.parse_args()
    ev = asyncio.run(run(args.origin.rstrip("/"), Path(args.out),
                         Path(args.server_log) if args.server_log else None,
                         args.refresh_after))
    print(json.dumps({
        "session_before": ev["before_refresh"]["page"].get("sessionid"),
        "session_after": ev["after_refresh_page"].get("sessionid"),
        "session_kept": ev["session_kept"],
        "brain_before": ev["before_refresh"]["meeting"].get("brain_sessionid"),
        "brain_after": ev["after_refresh_meeting"].get("brain_sessionid"),
        "brain_kept": ev["brain_kept"],
        "refresh_seconds": ev["after_refresh_seconds"],
        "after_refresh_conn": ev["after_refresh_page"].get("connState"),
        "after_refresh_error": ev["after_refresh_page"].get("error") or ev["after_refresh_start_error"],
        "speak_after_refresh": ev["speak_after_refresh"],
        "after_speak_state": ev["after_speak_status"].get("state"),
        "after_speak_speaking": ev["after_speak_status"].get("speaking"),
        "markers": {k: len(v) for k, v in (ev.get("server_markers") or {}).items()},
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
