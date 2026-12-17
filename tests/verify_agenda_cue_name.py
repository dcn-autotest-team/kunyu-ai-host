"""Real /meeting-agenda.html Chromium/Firefox at 390x844; local resources only."""
import argparse
import json
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright


EMPTY = "环节名称不能为空（不能只有空格）。"
LONG = "环节名称不能超过 120 字符。"
CASES = (
    ("ascii-spaces", 0, "   "),
    ("fullwidth-spaces", 5, "　　"),
    ("empty", 0, ""),
    ("overlong", 0, "长" * 121),
)


def check(browser, web, baseline, artifact, case, index, value):
    page = browser.new_page(viewport={"width": 390, "height": 844}, locale="zh-CN")
    requests = []
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))

    def fixture(route):
        path = urlsplit(route.request.url).path
        if route.request.method != "GET":
            requests.append((route.request.method, path))
            route.fulfill(status=405)
        elif path.startswith("/api/"):
            route.fulfill(json={"code": 0, "data": {}})
        else:
            file = web / path.lstrip("/")
            if file.is_file():
                route.fulfill(path=str(file))
            else:
                route.fulfill(status=404)

    try:
        page.route("**/*", fixture)
        page.goto("http://127.0.0.1:18642/meeting-agenda.html")
        page.get_by_role("button", name="编排议程").click()
        dialog = page.get_by_role("dialog", name="编排会议议程")
        title = dialog.get_by_label("环节名称")
        save = dialog.get_by_role("button", name="保存环节")
        note = dialog.locator("[data-v=editorNote]")
        if index:
            dialog.get_by_label("当前环节").select_option(index=index)
            expect(title).to_have_value("重点项目与行动部署")
        original = title.input_value()
        row = page.locator("[data-v=list] button").nth(index)
        original_row = row.text_content()
        if case == "overlong":
            # Usual typing is capped at maxlength. Exercise a programmatic/autofill
            # value above the cap without changing production input semantics.
            title.evaluate("(e, v) => { e.value = v; e.dispatchEvent(new Event('input', {bubbles:true})); }", value)
        else:
            title.fill(value)
        save.click()
        expect(dialog).to_be_visible()
        expect(title).to_have_value(value)
        assert row.text_content() == original_row
        observed = title.evaluate("e => ({validation:e.validationMessage, valid:e.validity.valid})")
        observed.update(case=case, chars=len(value), note=note.inner_text(), dialog_open=True,
                        focus=title.evaluate("e => e === document.activeElement"))
        if baseline:
            if case == "empty":
                assert not observed["valid"] and not observed["note"] and observed["validation"]
            else:
                assert observed["valid"] and "title" in observed["note"] and "120" in observed["note"]
        else:
            message = LONG if case == "overlong" else EMPTY
            assert observed["note"] == message and observed["validation"] == message and not observed["valid"]
            assert observed["focus"]
            assert title.get_attribute("aria-invalid") == "true"
        if artifact:
            dialog.screenshot(path=str(artifact / (case + ".png")))
        kept = "  " + original + "新版　"
        title.fill(kept)
        if not baseline:
            assert title.get_attribute("aria-invalid") is None
            assert not note.inner_text()
        save.click()
        expect(note).to_have_text("本环节已更新。")
        assert title.input_value() == kept
        assert kept in row.text_content()
        assert not requests and not errors, (requests, errors)
        observed.update(recovery="saved unchanged", writes=len(requests))
        print(json.dumps(observed, ensure_ascii=False), flush=True)
    finally:
        page.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--web", type=Path, default=Path("web"))
    parser.add_argument("--browser", choices=("chromium", "firefox"), default="chromium")
    parser.add_argument("--executable")
    parser.add_argument("--baseline", action="store_true")
    parser.add_argument("--artifacts", type=Path)
    args = parser.parse_args()
    if args.artifacts:
        args.artifacts.mkdir(exist_ok=True, parents=True)
    with sync_playwright() as pw:
        b = getattr(pw, args.browser).launch(executable_path=args.executable)
        for case in CASES:
            check(b, args.web, args.baseline, args.artifacts, *case)
        b.close()


if __name__ == "__main__":
    main()
