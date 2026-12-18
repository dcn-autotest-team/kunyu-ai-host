"""Loopback-only browser regression for professional mobile cut controls (#620, order per #693)."""
import argparse
import json
import os
from contextlib import contextmanager
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

from playwright.sync_api import sync_playwright


class QuietStatic(SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


@contextmanager
def local_site(root):
    with ThreadingHTTPServer(("127.0.0.1", 0), partial(QuietStatic, directory=root)) as server:
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()
            worker.join()


def measure(page):
    return page.evaluate("""() => {
      const rect = id => {
        const e = document.getElementById(id), b = e.getBoundingClientRect();
        const center = document.elementFromPoint(b.x + b.width/2, b.y + b.height/2);
        return {top: Math.round(b.top), bottom: Math.round(b.bottom), left: Math.round(b.left),
                height: Math.round(b.height), hit: !!center && e.contains(center)};
      };
      return {take: rect('take'), back: rect('back'), black: rect('black'),
              panic: rect('panic'), preview: rect('preview'), program: rect('program'),
              scroll: scrollY, height: innerHeight, document: document.documentElement.scrollHeight,
              overflow: document.documentElement.scrollWidth > innerWidth};
    }""")


def run(browser, base, label, evidence):
    result = {}
    for w, h in [(390, 844), (320, 640), (430, 932), (1440, 900)]:
        page = browser.new_page(viewport={"width": w, "height": h}, has_touch=(w < 601))
        page.set_default_timeout(16000)
        writes, errors = [], []
        page.on("pageerror", lambda error: errors.append(str(error)))
        def route_request(route):
            req = route.request
            if not req.url.startswith(base + "/"):
                route.abort()
            elif req.method not in ("GET", "HEAD"):
                writes.append(req.method + " " + req.url.partition(base)[2])
                route.abort()
            elif "/api/" in req.url:
                route.fulfill(status=404, json={})
            else:
                route.continue_()
        page.route("**/*", route_request)
        page.goto(base + "/console-next.html", wait_until="commit")
        page.locator(".mode-badge").wait_for()
        take, back, black, panic = (page.locator("#" + id) for id in ("take", "back", "black", "panic"))
        assert "操作不会上屏" in page.locator(".mode-badge").inner_text()
        assert take.is_enabled() and back.is_disabled() and not errors, errors
        state = measure(page)
        if evidence:
            page.screenshot(path=evidence / f"{label}-{w}x{h}-initial.png")
        assert state["scroll"] == 0 and not state["overflow"], state
        assert state["take"]["height"] >= 44 and state["back"]["height"] >= 44
        if w < 601:
            # #693：手机单列与桌面同序——播出在前、待播随后。
            assert state["program"]["top"] < state["preview"]["top"], state
            assert state["take"]["height"] >= 44 and state["back"]["height"] >= 44
            if (w, h) == (390, 844):
                # 应急动作跟播出卡走，出现在首屏；切播在待播卡，滚动可达。
                assert state["black"]["hit"] and state["black"]["bottom"] <= h, state
        else:
            assert state["take"]["hit"] and state["black"]["hit"], state
            assert state["program"]["left"] < state["preview"]["left"], state
            assert abs(state["program"]["top"] - state["preview"]["top"]) <= 1, state

        take.scroll_into_view_if_needed()
        before = measure(page)["scroll"]
        take.click()
        assert "模拟上屏" in page.locator("#message").inner_text()
        assert back.is_enabled()
        assert measure(page)["scroll"] == before, (w, state, measure(page))
        back.click()
        assert "已回切" in page.locator("#message").inner_text()
        assert back.is_disabled()
        if w == 390:
            # 视口切换只移动模板条；两块监视器都不重新挂载，播出始终在前。
            take.focus()
            page.evaluate("""() => {
              const program = document.getElementById('program').closest('section');
              window.programRemovals = 0;
              new MutationObserver(records => {
                for (const r of records) if ([...r.removedNodes].includes(program)) ++window.programRemovals;
              }).observe(program.parentElement, {childList:true});
            }""")
            for width in (1040, 390):
                page.set_viewport_size({"width": width, "height": 844})
                page.wait_for_function("""() => {
                  const first = document.querySelector('.screens').firstElementChild;
                  return first.contains(document.getElementById('program'));
                }""")
                assert take.evaluate("e=>document.activeElement===e")
                assert page.evaluate("window.programRemovals") == 0
        # Existing emergency demo actions remain operable and inhibit normal cut before recovery.
        black.click()
        assert "画面已关 · 声音不变" in page.locator("#message").inner_text()
        assert take.is_disabled()
        black.click()
        assert take.is_enabled()
        panic.click()
        assert "安全画面 · 静音" in page.locator("#message").inner_text()
        assert take.is_disabled()
        panic.click()
        assert take.is_enabled() and not writes and not errors, (writes, errors)
        page.close()
        result[str(w)] = state
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--web", default=str(Path(__file__).resolve().parents[1] / "web"))
    parser.add_argument("--browser", choices=("chromium", "firefox"), default="chromium")
    parser.add_argument("--evidence", type=Path)
    args = parser.parse_args()
    if args.evidence:
        args.evidence.mkdir(exist_ok=True, parents=True)
    env = f"KUNYU_TEST_{args.browser.upper()}"
    options = {"executable_path": os.environ[env]} if os.getenv(env) else {}
    with local_site(args.web) as base, sync_playwright() as playwright:
        with getattr(playwright, args.browser).launch(**options) as browser:
            print(json.dumps(run(browser, base, args.browser, args.evidence), indent=2))
