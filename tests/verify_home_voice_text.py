"""Text composer / suggestion chips in the private home AI dialog.

Real dialog markup + CSS + JS in Chromium; fake access/turn/TTS APIs; no mic
required for typed chat. Run:
    CHROMIUM_EXECUTABLE=/path/to/chromium python -m unittest tests.verify_home_voice_text -v
"""
import asyncio
import json
import os
import re
import unittest
from pathlib import Path

from aiohttp import web
from aiohttp.test_utils import TestServer
from playwright.async_api import async_playwright

try:
    from . import verify_home_voice_bargein as base
except ImportError:  # direct execution
    import verify_home_voice_bargein as base

ROOT = Path(__file__).resolve().parents[1]


def _markup() -> str:
    html = (ROOT / "web/index.html").read_text(encoding="utf-8")
    entry = re.search(r'<button id="homeVoiceStart".*?</button>', html, re.S)[0]
    dialog = re.search(r'<dialog id="homeVoiceChat".*?</dialog>', html, re.S)[0]
    css = re.search(r'<link rel="stylesheet" href="assets/css/home-voice-chat\.css(?:\?[^"]*)?">', html)[0]
    js = re.search(r'<script src="assets/js/home-voice-chat\.js(?:\?[^"]*)?" defer></script>', html)[0]
    return f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">{css}</head><body>
<nav>{entry}</nav>{dialog}
<div id="meetingPhaseOverlay" hidden></div>{js}</body></html>"""


class TextComposer(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.turns = []
        self.mic_calls = 0
        self.html = _markup()

        async def index(request):
            return web.Response(text=self.html, content_type="text/html")

        async def access(request):
            return web.json_response({"available": True})

        async def status(request):
            return web.json_response({"code": 0, "data": {"running": False}})

        async def programme(request):
            return web.json_response({"code": 0, "data": {"voice": "zh_spark_yanglan"}})

        async def turn(request):
            body = await request.json()
            self.turns.append(body)
            n = len(self.turns)
            stream = web.StreamResponse(headers={"Content-Type": "text/event-stream; charset=utf-8"})
            await stream.prepare(request)
            for frame in (
                'event: sentence\ndata: {"text":"第%d次回答。"}\n\n' % n,
                'event: done\ndata: {}\n\n',
            ):
                await stream.write(frame.encode())
            return stream

        async def tts(request):
            return web.Response(body=base.tone(0.08), content_type="audio/wav")

        app = web.Application()
        for prefix in ("/kunyu", ""):
            app.router.add_static(prefix + "/assets", ROOT / "web/assets")
            app.router.add_get(prefix + "/index.html", index)
            app.router.add_get(prefix + "/api/home-chat/access", access)
            app.router.add_get(prefix + "/api/host/status", status)
            app.router.add_get(prefix + "/api/programme", programme)
            app.router.add_post(prefix + "/api/home-chat/turn", turn)
            app.router.add_post(prefix + "/api/tts/preview", tts)
        self.server = TestServer(app)
        await self.server.start_server()
        self.pw = await async_playwright().start()
        self.browser = await self.pw.chromium.launch(
            executable_path=os.getenv("CHROMIUM_EXECUTABLE"),
            args=["--no-sandbox", "--autoplay-policy=no-user-gesture-required"])
        self.page = await self.browser.new_page(viewport={"width": 760, "height": 900})
        self.page.set_default_timeout(8000)
        self.errors = []
        self.page.on("pageerror", lambda error: self.errors.append(str(error)))
        await self.page.add_init_script("""(() => {
            window.mic_calls = 0;
            if (navigator.mediaDevices) navigator.mediaDevices.getUserMedia = async () => {
                window.mic_calls++;
                throw new DOMException('unexpected microphone', 'NotAllowedError');
            };
        })()""")
        # AudioWorkletNode isn't constructed by typed chat; keep the guard harmless.
        await self.page.goto(str(self.server.make_url("/kunyu/index.html")))
        await self.page.wait_for_function("!document.getElementById('homeVoiceStart').disabled")
        await self.page.evaluate("document.getElementById('homeVoiceChat').showModal()")

    async def asyncTearDown(self):
        await self.browser.close()
        await self.pw.stop()
        await self.server.close()
        self.assertFalse(self.errors)

    def dialog(self):
        return self.page.locator("#homeVoiceChat")

    def input(self):
        return self.page.locator("#homeVoiceChat [data-text-input]")

    async def test_suggestion_sends_text_without_microphone_and_renders_chat_thread(self):
        chip = self.page.locator("#homeVoiceChat [data-suggestions] button").nth(1)
        text = await chip.text_content()
        await chip.click()
        await self.page.wait_for_function("document.querySelectorAll('#homeVoiceChat [role=log] .home-voice-line').length === 2")
        self.assertEqual(self.turns[0]["messages"][-1], {"role": "user", "content": text})
        self.assertEqual(await self.page.evaluate("window.mic_calls"), 0)
        roles = await self.page.locator("#homeVoiceChat [role=log] .home-voice-line").evaluate_all(
            "els => els.map(e => e.dataset.role)")
        self.assertEqual(roles, ["user", "assistant"])
        self.assertEqual(await self.page.locator("#homeVoiceChat [data-count]").text_content(), "2")
        self.assertIn("第1次回答", await self.page.locator("#homeVoiceChat [role=log]").text_content())
        self.assertIn("第1次回答", await self.page.locator("#homeVoiceChat [data-caption]").text_content())

    async def test_typed_followup_uses_enter_then_send_button_and_keeps_history(self):
        await self.input().fill("今天几点开会？")
        self.assertFalse(await self.page.locator("#homeVoiceChat [data-send]").is_disabled())
        await self.input().press("Enter")
        await self.page.wait_for_function("document.querySelectorAll('#homeVoiceChat [role=log] .home-voice-line').length === 2")
        self.assertEqual(await self.input().input_value(), "")
        self.assertEqual(self.turns[0]["messages"], [{"role": "user", "content": "今天几点开会？"}])

        await self.input().fill("那需要准备什么？")
        await self.page.locator("#homeVoiceChat [data-send]").click()
        await self.page.wait_for_function("document.querySelectorAll('#homeVoiceChat [role=log] .home-voice-line').length === 4")
        msgs = self.turns[1]["messages"]
        self.assertEqual([m["role"] for m in msgs], ["user", "assistant", "user"])
        self.assertEqual(msgs[-1]["content"], "那需要准备什么？")
        self.assertIn("第1次回答", msgs[1]["content"])
        self.assertEqual(await self.page.locator("#homeVoiceChat [data-count]").text_content(), "4")
        self.assertEqual(await self.input().input_value(), "")

    async def test_mic_denied_still_allows_typed_chat(self):
        # Real entry path: permission is rejected, then the operator can type.
        await self.page.evaluate("document.getElementById('homeVoiceChat').close()")
        await self.page.locator("#homeVoiceStart").click()
        await self.page.wait_for_function(
            "document.querySelector('#homeVoiceChat').dataset.callPhase === 'error'")
        self.assertIn("未获得麦克风权限", await self.page.locator("#homeVoiceChat [role=status]").text_content())
        await self.input().fill("麦克风不可用，用文字问。")
        await self.input().press("Enter")
        await self.page.wait_for_function("document.querySelectorAll('#homeVoiceChat [role=log] .home-voice-line').length === 2")
        self.assertEqual(self.turns[-1]["messages"][-1], {"role": "user", "content": "麦克风不可用，用文字问。"})
        self.assertEqual(await self.page.evaluate("window.mic_calls"), 1)
        self.assertIn("第1次回答", await self.page.locator("#homeVoiceChat [data-caption]").text_content())

    async def test_send_button_disabled_until_text_present(self):
        send = self.page.locator("#homeVoiceChat [data-send]")
        self.assertTrue(await send.is_disabled())
        await self.input().fill("   ")
        self.assertTrue(await send.is_disabled())
        await self.input().fill("你好")
        self.assertFalse(await send.is_disabled())
        await self.input().fill("")
        self.assertTrue(await send.is_disabled())


if __name__ == "__main__":
    unittest.main()
