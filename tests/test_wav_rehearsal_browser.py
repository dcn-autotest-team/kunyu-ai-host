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

    async def _page(self, browser, *, token=TOKEN, probe=None, width=390):
        context = await browser.new_context(
            viewport={"width": width, "height": 844 if width == 390 else 900}, service_workers="block",
        )
        async def local_only(route):
            if route.request.url.startswith(self.base + "/"):
                await route.continue_()
            else:
                await route.abort()
        await context.route("**/*", local_only)
        page = await context.new_page()
        page.set_default_timeout(8_000)
        self.requests = []

        def record(request):
            if "mode=offline-speakers" in request.url:
                self.requests.append(request.method)

        page.on("request", record)
        if probe:
            await page.route(self.base + "/api/host/feed?mode=offline-speakers", probe)
        await page.goto(self.base + "/host.html?token=" + token, wait_until="domcontentloaded")
        panel = page.locator("#offlineWavTrial")
        if not await panel.is_visible():
            await page.locator("#soundToggle").click()
        self.assertEqual(self.requests, [], "opening sound settings must not check or upload")
        await panel.locator("summary").click()
        return page

    async def test_disabled_or_restricted_trial_explains_next_step_without_upload(self):
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(
                executable_path=os.getenv("CHROMIUM_BIN"), headless=True,
            )
            for config, token, width in [("", "", 390), (TOKEN, "", 1440), (TOKEN, TOKEN, 390)]:
                with self.subTest(width=width, configured=bool(config), signed_in=bool(token)), \
                        mock.patch.dict(os.environ, {"KUNYU_CONTROL_TOKEN": config, "EVENT_CONTROL_TOKEN": ""}), \
                        mock.patch.object(trial_routes, "_configured_models", return_value=None):
                    page = await self._page(browser, token=token, width=width)
                    panel = page.locator("#offlineWavTrial")
                    await expect(panel.locator("summary")).to_contain_text("暂不能区分发言人")
                    hint = "访问权限" if config and not token else "用一段录音试一遍"
                    await expect(page.locator("#offlineWavNote")).to_contain_text(hint)
                    self.assertNotRegex(await panel.inner_text(), r"分节|主控|授权|令牌|[Tt]oken|模型")
                    await expect(page.locator("#offlineWavOptions,#offlineWavFile,#offlineWavRun")).to_have_count(0)
                    box = await panel.locator("summary").bounding_box()
                    self.assertGreaterEqual(min(box["width"], box["height"]), 44)
                    self.assertLessEqual(await page.evaluate("document.documentElement.scrollWidth - innerWidth"), 0)
                    async with page.expect_file_chooser() as chooser:
                        await page.get_by_role("button", name="用一段录音试一遍").click()
                    self.assertEqual(await (await chooser.value).element.get_attribute("id"), "testFile")
                    self.assertEqual(self.requests, ["GET"])
                    await page.context.close()
            await browser.close()

    async def test_probe_retry_then_access_change_never_automatically_submits(self):
        async def probe(route):
            if len(self.requests) == 1:
                return await route.fulfill(status=502, body="<html>HTTP 502</html>")
            if len(self.requests) == 2:
                return await route.fulfill(json={"code": 0, "data": {"available": True, "max_bytes": 0}})
            await route.continue_()

        fixture = Path(__file__)
        models = trial_routes.WavModels(fixture, fixture, fixture)
        with mock.patch.object(trial_routes, "_configured_models", return_value=models) as capability:
            async with async_playwright() as playwright:
                browser = await playwright.chromium.launch(
                    executable_path=os.getenv("CHROMIUM_BIN"), headless=True,
                )
                page = await self._page(browser, probe=probe)
                for _ in range(2):
                    await expect(page.locator("#offlineWavNote")).to_contain_text("重试")
                    await expect(page.locator("#offlineWavOptions")).to_have_count(0)
                    await page.get_by_role("button", name="重新检查").click()
                await expect(page.locator("#offlineWavFile")).to_be_enabled(timeout=3000)
                await page.locator("#offlineWavFile").set_input_files({
                    "name": "sample.wav", "mimeType": "audio/wav", "buffer": _wav([_tone(1)])[0].getvalue(),
                })
                self.assertEqual(self.requests, ["GET"] * 3)
                capability.return_value = None
                await page.get_by_role("button", name="同意上传并试跑").click()
                await expect(page.locator("#offlineWavNote")).to_contain_text("管理员")
                await expect(page.locator("#offlineWavOptions")).to_have_count(0)
                self.assertEqual(self.requests, ["GET"] * 3 + ["POST"])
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
