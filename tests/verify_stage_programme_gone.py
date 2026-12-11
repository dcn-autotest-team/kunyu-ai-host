#!/usr/bin/env python3
"""Page-level verification: a live big-screen page must recover after 409.

Reproduces the field report "大屏静置一段时间就断开，只能人工点重新连接" on the
real ``web/index.html`` WebRTC (UDP) path, without touching 150 production:

* the page, its JS and the show-control socket are real; only the media server
  and ``RTCPeerConnection`` are local fixtures;
* the programme session is deliberately reported as gone (``/api/rtc/stage-resume``
  answers 409 "节目已结束或切换，已停止续接"), which is what the page sees after
  an 8010 restart or after the session was released.

Usage:
    CHROMIUM_BIN=... venv/bin/python tests/verify_stage_programme_gone.py --expect rebuild
    venv/bin/python tests/verify_stage_programme_gone.py --index /tmp/before-index.html --expect stop

``--expect rebuild`` asserts the fixed page drops the dead session and sends one
fresh ``/offer`` (auto rebuild). ``--expect stop`` asserts the legacy page stops
on manualDisconnect and never re-offers (the old, reported behaviour).
"""
import argparse
import asyncio
import os
import sys
from pathlib import Path

from aiohttp import web
from playwright.async_api import async_playwright

ROOT = Path(os.environ.get("KUNYU_TEST_ROOT", Path(__file__).resolve().parents[1]))

INIT_SCRIPT = """
(() => {
  const pcs = window.__fixturePcs = [];
  class FakePC extends EventTarget {
    constructor() {
      super();
      pcs.push(this);
      this.signalingState = 'stable';
      this.iceGatheringState = 'complete';
      this.connectionState = 'new';
    }
    addTransceiver() {}
    createDataChannel() { const c = new EventTarget(); c.send = () => {}; c.close = () => {}; return c; }
    async createOffer() { return { type: 'offer', sdp: 'v=0\\r\\nfake' }; }
    async setLocalDescription(d) { this.localDescription = d; this.signalingState = 'have-local-offer'; }
    async setRemoteDescription() { this.signalingState = 'stable'; }
    close() { this.connectionState = 'closed'; this.signalingState = 'closed'; }
  }
  window.RTCPeerConnection = FakePC;
  window.RTCSessionDescription = class { constructor(v) { Object.assign(this, v); } };
})();
"""


class Fixture:
    def __init__(self, index_path: Path):
        self.index_path = index_path
        self.offers = []
        self.resumes = []
        self.ctrl = None
        self.gone = True
        self.app = web.Application()
        self.app.router.add_route("*", "/{tail:.*}", self.handle)

    async def handle(self, request):
        path = request.path
        if path == "/api/show/ws":
            ws = web.WebSocketResponse()
            await ws.prepare(request)
            self.ctrl = ws
            await ws.send_json({"type": "hello",
                                "data": {"media_key": "fixture-stage", "viewer": False,
                                         "state": {"revision": 1}}})
            async for _ in ws:
                pass
            return ws
        if path == "/api/programme":
            return web.json_response({"code": 0, "data": {"voice": "zh_meet_m01"}})
        if path == "/api/rtc/stage-resume":
            body = await request.json()
            self.resumes.append(body)
            if self.gone:
                # 8010 restart / 节目被换掉：旧 session 永远续不回来。
                return web.json_response({"code": -1, "msg": "节目已结束或切换，已停止续接"}, status=409)
            return web.json_response({"sdp": "v=0", "type": "answer",
                                      "sessionid": body.get("resume"), "voice": "zh_meet_m01"})
        if path == "/offer":
            body = await request.json()
            self.offers.append(body)
            return web.json_response({"sdp": "v=0", "type": "answer",
                                      "sessionid": "sid-%d" % len(self.offers),
                                      "voice": "zh_meet_m01", "audio_owner": True})
        if path.startswith("/api/"):
            return web.json_response({"code": 0, "data": {}})
        if path == "/index.html" or path == "/":
            return web.Response(text=self.index_path.read_text(),
                                content_type="text/html")
        p = ROOT / "web" / path.lstrip("/")
        if p.is_file():
            return web.FileResponse(p)
        return web.Response(text="", content_type=("text/css" if path.endswith(".css")
                                                  else "text/javascript"))


async def drive(page, expect):
    await page.wait_for_function("window.ShowAgent?.mediaAvailable()", timeout=5000)
    await page.evaluate("start()")
    await page.wait_for_function("window.__fixturePcs.length === 1 && drivingState === 'opening'",
                                 timeout=5000)
    # First frame: mark the renderer live without a real encoder.
    await page.evaluate("""
        () => {
            const p = window.__fixturePcs.at(-1);
            p.connectionState = 'connected';
            p.dispatchEvent(new Event('connectionstatechange'));
            _answerAppliedAt = performance.now();
            _sawRemoteFrame = true;
            markStageLive();
        }
    """)
    assert await page.evaluate("drivingState") == "live", "fixture never reached live"

    # The link drops (network blip / app restart): resume is answered with 409.
    await page.evaluate("""
        () => {
            const p = window.__fixturePcs.at(-1);
            p.connectionState = 'failed';
            p.dispatchEvent(new Event('connectionstatechange'));
        }
    """)
    await page.wait_for_function(f"(window.__resumeCount || 0) >= 1", timeout=6000)
    await asyncio.sleep(2.0 if expect == "rebuild" else 4.0)


STATE_JS = """() => ({
    offers: window.__offerCount || 0,
    resumes: window.__resumeCount || 0,
    manual: manualDisconnect,
    sessionid: sessionid,
    tries: typeof freshStageTries === 'number' ? freshStageTries : null,
    sub: document.getElementById('videoStatusSub')?.textContent || '',
})"""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--index", default=str(ROOT / "web" / "index.html"))
    ap.add_argument("--expect", choices=("rebuild", "stop"), default="rebuild")
    ap.add_argument("--headful", action="store_true")
    args = ap.parse_args()

    fixture = Fixture(Path(args.index))

    async def run():
        runner = web.AppRunner(fixture.app)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        url = "http://127.0.0.1:%d" % site._server.sockets[0].getsockname()[1]
        try:
            async with async_playwright() as pw:
                browser = await pw.chromium.launch(
                    executable_path=os.getenv("CHROMIUM_BIN"),
                    headless=not args.headful,
                    args=["--no-sandbox", "--autoplay-policy=no-user-gesture-required"])
                page = await browser.new_page()
                await page.add_init_script(INIT_SCRIPT)
                await page.add_init_script("""
                    window.__offerCount = 0; window.__resumeCount = 0;
                    const of = window.fetch;
                    window.fetch = function(url, opts) {
                        if (url === '/offer') window.__offerCount++;
                        if (url === '/api/rtc/stage-resume') window.__resumeCount++;
                        return of.apply(this, arguments);
                    };
                """)
                await page.goto(url + "/index.html")
                try:
                    await drive(page, args.expect)
                    state = await page.evaluate(STATE_JS)
                except AssertionError as exc:
                    print("FAIL:", exc)
                    return 1
                print("state:", state)
                print("offers:", [o.get("resume") for o in fixture.offers],
                      "resumes:", len(fixture.resumes))
                if args.expect == "rebuild":
                    ok = (state["offers"] >= 2 and not state["manual"]
                          and state["sessionid"] and state["sessionid"] != "sid-1")
                else:
                    ok = state["offers"] == 1 and state["manual"]
                print(("PASS" if ok else "FAIL")
                      + " expect=%s offers=%d manual=%s sessionid=%s"
                      % (args.expect, state["offers"], state["manual"], state["sessionid"]))
                return 0 if ok else 1
        finally:
            await runner.cleanup()

    raise SystemExit(asyncio.run(run()))


if __name__ == "__main__":
    main()
