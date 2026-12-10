"""Two-browser-page regression for console-next -> Show Control -> index."""
import asyncio
import json
import os
import re
import sys
import tempfile
from pathlib import Path

from aiohttp import web
from PIL import Image
from playwright.async_api import async_playwright, expect


async def run(root):
    root = root.resolve()
    sys.path.insert(0, str(root))
    from server import deck_routes
    from server.show_routes import setup_show_routes
    original_convert = deck_routes.convert

    async def fixture_convert(work, extension):
        if extension != ".pptx":
            return await original_convert(work, extension)
        paths = [work / f"fixture-{i}.jpg" for i in (1, 2)]
        for path, color in zip(paths, ("red", "blue")):
            Image.new("RGB", (48, 24), color).save(path)
        return paths

    deck_routes.convert = fixture_convert
    with tempfile.TemporaryDirectory() as folder:
        deck_routes.ROOT = Path(folder)
        @web.middleware
        async def stage_network(request, handler):
            if request.path == "/api/show/state" and request.headers.get("X-Stage-Test"):
                await asyncio.sleep(1.55)
            return await handler(request)

        app = web.Application(middlewares=[stage_network])
        setup_show_routes(app, state_path="", audit_path="")
        from server.stage_cover_routes import setup_stage_cover_routes
        os.environ["KUNYU_STAGE_COVERS_DIR"] = folder
        cover_id = "3" * 32 + ".webp"
        Image.new("RGB", (64, 36), "navy").save(Path(folder) / cover_id)
        (Path(folder) / "manifest.json").write_text(json.dumps({"slides": ["builtin-1", "builtin-2", cover_id]}))
        setup_stage_cover_routes(app)
        webroot = root / "web"

        async def static(request):
            p = webroot / request.match_info["path"]
            if p.is_file():
                return web.FileResponse(p)
            if request.path.startswith("/api/"):
                return web.json_response({"code": 0, "data": {}})
            if request.path.endswith((".js", ".css")):
                return web.Response(text="", content_type=(
                    "text/javascript" if request.path.endswith(".js") else "text/css"))
            return web.Response(status=404)

        app.router.add_get("/{path:.*}", static)
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        url = f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}"
        failures = []
        async def check(label, test):
            try:
                await test()
                print("PASS", label)
            except Exception as exc:
                failures.append(label)
                print("FAIL", label, (str(exc).splitlines() or [type(exc).__name__])[0])

        try:
            async with async_playwright() as pw:
                browser = await pw.chromium.launch(executable_path=os.environ.get("CHROMIUM_BIN"), args=["--no-sandbox"])
                ctx = await browser.new_context()
                stage = await ctx.new_page()
                desk = await ctx.new_page()
                await stage.goto(url + "/index.html?show_control=1")
                await desk.goto(url + "/console-next.html?rehearsal=1&remote=1")
                await desk.locator("#takeoverConfirm").click(timeout=5000)
                await expect(desk.locator("#rbLease")).to_have_text("已接管")
                if await desk.locator("#avatarPrompt").is_visible():
                    await desk.locator("#avatarLater").click()
                await desk.locator("#kind").select_option("card")
                await desk.locator("#copy").fill("联调标题卡")
                await desk.locator("#apply").click()
                await expect(desk.locator("#preview b")).to_have_text("联调标题卡")
                assert not await stage.locator("#showLowerThird").is_visible()
                await desk.locator("#take").click()
                await expect(stage.locator("#showLowerName")).to_have_text("联调标题卡")
                await check("title card fills stage", lambda: expect(stage.locator("#showLowerThird")).to_have_class("show-lower-third is-title-card", timeout=2200))

                # PPT converter is stubbed; real HTTP upload, deck registration,
                # JPEG delivery, command/lease/WS and DOM painting are exercised.
                upload = await desk.request.post(url + "/api/show/decks", multipart={
                    "file": {"name": "测试文稿.pptx", "mimeType": "application/octet-stream", "buffer": b"converter fixture"}})
                assert upload.status == 201, await upload.text()
                deck = await upload.json()
                await desk.evaluate("(d) => KunyuRehearsal.command('graphic_preview', {...d,kind:'deck', source:'slides',layout:'full',text:d.title,page:1})", deck)
                await expect(stage.locator("#stageDeckPage")).to_be_hidden()
                await check("preview displays PPT page", lambda: expect(desk.locator("#preview")).to_have_class("pic slides", timeout=2200))
                await desk.locator("#take").click()
                await expect(stage.locator("#stageDeckPage")).to_be_visible()
                await stage.wait_for_function("document.querySelector('#stageDeckPage').naturalWidth === 48")
                await check("program monitor shows PPT", lambda: expect(desk.locator("#program")).to_have_class("pic slides", timeout=2200))
                await desk.locator("#pgNext").click()
                await expect(stage.locator("#stageDeckPage")).to_have_attribute("src", f"/api/show/decks/{deck['id']}/2.jpg")
                await stage.wait_for_function("document.querySelector('#stageDeckPage').complete && document.querySelector('#stageDeckPage').naturalWidth===48")

                slow = await ctx.new_page()
                await slow.set_extra_http_headers({"X-Stage-Test":"1"})
                await slow.route("**/stage-sidebar.js?*", lambda route: route.abort())
                await slow.goto(url + "/index.html")
                async def slow_ppt():
                    await slow.wait_for_function("document.querySelector('#stageDeckPage').naturalWidth===48 && !document.querySelector('#stageDeckPage').hidden", timeout=4800)
                await check("slow bootstrap still paints PPT without sidebar", slow_ppt)
                await slow.close()

                # Stage the next title after switching its editor draft explicitly.
                await desk.locator("#copy").fill("文稿后回到标题")
                await desk.locator("#apply").click()
                await desk.locator("#take").click()
                async def replaced():
                    await expect(stage.locator("#showLowerName")).to_have_text("文稿后回到标题", timeout=2800)
                    await expect(stage.locator("#stageDeckPage")).to_be_hidden(timeout=2800)
                await check("next title replaces active PPT", replaced)

                await desk.evaluate("() => KunyuRehearsal.command('captions_set', {visible:false,mode:'off'})")
                await desk.locator('[data-output="字幕"]').click()
                async def caption_restored():
                    await expect(stage.locator("body")).not_to_have_class(re.compile(r"captions-off"), timeout=2800)
                    await stage.evaluate("() => showSubtitleCue('彩排字幕回归', '鲲语')")
                    await expect(stage.locator("#programOverlayCaption")).to_be_visible(timeout=2800)
                    assert await stage.locator("#programOverlayCaption").evaluate(
                        "(e) => +getComputedStyle(e).zIndex > +getComputedStyle(document.getElementById('showLowerThird')).zIndex")
                    await desk.locator('[data-output="字幕"]').click()
                    await expect(stage.locator("#programOverlayCaption")).to_be_hidden()
                await check("caption can reopen after off and displays above title", caption_restored)

                sound = desk.locator('[data-output="舞台声音"]')
                await sound.click()
                await stage.wait_for_function("document.querySelector('#audio').muted")
                await sound.click()
                await stage.wait_for_function("!document.querySelector('#audio').muted")
                await check("no audio track does not claim playback", lambda: expect(desk.locator("#message")).to_contain_text("舞台音轨未播放", timeout=1800))

                rec = desk.locator('[data-output="录制"]')
                await stage.evaluate("() => { sessionid = 'fixture-session'; }")
                await stage.route("**/record", lambda route: route.fulfill(status=200, content_type="text/html", body="<p>sign in</p>"))
                await rec.click()
                async def rejected_record():
                    await expect(desk.locator("#message")).to_contain_text("录像接口未返回有效结果", timeout=2800)
                    await expect(rec).to_have_attribute("aria-pressed", "false")
                await check("recording rejects HTTP 200 HTML", rejected_record)
                await stage.unroute("**/record")
                await stage.route("**/record", lambda route: route.fulfill(status=200, json={"code":0}))
                async def record_ok():
                    await stage.evaluate("() => { recording=false; }")
                    await desk.evaluate("() => KunyuRehearsal.refresh()")
                    data=await desk.evaluate("() => KunyuRehearsal.command('record_start')")
                    assert data["stage_result"]["recording"] is True and data["state"]["avatar"]["recording"] is True
                    await expect(rec).to_have_attribute("aria-pressed", "true")
                    await rec.click()
                    await expect(rec).to_have_attribute("aria-pressed", "false")
                await check("recording requires actual stage and valid response", record_ok)

                display = desk.locator('[data-output="舞台大屏"]')
                # The normal monitor supports a document-level overlay when an
                # automated remote action cannot grant native fullscreen.
                await stage.evaluate("() => { document.documentElement.requestFullscreen=()=>Promise.reject(Error('gesture required')); }")
                await display.click()
                await expect(stage.locator("#bigscreen")).to_be_visible()
                await display.click()
                await expect(stage.locator("#bigscreen")).to_be_hidden()
                print("PASS program mute and normal stage overlay open/close")

                async def stage_cover():
                    await desk.locator('[data-tab="sources"]').click()
                    await desk.locator('[data-source="standby"]').click()
                    await desk.get_by_role("button", name="轮播图 3", exact=True).click()
                    await desk.locator("#apply").click()
                    await desk.wait_for_function("id => KunyuRehearsal.state?.preview?.data?.cover_id === id", arg=cover_id, timeout=2600)
                    await expect(desk.locator("#preview")).to_have_class("pic standby")
                    await expect(stage.locator("#guestStandby")).to_be_hidden()
                    await desk.locator("#take").click()
                    await expect(desk.locator("#program")).to_have_class("pic standby")
                    await stage.wait_for_function("document.querySelector('.show-standby-cover')?.naturalWidth === 64")
                    await expect(stage.locator(".show-standby-cover")).to_be_visible()
                    await stage.reload()
                    await stage.wait_for_function("document.querySelector('.show-standby-cover')?.naturalWidth === 64")
                    await expect(stage.locator(".show-standby-cover")).to_be_visible()
                    assert await stage.locator('#guestStandbyTitle').is_hidden()
                await check("published cover 3 stays on stage after TAKE and refresh", stage_cover)

                async def deck_after_rollback():
                    await desk.locator("#back").click()
                    await expect(stage.locator("#guestStandby")).to_be_hidden()
                    await desk.locator('[data-tab="agenda"]').click()
                    await desk.get_by_role("button",name="准备",exact=True).nth(2).click()
                    await desk.locator("#kind").select_option("deck")
                    await desk.locator(".deck-library input[type=file]").set_input_files(
                        {"name":"回切后文稿.pptx","mimeType":"application/octet-stream","buffer":b"converter fixture"})
                    await expect(desk.locator("#apply")).to_be_enabled()
                    await desk.locator("#apply").click()
                    await expect(desk.locator("#preview")).to_have_class("pic slides")
                    await expect(stage.locator("#stageDeckPage")).to_be_hidden()
                    await desk.locator("#take").click()
                    await expect(stage.locator("#stageDeckPage")).to_be_visible(timeout=2500)
                    await expect(stage.locator("#guestStandby")).to_be_hidden()
                    await desk.locator("#pgNext").click()
                    await expect(stage.locator("#stageDeckPage")).to_have_attribute("src",re.compile(r"/2\.jpg$"))
                    await stage.wait_for_function("document.querySelector('#stageDeckPage').naturalWidth === 48")
                await check("standby rollback -> agenda deck -> TAKE and flip without restoring standby",deck_after_rollback)

                async def invalid_cover():
                    await desk.evaluate("() => KunyuRehearsal.command('preview_set',{scene:'holding',data:{title:'备用',cover_id:'https://example.invalid/evil'}})")
                    assert not (await desk.evaluate("() => KunyuRehearsal.state.preview.data")).get("cover_id")
                await check("arbitrary image URL is not accepted", invalid_cover)

                await desk.evaluate("() => KunyuRehearsal.command('panic', {})")
                await expect(stage.locator("#guestStandby")).to_be_visible()
                await expect(stage.locator(".show-standby-cover")).to_be_hidden()
                await expect(stage.locator("#guestStandbyTitle")).to_be_visible()
                await expect(stage.locator("#stageDeckPage")).to_be_hidden()
                print("PASS preview isolation, JPEG fetch, flip and panic")
                await stage.close()
                await desk.evaluate("() => KunyuRehearsal.refresh()")
                async def offline():
                    result=await desk.evaluate("() => KunyuRehearsal.command('record_start')")
                    assert result["degraded"] and not result["state"]["avatar"]["recording"]
                await check("main stage offline never marks recording active", offline)
                from server.show_routes import SHOW_STATE
                state = app[SHOW_STATE]
                class AudienceOnly:
                    def __init__(self):
                        self.revisions = []
                    def online(self):
                        return False
                    async def push_state(self, state):
                        self.revisions.append(state["revision"])
                        return False
                    async def send_command(self, *_args):
                        raise AssertionError("viewer cannot execute commands")
                async def audience_only():
                    bridge=AudienceOnly()
                    async def write(action, args):
                        status=await desk.evaluate("() => KunyuRehearsal.status()")
                        result=await state.execute({
                            "command_id": "audience-fixture-"+action, "actor": status["lease"]["actor"],
                            "action": action, "args": args, "lease_id": status["leaseId"],
                            "expected_revision":state.snapshot()["revision"]
                        },deliver=bridge)
                        assert result["degraded"] and not result["ack"]["acked"]
                    await write("captions_set", {"visible":False})
                    await write("audio_set", {"muted":True})
                    assert len(bridge.revisions)==2 and bridge.revisions[0] < bridge.revisions[1]
                await check("state still broadcasts to read-only viewers", audience_only)

        finally:
            await runner.cleanup()
        if failures:
            raise SystemExit(1)


if __name__ == "__main__":
    asyncio.run(run(Path(sys.argv[1]) if len(sys.argv) > 1 else Path.cwd()))
