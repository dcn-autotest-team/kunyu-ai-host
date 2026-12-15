"""Required Chromium clicks: actual host assets, private route and real worker."""
import asyncio
import os
from pathlib import Path
import sys
import unittest
from unittest import mock

from aiohttp import web
from playwright.async_api import async_playwright, expect

from server.auth_middleware import control_auth_middleware
from server import wav_rehearsal_routes as trial_routes
from tests.test_wav_rehearsal import _tone, _wav

ROOT = Path(__file__).resolve().parents[1]
TOKEN = "synthetic-offline-wav-browser"
# Only model factories are substituted. The child uses the real worker, binary
# protocol, PCM validation, segmenting, speaker grouping, and deadlines.
BOOT = r"""
import runpy
import sys
import time
from types import SimpleNamespace
import numpy as np

class Stream:
    def accept_waveform(self, rate, pcm):
        assert rate == 16000
        self.pcm = pcm
    def input_finished(self):
        pass

class Recognition:
    def create_stream(self):
        return Stream()
    def decode_stream(self, stream):
        if sys.argv[1] == "hang":
            time.sleep(900)
        stream.result = SimpleNamespace(text="合成测试文字")

class Embedding:
    dim = 192
    def __init__(self, config):
        pass
    def create_stream(self):
        return Stream()
    def is_ready(self, stream):
        return True
    def compute(self, stream):
        result = np.zeros(192, dtype=np.float32)
        result[int(stream.pcm.mean() < 0)] = 1
        return result

sys.modules["sherpa_onnx"] = SimpleNamespace(
    OfflineRecognizer=SimpleNamespace(from_sense_voice=lambda **kw: Recognition()),
    SpeakerEmbeddingExtractorConfig=lambda **kw: SimpleNamespace(validate=lambda: True),
    SpeakerEmbeddingExtractor=Embedding,
)
runpy.run_module("server.wav_rehearsal_worker", run_name="__main__")
"""


class WavRehearsalBrowserGate(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        app = web.Application(middlewares=[control_auth_middleware])
        trial_routes.setup(app)
        app.router.add_get("/api/host/feed", trial_routes.availability)

        async def upload(request):
            self.assertEqual(request.query.get("mode"), trial_routes.MODE)
            return await trial_routes.upload(request, meeting_live=lambda: False)

        async def file(request):
            path = request.match_info["path"]
            if path.startswith("api/"):
                return web.json_response({"code": 0, "data": {}})
            source = (ROOT / "web" / path).resolve()
            if source.is_relative_to(ROOT / "web") and source.is_file():
                return web.FileResponse(source)
            return web.Response(status=404)

        app.router.add_post("/api/host/feed", upload)
        app.router.add_get("/{path:.*}", file)
        runner = web.AppRunner(app)
        await runner.setup()
        self.addAsyncCleanup(runner.cleanup)
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        self.base = f"http://127.0.0.1:{runner.addresses[0][1]}"
        config = mock.patch.dict(os.environ, {"KUNYU_CONTROL_TOKEN": TOKEN})
        config.start()
        self.addCleanup(config.stop)

    async def _page(self, browser):
        context = await browser.new_context(
            viewport={"width": 390, "height": 820}, service_workers="block",
        )
        async def local_only(route):
            if route.request.url.startswith(self.base + "/"):
                await route.continue_()
            else:
                await route.abort()
        await context.route("**/*", local_only)
        page = await context.new_page()
        page.set_default_timeout(8_000)
        await page.goto(self.base + "/host.html?token=" + TOKEN, wait_until="domcontentloaded")
        panel = page.locator("#offlineWavTrial")
        if not await panel.is_visible():
            await page.locator("#soundToggle").click()
        await panel.locator("summary").click()
        return page

    async def test_disabled_model_does_not_offer_upload_or_remove_normal_trial(self):
        with mock.patch.object(trial_routes, "_configured_models", return_value=None):
            async with async_playwright() as playwright:
                browser = await playwright.chromium.launch(
                    executable_path=os.getenv("CHROMIUM_BIN"), headless=True,
                )
                page = await self._page(browser)
                await expect(page.locator("#offlineWavNote")).to_contain_text("未启用或缺少离线模型")
                await expect(page.locator("#offlineWavFile")).not_to_be_visible()
                await expect(page.get_by_role("button", name="用一段录音试一遍")).to_be_visible()
                await browser.close()

    async def test_actual_child_timeout_browser_stop_and_subsequent_trial(self):
        model_file = Path(__file__).resolve()
        models = trial_routes.WavModels(model_file, model_file, model_file)
        samples = _wav([_tone(1), _tone(-1)] * 2)[0].getvalue()
        mode = "hang"
        processes = asyncio.Queue()
        child_processes = []
        orig_spawn = trial_routes._spawn_worker

        async def spawn():
            process = await orig_spawn()
            child_processes.append(process)
            processes.put_nowait(process)
            return process

        with mock.patch.object(trial_routes, "_configured_models", return_value=models), \
                mock.patch.object(trial_routes, "_worker_command",
                                  side_effect=lambda: (sys.executable, "-B", "-c", BOOT, mode)), \
                mock.patch.object(trial_routes, "_spawn_worker", side_effect=spawn), \
                mock.patch.object(trial_routes, "WORKER_SECONDS", 2):
            async with async_playwright() as playwright:
                browser = await playwright.chromium.launch(
                    executable_path=os.getenv("CHROMIUM_BIN"), headless=True,
                )
                page = await self._page(browser)
                file = page.locator("#offlineWavFile")
                await expect(file).to_be_visible()
                await file.set_input_files({"name": "synthetic.wav", "mimeType": "audio/wav",
                                            "buffer": samples})
                start = page.locator("#offlineWavRun")
                async with page.expect_response(lambda resp: resp.request.method == "POST"
                                                and "mode=offline-speakers" in resp.url) as pending:
                    await start.click()
                response = await pending.value
                self.assertEqual(response.status, 504)
                first = await asyncio.wait_for(processes.get(), timeout=3)
                self.assertIsNotNone(first.returncode)
                await expect(start).to_be_enabled()

                await start.click()
                second = await asyncio.wait_for(processes.get(), timeout=3)
                await page.locator("#offlineWavCancel").click()
                await expect(start).to_be_enabled()
                await asyncio.wait_for(second.wait(), timeout=3)
                await expect(page.locator("#offlineWavResult")).not_to_be_visible()

                mode = "normal"
                await start.click()
                await expect(page.locator("#offlineWavResult")).to_contain_text("发言人 A")
                await expect(page.locator("#offlineWavResult")).to_contain_text("发言人 B")
                await expect(page.locator("#offlineWavDownload")).to_be_visible()
                self.assertTrue(all(p.returncode is not None for p in child_processes))
                await browser.close()
