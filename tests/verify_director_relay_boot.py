"""Browser acceptance for relative URLs delivered by the real path-isolating relay.

Run from the repository root: PYTHONPATH=. python tests/verify_director_relay_boot.py
Set CHROMIUM_BIN to use an installed Chromium. All state and requests are local.
"""
import asyncio
import io
import os
import threading
from pathlib import Path
from urllib.parse import urlsplit

from aiohttp import web
from aiohttp.test_utils import TestServer
from PIL import Image
from playwright.async_api import async_playwright, expect

from deploy.relay.kunyu_path_proxy import Handler, ProxyConfig, ThreadingHTTPServer, _drop_upstream_connection
from server.show_routes import setup_show_routes

WEB = Path(__file__).resolve().parents[1] / "web"
COVER = "b" * 32 + ".webp"


async def run():
    app = web.Application()
    state = setup_show_routes(app, state_path="", audit_path="")
    state.update_meeting({"running": True, "state": "discussing"})
    seen = []
    end_requests = []
    errors = []
    image_data = io.BytesIO()
    Image.new("RGB", (32, 18), "red").save(image_data, format="WEBP")

    async def host_status(request):
        return web.json_response({"code": 0, "data": {"running": True, "started_at": 123, "brain": {"state": "discussing"}}})

    async def end_stage(request):
        end_requests.append(await request.json())
        return web.json_response({"code": 0, "data": {"host_ended": True, "stage": {"ack": {"acked": True}}}})

    async def covers(request):
        return web.json_response({"code": 0, "data": {"slides": [{"id": COVER}], "builtins": [{"id": "builtin-1"}]}})

    async def cover_file(request):
        return web.Response(body=image_data.getvalue(), content_type="image/webp")

    app.router.add_get("/api/host/status", host_status)
    app.router.add_post("/api/host/end-with-stage", end_stage)
    app.router.add_get("/api/stage/covers", covers)
    app.router.add_get("/api/stage/covers/file/" + COVER, cover_file)
    app.router.add_static("/", WEB)

    async with TestServer(app) as upstream:
        target = ("127.0.0.1", upstream.port)

        class Relay(Handler):
            config = ProxyConfig("/kunyu", target, ("127.0.0.1", 1), "fixture", "local", "http")

            def log_message(self, fmt, *args):
                pass

            def finish(self):
                try:
                    super().finish()
                finally:
                    _drop_upstream_connection("http", *target)

        with ThreadingHTTPServer(("127.0.0.1", 0), Relay) as relay:
            relay.daemon_threads = True
            thread = threading.Thread(target=relay.serve_forever, daemon=True)
            thread.start()
            try:
                async with async_playwright() as pw:
                    browser = await pw.chromium.launch(executable_path=os.getenv("CHROMIUM_BIN"))
                    try:
                        for public, prefix in [(f"http://127.0.0.1:{upstream.port}", ""),
                                               (f"http://127.0.0.1:{relay.server_port}", "/kunyu")]:
                            async with (await browser.new_context(
                                    http_credentials={"username": "fixture", "password": "local"})) as ctx:
                                page = await ctx.new_page()
                                page.set_default_timeout(5000)
                                page.on("pageerror", lambda err: errors.append(str(err)))
                                page.on("response", lambda r: seen.append((urlsplit(r.url).path, r.status)))
                                await page.goto(public + prefix + "/console-next.html?rehearsal=1&remote=1&workspace=full")
                                # 编导台已不挂会议主线流程条（2026-12-11），直接验证舞台页本身。
                                print("entry:", prefix or "/",
                                      "script:", await page.locator("script[src*='stage-cover-url']").get_attribute("src"),
                                      "uncaught:", errors, flush=True)
                                # 正式入口（remote=1）会弹一次「接管本场导播？」；有弹窗先授权，否则走右侧条。
                                consent = page.locator("#directorConsent")
                                try:
                                    await consent.wait_for(state="visible", timeout=3000)
                                    await page.locator("#directorConsentAllow").click()
                                except Exception:
                                    await page.locator("#rbAcquire").click()
                                await expect(page.locator("#rbLease")).to_have_text("已接管")
                                await page.locator('[data-tab="agenda"]').click()
                                await page.locator('[data-source="standby"]').click()
                                tile = page.get_by_role("button", name="轮播图 1", exact=True)
                                await tile.click()
                                await expect(tile.locator("img")).to_have_js_property("naturalWidth", 32)
                                end = page.locator("#rbEnd")
                                await end.click()
                                await page.locator("dialog.ma-confirm[open] [data-a=yes]").click()
                                await expect(page.locator("#message")).to_contain_text("数字人已断开")
                                assert end_requests[-1]["lease_id"] and end_requests[-1]["expected_revision"] == state.snapshot()["revision"]
                                for path in ("assets/js/stage-cover-url.js", "assets/js/copy-assist.js",
                                             "api/show/state", "api/stage/covers", "api/stage/covers/file/" + COVER,
                                             "api/host/status", "api/host/end-with-stage"):
                                    assert (prefix + "/" + path, 200) in seen, path
                                stage = await ctx.new_page()
                                stage.on("pageerror", lambda err: errors.append(str(err)))
                                stage.on("response", lambda r: seen.append((urlsplit(r.url).path, r.status)))
                                await stage.goto(public + prefix + "/index.html")
                                await stage.wait_for_load_state("domcontentloaded")
                                assert await stage.locator("#video").count() == 1
                                await stage.close()
                                assert not errors, errors
                                assert not any("/kunyu/kunyu/" in path for path, _ in seen), seen
                                release = page.locator("#rbRelease")
                                if await release.is_visible():
                                    await release.click()
                                await expect(page.locator("#rbLease")).not_to_have_text("已接管")
                                seen.clear()
                                print("PASS:", prefix or "/", "stage boot, takeover, cover listing and pixels, end route")
                        assert len(end_requests) == 2
                    finally:
                        await browser.close()
            finally:
                await asyncio.to_thread(relay.shutdown)
                thread.join()


if __name__ == "__main__":
    asyncio.run(run())
