"""Browser regressions for the deck library: deleted-on-server sync (#976) and
server-persisted speaker editing (#977). Uses a real isolated deck_routes app."""
import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path

try:
    from aiohttp import web
    from aiohttp.test_utils import TestServer
    from playwright.async_api import async_playwright, expect
except Exception:  # pragma: no cover
    web = TestServer = async_playwright = expect = None

from server import deck_routes

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"
LIVE = "b" * 32
GONE = "a" * 32

HTML = """<!doctype html><meta charset="utf-8">
<div id="list"></div><div id="editor"></div><p id="title"></p>
<button id="apply"></button><p id="hint"></p>
<script src="/assets/js/presentation-desk.js"></script>
<script>
const el = id => document.getElementById(id);
window.KunyuDecks.mount({
  list: el('list'), editor: el('editor'), title: el('title'),
  apply: el('apply'), hint: el('hint'), rundownId: '',
  cues: [{id: 'general', title: '本场会议'}], inline: false, compact: false,
  canStage: () => true, isStaged: () => false, stage: () => {},
});
</script>"""


@unittest.skipIf(web is None or async_playwright is None, "aiohttp/playwright required")
class DeckLibrarySyncBrowserTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "decks"
        self.seed(LIVE, "保留稿", "甲")
        self.app = web.Application()
        deck_routes.setup_deck_routes(self.app, lambda req: True, self.root)

        async def desk(req):
            return web.Response(text=HTML, content_type="text/html")

        async def script(req):
            return web.FileResponse(WEB / "assets" / "js" / "presentation-desk.js")

        self.app.router.add_get("/desk.html", desk)
        self.app.router.add_get("/assets/js/presentation-desk.js", script)
        self.server = TestServer(self.app)
        await self.server.start_server()
        self.addAsyncCleanup(self.server.close)
        self.base = str(self.server.make_url("")).rstrip("/")
        self.pw = await async_playwright().start()
        self.addAsyncCleanup(self.pw.stop)
        options = {}
        executable = os.getenv("KUNYU_TEST_CHROMIUM") or os.getenv("CHROMIUM_BIN")
        if executable:
            options["executable_path"] = executable
        self.browser = await self.pw.chromium.launch(headless=True, **options)
        self.addAsyncCleanup(self.browser.close)

    def seed(self, deck_id, title, speaker=""):
        folder = self.root / deck_id
        folder.mkdir(parents=True, exist_ok=True)
        meta = {"id": deck_id, "title": title, "pages": 1,
                "created_at": "2026-12-11T08:00:00Z"}
        if speaker:
            meta["speaker"] = speaker
        (folder / "meta.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
        (folder / "1.jpg").write_bytes(b"jpeg")

    async def page_with_local_decks(self, local_ids):
        ctx = await self.browser.new_context(viewport={"width": 1280, "height": 900})
        self.addAsyncCleanup(ctx.close)
        decks = [{"id": g, "title": "已删稿", "pages": 1, "speaker": "乙"} for g in local_ids]
        decks.append({"id": LIVE, "title": "保留稿", "pages": 1, "speaker": "甲"})
        await ctx.add_init_script(
            "sessionStorage.setItem('kunyu.presentation-library.v1', %s)"
            % json.dumps(json.dumps(decks)))
        page = await ctx.new_page()
        page.set_default_timeout(8000)
        return page

    async def test_server_authoritative_list_removes_deleted_deck(self):
        page = await self.page_with_local_decks([GONE])
        await page.goto(self.base + "/desk.html")
        rows = page.locator(".doc-row")
        await expect(rows).to_have_count(1)
        await expect(page.locator("#list")).to_contain_text("保留稿")
        await expect(page.locator("#list")).not_to_contain_text("已删稿")
        stored = await page.evaluate(
            "JSON.parse(sessionStorage.getItem('kunyu.presentation-library.v1')||'[]').map(d=>d.id)")
        self.assertEqual(stored, [LIVE])

    async def test_failed_library_load_keeps_local_copy(self):
        page = await self.page_with_local_decks([GONE])
        await page.route("**/api/show/decks", lambda route: route.fulfill(status=500, body="offline"))
        await page.goto(self.base + "/desk.html")
        await expect(page.locator(".doc-row")).to_have_count(2)
        stored = await page.evaluate(
            "JSON.parse(sessionStorage.getItem('kunyu.presentation-library.v1')||'[]').map(d=>d.id)")
        self.assertEqual(sorted(stored), sorted([GONE, LIVE]))

    async def test_edit_speaker_only_persists_to_server_and_new_browser(self):
        ctx = await self.browser.new_context(viewport={"width": 1280, "height": 900})
        self.addAsyncCleanup(ctx.close)
        page = await ctx.new_page()
        page.set_default_timeout(8000)
        await page.goto(self.base + "/desk.html")
        await expect(page.locator(".doc-row")).to_have_count(1)
        await page.get_by_role("button", name="编辑 保留稿").click()
        dialog = page.locator("dialog.dg-deck-edit-dialog")
        await expect(dialog).to_be_visible()
        patches = []

        async def capture(route):
            if route.request.method == "PATCH":
                patches.append(json.loads(route.request.post_data or "{}"))
            await route.continue_()

        await page.route("**/api/show/decks/**", capture)
        await dialog.get_by_label("讲者（可选）").fill("王五")
        await dialog.get_by_role("button", name="保存").click()
        await expect(dialog).to_be_hidden()
        self.assertEqual(patches, [{"speaker": "王五"}])
        await expect(page.locator(".doc-row")).to_contain_text("王五")

        decks = await (await page.request.get(self.base + "/api/show/decks")).json()
        self.assertEqual(decks["decks"][0].get("speaker"), "王五")
        self.assertEqual(decks["decks"][0]["title"], "保留稿")

        fresh = await self.browser.new_context(viewport={"width": 1280, "height": 900})
        self.addAsyncCleanup(fresh.close)
        page2 = await fresh.new_page()
        await page2.goto(self.base + "/desk.html")
        await expect(page2.locator(".doc-row")).to_have_count(1)
        await expect(page2.locator(".doc-row")).to_contain_text("王五")

        # Combined title + speaker edit saves both fields in one PATCH.
        await page.get_by_role("button", name="编辑 保留稿").click()
        await expect(dialog).to_be_visible()
        await dialog.get_by_label("标题", exact=True).fill("新标题")
        await dialog.get_by_label("讲者（可选）").fill("赵六")
        await dialog.get_by_role("button", name="保存").click()
        await expect(dialog).to_be_hidden()
        self.assertEqual(patches[-1], {"title": "新标题", "speaker": "赵六"})
        await expect(page.locator(".doc-row")).to_contain_text("新标题")
        await expect(page.locator(".doc-row")).to_contain_text("赵六")

        # Title-only edit keeps the existing title-only PATCH contract.
        await page.get_by_role("button", name="编辑 新标题").click()
        await dialog.get_by_label("标题", exact=True).fill("再改名")
        await dialog.get_by_role("button", name="保存").click()
        await expect(dialog).to_be_hidden()
        self.assertEqual(patches[-1], {"title": "再改名"})

        decks = await (await page.request.get(self.base + "/api/show/decks")).json()
        self.assertEqual((decks["decks"][0]["title"], decks["decks"][0].get("speaker")),
                         ("再改名", "赵六"))
        await page2.reload()
        await expect(page2.locator(".doc-row")).to_contain_text("再改名")
        await expect(page2.locator(".doc-row")).to_contain_text("赵六")


if __name__ == "__main__":
    unittest.main()
