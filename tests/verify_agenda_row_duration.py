"""Isolated #619 E2E: real console, fixed viewport, mock read-only host status.

Usage: python tests/verify_agenda_row_duration.py --web web [--browser firefox]
Optional --executable PATH uses an existing browser binary. --baseline asserts
the old broken behavior. No network or hosted meeting is used.
"""
import argparse
import json
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright, expect

MINUTES = [5, 20, 30, 25, 10, 25, 2, 25, 15, 15, 4, 4]


def measure(browser, web, width, height, live, artifact=None):
    page = browser.new_page(viewport={"width": width, "height": height})
    writes = []
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))

    def route(request):
        path = urlsplit(request.request.url).path
        if request.request.method != "GET":
            writes.append((request.request.method, path))
            request.fulfill(status=405)
            return
        if path.startswith("/api/"):
            brain = {
                "state": "discussing",
                "current": 1,
                "agenda": [{"id": f"demo-{i}"} for i in range(12)],
                "meeting_key": "isolated-619",
            } if live else None
            request.fulfill(json={"code": 0, "data": {"brain": brain} if path == "/api/host/status" else []})
            return
        file = web / path.lstrip("/")
        if file.is_file():
            request.fulfill(path=str(file))
        else:
            request.fulfill(status=404)

    try:
        page.route("**/*", route)
        page.goto("http://127.0.0.1:18619/console-next.html")
        board = page.locator(".director-agenda")
        expect(board.locator("[data-v=mode]")).to_contain_text("正式会议" if live else "会议未开始")
        rows = board.locator("[data-v=list] button")
        expect(rows).to_have_count(12)
        second, third = rows.nth(1), rows.nth(2)
        # Same actual cue click on either build. The click must never advance
        # formal playback, even when the operator previews a different cue.
        (third if live else second).click()
        expect(third if live else second).to_have_attribute("aria-pressed", "true")
        if live:
            expect(second).to_have_attribute("aria-current", "step")
            assert third.get_attribute("aria-current") is None
        state = second.locator(".da-state").text_content()
        assert state == ("当前" if live else "预览")
        assert not writes, writes
        assert not errors, errors
        data = rows.evaluate_all(r"""rows => rows.map(r => {
          const texts=[...r.querySelectorAll('.da-duration, .da-state')].filter(x=>!x.hidden);
          const minutes=texts.map(x=>x.textContent.match(/^(\d+) 分$/)).find(Boolean);
          const b=r.getBoundingClientRect();
          return {minutes:minutes ? Number(minutes[1]) : null, noClipping:texts.every(x=>{
            const z=x.getBoundingClientRect();
            return z.width>0 && z.height>0 && z.right<=b.right+1 && z.left>=b.left-1;
          })};
        })""")
        layout = page.evaluate("document.documentElement.scrollWidth === innerWidth")
        name_has_status = board.get_by_role("button", name=("领导致辞 当前" if live else "领导致辞 预览"), exact=False).count() == 1
        name_has_both = (board.get_by_role("button", name="领导致辞 当前 20 分" if live else "领导致辞 预览 20 分", exact=False).count() == 1)
        if artifact:
            # Document only the agenda panel, keeping viewport measurements exact.
            second.screenshot(path=str(artifact))
        return {
            "viewport": [width, height], "mode": "live-mock" if live else "preview",
            "durations": [row["minutes"] for row in data],
            "visible_sum": sum(row["minutes"] or 0 for row in data),
            "header": board.locator("[data-v=summary]").inner_text(),
            "second_status": state, "rows_fit": all(row["noClipping"] for row in data),
            "page_fits": layout, "accessible_status": name_has_status, "accessible_duration_and_status": name_has_both,
            "writes": len(writes),
        }
    finally:
        page.close()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--web", type=Path, default=Path("web"))
    ap.add_argument("--browser", choices=("chromium", "firefox"), default="chromium")
    ap.add_argument("--executable")
    ap.add_argument("--baseline", action="store_true")
    ap.add_argument("--artifacts", type=Path)
    a = ap.parse_args()
    if a.artifacts:
        a.artifacts.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        b = getattr(p, a.browser).launch(executable_path=a.executable)
        for width, height in ((320, 740), (390, 844), (1440, 900)):
            for live in (False, True):
                result = measure(b, a.web, width, height, live, a.artifacts and (
                    a.artifacts / f"{a.browser}-{width}-{'live-mock' if live else 'preview'}.png"))
                print(json.dumps(result, ensure_ascii=False), flush=True)
                assert "180 分钟" in result["header"]
                assert result["rows_fit"] and result["page_fits"] and result["accessible_status"], result
                if a.baseline:
                    assert result["visible_sum"] == (0 if live else 160), result
                    assert not result["accessible_duration_and_status"], result
                else:
                    assert result["durations"] == MINUTES and result["visible_sum"] == 180, result
                    assert result["accessible_duration_and_status"], result


if __name__ == "__main__":
    main()
