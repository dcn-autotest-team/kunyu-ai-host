"""Isolated Chromium regression for template feedback geometry (#741)."""
import argparse
import json
import os
from mimetypes import guess_type
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

parser = argparse.ArgumentParser()
parser.add_argument("--observe", action="store_true")
observe = parser.parse_args().observe
web = Path(os.getenv("KUNYU_TEST_WEB_ROOT", Path(__file__).resolve().parents[1] / "web"))
exe = os.getenv("KUNYU_TEST_CHROMIUM")
origin = "http://127.0.0.1:7410"
uid = "c7374741-451e-4d57-8381-9ed83839da9c"
row = {"id": uid, "name": "还是不错", "item_count": 1, "duration_minutes": 3}
selectors = ["#reuseMore", "#studioHead h1", ".screens", "#templatePick", "#templateName", "#saveTemplate", "#copyLastMeeting"]

def boxes(page):
    return page.evaluate("""sels => Object.fromEntries(sels.map(s => {
      const r=document.querySelector(s).getBoundingClientRect();
      return [s,[r.x+scrollX,r.y+scrollY,r.width,r.height]];
    }))""", selectors)

with sync_playwright() as pw, pw.chromium.launch(**({"executable_path": exe} if exe else {})) as browser:
    for w, h in ((1024, 768), (1440, 900), (761, 900), (390, 844)):
        page = browser.new_page(viewport={"width": w, "height": h}, has_touch=w<600, service_workers="block")
        writes = []
        def respond(route):
            req = route.request
            url = urlsplit(req.url)
            if f"{url.scheme}://{url.netloc}" != origin:
                return route.abort()
            path = url.path.removeprefix("/kunyu").lstrip("/")
            if req.method != "GET":
                writes.append((req.method, path))
                if (req.method, path) == ("POST", "api/templates"):
                    return route.fulfill(status=502, content_type="text/html", body="<h1>fixture gateway</h1>")
                return route.fulfill(status=405)
            if path == "api/templates":
                return route.fulfill(json={"templates": [row]})
            if path == "api/templates/" + uid:
                return route.fulfill(json={**row, "agenda": [{"title":"测试环节", "minutes":3}]})
            if path == "api/programme/rehearsal":
                return route.fulfill(status=404)
            if path.startswith("api/"):
                return route.fulfill(json={"code":0, "data":{}})
            file = web / path
            if file.is_file():
                return route.fulfill(path=file, content_type=guess_type(file)[0] or "application/octet-stream")
            return route.fulfill(status=404)

        page.route("**/*", respond)
        page.goto(origin + "/kunyu/console-next.html?rehearsal=0&remote=1")
        if not page.locator("#studioHead").is_visible():
            page.locator("#guideAdvanced").click()
        block = page.locator("#reuseMore")
        if w == 390:
            assert not block.evaluate("e=>e.open")
            block.locator("summary").click()
        status = page.locator("#templateStatus")
        name = page.locator("#templateName")
        save = page.locator("#saveTemplate")
        apply = page.locator("#applyTemplate")
        expect(apply).to_be_enabled()
        expect(status).to_have_text("")
        idle = boxes(page)
        name.fill(row["name"])
        save.click()
        dialog = page.locator("dialog.ma-confirm[open]")
        dialog.get_by_role("button", name="取消，改名", exact=True).click()
        expect(status).not_to_have_text("")
        duplicate = boxes(page)
        apply.click()
        dialog.get_by_role("button",name="取消",exact=True).click()
        expect(status).to_have_text("")
        expect(apply).to_be_focused()
        cleared = boxes(page)
        name.fill("现场测试样本")
        save.click()
        expect(status).not_to_have_text("")
        failed = boxes(page)
        assert writes == [("POST","api/templates")], writes
        print(json.dumps({"width":w, "idle":idle,"duplicate":duplicate,"cleared":cleared,"failed502":failed,"writes":writes},ensure_ascii=False), flush=True)
        if not observe:
            assert page.evaluate("document.documentElement.scrollWidth<=innerWidth+1")
        if w >= 761 and not observe:
            for g in (duplicate, cleared, failed):
                for s in selectors:
                    assert all(abs(a-b)<1 for a,b in zip(idle[s],g[s])), (w,s,idle[s],g[s])
            namebox,savebox=idle["#templateName"],idle["#saveTemplate"]
            assert min(namebox[2],idle["#templatePick"][2])>=110, idle
            assert abs(namebox[1]+namebox[3]/2-savebox[1]-savebox[3]/2)<1
            assert 0<=savebox[0]-namebox[0]-namebox[2]<=10
        if w == 390 and not observe:
            for g in (duplicate, cleared, failed):
                assert abs(idle["#reuseMore"][2]-g["#reuseMore"][2])<1
            assert page.evaluate("""() => document.querySelector('.screens').compareDocumentPosition(document.querySelector('#reuseMore')) & Node.DOCUMENT_POSITION_FOLLOWING""")
        page.close()
