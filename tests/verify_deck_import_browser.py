"""Manual integration gate: Chromium + actual LibreOffice, Poppler and the app's bwrap sandbox.

Run from the repository root: CHROMIUM_BIN=/path/to/chromium python tests/verify_deck_import_browser.py
The fixtures are authored locally; no meeting server, token or customer file is used.
Optional fixture-authoring packages: python-pptx, reportlab.
"""
import asyncio
import os
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

from aiohttp import web
from playwright.async_api import async_playwright, expect

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from deploy.relay.kunyu_path_proxy import Handler, ProxyConfig, ThreadingHTTPServer
from server import deck_routes
from server.show_routes import setup_show_routes


def fixtures(root):
    from pptx import Presentation
    from pptx.dml.color import RGBColor
    from reportlab.pdfgen.canvas import Canvas

    ppt = Presentation()
    pdf = Canvas(str(root / "年度演示.pdf"), pagesize=(600, 340))
    for num in range(1, 30):
        rgb = (190, 25, 48) if num == 1 else (28, 80, 180)
        page = ppt.slides.add_slide(ppt.slide_layouts[6])
        page.background.fill.solid()
        page.background.fill.fore_color.rgb = RGBColor(*rgb)
        pdf.setFillColorRGB(*(x/255 for x in rgb))
        pdf.rect(0, 0, 600, 340, fill=1)
        pdf.showPage()
    pdf.save()
    pptx = root / "年度演示.pptx"
    ppt.save(pptx)
    subprocess.run(["soffice", "-env:UserInstallation=" + (root/"profile").as_uri(),
                    "--headless", "--convert-to", "ppt:MS PowerPoint 97",
                    "--outdir", str(root), str(pptx)], check=True, timeout=60)
    paths = [pptx.with_suffix(s) for s in (".ppt", ".pptx", ".pdf")]
    assert all(p.is_file() for p in paths)
    return paths


async def run():
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        files = await asyncio.to_thread(fixtures, work)
        deck_routes.ROOT = work / "decks"
        app = web.Application()
        setup_show_routes(app, state_path="", audit_path="")
        webroot = ROOT / "web"

        async def static(req):
            target = webroot / req.match_info["path"]
            if target.is_file() and target.resolve().is_relative_to(webroot):
                return web.FileResponse(target)
            if req.path.startswith("/api/"):
                return web.json_response({"code": 0, "data": {}})
            return web.Response(status=404)

        app.router.add_get("/{path:.*}", static)
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        target = ("127.0.0.1", port)
        class Relay(Handler):
            config = ProxyConfig("/kunyu", target, target, "", "", "http")
            def log_message(self, fmt, *args):
                pass
        proxy = ThreadingHTTPServer(("127.0.0.1", 0), Relay)
        proxy.daemon_threads = True
        thread = threading.Thread(target=proxy.serve_forever, daemon=True)
        thread.start()
        try:
            async with async_playwright() as pw:
                browser = await pw.chromium.launch(executable_path=os.environ.get("CHROMIUM_BIN"))
                ctx = await browser.new_context(viewport={"width": 1440, "height": 900})
                direct = f"http://127.0.0.1:{port}"
                relay = f"http://127.0.0.1:{proxy.server_port}/kunyu"
                proxied = await ctx.new_page()
                # Ensure Chromium supplies its real Origin and Sec-Fetch-Site.
                await proxied.goto(relay + "/console-next.html?rehearsal=1&remote=1")
                desk = await ctx.new_page()
                stage = await ctx.new_page()
                await stage.goto(direct + "/index.html?show_control=1")
                await desk.goto(direct + "/console-next.html?rehearsal=1&remote=1")
                await desk.locator("#takeoverConfirm").click()
                await expect(desk.locator("#rbLease")).to_have_text("已接管")
                if await desk.locator("#avatarPrompt").is_visible():
                    await desk.locator("#avatarLater").click()
                await desk.locator("#kind").select_option("deck")
                for path in files:
                    async with desk.expect_response(lambda r: r.request.method == "POST" and
                                                     r.url.endswith("/api/show/decks"), timeout=160000) as sent:
                        await desk.locator(".deck-library input[type=file]").set_input_files(path)
                    res = await sent.value
                    assert res.status == 201, (res.status, await res.text())
                    deck = await res.json()
                    assert deck["pages"] == 29
                    img = desk.locator(".deck-view .deck-page-image")
                    await expect(img).to_have_attribute("src", f"/api/show/decks/{deck['id']}/1.jpg")
                    await expect(desk.locator("#apply")).to_be_enabled()
                    await expect(desk.locator(".slide-strip button")).to_have_count(29)
                    bounds = await desk.evaluate("""()=>{let a=document.querySelector('aside').getBoundingClientRect(),
                      i=document.querySelector('.deck-page-image').getBoundingClientRect();
                      return [Math.round(a.right),Math.round(i.right),document.documentElement.scrollWidth,innerWidth]}""")
                    assert bounds[1] <= bounds[0]+1 and bounds[2] <= bounds[3]+1, ("deck overflow",bounds)
                    await desk.locator("#apply").click()
                    await expect(desk.locator("#preview")).to_have_class("pic slides")
                    await desk.locator("#take").click()
                    stage_img = stage.locator("#stageDeckPage")
                    async def pixel(page):
                        src = f"/api/show/decks/{deck['id']}/{page}.jpg"
                        await expect(stage_img).to_have_attribute("src", src)
                        await stage.wait_for_function("id=>{let i=document.querySelector('#stageDeckPage');return i.currentSrc.endsWith(id)&&i.complete&&i.naturalWidth>0}",arg=src)
                        return await stage_img.evaluate("""i=>{let c=document.createElement('canvas'),x=c.getContext('2d');c.width=c.height=1;
                          x.drawImage(i,0,0,1,1);return [...x.getImageData(0,0,1,1).data].slice(0,3)}""")
                    first = await pixel(1)
                    assert first[0] > first[2]+75, first
                    await desk.locator("#pgNext").click()
                    second = await pixel(2)
                    assert second[2] > second[0]+75, second
                    print(path.suffix, deck["pages"], "pages, TAKE + flip:", first, second, "bounds:", bounds)
                # A missing/corrupt JPEG must not appear ready to stage. A retry
                # is local to the editor and never changes the live page.
                await desk.route("**/api/show/decks/*/29.jpg", lambda route: route.abort())
                await desk.get_by_role("button", name="预览第 29 页", exact=True).click()
                await expect(desk.locator(".deck-page-error")).to_contain_text("第 29 页未能加载")
                await expect(desk.locator("#apply")).to_be_disabled()
                await desk.unroute("**/api/show/decks/*/29.jpg")
                await desk.get_by_role("button", name="重试", exact=True).click()
                await expect(desk.locator("#apply")).to_be_enabled()
                await expect(stage.locator("#stageDeckPage")).to_have_attribute("src", f"/api/show/decks/{deck['id']}/2.jpg")
                print("failed page blocks staging; retry does not change program")
                await desk.set_viewport_size({"width":390,"height":844})
                await desk.wait_for_function("""()=>document.querySelector('.deck-page-image').getBoundingClientRect().right
                    <= document.querySelector('aside').getBoundingClientRect().right+1""")
                print("29-page preview stays inside mobile panel")
                # Use the actual relay and browser after the direct three-format gate.
                await proxied.locator("body").evaluate("""body=>{let e=document.createElement('input');e.type='file';e.id='relayFixture';body.append(e)}""")
                await proxied.locator("#relayFixture").set_input_files(files[-1])
                result = await proxied.evaluate("""async()=>{let f=new FormData();f.append('file',document.querySelector('#relayFixture').files[0]);
                  let r=await fetch('api/show/decks',{method:'POST',body:f});return [r.status,await r.text()]}""")
                assert result[0] == 201, result
                print("same-origin relay upload: 201")
                await browser.close()
        finally:
            await asyncio.to_thread(proxy.shutdown)
            proxy.server_close()
            await runner.cleanup()


if __name__ == "__main__":
    asyncio.run(run())
