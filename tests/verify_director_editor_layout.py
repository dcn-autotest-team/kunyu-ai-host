"""Chromium regression for the normal director's agenda, document, and guest editor.

Run: CHROMIUM_BIN=/path/to/chromium python tests/verify_director_editor_layout.py
Uses the real console DOM and isolated fixture data. This is not a live-stage test.
"""
import json
import os
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

WEB = Path(__file__).resolve().parents[1] / "web"
TITLE = "中国外汇交易中心_ForeignExchangeTradingCenterAcceleratorArchitectureOptimization_联合演讲"
SPEAKER = "AlexanderMikhailovichTechnologyArchitectureAdvisoryBoardChairman"
DOCUMENT = TITLE + "_2026版.pptx"
ROLE = "集团技术委员会联席主席 · " + SPEAKER
CUE = dict(id="cue-visual", title=TITLE, kind="human", minutes=15, owner=SPEAKER,
           content="欢迎今天的嘉宾。", backup="", topic="", question="", backupQuestion="")
DECK = dict(id="a"*32, title=DOCUMENT, pages=29, cueId=CUE["id"], cueTitle=TITLE, speaker=SPEAKER)
# Range bounding boxes expose clipping inside overflow:hidden cards. Page scrollWidth alone cannot.
CLIP = """item => {
  const p = item.closest('.panel').getBoundingClientRect(), r = document.createRange();
  r.selectNodeContents(item);
  return Math.max(0, ...Array.from(r.getClientRects(), t => Math.max(t.right-p.right, p.left-t.left)));
}"""


def serve(route):
    url = urlsplit(route.request.url)
    assert url.hostname == "127.0.0.1", "The fixture must never contact an outside service"
    path = url.path.lstrip("/")
    if path.startswith("api/show/decks/") and path.endswith(".jpg"):
        return route.fulfill(content_type="image/svg+xml", body=(
            '<svg xmlns="http://www.w3.org/2000/svg" width="192" height="108">'
            '<rect width="192" height="108" fill="#d7001b"/></svg>'))
    file = (WEB / path).resolve()
    if file.is_relative_to(WEB) and file.is_file():
        return route.fulfill(path=str(file))
    if path.startswith("api/"):
        return route.fulfill(json={"code": 0, "data": {}})
    return route.fulfill(status=404, body="")


def check(browser, width, theme):
    ctx = browser.new_context(viewport={"width": width, "height": 900}, color_scheme=theme)
    try:
        ctx.route("**/*", serve)
        pg = ctx.new_page()
        plan = json.dumps({"schema": "kunyu-kickoff-plan/1", "cues": [CUE]})
        docs = json.dumps([DECK])
        pg.add_init_script(f'sessionStorage.setItem("kunyu.demo.plan",{json.dumps(plan)});'
                           f'sessionStorage.setItem("kunyu.presentation-library.v1",{json.dumps(docs)});')
        pg.goto(f"http://127.0.0.1/console-next.html?rehearsal=1&remote=1&theme={theme}")
        expect(pg.locator("html")).to_have_attribute("data-theme", theme)
        cancel = pg.locator("#takeoverCancel")
        if cancel.is_visible():
            cancel.click()
        line = pg.locator("#list > .line").first
        label, action = line.locator("strong"), line.get_by_role("button", name="准备")
        expect(label).to_have_text(TITLE)
        assert label.evaluate(CLIP) <= 1, f"{width}px: agenda title clipped"
        a, t = action.bounding_box(), label.bounding_box()
        assert a["height"] >= 44 and a["x"] >= t["x"]+t["width"]-1, "Prepare target wrapped or too small"
        action.click()
        expect(pg.locator("#title")).to_have_text(TITLE)
        assert pg.locator("#title").evaluate(CLIP) <= 1
        assert pg.evaluate("document.documentElement.scrollWidth<=innerWidth")
        pg.locator('[data-tab="materials"]').click()
        pg.locator(".deck-file").first.click()
        expect(pg.locator("#title")).to_have_text(DOCUMENT)
        pg.get_by_label("草稿下一页").click()
        expect(pg.locator("#ops .deck-page-image")).to_have_attribute("alt", DOCUMENT+" · 第 2 页")
        assert pg.locator("#ops>small").last.evaluate(CLIP) <= 1, "Speaker or cue name clipped"
        assert pg.locator("#list h3").filter(has_text=TITLE).last.evaluate(CLIP) <= 1, "Deck group clipped"
        assert pg.evaluate("document.documentElement.scrollWidth<=innerWidth")
        pg.locator('[data-tab="sources"]').click()
        pg.locator('[data-source="guest"]').click()
        pg.get_by_label("嘉宾姓名").fill("张教授")
        inp = pg.get_by_label("职务或机构（选填）")
        inp.fill(ROLE)
        expect(pg.locator(".np-role")).to_have_text(ROLE)
        assert pg.locator(".np-role").evaluate(CLIP) <= 1
        inner = pg.locator(".guest-form").bounding_box()["width"]
        if inner <= 420:
            assert inp.bounding_box()["width"] >= inner-2, "Guest fields too narrow in two-column tablet layout"
        assert pg.evaluate("document.documentElement.scrollWidth<=innerWidth")
        pg.locator("#apply").click()
        print(f"PASS: {theme}, {width}px (agenda, 29-page deck, guest)")
    finally:
        ctx.close()


if __name__ == "__main__":
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.environ.get("CHROMIUM_BIN"))
        try:
            for theme in ("light", "dark"):
                for width in (390, 768, 1366):
                    check(browser, width, theme)
        finally:
            browser.close()
