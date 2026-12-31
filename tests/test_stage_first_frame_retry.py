"""Deterministic regression for the stage HTTPS receiver: a first attach that the
server already acknowledged with a session may retry the SAME programme when its
first frame is late, instead of treating the 15s deadline as terminal.

Real web/index.html, real stage-https-media.js, a fake control WS and a fake media
WS that sends the session and (deliberately) no bytes; the page clock is faked so
the deadline and the retry window are exercised without waiting real seconds.
Fixture shape follows tests/verify_https_stage_recovery.py.
"""
import asyncio
import os
import unittest
from pathlib import Path

from aiohttp import web
from playwright.async_api import async_playwright

ROOT = Path(os.environ.get("KUNYU_TEST_ROOT", Path(__file__).resolve().parents[1]))
MIME = 'video/mp4; codecs="avc1.42C01F,mp4a.40.2"'
SID = "first-frame-programme"


class StageFirstFrameRetry(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        # mode: "quiet"   -> every attach sends the session, no media bytes.
        #       "nosession" -> the first attach closes cleanly without a session.
        #       "changed"   -> the retry attaches to a different programme.
        self.mode = "quiet"
        self.attaches, self.tickets, self.offers = [], [], 0
        app = web.Application()

        async def handle(request):
            if request.path == "/api/show/ws":
                ws = web.WebSocketResponse()
                await ws.prepare(request)
                self.ctrl = ws
                await ws.send_json({"type": "hello", "data": {"media_key": "fixture-stage", "viewer": False}})
                async for _ in ws:
                    pass
                return ws
            if request.path == "/api/show/media-ticket":
                body = await request.json()
                self.tickets.append(body)
                data = {"ticket": "fixture-token"}
                if body.get("resume_only"):
                    data["resume_only"] = True
                return web.json_response(data)
            if request.path == "/api/show/media":
                ws = web.WebSocketResponse(protocols=["kunyu-stage-v1"])
                await ws.prepare(request)
                index = len(self.attaches)
                self.attaches.append(ws)
                if self.mode == "nosession" and index == 0:
                    # A rejected/ended attach that never owned a programme.
                    await ws.close(code=1000)
                    return ws
                sid = "changed-programme" if self.mode == "changed" and index else SID
                await ws.send_json({"session": {"sessionid": sid, "viewer_instance": 1, "audio_owner": True},
                                    "mime": MIME})
                # Never send bytes: the first-frame deadline is what this test drives.
                async for _ in ws:
                    pass
                return ws
            if request.path == "/offer":
                self.offers += 1
            if request.path.startswith("/api/") or request.method != "GET":
                return web.json_response({"code": 0, "data": {}})
            p = ROOT / "web" / request.path.lstrip("/")
            if request.path == "/index.html":
                return web.Response(text=p.read_text().replace(
                    "<head>", '<head><meta name="kunyu-base-path" content="/">', 1), content_type="text/html")
            if p.is_file():
                return web.FileResponse(p)
            return web.Response(text="", content_type=("text/css" if request.path.endswith(".css") else "text/javascript"))

        app.router.add_route("*", "/{tail:.*}", handle)
        runner = web.AppRunner(app)
        await runner.setup()
        self.addAsyncCleanup(runner.cleanup)
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        url = "http://127.0.0.1:" + str(site._server.sockets[0].getsockname()[1])
        pw = await async_playwright().start()
        self.addAsyncCleanup(pw.stop)
        browser = await pw.chromium.launch(executable_path=os.getenv("CHROMIUM_BIN"),
                                           args=["--no-sandbox", "--autoplay-policy=no-user-gesture-required"])
        self.addAsyncCleanup(browser.close)
        page = self.page = await browser.new_page()
        # Fake clock so the 15s deadline and the retry window are deterministic.
        await page.clock.install()
        await page.goto(url + "/index.html?show_control=1")
        await page.wait_for_function("window.ShowAgent?.mediaAvailable() && window.KunyuStageMedia?.supported()",
                                     timeout=3500)

    async def begin(self):
        await self.page.evaluate("start()")

    async def attach(self, count, timeout=6):
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while len(self.attaches) < count:
            self.assertLess(loop.time(), deadline,
                            "expected %d media sockets, saw %d" % (count, len(self.attaches)))
            await asyncio.sleep(0.02)

    async def first_frame_wait(self, sid=SID):
        await self.page.wait_for_function(
            "sid => pc?.transport === 'https' && sessionid === sid && drivingState !== 'live'",
            arg=sid, timeout=4000)

    def counts(self):
        return (len(self.attaches), len(self.tickets), self.offers)

    async def test_first_attach_with_session_retries_same_programme_then_stops(self):
        await self.begin()
        await self.first_frame_wait()
        self.assertEqual(self.counts(), (1, 1, 0))
        # 15s without a real frame: retryable, but only for the acknowledged sid.
        await self.page.clock.fast_forward(15000)
        self.assertTrue(await self.page.evaluate("httpsStageRoute.pending && !pc"))
        await self.page.clock.fast_forward(1000)       # first probe is 1s after the drop
        await self.attach(2)
        await self.first_frame_wait()
        # The retry is a strict resume of the same programme: no /offer, no new one.
        self.assertEqual((self.tickets[1]["resume"], self.tickets[1].get("resume_only")), (SID, True))
        self.assertEqual(self.counts(), (2, 2, 0))
        await self.page.clock.fast_forward(15000)
        self.assertTrue(await self.page.evaluate("httpsStageRoute.pending && !pc"))
        await self.page.clock.fast_forward(2000)       # second probe is 2s after the drop
        await self.attach(3)
        await self.first_frame_wait()
        self.assertEqual(self.counts(), (3, 3, 0))
        # Two first-frame probes are the whole budget: the next deadline is terminal.
        await self.page.clock.fast_forward(15000)
        await self.page.wait_for_function("!pc && !httpsStageRoute.pending", timeout=4000)
        await self.page.evaluate("dispatchEvent(new Event('online'))")
        await self.page.clock.fast_forward(3000)
        self.assertEqual(self.counts(), (3, 3, 0))

    async def test_attach_without_a_session_stays_terminal(self):
        self.mode = "nosession"
        await self.begin()
        await self.page.wait_for_function("!pc && !httpsStageRoute.pending", timeout=4000)
        await self.page.clock.fast_forward(20000)
        await self.page.evaluate("dispatchEvent(new Event('online'))")
        await asyncio.sleep(0.3)
        self.assertEqual(self.counts(), (1, 1, 0))

    async def test_takeover_standby_cancels_the_first_frame_retry(self):
        await self.begin()
        await self.first_frame_wait()
        await self.page.evaluate("dispatchEvent(new Event('kunyu-stage-media-standby'))")
        await self.page.clock.fast_forward(15000)
        await self.page.wait_for_function("!pc", timeout=4000)
        await self.page.clock.fast_forward(5000)
        await asyncio.sleep(0.3)
        self.assertEqual(self.counts(), (1, 1, 0))

    async def test_manual_stop_cancels_the_first_frame_retry(self):
        await self.begin()
        await self.first_frame_wait()
        await self.page.evaluate("stop()")
        await self.page.clock.fast_forward(30000)
        await self.page.evaluate("dispatchEvent(new Event('online'))")
        await asyncio.sleep(0.3)
        self.assertEqual(self.counts(), (1, 1, 0))

    async def test_retry_is_terminal_when_the_programme_changed(self):
        self.mode = "changed"
        await self.begin()
        await self.first_frame_wait()
        await self.page.clock.fast_forward(15000)
        await self.page.clock.fast_forward(1000)
        await self.attach(2)
        await self.page.wait_for_function("!pc && !httpsStageRoute.pending", timeout=4000)
        self.assertIsNone(await self.page.evaluate("sessionid"))
        await self.page.clock.fast_forward(20000)
        await asyncio.sleep(0.3)

    async def test_regrant_after_standby_resumes_failed_media_same_programme(self):
        await self.begin()
        await self.first_frame_wait()
        await self.page.evaluate("dispatchEvent(new Event('kunyu-stage-media-standby'))")
        await self.attaches[-1].close(code=1012)
        await self.page.wait_for_function("!pc", timeout=4000)
        await self.page.clock.fast_forward(5000)
        self.assertEqual(self.counts(), (1, 1, 0))
        await self.page.evaluate(
            "dispatchEvent(new CustomEvent('kunyu-stage-media-granted',{detail:{epoch:2}}))")
        await self.page.clock.fast_forward(1000)
        await self.attach(2)
        await self.first_frame_wait()
        self.assertEqual((self.tickets[-1]["resume"], self.tickets[-1].get("resume_only")),
                         (SID, True))
        self.assertEqual(self.counts(), (2, 2, 0))

    async def test_drop_after_regrant_resumes_same_programme(self):
        await self.begin()
        await self.first_frame_wait()
        await self.page.evaluate(
            "dispatchEvent(new CustomEvent('kunyu-stage-media-granted',{detail:{epoch:2}}))")
        await self.attaches[-1].close(code=1012)
        await self.page.wait_for_function("!pc", timeout=4000)
        await self.page.clock.fast_forward(1000)
        await self.attach(2)
        await self.first_frame_wait()
        self.assertEqual((self.tickets[-1]["resume"], self.tickets[-1].get("resume_only")),
                         (SID, True))
        self.assertEqual(self.counts(), (2, 2, 0))


if __name__ == "__main__":
    unittest.main()
