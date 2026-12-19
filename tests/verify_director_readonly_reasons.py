"""#728: read-only cue buttons share one visible, accessible explanation."""
import argparse
import json
import os
import time
from mimetypes import guess_type
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

parser = argparse.ArgumentParser()
parser.add_argument("--observe", action="store_true", help="Measure the baseline without asserting the fix")
args = parser.parse_args()
web = Path(os.environ.get("KUNYU_TEST_WEB_ROOT", Path(__file__).resolve().parents[1] / "web"))
executable = os.environ.get("KUNYU_TEST_CHROMIUM")
origin = "http://127.0.0.1:7280"
cue_buttons = ("back", "take", "black", "panic")
reason = "未接管播控，接管后才能操作"


def snapshot(page):
    return page.evaluate("""ids => Object.fromEntries(ids.map(id=>{
      const e=document.getElementById(id);
      return [id,{disabled:e.disabled,title:e.title,description:e.getAttribute('aria-describedby')}];
    }))""", cue_buttons)


with sync_playwright() as pw, pw.chromium.launch(**({"executable_path": executable} if executable else {})) as browser:
    for w, h in ((320, 640), (390, 844), (1440, 900)):
        page = browser.new_page(viewport={"width": w, "height": h}, has_touch=w < 600)
        actions, unexpected, errors = [], [], []
        page.on("pageerror", lambda error: errors.append(str(error)))
        now = int(time.time() * 1000)
        old = {"scene": "lower_third", "data": {"name": "回顾"}}
        shot = {"scene": "lower_third", "data": {"name": "开场"}}
        state = {
            "revision": 40, "updated_at": now,
            "stage": {"online": True, "stale": False, "page": "index", "viewport": {"visible": True}},
            "program": {**shot, "prev": [old]}, "preview": old, "graphic": {},
            "audio": {"muted": False}, "captions": {"visible": True}, "meeting": {},
            "display": {}, "avatar": {"desired": "disconnected", "conn": "idle"},
        }

        def reply(route):
            req = route.request
            url = urlsplit(req.url)
            if f"{url.scheme}://{url.netloc}" != origin:
                return route.abort()
            path = url.path.removeprefix("/kunyu")
            if path == "/api/show/state" and req.method == "GET":
                return route.fulfill(json={"code": 0, "data": state})
            if path == "/api/show/command" and req.method == "POST":
                body = req.post_data_json
                action = body["action"]
                actions.append(action)
                if action == "lease_acquire":
                    state["lease"] = {"id": "fixture-lease", "control_run": "fixture-run",
                                      "actor": body["actor"], "expires_at": int(time.time()*1000) + 120000}
                    return route.fulfill(json={"code": 0, "data": {"lease_id": "fixture-lease", "state": state}})
                if action == "lease_release":
                    state.pop("lease", None)
                    return route.fulfill(json={"code": 0, "data": {"state": state}})
            if req.method != "GET":
                if (req.method, path) != ("POST", "/api/show/prewarm-agenda"):
                    unexpected.append((req.method, path))
                return route.fulfill(status=405)
            if path.startswith("/api/"):
                return route.fulfill(json={"code": 0, "data": {}})
            file = web / path.lstrip("/")
            if file.is_file():
                return route.fulfill(path=file, content_type=guess_type(file)[0] or "application/octet-stream")
            return route.fulfill(status=404)

        page.route("**/*", reply)
        page.goto(origin + "/kunyu/console-next.html?rehearsal=1&remote=1&token=fixture")
        page.wait_for_function("window.KunyuRehearsal?.status().connected")
        toggle = page.locator("#guideAdvanced")
        expect(toggle).to_have_text("进入编导台")
        toggle.click()
        expect(toggle).to_have_text("返回本机彩排")

        def assert_read_only():
            hint = page.locator("#takeReason")
            expect(hint).to_be_visible()
            data = snapshot(page)
            assert all(item["disabled"] for item in data.values()), data
            if not args.observe:
                expect(hint).to_have_text(reason)
                for key in cue_buttons:
                    button = page.locator(f"#{key}")
                    expect(button).to_have_attribute("title", reason)
                    expect(button).to_have_accessible_description(reason)
                    expect(button).to_have_attribute("aria-describedby", "takeReason")
            return data

        before = assert_read_only()
        assert actions == [], actions
        page.evaluate("KunyuRehearsal.stop()")
        # Fixture acquires/releases the lease. It never sends a control or media action.
        page.evaluate("KunyuRehearsal.acquire()")
        page.wait_for_function("KunyuRehearsal.status().writable")
        for key in cue_buttons:
            expect(page.locator(f"#{key}")).to_be_enabled()
        on = snapshot(page)
        assert on["panic"]["title"] == "长按约 1 秒，切安全画面并静音", on
        assert on["black"]["title"] == "只关画面，声音不变", on
        assert all(item["description"] is None for item in on.values()), on
        expect(page.locator("#takeReason")).to_be_hidden()
        page.evaluate("KunyuRehearsal.release()")
        after = assert_read_only()
        assert before == after and actions == ["lease_acquire", "lease_release"] and not unexpected and not errors, (
            before, after, actions, unexpected, errors)
        print(json.dumps({"width": w, "readOnly": before, "writable": on, "actions": actions}, ensure_ascii=False))
        page.close()
