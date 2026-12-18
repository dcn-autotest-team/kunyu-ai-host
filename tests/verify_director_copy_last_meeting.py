"""Real Chromium regression for #729; no network or production state is used."""
import argparse
import json
import os
from mimetypes import guess_type
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright

parser = argparse.ArgumentParser()
parser.add_argument("--observe", action="store_true", help="Measure the old page without requiring the fix")
args = parser.parse_args()
web = Path(os.getenv("KUNYU_TEST_WEB_ROOT", Path(__file__).resolve().parents[1] / "web"))
exe = os.getenv("KUNYU_TEST_CHROMIUM")
origin = "http://127.0.0.1:7290"
entry = origin + "/kunyu/console-next.html?rehearsal=1&remote=1"
source_id = "fixture-source-rundown"
title = "上周例会 <复盘>"
agenda = [{"id": "src-1", "kind": "human", "title": "源场环节", "minutes": 6, "topic": "源场要点",
           "owner": "不复制负责人", "content": "不复制台词", "backup": "不复制备份", "question": "不复制提问"}]

with sync_playwright() as pw, pw.chromium.launch(**({"executable_path": exe} if exe else {})) as browser:
    cases = [(1440, 900, "named", "cancel"), (390, 844, "named", "escape"),
             (390, 844, "named", "confirm"), (1440, 900, "missing", "cancel"),
             (390, 844, "missing", "confirm"), (1440, 900, "error", "cancel")]
    for w, h, data, action in cases:
        page = browser.new_page(viewport={"width": w, "height": h}, has_touch=w < 600, timezone_id="Asia/Shanghai")
        writes, reads = [], []
        page.add_init_script(f"""(() => {{
            localStorage.setItem("kunyu.rundown-title.v1.wrong-rundown", "不是来源的名称");
            if ({json.dumps(data)} === "named")
                localStorage.setItem("kunyu.rundown-title.v1.{source_id}", {json.dumps(title)});
        }})();""")
        def reply(route):
            req = route.request
            url = urlsplit(req.url)
            if f"{url.scheme}://{url.netloc}" != origin:
                return route.abort()
            path = url.path.removeprefix("/kunyu").lstrip("/")
            if req.method != "GET":
                writes.append((req.method, path))
                return route.fulfill(status=405)
            if path == "api/show/state":
                return route.fulfill(json={"program": {"data": {"rundown_id": source_id}}})
            if path == "api/programme/rehearsal":
                return route.fulfill(status=404)
            if path == "api/show/rehearsal-plan" and parse_qs(url.query).get("rundown_id") == [source_id]:
                reads.append(path)
                if data == "error":
                    return route.fulfill(status=503, json={"message":"模拟节目单暂不可用"})
                return route.fulfill(json={"plan": {"rundown_id": source_id, "version": 3,
                    "updated_at": "2026-12-17T16:30:00Z" if data == "named" else "invalid",
                    "plan": {"cues": agenda}}, "version": 3})
            if path.startswith("api/"):
                return route.fulfill(json={"code": 0, "data": {}})
            file = web / path
            if file.is_file():
                return route.fulfill(path=file, content_type=guess_type(file)[0] or "application/octet-stream")
            return route.fulfill(status=404)

        page.route("**/*", reply)
        page.goto(entry)
        page.locator('#guideAdvanced').click()
        toggle = page.locator('#reuseMore')
        if not toggle.evaluate('e => e.open'):
            toggle.locator('summary').click()
        status = page.locator('#templateStatus')
        copy = page.locator('#copyLastMeeting')
        old_plan = page.evaluate("() => core.exportPlan(cues)")
        before = len(reads)
        copy.click()
        if data == "error":
            expect(status).to_contain_text("模拟节目单暂不可用")
            assert page.evaluate("() => core.exportPlan(cues)") == old_plan
            print(json.dumps({"w": w, "data": data, "status": status.inner_text()}, ensure_ascii=False))
            page.close()
            continue
        modal = page.locator('dialog.ma-confirm[open]')
        expect(modal).to_be_visible()
        heading, detail = modal.locator('h2').inner_text(), modal.locator('p').inner_text()
        waiting = status.inner_text()
        if not args.observe:
            assert waiting == ""
            assert ("「" + title + "」" in heading) == (data == "named")
            assert ("节目单更新于" in detail) == (data == "named")
            assert ("本机未记录源会议名称" in detail) == (data == "missing")
            if data == "named":
                assert "2026/12/18" in detail, detail
            assert "1 个环节" in detail and "不是来源的名称" not in heading + detail
            assert page.locator('dialog.ma-confirm h2').locator('img').count() == 0
        assert page.evaluate("() => core.exportPlan(cues)") == old_plan
        if action == "confirm":
            modal.get_by_role("button", name="沿用", exact=True).click()
            expect(status).to_contain_text("已沿用")
            if not args.observe:
                assert ("「" + title + "」" in status.inner_text()) == (data == "named")
                assert ("节目单更新于" in status.inner_text()) == (data == "named")
            changed = page.evaluate("() => cues.map(x=>[x.title,x.topic,x.minutes,x.owner,x.content,x.backup,x.question])")
            assert changed == [["源场环节", "源场要点", 6, "", "", "", ""]], changed
        elif action == "escape":
            page.keyboard.press("Escape")
        else:
            modal.get_by_role("button", name="取消", exact=True).click()
        expect(modal).to_have_count(0)
        if action != "confirm":
            assert page.evaluate("() => core.exportPlan(cues)") == old_plan
            expect(copy).to_be_focused()
            if not args.observe:
                expect(status).to_have_text("")
        assert len(reads) > before
        assert not any(path.startswith("api/show/") and path not in {
            "api/show/prewarm-agenda", "api/show/rehearsal-plan"
        } for _, path in writes), writes
        print(json.dumps({"w": w, "data": data, "action": action, "heading": heading,
                          "detail": detail, "when_open": waiting, "status": status.inner_text(),
                          "writes_intercepted": writes}, ensure_ascii=False))
        page.close()
