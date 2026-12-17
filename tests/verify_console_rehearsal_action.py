"""Isolated browser #618 regression. Run with Playwright's Chromium and Firefox.

python tests/verify_console_rehearsal_action.py [--baseline /other/checkout]
Use KUNYU_CHROMIUM_BIN / KUNYU_FIREFOX_BIN for explicit browser executables.
With --baseline, reports original measurements without requiring it to pass.
"""
import argparse
import functools
import http.server
import json
import os
from pathlib import Path
import threading

from playwright.sync_api import expect, sync_playwright


class QuietStatic(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


MEASURE = """id => {
    const button = document.getElementById(id), box = button.getBoundingClientRect();
    const target = document.elementFromPoint(box.x + box.width / 2, box.y + box.height / 2);
    return {
        top: Math.round(box.top), bottom: Math.round(box.bottom), height: innerHeight,
        visible: box.top >= 0 && box.bottom <= innerHeight && button.contains(target),
        focus: document.activeElement.id, scroll: scrollY,
    };
}"""
CHECK_REPEAT = """() => !document.activeElement.dispatchEvent(new KeyboardEvent(
    'keydown', {key: 'Enter', repeat: true, bubbles: true, cancelable: true}
))"""


def check_build(browser, side, root):
    with http.server.ThreadingHTTPServer(
        ("127.0.0.1", 0), functools.partial(QuietStatic, directory=root / "web"),
    ) as origin:
        worker = threading.Thread(target=origin.serve_forever, daemon=True)
        worker.start()
        try:
            url = f"http://127.0.0.1:{origin.server_port}/console-rehearsal.html"
            return [
                check_lesson(browser, url, side, width, height, lesson)
                for width, height in ((1440, 900), (390, 844), (320, 568))
                for lesson in ("guest", "break")
            ]
        finally:
            origin.shutdown()
            worker.join()


def check_lesson(browser, url, side, width, height, lesson):
    page = browser.new_page(
        viewport={"width": width, "height": height}, has_touch=width < 600,
        reduced_motion="reduce",
    )
    api_requests = []
    page.on("request", lambda request: api_requests.append(request.url)
            if request.resource_type in ("fetch", "xhr") else None)
    page.on("websocket", lambda socket: api_requests.append(socket.url))
    try:
        page.goto(url)
        if lesson == "break":
            page.locator("#skipTask").click()
        scene, name = ("lower_third", "林岚") if lesson == "guest" else ("holding", "茶歇十分钟")
        page.locator(f'[data-source="{scene}"]').click()
        page.locator("#mainField").fill(name)
        page.locator("#applyPreview").click()
        expect(page.locator("#lessonStep")).to_contain_text("2 / 3")
        expect(page.locator("#pgmCanvas")).to_have_attribute("data-scene", "avatar_live")
        expect(page.locator("#pvwCanvas")).to_have_attribute("data-scene", scene)
        confirm = activate(page, side, "take")
        expect(page.locator("#lessonStep")).to_contain_text("3 / 3")
        expect(page.locator("#pgmCanvas")).to_have_attribute("data-scene", scene)
        rollback = activate(page, side, "rollback")
        expect(page.locator("#lessonStep")).to_have_text("练习完成")
        expect(page.locator("#pgmCanvas")).to_have_attribute("data-scene", "avatar_live")
        assert not api_requests, api_requests
        return dict(browser=browser.browser_type.name, side=side, size=[width, height],
                    lesson=lesson, confirm=confirm, rollback=rollback, complete=True)
    finally:
        page.close()


def activate(page, side, action):
    measurement = page.evaluate(MEASURE, action)
    if side == "candidate":
        assert measurement["visible"] and measurement["focus"] == action, measurement
        assert page.evaluate(CHECK_REPEAT), "Held Enter was not cancelled"
        page.keyboard.press("Enter")
    else:
        page.locator(f"#{action}").click()  # Playwright scrolls to the old hidden action.
    return measurement


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path)
    args = parser.parse_args()
    candidate = Path(__file__).resolve().parents[1]
    builds = [("base", args.baseline.resolve())] if args.baseline else []
    builds.append(("candidate", candidate))
    results = []
    with sync_playwright() as playwright:
        for engine, binary in ((playwright.chromium, "KUNYU_CHROMIUM_BIN"),
                               (playwright.firefox, "KUNYU_FIREFOX_BIN")):
            with engine.launch(executable_path=os.environ.get(binary)) as browser:
                for side, root in builds:
                    results.extend(check_build(browser, side, root))
    print(json.dumps(results, ensure_ascii=False, indent=2))
