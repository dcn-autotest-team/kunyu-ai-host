"""390 CSS px Chromium interaction probe. Never points at a real site or mic.

Run: python -m tests.verify_mobile_scroll > /tmp/kunyu-ui.json
Uses loopback ShowState + synthetic decoded WebM tone; not an Android/PA SLA.
"""
import asyncio
import json
import os
from pathlib import Path
import subprocess
import tempfile
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import TestServer
from playwright.async_api import async_playwright, expect

from server import deck_routes
from server.show_routes import setup_show_routes
from server.show_state import ShowState
from tests.test_agenda_programme_sync import AVATARS, PROGRAMME, VOICES

ROOT = Path(__file__).resolve().parents[1]
SCOPE = "local-chromium-touch-390-v1"

# Track actual frame callback times, not just compositor timestamps or DOM writes.
# Clip both frames and long tasks to first touchmove through last scroll.
ARM = """() => {
  if (!PerformanceObserver.supportedEntryTypes.includes('longtask'))
    throw Error('Long Tasks API missing');
  const frames=[], scroll=[], tasks=[], moved=[];
  let raf;
  const loop=()=>{ frames.push(performance.now()); raf=requestAnimationFrame(loop); };
  const onScroll=()=>scroll.push([performance.now(),window.scrollY]);
  const onTouch=e=>{if(e.isTrusted) moved.push(performance.now())};
  const capture=entries=>entries.forEach(t=>tasks.push([t.startTime,t.duration]));
  const obs=new PerformanceObserver(l=>capture(l.getEntries()));
  obs.observe({type:'longtask'});
  addEventListener('scroll', onScroll);
  addEventListener('touchmove', onTouch, {passive:true});
  loop();
  window.finishSample=()=>{
    cancelAnimationFrame(raf); capture(obs.takeRecords()); obs.disconnect();
    removeEventListener('scroll',onScroll); removeEventListener('touchmove',onTouch);
    const a=moved[0], b=scroll.at(-1)?.[0];
    if (!a || !(b>a)) throw Error('No trusted swipe that moved document');
    const dt=frames.slice(1).map((t,i)=>[frames[i],t])
        .filter(([s,e])=>e>a&&s<b).map(([s,e])=>+(e-s).toFixed(2));
    const y=scroll.map(x=>x[1]);
    return {frame_intervals_ms:dt,
        long_tasks_ms:tasks.filter(([s,d])=>s<=b&&s+d>=a).map(x=>x[1]),
        touch_moves:moved.length,scroll_events:y.length,scroll_range_px:Math.max(...y)-Math.min(...y),
        measured_ms:+(b-a).toFixed(2)};
  };
}"""

MEDIA = """v => {
  const ctx=new AudioContext(), meter=ctx.createAnalyser(), samples=new Float32Array(2048);
  ctx.createMediaElementSource(v).connect(meter).connect(ctx.destination);
  window.mediaStart={};
  document.querySelector('[data-a=start]').addEventListener('click', e=>{
    if (!e.isTrusted) return;
    const t=performance.now();
    v.requestVideoFrameCallback(()=>{
      if(v.videoWidth>0&&v.videoHeight>0&&v.getClientRects().length)
        mediaStart.first_frame_ms=+(performance.now()-t).toFixed(2);
    });
    function read() {
      meter.getFloatTimeDomainData(samples);
      if (!v.paused && !v.muted && samples.some(s=>Math.abs(s)>0.01))
        mediaStart.first_signal_ms=+(performance.now()-t).toFixed(2);
      else if (performance.now()-t<5000) requestAnimationFrame(read);
    }
    requestAnimationFrame(read);
  }, {capture:true,once:true});
}"""


async def scroll(page):
    cdp = await page.context.new_cdp_session(page)
    try:
        await page.evaluate(ARM)
        for start, end in [(610, 230), (230, 610)] * 2:
            for step in range(19):
                y = start + (end - start) * step / 18
                await cdp.send("Input.dispatchTouchEvent", {
                    "type": "touchMove" if step else "touchStart",
                    "touchPoints": [{"x": 215, "y": y}]})
                await page.wait_for_timeout(15)  # input pacing, not latency measurement
            await cdp.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})
        await page.wait_for_timeout(250)  # include last inertial scroll if present
        return await page.evaluate("finishSample()")
    finally:
        await cdp.detach()


async def measure(base, browser):
    output = {"scope": SCOPE, "browser": browser.version, "pages": {}}
    for path in ["console-next.html?rehearsal=1&remote=1&workspace=full", "meeting-agenda.html"]:
        errors = []
        page = await browser.new_page(viewport={"width": 390, "height": 844},
                                      is_mobile=True, has_touch=True)
        page.set_default_timeout(6500)
        page.on("pageerror", lambda e: errors.append(str(e)))
        await page.route("**/*", lambda r: r.continue_() if r.request.url.startswith(base) else r.abort())
        await page.goto(base + path)
        if path.startswith("console"):
            await page.locator("#directorConsentSkip").tap()
            await page.locator(".director-agenda button[data-cue]").first.tap()
            await expect(page.locator("#rbAcquire")).to_be_visible()
        else:
            await page.locator("#agendaAudio").check()
            video = page.locator("#agendaProgrammeVideo")
            await video.evaluate(MEDIA)
            await page.get_by_role("button", name="开始本机彩排").tap()
            await expect(video).to_be_visible()
            await expect(page.locator("#agendaProgrammeCaptionText")).not_to_have_text("")
            await page.wait_for_function("()=>mediaStart.first_frame_ms && mediaStart.first_signal_ms")
            output["rehearsal"] = await page.evaluate("mediaStart")
            t0 = await video.evaluate("v => v.currentTime")
        output["pages"][path.split("?")[0]] = await scroll(page)
        if path.startswith("meeting"):
            t1 = await video.evaluate("v => v.paused || v.muted ? 0 : v.currentTime")
            if t1 <= t0:
                raise RuntimeError("Rehearsal did not play through the swipe")
            await page.locator("[data-a=takeover]").tap()
            await expect(video).to_be_hidden()
        if errors:
            raise RuntimeError(errors)
        await page.close()
    return output


async def main():
    with tempfile.TemporaryDirectory() as td, patch.object(deck_routes, "ROOT", Path(td) / "decks"):
        video = Path(td) / "fixture.webm"
        subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i",
                        "color=c=0x223344:s=640x360:d=9", "-f", "lavfi", "-i",
                        "sine=frequency=440:duration=9", "-c:v", "libvpx", "-b:v", "200k",
                        "-c:a", "libopus", "-shortest", str(video)], check=True, timeout=30)
        clip = video.read_bytes()
        app = web.Application()
        setup_show_routes(app, state=ShowState(state_path="", audit_path=""))

        async def fixture(request):
            if request.path == "/api/agenda/video":
                return web.Response(body=clip, content_type="video/webm")
            return web.json_response(routes[request.path])

        routes = {"/api/programme": PROGRAMME, "/api/avatar": AVATARS, "/api/host/voices": VOICES}
        for url in routes:
            app.router.add_get(url, fixture)
        app.router.add_post("/api/agenda/video", fixture)
        app.router.add_static("/", ROOT / "web")
        async with TestServer(app) as srv, async_playwright() as pw:
            browser = await pw.chromium.launch(executable_path=os.getenv("CHROMIUM_BIN"))
            try:
                print(json.dumps(await measure(str(srv.make_url("/")), browser)))
            finally:
                await browser.close()


if __name__ == "__main__":
    asyncio.run(main())
