"""#742: Keep the return-to-rehearsal rail label readable."""
import argparse
import json
import os
from mimetypes import guess_type
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

parser = argparse.ArgumentParser()
parser.add_argument("--observe", action="store_true", help="Measure the old layout without asserting the fix")
args = parser.parse_args()
web = Path(os.getenv("KUNYU_TEST_WEB_ROOT", Path(__file__).resolve().parents[1] / "web"))
exe = os.getenv("KUNYU_TEST_CHROMIUM")
origin = "http://127.0.0.1:7270"
entry = origin + "/kunyu/console-next.html?rehearsal=1&remote=1"

with sync_playwright() as pw, pw.chromium.launch(**({"executable_path": exe} if exe else {})) as browser:
    for w, h in ((320, 640), (390, 844), (768, 900), (1024, 768), (1440, 900)):
        page = browser.new_page(viewport={"width": w, "height": h}, has_touch=w < 600)
        writes = []

        def reply(route):
            req = route.request
            url = urlsplit(req.url)
            if f"{url.scheme}://{url.netloc}" != origin:
                return route.abort()
            path = url.path.removeprefix("/kunyu").lstrip("/")
            if req.method != "GET":
                if (req.method, path) != ("POST", "api/show/prewarm-agenda"):
                    writes.append((req.method, path))
                return route.fulfill(status=405)
            if path.startswith("api/"):
                return route.fulfill(json={"code": 0, "data": {}})
            file = web / path
            if file.is_file():
                return route.fulfill(path=file, content_type=guess_type(file)[0] or "application/octet-stream")
            return route.fulfill(status=404)

        page.route("**/*", reply)
        page.goto(entry)
        toggle = page.locator("#guideAdvanced")
        expect(toggle).to_have_text("进入编导台")
        toggle.click()
        expect(toggle).to_have_text("返回本机彩排")
        expect(toggle).to_be_focused()
        result = page.evaluate("""() => {
            const rect = s => document.querySelector(s).getBoundingClientRect();
            const button = document.querySelector('#guideAdvanced');
            const rows = new Map(), walker=document.createTreeWalker(button,NodeFilter.SHOW_TEXT);
            for (let node;(node=walker.nextNode());) {
                const range=document.createRange(); range.selectNodeContents(node);
                for (const rect of range.getClientRects()) if(rect.width) {
                    const key=Math.round(rect.top);
                    rows.set(key,(rows.get(key)||0)+rect.width);
                }
            }
            const icon=button.querySelector('svg');
            const nav = [...document.querySelectorAll('.rail button')].map(e => {
                const r=e.getBoundingClientRect();
                return [r.left,r.right,r.height,e.scrollWidth,e.clientWidth];
            });
            return {rows:[...rows.values()], icon:!!icon && getComputedStyle(icon).display!=='none', emptyBand:rect('#directorGuide').height, inRail:!!button.closest('.rail'),
                buttonHeight:rect('#guideAdvanced').height, cutBottom:rect('#take').bottom,
                backBottom:rect('#back').bottom, scrollY, overflow:document.documentElement.scrollWidth-innerWidth,
                nav, togglePressed:button.getAttribute('aria-pressed'),
                cutDisabled:document.querySelector('#take').disabled, backDisabled:document.querySelector('#back').disabled};
        }""")
        print(json.dumps(dict(w=w, h=h, **result), ensure_ascii=False))
        if not args.observe:
            expect(toggle).to_have_accessible_name("返回本机彩排")
            assert result["icon"] == (w>=761), result
            if w>=761:
                assert min(result["rows"]) >= 22, result
            assert result["emptyBand"] == 0 and result["inRail"], result
            assert result["buttonHeight"] >= 44 and result["overflow"] == 0, result
            assert len(result["nav"]) == 4 and all(
                0 <= x1 < x2 <= w and height >= 44 and scroll <= client + 1
                for x1, x2, height, scroll, client in result["nav"]
            ), result
            assert result["togglePressed"] is None, result
            if w == 1440:
                assert result["scrollY"] == 0 and max(result["cutBottom"], result["backBottom"]) <= h, result
        assert result["cutDisabled"] and result["backDisabled"], result
        if not args.observe:
            page.locator('.rail [data-tab="materials"]').click()
            assert toggle.get_attribute("aria-pressed") is None
        toggle.click()
        expect(toggle).to_have_text("进入编导台")
        expect(toggle).to_be_focused()
        expect(page.locator("body")).to_have_attribute("data-guide", "local")
        page.keyboard.press("Enter")
        expect(toggle).to_have_text("返回本机彩排")
        assert toggle.count() == 1 and not writes, writes
        page.goto(entry + "&workspace=full")
        expect(toggle).to_have_count(0)
        assert not writes, writes
        page.close()
