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

                def ck(label,result,observed=None):
                    if not result: failures.append(label); print('FAIL',label,observed,flush=True)
                    else: print('PASS',label,flush=True)
                async def scene_state():
                    return await desk.evaluate("() => {const s=KunyuRehearsal.state;return [s.program.scene,s.audio.muted,s.captions.visible]}")
                async def wait_scene(want):
                    for _ in range(100):
                        if (await scene_state())[0] == want: return
                        await asyncio.sleep(0.03)
                    raise AssertionError(f'编导台未收敛到 {want}: {await scene_state()}')
                back,take,black,panic=[desk.locator('#'+id) for id in ['back','take','black','panic']]
                mute=desk.locator('[data-output="舞台声音"]')
                caps=desk.locator('[data-output="字幕"]')
                ck('接管后未准备新画面不可上屏',await take.is_disabled())
                ck('无历史时回切不可点击',await back.is_disabled())
                await desk.locator("#kind").select_option("card")
                await desk.locator("#copy").fill("受控的测试标题")
                await desk.locator("#apply").click()
                await expect(desk.locator("#preview b")).to_have_text("受控的测试标题")
                ck('待播不泄漏到大屏',not await stage.locator("#showLowerThird").is_visible())
                await take.click()
                await expect(stage.locator("#showLowerName")).to_have_text("受控的测试标题")
                await expect(stage.locator("#showLowerThird")).to_be_visible()
                ck('观众端收到了已确认的标题',True)
                await black.click()
                await expect(stage.locator("#showBlackout")).to_be_visible()
                await wait_scene('blackout')
                ck('只关画面后按钮告诉编导可恢复画面','恢复' in (await black.inner_text()),await black.inner_text())
                ck('只关画面不更改静音',not (await scene_state())[1],await scene_state())
                await black.click()
                await expect(stage.locator("#showLowerThird")).to_be_visible()
                ck('恢复黑场后观众回到原画面',await stage.locator("#showLowerName").inner_text()=='受控的测试标题')
                await panic.click(delay=1100)
                await expect(stage.locator("#guestStandby")).to_be_visible()
                await wait_scene('holding')
                ck('长按安全静音的实际节目状态',(await scene_state())==['holding',True,False],await scene_state())
                ck('安全态禁用上屏',await take.is_disabled())
                ck('安全态禁用回切',await back.is_disabled())
                ck('安全态禁用黑场覆盖',await black.is_disabled())
                ck('安全态禁止绕开恢复直接开声音',await mute.is_disabled())
                ck('安全态禁止绕开恢复直接开字幕',await caps.is_disabled())
                if not await back.is_disabled():
                    await back.click()
                    await expect(stage.locator("#showLowerThird")).to_be_visible()
                    await wait_scene('lower_third')
                    print('REPRO: 安全静音后点击回切，大屏重新显示',await stage.locator('#showLowerName').inner_text(),'节目状态',await scene_state(),flush=True)
                    await panic.click(delay=1100)
                await expect(stage.locator("#guestStandby")).to_be_visible()
                if not await mute.is_disabled():
                    await mute.click()
                    await expect(stage.locator('#audio')).to_have_js_property('muted',False)
                    print('REPRO: 安全静音后点音量，舞台实际 audio.muted=false；不证明物理扩声。',await scene_state(),flush=True)
                    await desk.evaluate("() => KunyuRehearsal.command('panic', {})")
                await panic.click()
                await expect(stage.locator("#guestStandby")).to_be_hidden()
                await wait_scene('avatar_live')
                ck('明确点恢复回到正常模式',await scene_state()==['avatar_live',False,True],await scene_state())
                print('SUMMARY',len(failures),'failed',flush=True)
        finally:
            await runner.cleanup()
        if failures:
            raise SystemExit(1)


if __name__ == "__main__":
    asyncio.run(run(Path(sys.argv[1]) if len(sys.argv) > 1 else Path.cwd()))
