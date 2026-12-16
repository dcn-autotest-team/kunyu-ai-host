"""Run with CHROMIUM_EXECUTABLE if using a system Chromium. Local synthetic mic/model only."""
import array
import asyncio
import io
import json
import math
import os
import re
import tempfile
import unittest
import wave
from pathlib import Path

from aiohttp import web
from aiohttp.test_utils import TestServer
from playwright.async_api import async_playwright

ROOT = Path(__file__).resolve().parents[1]


def wav(periodic=False):
    data = io.BytesIO()
    with wave.open(data, "wb") as f:
        rate = 48000
        f.setparams((1, 2, rate, 0, "NONE", "not compressed"))
        samples = array.array("h", (int(14000 * math.sin(i * 2 * math.pi * 400 / rate))
                              if not periodic or .08 < (i / rate) % 2 < .80 else 0
                              for i in range(4 * rate if periodic else rate // 2)))
        f.writeframes(samples.tobytes())
    return data.getvalue()


class BrowserConversation(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.wav_path = Path(self.tmp.name) / "speech.wav"
        self.wav_path.write_bytes(wav(True))
        self.sizes, self.calls, self.synth = [], [], []
        self.access = 200
        self.model_gate = asyncio.Event()
        self.model_gate.set()
        self.speech = wav(False)
        # Use exact entry/dialog styles and markup from the real homepage. The fixture
        # deliberately omits unrelated stage scripts, their devices and media sessions.
        html = (ROOT / "web/index.html").read_text()
        entry = re.search(r'<button id="homeVoiceStart".*?</button>', html, re.S)[0]
        notice = re.search(r'<span id="homeVoiceNotice".*?</span>', html, re.S)[0]
        dlg = re.search(r'<dialog id="homeVoiceChat".*?</dialog>', html, re.S)[0]
        css = re.search(r'<link rel="stylesheet" href="assets/css/home-voice-chat\.css(?:\?[^"]*)?">', html)[0]
        js = re.search(r'<script src="assets/js/home-voice-chat\.js(?:\?[^"]*)?" defer></script>', html)[0]

        async def home(req):
            if req.query.get('full') == '1':
                return web.Response(text=html, content_type='text/html')
            return web.Response(text=f'<!doctype html>{css}<nav>{entry}</nav>{notice}{dlg}{js}',content_type="text/html")
        async def asr(req):
            ws = web.WebSocketResponse()
            await ws.prepare(req)
            size = 0
            async for msg in ws:
                if msg.type == web.WSMsgType.BINARY:
                    size += len(msg.data)
                elif msg.type == web.WSMsgType.TEXT:
                    started = json.loads(msg.data)["is_speaking"]
                    if started:
                        size = 0
                    else:
                        self.sizes.append(size)
                        await ws.send_json({"is_final":True,"text":"第%s个问题" % len(self.sizes)})
            return ws
        async def idle_meeting(req):
            # The full homepage requires confirmed idle status before microphone access.
            return web.json_response({'code':0, 'data':{'running':False}})
        async def access(req):
            return web.json_response({'available': self.access==200},status=self.access)
        async def model(req):
            self.calls.append(await req.json())
            await self.model_gate.wait()
            return web.json_response({"text":"第%s个回答" % len(self.calls)})
        async def tts(req):
            self.synth.append(await req.json())
            return web.Response(body=self.speech,content_type="audio/wav")

        app = web.Application()
        for prefix in ("/kunyu",""):
            app.router.add_get(prefix + "/index.html", home)
            app.router.add_get(prefix + "/api/host/status", idle_meeting)
            app.router.add_get(prefix + "/api/asr", asr)
            app.router.add_get(prefix + "/api/home-chat/access", access)
            app.router.add_post(prefix + "/api/home-chat/turn", model)
            app.router.add_post(prefix + "/api/tts/preview", tts)
            app.router.add_static(prefix + "/assets", ROOT / "web/assets")
        self.server = TestServer(app)
        await self.server.start_server()
        self.pw = await async_playwright().start()
        self.browser = await self.pw.chromium.launch(executable_path=os.getenv("CHROMIUM_EXECUTABLE"),
            args=["--no-sandbox","--use-fake-device-for-media-stream","--use-fake-ui-for-media-stream",
                  "--use-file-for-fake-audio-capture="+str(self.wav_path)])
        self.page = await self.browser.new_page()
        await self.page.add_init_script("""window.captureCalls=0; window.tracks=[]; window.playCount=0;
          const orig=navigator.mediaDevices.getUserMedia.bind(navigator.mediaDevices);
          navigator.mediaDevices.getUserMedia=async (...args)=>{window.captureCalls++;
             const s=await orig(...args); window.tracks.push(...s.getTracks());
             if(window.delayPermission){window.delayPermission=false;await new Promise(r=>window.releasePermission=r);} return s;};
          const start=AudioBufferSourceNode.prototype.start;
          AudioBufferSourceNode.prototype.start=function(...a){window.playCount++;return start.apply(this,a);};
        """)
        self.paths = []
        self.page.on("request", lambda r:self.paths.append(r.url))
        self.entry = self.page.locator("#homeVoiceStart")
        self.status = self.page.get_by_role("status")
        self.stop = self.page.get_by_role("button",name="结束对话")

    async def go(self, path="/kunyu/index.html"):
        await self.page.goto(str(self.server.make_url(path)))

    async def asyncTearDown(self):
        self.model_gate.set()
        await self.browser.close()
        await self.pw.stop()
        await self.server.close()
        self.tmp.cleanup()

    async def test_stream_two_turns_local_reply_and_release(self):
        await self.go()
        self.assertFalse(await self.entry.is_hidden())
        self.assertEqual(await self.page.evaluate("captureCalls"),0)
        await self.entry.click()
        await self.page.wait_for_function("playCount >= 2",timeout=18000)
        await self.stop.click()
        self.assertLessEqual(len(self.sizes), 2)
        self.assertTrue(all(n>10000 for n in self.sizes))
        self.assertEqual(len(self.calls[1]["messages"]),3)
        self.assertEqual(len(self.synth),2)
        self.assertTrue(await self.page.evaluate("tracks.length>0 && tracks.every(t=>t.readyState==='ended')"))
        self.assertFalse(any("/host/" in url or "/show/" in url for url in self.paths))
        self.assertTrue(any("/kunyu/api/tts/preview" in url for url in self.paths))

    async def test_stop_during_model_and_role_loss(self):
        self.model_gate.clear()
        await self.go("/index.html?show_control=0")
        await self.entry.click()
        await self.status.filter(has_text="AI 正在想").wait_for()
        await self.page.evaluate("dispatchEvent(new Event('kunyu-stage-media-standby'))")
        self.assertTrue(await self.entry.is_hidden())
        self.model_gate.set()
        await asyncio.sleep(.25)
        self.assertFalse(self.synth)
        self.assertTrue(await self.page.evaluate("tracks.every(t=>t.readyState==='ended')"))
        await self.go("/index.html?program_output=1&show_control=0")
        self.assertTrue(await self.entry.is_hidden())
        self.assertEqual(await self.page.evaluate("captureCalls"),0)

    async def test_normal_home_and_ended_overlay_offer_one_entry(self):
        # Full, real index markup/scripts on a local origin; service hello is injected.
        await self.go("/kunyu/index.html?full=1")
        await self.page.evaluate("dispatchEvent(new Event('kunyu-stage-media-granted'))")
        await self.page.evaluate("document.querySelector('#meetingPhaseOverlay').hidden=false")
        await self.page.locator('#meetingPhaseOverlay #homeVoiceStart').wait_for()
        self.assertEqual(await self.entry.count(), 1)
        await self.entry.click()
        await self.status.filter(has_text="正在听").wait_for()
        await self.stop.click()
        await self.page.evaluate("document.querySelector('#meetingPhaseOverlay').hidden=true")
        await self.page.locator('nav #homeVoiceStart').wait_for()
        self.assertTrue(await self.page.evaluate("tracks.length>0 && tracks.every(t=>t.readyState==='ended')"))

    async def test_denied_operator_never_prompts_microphone(self):
        self.access = 403
        await self.go()
        await self.entry.click()
        await self.status.filter(has_text="无法确认对话权限").wait_for()
        self.assertFalse(await self.page.locator('#homeVoiceChat').is_visible())
        self.assertEqual(await self.page.evaluate("captureCalls"),0)
        self.assertFalse(self.calls)

    async def test_distinct_reply_and_synthesis_errors_preserve_text_without_resend(self):
        for endpoint, expected in (("home-chat/turn", "本次对话请求未获授权"),
                                   ("tts/preview", "本次语音合成未获授权")):
            with self.subTest(endpoint=endpoint):
                await self.go()
                url = "**/api/" + endpoint
                await self.page.route(url, lambda route: route.fulfill(
                    status=403, content_type="text/html", body="<p>gateway detail</p>"))
                await self.entry.click()
                await self.status.filter(has_text=expected).wait_for(timeout=9000)
                log = self.page.locator("#homeVoiceChat [role=log]")
                question = await log.text_content()
                self.assertIn("个问题", question)
                self.assertNotIn("gateway detail", await self.status.text_content())
                self.assertTrue(await self.page.evaluate("tracks.length>0 && tracks.every(t=>t.readyState==='ended')"))
                await self.page.unroute(url)
                before = sum("/api/home-chat/turn" in path for path in self.paths)
                await self.page.locator("#homeVoiceChat [data-retry]").click()
                await self.status.filter(has_text="正在听").wait_for(timeout=4000)
                self.assertEqual(await log.text_content(), question)
                self.assertEqual(sum("/api/home-chat/turn" in path for path in self.paths), before)
                await self.stop.click()
                self.assertEqual(await log.text_content(), "")

    async def set_hidden(self, value):
        # Chromium runs the real modal/capture/worklet/WS code. Only lifecycle delivery
        # is simulated: desktop headless cannot display a vendor Android permission sheet.
        await self.page.evaluate("""value => {
          Object.defineProperty(document,'hidden',{configurable:true,get:()=>value});
          document.dispatchEvent(new Event('visibilitychange'));
        }""", value)

    async def pending_prompt(self):
        await self.go()
        await self.page.evaluate("window.delayPermission=true")
        await self.entry.click()
        await self.page.wait_for_function("typeof releasePermission==='function'")

    async def test_permission_sheet_returns_before_grant(self):
        await self.pending_prompt()
        await self.set_hidden(True)
        await self.set_hidden(False)
        self.assertTrue(await self.page.locator('#homeVoiceChat').is_visible())
        await self.page.evaluate("releasePermission()")
        await self.status.filter(has_text="正在听").wait_for(timeout=4000)
        await self.page.wait_for_function("playCount >= 1", timeout=9000)
        self.assertEqual(await self.page.evaluate("captureCalls"), 1)
        await self.stop.click()
        self.assertTrue(await self.page.evaluate("tracks.every(t=>t.readyState==='ended')"))

    async def test_permission_granted_while_sheet_still_covers_page(self):
        await self.pending_prompt()
        await self.set_hidden(True)
        await self.page.evaluate("releasePermission()")
        await self.page.wait_for_function("tracks[0].readyState==='ended'")
        self.assertFalse(any("/api/asr" in url for url in self.paths))
        self.assertEqual(await self.page.evaluate("captureCalls"), 1)
        await self.set_hidden(False)
        await self.status.filter(has_text="正在听").wait_for(timeout=4000)
        await self.page.wait_for_function("playCount >= 1", timeout=9000)
        self.assertEqual(await self.page.evaluate("captureCalls"), 2)
        await self.stop.click()
        self.assertTrue(await self.page.evaluate("tracks.every(t=>t.readyState==='ended')"))

    async def test_late_foreground_return_offers_retry_without_listening(self):
        await self.pending_prompt()
        await self.set_hidden(True)
        await self.page.evaluate("releasePermission()")
        await self.page.wait_for_function("tracks[0].readyState==='ended'")
        await self.page.wait_for_function("!document.querySelector('[data-retry]').hidden", timeout=5000)
        await self.set_hidden(False)
        self.assertTrue(await self.page.locator('#homeVoiceChat [data-retry]').is_visible())
        self.assertEqual(await self.page.evaluate("captureCalls"), 1)
        self.assertFalse(any("/api/asr" in url for url in self.paths))
        self.assertFalse(self.calls)

    async def test_guarded_second_request_cannot_reopen_after_explicit_stop(self):
        await self.pending_prompt()
        await self.set_hidden(True)
        await self.page.evaluate("releasePermission()")
        await self.page.wait_for_function("tracks[0].readyState==='ended'")
        await self.page.evaluate("window.delayPermission=true;window.releasePermission=null")
        await self.set_hidden(False)
        await self.page.wait_for_function("typeof releasePermission==='function' && captureCalls===2")
        await self.stop.click()
        await self.page.evaluate("releasePermission()")
        await self.page.wait_for_function("tracks.length===2 && tracks.every(t=>t.readyState==='ended')")
        self.assertFalse(await self.page.locator('#homeVoiceChat').is_visible())
        self.assertFalse(any("/api/asr" in url for url in self.paths))

    async def test_real_background_after_listening_never_restarts_capture(self):
        await self.go()
        await self.entry.click()
        await self.status.filter(has_text="正在听").wait_for(timeout=4000)
        await self.set_hidden(True)
        self.assertTrue(await self.page.evaluate("tracks.every(t=>t.readyState==='ended')"))
        await self.set_hidden(False)
        await self.page.locator('#homeVoiceChat [data-retry]').wait_for(timeout=2000)
        self.assertEqual(await self.page.evaluate("captureCalls"), 1)
        self.assertFalse(self.calls)

    async def test_pagehide_or_role_loss_discards_hidden_permission(self):
        for event in ('pagehide', 'kunyu-stage-media-standby'):
            with self.subTest(event=event):
                await self.pending_prompt()
                await self.set_hidden(True)
                await self.page.evaluate("name=>dispatchEvent(new Event(name))", event)
                await self.page.evaluate("releasePermission()")
                await self.page.wait_for_function("tracks[0].readyState==='ended'")
                await self.set_hidden(False)
                self.assertFalse(await self.page.locator('#homeVoiceChat').is_visible())
                self.assertEqual(await self.page.evaluate("captureCalls"), 1)
                self.assertFalse(self.calls)

    async def test_cancel_pending_permission(self):
        await self.go()
        await self.page.evaluate("window.delayPermission=true")
        await self.entry.click()
        await self.page.wait_for_function("typeof window.releasePermission==='function'")
        await self.stop.click()
        await self.page.evaluate("window.releasePermission()")
        await self.page.wait_for_function("tracks.length>0 && tracks.every(t=>t.readyState==='ended')")
        self.assertFalse(self.calls)
        self.assertFalse(self.synth)


if __name__=="__main__":
    unittest.main()
