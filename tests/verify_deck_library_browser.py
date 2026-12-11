"""Manual page gate for the server-backed deck library.

Scenarios (all on an isolated app: no meeting server, token, production deck or
customer file):

  venv/bin/python tests/verify_deck_library_browser.py --pptx <real .pptx>
      upload through the console -> clear sessionStorage -> reload ->
      deck visible -> select/preview -> apply -> take on the isolated stage.

  venv/bin/python tests/verify_deck_library_browser.py
      a deck pre-seeded under meeting_host/presentations must appear after a
      refresh that clears sessionStorage; server title/pages win over a stale
      local copy while the local cue linkage survives.

  --legacy serves the pre-change frontend (via KUNYU_VERIFY_WEBROOT) and expects
  the deck NOT to survive, producing the before screenshots.
Screenshots go to test-artifacts/product/persist-p1/.
"""
import argparse
import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path

from aiohttp import web
from PIL import Image
from playwright.async_api import async_playwright, expect

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from server import deck_routes
from server.show_routes import setup_show_routes

DECK = "b" * 32
TITLE = "年度预算总览"
ARTIFACTS = ROOT / "test-artifacts" / "product" / "persist-p1"
STORE = "kunyu.presentation-library.v1"


def seed_library(root):
    deck = root / DECK
    deck.mkdir(parents=True)
    for page, color in ((1, "#b31b30"), (2, "#1c50b4")):
        Image.new("RGB", (640, 360), color).save(deck / f"{page}.jpg", quality=86)
    (deck / "meta.json").write_text(json.dumps(
        {"id": DECK, "title": TITLE, "pages": 2,
         "created_at": "2026-12-11T07:00:00Z"}, ensure_ascii=False), encoding="utf-8")


async def upload_deck(page, path):
    await page.get_by_label("讲者姓名").fill("财务主讲")
    async with page.expect_response(
            lambda r: r.request.method == "POST" and r.url.endswith("/api/show/decks"),
            timeout=180000) as sent:
        await page.locator("#list input[type=file]").set_input_files(path)
    response = await sent.value
    body = await response.text()
    assert response.status == 201, (response.status, body)
    deck = await response.json()
    assert deck["pages"] >= 1 and deck.get("created_at"), deck
    return deck


async def run(legacy, pptx):
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        deck_routes.ROOT = work / "decks"
        if not pptx:
            seed_library(deck_routes.ROOT)
        app = web.Application()
        setup_show_routes(app, state_path="", audit_path="")
        webroot = Path(os.environ.get("KUNYU_VERIFY_WEBROOT", ROOT / "web"))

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
        base = f"http://127.0.0.1:{port}"
        try:
            async with async_playwright() as pw:
                browser = await pw.chromium.launch(
                    executable_path=os.environ.get("CHROMIUM_BIN"), args=["--no-sandbox"])
                ctx = await browser.new_context(viewport={"width": 1440, "height": 1000})
                stage = await ctx.new_page()
                if pptx and not legacy:
                    await stage.goto(base + "/index.html?show_control=1")
                page = await ctx.new_page()
                page.on("pageerror", lambda err: print("PAGEERROR:", err))

                async def materials():
                    await page.goto(base + "/console-next.html?rehearsal=1&remote=1")
                    await page.wait_for_function(
                        "()=>document.readyState==='complete'&&window.KunyuDecks")
                    # 进页会弹一次「接管本场导播?」确认框；不接管则后续面板只读。
                    for _ in range(12):
                        if await page.locator("#directorConsent[open]").count():
                            await page.locator("#directorConsentAllow").click()
                            await page.wait_for_timeout(500)
                            break
                        await page.wait_for_timeout(300)
                    if await page.locator("#rbAcquire").is_visible():
                        try:
                            await page.locator("#rbAcquire").click(timeout=3000)
                        except Exception:
                            pass
                    for _ in range(3):
                        await page.locator("[data-tab=materials]").click()
                        try:
                            await expect(page.locator("#list .deck-add")).to_be_visible(timeout=4000)
                            return
                        except AssertionError:
                            await page.wait_for_timeout(500)
                    raise AssertionError("materials panel did not mount")

                await page.goto(base + "/console-next.html")
                status, body = await page.evaluate(
                    "async()=>{let r=await fetch('./api/show/decks',{cache:'no-store'});"
                    "return [r.status,await r.text()]}")
                print("isolated GET /api/show/decks:", status)
                assert status == 200, (status, body)
                assert DECK in body if not pptx else True

                if legacy and pptx:
                    await materials()
                    deck = await upload_deck(page, pptx)
                    print("legacy upload persisted server-side:", deck["id"], deck["pages"], "pages")
                    await page.evaluate("sessionStorage.clear()")
                    await materials()
                    await expect(page.locator(".deck-file")).to_have_count(0)
                    shot = ARTIFACTS / "before-pptx-refresh-empty.png"
                    await page.screenshot(path=str(shot))
                    print(json.dumps({"mode": "legacy-pptx", "deck_rows": 0,
                                      "server_id": deck["id"], "screenshot": str(shot)}))
                    await browser.close()
                    return

                if legacy:
                    await page.evaluate("sessionStorage.clear()")
                    await materials()
                    labels = await page.locator(".deck-file").evaluate_all(
                        "els=>els.map(e=>e.getAttribute('aria-label'))")
                    print("legacy deck rows:", labels)
                    await expect(page.locator(".deck-file")).to_have_count(0)
                    # The pre-change frontend had no server-backed empty hint on
                    # the materials tab; record it instead of asserting on copy.
                    hint = (await page.locator(".doc-empty").last.text_content()
                            if await page.locator(".doc-empty").count() else None)
                    print("legacy empty hint:", hint)
                    shot = ARTIFACTS / "before-refresh-empty.png"
                    await page.screenshot(path=str(shot))
                    await page.locator("#list").scroll_into_view_if_needed()
                    await page.screenshot(path=str(ARTIFACTS / "before-empty.png"),
                                          full_page=True)
                    await page.locator("#list").screenshot(
                        path=str(ARTIFACTS / "before-empty-list.png"))
                    print(json.dumps({"mode": "legacy", "deck_rows": 0,
                                      "server_status": status,
                                      "screenshots": [str(shot),
                                                      str(ARTIFACTS / "before-empty.png"),
                                                      str(ARTIFACTS / "before-empty-list.png")]}))
                    await browser.close()
                    return

                if pptx:
                    # Real PPTX through the real HTTP upload, then the operator
                    # path: refresh + cleared sessionStorage, select, apply, take.
                    title = Path(pptx).stem
                    await materials()
                    deck = await upload_deck(page, pptx)
                    print("uploaded real pptx:", deck["id"], deck["pages"], "pages")
                    await expect(page.locator(".deck-file")).to_have_count(1)
                    shot0 = ARTIFACTS / "after-pptx-uploaded.png"
                    await page.screenshot(path=str(shot0))
                    await page.evaluate("sessionStorage.clear()")
                    await materials()
                    await expect(page.locator(".deck-file")).to_have_count(1)
                    await expect(page.locator(".deck-file")).to_have_attribute(
                        "aria-label", f"{title} · {deck['pages']} 页")
                    shot1 = ARTIFACTS / "after-pptx-refresh-listed.png"
                    await page.screenshot(path=str(shot1))
                    await page.locator(".deck-file").click()
                    img = page.locator(".deck-page-image")
                    await expect(img).to_have_attribute(
                        "src", f"./api/show/decks/{deck['id']}/1.jpg")
                    await page.wait_for_function(
                        "()=>{let i=document.querySelector('.deck-page-image');"
                        "return i&&i.complete&&i.naturalWidth>0}")
                    shot2 = ARTIFACTS / "after-pptx-selected.png"
                    await page.screenshot(path=str(shot2))
                    await page.locator("#apply").click()
                    await expect(page.locator("#preview")).to_have_class("pic slides")
                    await page.locator("#take").click()
                    stage_img = f"/api/show/decks/{deck['id']}/1.jpg"
                    try:
                        await stage.wait_for_function(
                            "src=>{let i=document.querySelector('#stageDeckPage');"
                            "return i&&i.currentSrc.endsWith(src)&&i.complete&&i.naturalWidth>0}",
                            arg=stage_img)
                    except Exception:
                        await page.screenshot(path="/tmp/deckword/debug-desk.png", full_page=True)
                        await stage.screenshot(path="/tmp/deckword/debug-stage.png", full_page=True)
                        print("DEBUG desk url:", page.url)
                        print("DEBUG preview class:", await page.locator("#preview").get_attribute("class"))
                        print("DEBUG take disabled:", await page.locator("#take").is_disabled())
                        print("DEBUG stage html:", (await stage.locator("body").inner_html())[:600])
                        state = await page.evaluate(
                            "async()=>{let r=await fetch('./api/show/state');return await r.text()}")
                        print("DEBUG state:", state[:600])
                        raise
                    shot3 = ARTIFACTS / "after-pptx-on-stage.png"
                    await stage.screenshot(path=str(shot3))
                    print(json.dumps({"mode": "pptx-chain", "deck_id": deck["id"],
                                      "pages": deck["pages"],
                                      "screenshots": [str(p) for p in (shot0, shot1, shot2, shot3)]}))
                    await browser.close()
                    return

                # 1. A fresh browser session (sessionStorage cleared) must still
                #    find the server deck and be able to preview page 1.
                await page.evaluate("sessionStorage.clear()")
                await materials()
                await expect(page.locator(".deck-file")).to_have_count(1)
                await expect(page.locator(".deck-file")).to_have_attribute(
                    "aria-label", TITLE + " · 2 页")
                shot = ARTIFACTS / "after-refresh-listed.png"
                await page.screenshot(path=str(shot))
                await page.locator("#list").scroll_into_view_if_needed()
                await page.screenshot(path=str(ARTIFACTS / "after-list.png"),
                                      full_page=True)
                await page.locator("#list").screenshot(
                    path=str(ARTIFACTS / "after-list-library.png"))
                await page.locator(".deck-file").click()
                img = page.locator(".deck-page-image")
                await expect(img).to_have_attribute("src", f"./api/show/decks/{DECK}/1.jpg")
                await page.wait_for_function(
                    "()=>{let i=document.querySelector('.deck-page-image');"
                    "return i&&i.complete&&i.naturalWidth>0}")
                shot2 = ARTIFACTS / "after-deck-selected.png"
                await page.screenshot(path=str(shot2))
                print("fresh session lists and previews the server deck")

                # 2. A stale local entry keeps its cue linkage, but server
                #    title/pages win over the dirty local copy.
                await page.evaluate(
                    """({key,id})=>sessionStorage.setItem(key,JSON.stringify([{
                      id, title:'本地旧标题', pages:1,
                      cueId:'cue-a', cueTitle:'开场环节', speaker:'甲'}]))""",
                    {"key": STORE, "id": DECK})
                await materials()
                await expect(page.locator(".deck-file")).to_have_count(1)
                await expect(page.locator(".deck-file")).to_have_attribute(
                    "aria-label", TITLE + " · 2 页")
                stored = json.loads(await page.evaluate(
                    f"sessionStorage.getItem({STORE!r})"))
                assert stored[0]["id"] == DECK
                assert stored[0]["title"] == TITLE and stored[0]["pages"] == 2, stored
                assert stored[0]["cueId"] == "cue-a" and stored[0]["cueTitle"] == "开场环节", stored
                shot3 = ARTIFACTS / "after-merged-cue-link.png"
                await page.screenshot(path=str(shot3))
                print("server title/pages win; local cue linkage survives merge")
                print(json.dumps({"mode": "after", "deck_rows": 1,
                                  "server_status": status,
                                  "screenshots": [str(shot), str(shot2), str(shot3)]}))
                await browser.close()
        finally:
            await runner.cleanup()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--legacy", action="store_true",
                        help="expect the old session-only frontend (pre-change evidence)")
    parser.add_argument("--pptx", help="real .pptx: upload, refresh, select, take to stage")
    args = parser.parse_args()
    asyncio.run(run(args.legacy, args.pptx))
