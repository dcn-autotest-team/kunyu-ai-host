"""Read-only director preflight. No probes, models, host or media service."""
import os
import tempfile
import unittest
import warnings
from pathlib import Path
from unittest.mock import Mock, call, patch
from urllib.parse import urlsplit

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from server import show_routes
from tests.test_show_kb_preflight import stage_ready
from tests.test_show_materials import HEADERS, WEB

try:
    from playwright.async_api import async_playwright, expect
except ImportError:
    async_playwright = None


PATH = "/api/show/preflight"
ENGINES = ("asr", "tts", "llm", "render")


def sample(key, **overrides):
    return {"key": key, "status": "up", "age_sec": 0, "latency_ms": 42,
            "http_status": 200, "url": "PRIVATE_URL", "detail": "PRIVATE_ERROR",
            "name": "PRIVATE_MODEL", **overrides}


class EnginePreflight(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        env = patch.dict(os.environ, KUNYU_CONTROL_TOKEN=HEADERS["X-Control-Token"])
        env.start()
        self.addCleanup(env.stop)
        app = web.Application()
        self.cache = Mock(spec=["snapshot", "interval"], interval=15)
        self.cache.snapshot.return_value = []
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", web.NotAppKeyWarning)
            app["probe_manager"] = self.cache
        self.state = show_routes.setup_show_routes(
            app, state_path=str(root / "state.json"), audit_path=str(root / "audit.jsonl"))
        app[show_routes.SHOW_INDEX]._operation = lambda *_: {"status": "unselected"}
        app.router.add_static("/", WEB)
        self.client = TestClient(TestServer(app))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)
        stage_ready(self.state)

    async def read(self, expected, stage="GO"):
        response = await self.client.get(PATH, headers=HEADERS)
        self.assertEqual(response.status, 200)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        data = (await response.json())["data"]
        self.assertNotIn("PRIVATE_", str(data))
        self.assertEqual(data["status"], stage)
        checks = {c["id"]: c for c in data["checks"] if c["id"] in ENGINES}
        self.assertEqual({key: c["state"] for key, c in checks.items()}, expected)
        for check in checks.values():
            self.assertFalse(check["critical"])
            self.assertFalse(check["ok"], "probe is not evidence of successful inference")
        return checks

    async def test_stage_only_go_survives_missing_engines_and_offline_stays_no_go(self):
        before = self.state.snapshot()
        self.cache.snapshot.return_value = [sample("app")] + [
            sample(key, status="down", http_status=None) for key in ENGINES]
        expected = dict.fromkeys(ENGINES, "down")
        await self.read(expected)
        self.cache.snapshot.assert_called_once_with()
        self.assertEqual(self.state.snapshot()["revision"], before["revision"])
        self.assertFalse(self.state.audit_items())
        self.state.set_stage_online(False)
        await self.read(expected, "NO-GO")
        self.assertEqual(self.cache.method_calls, [call.snapshot()] * 2)

    async def test_fresh_endpoints_are_not_generation_or_audio_acceptance(self):
        self.cache.snapshot.return_value = [
            sample("asr", latency_ms=999), sample("tts", latency_ms=1000),
            sample("llm", status="degraded"), sample("render", status="down", http_status=503)]
        checks = await self.read(dict(asr="reachable", tts="slow", llm="degraded", render="down"))
        self.assertIn("未验证转写", checks["asr"]["detail"])
        self.cache.snapshot.return_value = [sample(k) for k in ENGINES]
        checks = await self.read(dict.fromkeys(ENGINES, "reachable"))
        for c in checks.values():
            self.assertIn("未验证", c["detail"])

    async def test_startup_stale_unparseable_and_broken_caches_never_pass(self):
        unknown = dict.fromkeys(ENGINES, "unknown")
        for cache in [None, {}, [], [None, sample("app")], [sample("tts"), sample("tts")],
                      [sample("asr", age_sec=31), sample("llm", age_sec=-1),
                       sample("render", latency_ms=float("inf")), sample("tts", latency_ms=True)],
                      [sample("asr", status="other"), sample("llm", age_sec=None),
                       sample("render", http_status=500), sample("tts", http_status=True)]]:
            with self.subTest(cache=cache):
                self.cache.snapshot.return_value = cache
                await self.read(unknown)
        self.cache.snapshot.side_effect = RuntimeError("PRIVATE_ERROR")
        await self.read(unknown)
        self.assertEqual(self.state.preflight()["status"], "GO")
        public = self.state.snapshot()["preflight"]["checks"]
        self.assertFalse(set(ENGINES) & {item["id"] for item in public})

    async def test_cache_age_tracks_sampler_but_never_trusts_old_or_invalid_intervals(self):
        absent = list(show_routes._engine_checks(None))
        self.assertEqual([item["state"] for item in absent], ["unknown"] * 4)
        for interval, age, state in [(5, 10, "reachable"), (5, 10.1, "unknown"),
                                     (120, 61, "unknown"), (float("nan"), 0, "unknown"),
                                     (False, 0, "unknown"), (None, 0, "unknown")]:
            with self.subTest(interval=interval, age=age):
                self.cache.interval = interval
                self.cache.snapshot.return_value = [sample(k, age_sec=age) for k in ENGINES]
                await self.read(dict.fromkeys(ENGINES, state))

    async def test_only_authorized_desk_gets_engine_metadata(self):
        for headers in ({}, {"X-Control-Token": "wrong"}):
            response = await self.client.get(PATH + "?token=desk-test", headers=headers)
            checks = (await response.json())["data"]["checks"]
            self.assertFalse(set(ENGINES) & {c["id"] for c in checks})
        with patch.dict(os.environ, KUNYU_CONTROL_TOKEN="", EVENT_CONTROL_TOKEN=""):
            checks = (await (await self.client.get(PATH)).json())["data"]["checks"]
            self.assertFalse(set(ENGINES) & {c["id"] for c in checks})
        self.cache.snapshot.assert_not_called()

    @unittest.skipUnless(async_playwright, "Playwright required for console checks")
    async def test_read_only_director_entry_in_chromium(self):
        initial = [
            sample("asr"), sample("tts", latency_ms=1300), sample("llm", status="down"),
            sample("render", age_sec=900)]
        url = str(self.client.make_url("/console.html?token=desk-test"))
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(executable_path=os.getenv("KUNYU_TEST_CHROMIUM") or None)
            try:
                for width in (320, 390, 1366):
                    with self.subTest(width=width):
                        stage_ready(self.state)
                        self.cache.snapshot.return_value = initial
                        page = await browser.new_page(viewport={"width": width, "height": 844})
                        page.set_default_timeout(5500)
                        writes, errors = [], []
                        page.on("pageerror", lambda e: errors.append(str(e)))
                        page.on("request", lambda r: writes.append(r.method) if r.method != "GET" else None)
                        await page.route("**/*", lambda r: r.continue_() if
                                         urlsplit(r.request.url).netloc == urlsplit(url).netloc else r.abort())
                        await page.goto(url)
                        await page.get_by_role("button", name="仅查看", exact=True).click()
                        await page.get_by_role("button", name="工具与诊断").click()
                        summary = page.locator(".diag-head .engine-warning")
                        await expect(summary).to_contain_text("舞台 GO")
                        await expect(summary).to_contain_text("引擎待查")
                        rows = page.locator(".diag-checks")
                        await expect(rows).to_contain_text("现场声音 · 未静音")
                        await expect(rows).not_to_contain_text("声音输出正常")
                        for key, tone, text in [
                                ("asr", "neutral", "未验证转写"), ("tts", "bad", "响应慢"),
                                ("llm", "bad", "检查失败"), ("render", "neutral", "未确认")]:
                            row = page.locator(f'.diag-checks [data-check="{key}"]')
                            await expect(row).to_have_attribute("data-tone", tone)
                            await expect(row).to_contain_text(text)
                            await row.scroll_into_view_if_needed()
                            bounds = await row.bounding_box()
                            self.assertLessEqual(bounds["x"] + bounds["width"], width + 1)
                        # Re-open from the existing navigation; do not use a test-only refresh.
                        self.cache.snapshot.return_value = [sample(k) for k in ENGINES]
                        await page.locator('.rail [data-tab="agenda"]').click()
                        await page.get_by_role("button", name="工具与诊断").click()
                        await expect(rows).to_contain_text("语音合成 · 接口可达，未验证出声")
                        await expect(summary).to_have_count(0)
                        self.assertEqual(writes + errors, [])
                        self.assertFalse(self.state.audit_items())
                        await page.close()
            finally:
                await browser.close()
