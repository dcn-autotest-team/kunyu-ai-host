"""Loopback-only browser regression for professional mobile cut controls.

Covers #620 (direct and reload-desk entry both keep the four controls on the
first screen), #688 (both monitor titles share the same left inset) and #697
(transient feedback never covers 确认上屏), plus the #693 monitor order and the
#692 compressed standby monitors.
"""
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
            yield "http://127.0.0.1:%d" % server.server_port
        finally:
            server.shutdown()
            worker.join()


def measure(page):
    return page.evaluate("""() => {
      const box = e => {
        if (!e) return null;
        const b = e.getBoundingClientRect();
        return {top: b.top, bottom: b.bottom, left: b.left, right: b.right,
                height: b.height, width: b.width};
      };
      const round = b => b && {top: Math.round(b.top), bottom: Math.round(b.bottom),
                left: Math.round(b.left), right: Math.round(b.right),
                height: Math.round(b.height), width: Math.round(b.width)};
      const rect = id => {
        const e = document.getElementById(id), b = box(e);
        const center = document.elementFromPoint(b.left + b.width / 2, b.top + b.height / 2);
        return {...round(b), disabled: !!e.disabled, hit: !!center && e.contains(center)};
      };
      const overlap = (a, c) => {
        if (!a || !c) return 0;
        const w = Math.min(a.right, c.right) - Math.max(a.left, c.left);
        const h = Math.min(a.bottom, c.bottom) - Math.max(a.top, c.top);
        return Math.round(Math.max(0, w) * Math.max(0, h));
      };
      const title = id => {
        const e = document.getElementById(id), section = e.closest('section');
        const b = box(e), s = box(section);
        return {...round(b), sectionLeft: Math.round(s.left),
                inset: Math.round((b.left - s.left) * 10) / 10};
      };
      const bar = document.getElementById('phoneCueBar'), barBox = box(bar);
      const msg = box(document.getElementById('message'));
      const ids = [...document.querySelectorAll('[id]')].map(e => e.id);
      const take = rect('take'), black = rect('black'), panic = rect('panic');
      return {take, back: rect('back'), black, panic,
              preview: rect('preview'), program: rect('program'),
              message: {...round(msg), text: document.getElementById('message').textContent,
                        overlapsTake: overlap(take, msg), overlapsBlack: overlap(black, msg),
                        overlapsPanic: overlap(panic, msg)},
              bar: {controls: [...bar.querySelectorAll('button')].map(e => e.id),
                    top: Math.round(barBox.top), bottom: Math.round(barBox.bottom),
                    height: Math.round(barBox.height),
                    cssHeight: getComputedStyle(document.documentElement)
                      .getPropertyValue('--phone-bar-h').trim()},
              programTitle: title('programMonitorName'),
              previewTitle: title('previewMonitorName'),
              idCount: ids.length, uniqueIds: new Set(ids).size,
              scroll: scrollY, height: innerHeight,
              document: document.documentElement.scrollHeight,
              overflow: document.documentElement.scrollWidth > innerWidth};
    }""")


def overlap(a, b):
    area = max(0, min(a["right"], b["right"]) - max(a["left"], b["left"])) * \
        max(0, min(a["bottom"], b["bottom"]) - max(a["top"], b["top"]))
    return round(area)


def assert_first_screen(state, height):
    """#620/#697: the four controls are centred on the first screen and hit-test themselves."""
    assert state["bar"]["controls"] == ["back", "take", "black", "panic"], state
    assert state["bar"]["top"] >= 0 and state["bar"]["bottom"] <= height, state
    for name in ("back", "take", "black", "panic"):
        control = state[name]
        center = (control["top"] + control["bottom"]) / 2
        assert control["hit"], (name, state)
        assert 0 <= center <= height, (name, state)


def assert_message_above_bar(state, height):
    """#697: the toast is visible and never intersects 确认上屏 or the emergency actions."""
    message = state["message"]
    assert message["text"], state
    assert message["height"] > 0 and 0 <= message["top"] and message["bottom"] <= height, state
    assert message["bottom"] <= state["bar"]["top"] + 1, state
    assert message["overlapsTake"] == 0 and message["overlapsBlack"] == 0 \
        and message["overlapsPanic"] == 0, state


def assert_monitor_titles(state, absolute):
    """#688: both monitor titles start at the same inset (absolute x when stacked)."""
    program, preview = state["programTitle"], state["previewTitle"]
    assert abs(program["inset"] - preview["inset"]) <= 1, state
    if absolute:
        assert abs(program["left"] - preview["left"]) <= 1, state


def open_page(browser, base, width, height, query="", storage=None):
    page = browser.new_page(viewport={"width": width, "height": height}, has_touch=(width < 601))
    page.set_default_timeout(16000)
    page.writes, page.errors = [], []
    page.on("pageerror", lambda error: page.errors.append(str(error)))

    def route_request(route):
        req = route.request
        if not req.url.startswith(base + "/"):
            route.abort()
        elif req.method not in ("GET", "HEAD"):
            page.writes.append(req.method + " " + req.url.partition(base)[2])
            route.abort()
        elif "/api/" in req.url:
            route.fulfill(status=404, json={})
        else:
            route.continue_()

    page.route("**/*", route_request)
    if storage:
        page.add_init_script("for (const [k, v] of Object.entries(%s)) sessionStorage.setItem(k, v);"
                             % json.dumps(storage))
    page.goto(base + "/console-next.html" + query, wait_until="commit")
    return page


def run(browser, base, label, evidence):
    result = {}

    for w, h in [(390, 844), (320, 640), (430, 932), (1440, 900)]:
        page = open_page(browser, base, w, h)
        page.locator(".mode-badge").wait_for()
        take, back, black, panic = (page.locator("#" + id) for id in ("take", "back", "black", "panic"))
        assert "操作不会上屏" in page.locator(".mode-badge").inner_text()
        assert take.is_enabled() and back.is_disabled() and not page.errors, page.errors
        state = measure(page)
        result["initial-" + str(w)] = state
        if evidence:
            page.screenshot(path=evidence / f"{label}-{w}x{h}-initial.png")
        assert state["scroll"] == 0 and not state["overflow"], state
        assert state["uniqueIds"] == state["idCount"], state
        assert state["take"]["height"] >= 44 and state["back"]["height"] >= 44
        if w < 601:
            # #693：手机单列与桌面同序——播出在前、待播随后。
            assert state["program"]["top"] < state["preview"]["top"], state
            # #620/#643：切播与安全动作合成一条常驻底栏，首屏四键都在视口内且可点。
            assert_first_screen(state, h)
            # #692：待机态监视器保持压条，不被动作条重新撑高。
            assert state["program"]["height"] <= 80 and state["preview"]["height"] <= 80, state
            # #688：单列时两条监视器标题的绝对左边对齐。
            assert_monitor_titles(state, absolute=True)
        else:
            assert state["take"]["hit"] and state["black"]["hit"], state
            assert state["program"]["left"] < state["preview"]["left"], state
            assert abs(state["program"]["top"] - state["preview"]["top"]) <= 1, state
            # #688：双列时比较各标题相对所属监视器的内缩左边。
            assert_monitor_titles(state, absolute=False)

        take.scroll_into_view_if_needed()
        before = measure(page)["scroll"]
        take.click()
        assert "模拟上屏" in page.locator("#message").inner_text()
        assert back.is_enabled()
        state = measure(page)
        result["toast-" + str(w)] = state
        assert state["scroll"] == before, (w, state)
        if w < 601:
            # #697：上屏回执不压住切播与应急动作。
            assert_message_above_bar(state, h)
        if w == 390 and evidence:
            page.screenshot(path=evidence / f"{label}-{w}x{h}-toast.png")
        back.click()
        assert "已回切" in page.locator("#message").inner_text()
        assert back.is_disabled()
        if w < 601:
            assert_message_above_bar(measure(page), h)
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
                page.wait_for_function("""(mobile) => {
                  const bar = document.getElementById('phoneCueBar');
                  if (bar.contains(document.getElementById('take')) !== mobile) return false;
                  const first = document.querySelector('.screens').firstElementChild;
                  return first.contains(document.getElementById('program'));
                }""", arg=width < 601)
                assert take.evaluate("e=>document.activeElement===e")
                assert page.evaluate("window.programRemovals") == 0
        # Existing emergency demo actions remain operable and inhibit normal cut before recovery.
        black.click()
        assert "画面已关 · 声音不变" in page.locator("#message").inner_text()
        assert take.is_disabled()
        if w < 601:
            assert_message_above_bar(measure(page), h)
        black.click()
        assert take.is_enabled()
        panic.click()
        assert "安全画面 · 静音" in page.locator("#message").inner_text()
        assert take.is_disabled()
        if w < 601:
            assert_message_above_bar(measure(page), h)
        panic.click()
        assert take.is_enabled() and not page.writes and not page.errors, (page.writes, page.errors)
        page.close()
        result[str(w)] = state

    # #620：从引导进入专业台（deskSeen 持久化）后刷新，四条动作仍停在首屏。
    for w, h in [(390, 844), (320, 640)]:
        page = open_page(browser, base, w, h, query="?rehearsal=1&remote=1")
        page.locator("#guideAdvanced").wait_for()
        page.locator("#guideDetails summary").click()
        page.locator("#guideAdvanced").click()
        page.wait_for_function("() => !document.body.dataset.guide")
        assert page.locator("#studioLayout").is_visible()
        assert page.evaluate("sessionStorage.getItem('kunyu.director.desk-seen.none')") == "1"
        page.reload(wait_until="commit")
        page.locator("#phoneCueBar").wait_for()
        page.wait_for_function("() => !document.body.dataset.guide")
        state = measure(page)
        assert state["scroll"] == 0 and not state["overflow"], state
        assert state["program"]["top"] < state["preview"]["top"], state
        assert_first_screen(state, h)
        assert_monitor_titles(state, absolute=True)
        assert not page.errors, page.errors
        if evidence:
            page.screenshot(path=evidence / f"{label}-{w}x{h}-reload-desk.png", full_page=True)
        result["reload-" + str(w)] = state
        page.close()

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
