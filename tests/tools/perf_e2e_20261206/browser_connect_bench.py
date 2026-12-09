"""Black-box browser first-connect benchmark for the Kunyu host page.

Measures click -> ICE gathered / offer answered / video readyState>=2 /
first decoded video frame / currentTime>0 / playing. Uses fake media devices;
no production service is touched (pass an isolated --server).

Evidence: <out>/browser_runs.json, console.jsonl, screenshots. A missing
presented frame in any run fails the benchmark, even after a valid answer.
"""
from __future__ import annotations

import argparse
import json
import statistics
import time
from pathlib import Path

INIT_PERF = r"""
(() => {
  const st = window.__perfState = {
    active: false, clickT: null, clickEpoch: null,
    iceMs: null, iceConsoleMs: null, offerMs: null, offerConsoleMs: null,
    trackMs: null, trackConsoleMs: null, playingMs: null,
    ready2Ms: null, currentTimeMs: null,
    firstFrameMs: null, firstFrameMeta: null,
    frames: 0, firstFrameWall: null, lastFrameWall: null,
    pollRunning: false, frameLoop: false, runToken: 0
  };
  window.__perfReset = () => {
    Object.assign(st, {
      active: false, clickT: null, clickEpoch: null,
      iceMs: null, iceConsoleMs: null, offerMs: null, offerConsoleMs: null,
      trackMs: null, trackConsoleMs: null, playingMs: null,
      ready2Ms: null, currentTimeMs: null,
      firstFrameMs: null, firstFrameMeta: null,
      frames: 0, firstFrameWall: null, lastFrameWall: null,
      pollRunning: false, frameLoop: false, runToken: st.runToken + 1
    });
  };
  const origInfo = console.info.bind(console);
  console.info = (...args) => {
    try {
      const text = args.map(a => typeof a === 'string' ? a : String(a)).join(' ');
      if (text.includes('[host]') && st.clickT != null) {
        const t = performance.now() - st.clickT;
        if (text.includes('ICE gathered after')) {
          const m = text.match(/ICE gathered after (\d+)ms/);
          st.iceConsoleMs = m ? Number(m[1]) : null;
          st.iceMs = t;
        } else if (text.includes('offer answered after')) {
          const m = text.match(/offer answered after (\d+)ms/);
          st.offerConsoleMs = m ? Number(m[1]) : null;
          st.offerMs = t;
        } else if (text.includes('video track after')) {
          const m = text.match(/video track after (\d+)ms/);
          st.trackConsoleMs = m ? Number(m[1]) : null;
          st.trackMs = t;
        }
      }
    } catch (e) {}
    return origInfo(...args);
  };
  function poll() {
    if (!st.active || st.pollRunning === false) return;
    const v = document.getElementById('video');
    if (!v) return;
    if (st.ready2Ms == null && v.readyState >= 2) st.ready2Ms = performance.now() - st.clickT;
    if (st.currentTimeMs == null && v.currentTime > 0) st.currentTimeMs = performance.now() - st.clickT;
    if (st.ready2Ms == null || st.currentTimeMs == null) requestAnimationFrame(poll);
    else st.pollRunning = false;
  }
  function startFrames() {
    if (st.frameLoop) return;
    const v = document.getElementById('video');
    if (!v || typeof v.requestVideoFrameCallback !== 'function') return;
    st.frameLoop = true;
    const token = st.runToken;
    const tick = (now, meta) => {
      if (st.runToken !== token) return;
      if (!st.active) { if (st.frameLoop) st.frameLoop = false; return; }
      if (st.firstFrameMs == null) {
        st.firstFrameMs = now - st.clickT;
        st.firstFrameWall = Date.now() / 1000;
        st.firstFrameMeta = { presentedFrames: meta.presentedFrames, mediaTime: meta.mediaTime, width: meta.width, height: meta.height };
      }
      st.frames += 1;
      st.lastFrameWall = Date.now() / 1000;
      v.requestVideoFrameCallback(tick);
    };
    v.requestVideoFrameCallback(tick);
  }
  document.addEventListener('DOMContentLoaded', () => {
    const v = document.getElementById('video');
    const connect = document.getElementById('btnConnect');
    const disconnect = document.getElementById('btnDisconnect');
    connect.addEventListener('click', () => {
      st.active = true;
      st.clickT = performance.now();
      st.clickEpoch = Date.now() / 1000;
      st.pollRunning = true;
      requestAnimationFrame(poll);
    }, true);
    disconnect.addEventListener('click', () => { st.active = false; }, true);
    v.addEventListener('loadeddata', () => { st.pollRunning = true; requestAnimationFrame(poll); startFrames(); });
    v.addEventListener('playing', () => {
      if (st.playingMs == null && st.clickT != null) st.playingMs = performance.now() - st.clickT;
      startFrames();
    });
    v.addEventListener('loadedmetadata', startFrames);
  });
})();
"""


def nav_timing(page) -> dict:
    return page.evaluate("""() => {
      const n = performance.getEntriesByType('navigation')[0] || {};
      return {domContentLoaded: n.domContentLoadedEventEnd, loadEventEnd: n.loadEventEnd,
              responseEnd: n.responseEnd, duration: n.duration};
    }""")


def wait_state(page, timeout_s=30.0):
    deadline = time.time() + timeout_s
    last = None
    while time.time() < deadline:
        last = page.evaluate("window.__perfState")
        if last.get("firstFrameMs") is not None:
            break
        if last.get("active") is False and last.get("clickT") is None:
            break
        time.sleep(0.05)
    return last


def receiver_at_timeout(page):
    # Only this tab's video receiver, before disconnect. Do not save SDP,
    # addresses, ports, candidate URLs or credentials in this snapshot.
    return page.evaluate("""async () => {
      const peer = typeof pc === 'undefined' ? null : pc;
      const rx = peer?.getReceivers().find(r => r.track?.kind === 'video');
      const v = document.getElementById('video');
      const out = {connection: peer?.connectionState ?? null, ice: peer?.iceConnectionState ?? null,
                   dtls: rx?.transport?.state ?? null, videoTrack: !!rx,
                   readyState: v.readyState, width: v.videoWidth, height: v.videoHeight,
                   selectedPair: null, videoRtp: null};
      if (!rx) return out;
      try {
        const pair = rx.transport?.iceTransport?.getSelectedCandidatePair?.();
        if (pair) out.selectedPair = {local: pair.local?.type, remote: pair.remote?.type};
      } catch (_) { /* not available on every browser */ }
      let timer;
      try {
        const report = await Promise.race([
          rx.getStats(), new Promise(resolve => { timer = setTimeout(resolve, 1000); })
        ]);
        if (report) {
          out.videoRtp = [...report.values()].filter(s => s.type === 'inbound-rtp' && s.kind === 'video')
            .map(s => ({packets: s.packetsReceived ?? null, bytes: s.bytesReceived ?? null,
                        framesReceived: s.framesReceived ?? null, framesDecoded: s.framesDecoded ?? null}));
        }
      } catch (_) { /* null means unavailable, not zero packets */ }
      finally { clearTimeout(timer); }
      return out;
    }""")


def first_frame_outcome(runs):
    missing = [r["run"] for r in runs if r.get("firstFrameMs") is None]
    return {"attempted": len(runs), "presented": len(runs) - len(missing),
            "missing_runs": missing, "passed": bool(runs) and not missing}


def main() -> int:
    from playwright.sync_api import sync_playwright

    ap = argparse.ArgumentParser()
    ap.add_argument("--server", default="https://127.0.0.1:8021")
    ap.add_argument("--out", default="/tmp/perf-e2e/baseline/browser")
    ap.add_argument("--runs", type=int, default=3)
    ap.add_argument("--voice", default="", help="expected programme voice display (empty = read /api/programme)")
    ap.add_argument("--expect-voice", default="", help="displayed voice expected after load; default=--voice")
    ap.add_argument("--idle-between", type=float, default=10.0)
    ap.add_argument("--settle-after-first-frame", type=float, default=3.0)
    ap.add_argument("--timeout", type=float, default=30.0)
    args = ap.parse_args()
    if args.runs < 1:
        ap.error("--runs must be positive")
    expect_voice = args.expect_voice or args.voice
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    console_rows = []
    result = {"server": args.server, "voice": args.voice, "runs": [], "errors": []}

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, args=[
            "--use-fake-device-for-media-stream",
            "--use-fake-ui-for-media-stream",
            "--autoplay-policy=no-user-gesture-required",
        ])
        ctx = browser.new_context(ignore_https_errors=True, viewport={"width": 1600, "height": 1000})
        ctx.add_init_script(INIT_PERF)
        page = ctx.new_page()
        page.on("console", lambda m: console_rows.append({
            "epoch": round(time.time(), 3), "type": m.type, "text": m.text}))
        page.on("pageerror", lambda e: result["errors"].append({"kind": "pageerror", "text": str(e)}))
        page.on("requestfailed", lambda r: result["errors"].append({
            "kind": "requestfailed", "url": r.url, "error": r.failure}))

        t_goto = time.perf_counter()
        page.goto(args.server + "/host.html", wait_until="load", timeout=60000)
        goto_ms = (time.perf_counter() - t_goto) * 1000
        page.wait_for_timeout(500)
        result["page_load"] = {"goto_ms": round(goto_ms, 1), "navigation": nav_timing(page)}
        # 音色统一由编导台「节目设置」管理：主持页只显示，不再有下拉/本地存储。
        result["programme"] = page.evaluate(
            "async () => { try { const r=await fetch('/api/programme',{cache:'no-store'});"
            " const j=await r.json(); return (j && j.data) || {}; } catch(e) { return {}; } }")
        result["voice_display_initial"] = page.evaluate(
            "() => (document.getElementById('hostVoiceApplied')||{}).textContent || ''")
        page.screenshot(path=str(out / "page_loaded.png"))

        for i in range(1, args.runs + 1):
            page.evaluate("window.__perfReset()")
            sel = page.evaluate(
                "() => (document.getElementById('hostVoiceApplied')||{}).textContent || ''")
            if expect_voice and sel != expect_voice:
                result["errors"].append({"kind": "voice_display_mismatch", "run": i,
                                         "expected": expect_voice, "actual": sel})
            run = {"run": i, "voice_display": sel, "voice_expected": expect_voice,
                   "status_before": page.evaluate("""async () => {
                       const r = await fetch('/api/host/status', {cache:'no-store'});
                       const j = await r.json(); const d = (j && j.data) || {};
                       return {running: d.running, sessionid: d.sessionid, tts_backend: d.tts_backend};
                   }""")}
            page.click("#btnConnect")
            state = wait_state(page, args.timeout)
            run.update(state)
            if state.get("firstFrameMs") is None:
                run["failed"] = "no first video frame within timeout"
                run["receiver_at_timeout"] = receiver_at_timeout(page)
                page.screenshot(path=str(out / f"run{i}_failed.png"))
            else:
                page.wait_for_timeout(int(args.settle_after_first_frame * 1000))
                run["video_after_settle"] = page.evaluate("""() => {
                  const v=document.getElementById('video');
                  const q = v.getVideoPlaybackQuality ? v.getVideoPlaybackQuality() : {};
                  return {readyState:v.readyState, currentTime:v.currentTime, paused:v.paused,
                          videoWidth:v.videoWidth, videoHeight:v.videoHeight,
                          frames:q.totalVideoFrames, dropped:q.droppedVideoFrames,
                          perf:window.__perfState};
                }""")
                s0 = run["video_after_settle"]["perf"]
                if s0.get("firstFrameWall") and s0.get("lastFrameWall") and s0["lastFrameWall"] > s0["firstFrameWall"]:
                    run["fps_window"] = {
                        "seconds": round(s0["lastFrameWall"] - s0["firstFrameWall"], 2),
                        "frames": s0["frames"],
                        "fps": round(s0["frames"] / (s0["lastFrameWall"] - s0["firstFrameWall"]), 2),
                    }
                page.screenshot(path=str(out / f"run{i}_first_frame.png"))
                run["status_after"] = page.evaluate("""async () => {
                    const r = await fetch('/api/host/status', {cache:'no-store'});
                    const j = await r.json(); const d = (j && j.data) || {};
                    return {running: d.running, sessionid: d.sessionid, mode: d.mode,
                            asr_backend: d.asr_backend, tts_backend: d.tts_backend,
                            render_error: d.render_error, tts_error: d.tts_error};
                }""")
            result["runs"].append(run)
            disconnect = page.locator("#btnDisconnect")
            if disconnect.is_visible() and disconnect.is_enabled():
                disconnect.click()
            page.wait_for_timeout(int(args.idle_between * 1000))

        browser.close()

    (out / "console.jsonl").write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in console_rows), encoding="utf-8")
    (out / "browser_runs.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")

    def stats(key):
        vals = [r[key] for r in result["runs"] if isinstance(r.get(key), (int, float))]
        if not vals:
            return {"n": 0}
        return {"n": len(vals), "p50": round(statistics.median(vals), 1),
                "max": round(max(vals), 1), "min": round(min(vals), 1),
                "values": [round(v, 1) for v in vals]}

    summary = {"page_load_goto_ms": result["page_load"]["goto_ms"],
               "page_load_navigation": result["page_load"]["navigation"]}
    for key in ("iceMs", "offerMs", "trackMs", "ready2Ms", "currentTimeMs", "firstFrameMs", "playingMs"):
        summary[key] = stats(key)
    summary["fps_window"] = [r.get("fps_window") for r in result["runs"]]
    summary["first_frame_outcome"] = first_frame_outcome(result["runs"])
    summary["errors"] = result["errors"]
    result["summary"] = summary
    (out / "browser_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if summary["first_frame_outcome"]["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
