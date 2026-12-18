"""Real /meeting-agenda.html Chromium/Firefox: disabled reasons and minutes feedback.

Local resources only; every request is intercepted. Verifies #664 (why the
editor's step buttons are disabled) and #674 (station-side minutes feedback).
"""
import argparse
import json
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

MINUTES = "时长需在 0–180 分钟之间（整数）。"


def check(browser, web, artifacts=None):
    page = browser.new_page(viewport={"width": 1440, "height": 900}, locale="zh-CN")
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))

    def fixture(route):
        path = urlsplit(route.request.url).path
        if path.startswith("/api/"):
            route.fulfill(json={"code": 0, "data": {}})
        else:
            file = web / path.lstrip("/")
            route.fulfill(path=str(file)) if file.is_file() else route.fulfill(status=404)

    try:
        page.route("**/*", fixture)
        page.goto("http://127.0.0.1:18642/meeting-agenda.html")
        page.get_by_role("button", name="编排议程").click()
        dialog = page.get_by_role("dialog", name="编排会议议程")
        remove = dialog.get_by_role("button", name="删除")
        while int(page.locator("[data-v=summary]").inner_text().split(" ")[0]) > 1:
            remove.click()
            confirm = page.locator("dialog.ma-confirm[open]")
            expect(confirm).to_be_visible()
            confirm.locator("[data-a=yes]").click()
            expect(confirm).to_be_hidden()
        observed = remove.evaluate("""b => ({disabled:b.disabled, title:b.title,
            aria:b.getAttribute('aria-description')})""")
        assert observed["disabled"] and observed["title"] == "节目单至少保留 1 个环节"
        assert observed["aria"] == observed["title"]
        save = dialog.get_by_role("button", name="保存环节")
        assert save.evaluate("b => b.disabled && b.title === '没有改动，无需保存'")
        minutes = dialog.get_by_label("时长（分钟）")
        minutes.fill("181")
        save.click()
        expect(dialog).to_be_visible()
        assert minutes.get_attribute("aria-invalid") == "true"
        note = dialog.locator("[data-v=editorNote]")
        expect(note).to_have_text(MINUTES)
        assert "本环节已更新" not in note.inner_text()
        mk = observed | {"minutes": minutes.input_value(), "note": note.inner_text()}
        if artifacts:
            artifacts.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=str(artifacts / "agenda-editor-reasons.png"), full_page=False)
        assert not errors, errors
        print(json.dumps(mk, ensure_ascii=False), flush=True)
    finally:
        page.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--web", type=Path, default=Path("web"))
    parser.add_argument("--browser", choices=("chromium", "firefox"), default="chromium")
    parser.add_argument("--executable")
    parser.add_argument("--artifacts", type=Path)
    args = parser.parse_args()
    with sync_playwright() as pw:
        browser = getattr(pw, args.browser).launch(executable_path=args.executable)
        check(browser, args.web, args.artifacts)
        browser.close()


if __name__ == "__main__":
    main()
