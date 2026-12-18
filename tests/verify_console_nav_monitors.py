"""Loopback-only browser regression: director desk entry labels and monitor order (#691/#693).

python tests/verify_console_nav_monitors.py --browser chromium --evidence /tmp/nav-monitors
Loads the actual /console-next.html from a static server; /api/* answers 404, nothing is written.
"""
import argparse
import json
import os
import threading
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from playwright.sync_api import sync_playwright


class QuietStatic(SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        if "/api/" in self.path:
            self.send_response(404)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b"{}")
            return
        super().do_GET()


def site(root):
    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(QuietStatic, directory=root))
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    return server, f"http://127.0.0.1:{server.server_address[1]}"


PROBE = """() => {
  const box = el => {
    const r = el.getBoundingClientRect();
    return {left: Math.round(r.left), right: Math.round(r.right),
            top: Math.round(r.top), bottom: Math.round(r.bottom),
            width: Math.round(r.width), height: Math.round(r.height)};
  };
  const rail = document.querySelector('.rail');
  const entries = [...rail.querySelectorAll('button')].map(button => {
    const label = button.querySelector('.rail-label');
    const style = getComputedStyle(label);
    return {
      aria: button.getAttribute('aria-label'), text: label.innerText.trim(),
      button: box(button), label: box(label), fontSize: parseFloat(style.fontSize),
      clipped: label.scrollWidth > label.clientWidth,
    };
  });
  const monitors = [...document.querySelectorAll('.screens > section')].map(section => ({
    title: section.querySelector('.monitor-name').textContent.trim(), box: box(section),
  }));
  return {rail: box(rail), entries, monitors,
          scroll: scrollY, overflow: document.documentElement.scrollWidth - innerWidth};
}"""


def run(browser, base, label, evidence):
    result = {}
    for w, h in [(390, 844), (1440, 900)]:
        page = browser.new_page(viewport={"width": w, "height": h}, has_touch=(w < 601))
        page.set_default_timeout(16000)
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(base + "/console-next.html", wait_until="load")
        page.locator(".mode-badge").wait_for()
        state = page.evaluate(PROBE)
        result[f"{w}x{h}"] = state
        if evidence:
            page.screenshot(path=evidence / f"{label}-{w}x{h}.png")
        assert state["scroll"] == 0 and state["overflow"] == 0, state
        assert len(state["entries"]) == 3, state
        for entry in state["entries"]:
            # 可见文字就是入口名，图标仍在（按钮内含 svg）。
            assert entry["text"] and entry["text"] == entry["aria"], entry
            assert entry["fontSize"] >= 12, entry
            assert not entry["clipped"], entry
            assert entry["label"]["left"] >= entry["button"]["left"] - 1, entry
            assert entry["label"]["right"] <= entry["button"]["right"] + 1, entry
            assert entry["button"]["height"] >= 44, entry
        assert [m["title"] for m in state["monitors"]] == ["播出", "待播"], state
        program, preview = state["monitors"][0]["box"], state["monitors"][1]["box"]
        if w < 601:
            # #693：手机单列播出在前；#691：三个入口等分铺满横条。
            assert program["top"] < preview["top"], state
            widths = [entry["button"]["width"] for entry in state["entries"]]
            assert max(widths) - min(widths) <= 2, widths
            span = state["entries"][-1]["button"]["right"] - state["entries"][0]["button"]["left"]
            assert span >= state["rail"]["width"] * 0.9, state
        else:
            # 桌面档播出仍在左，待播在右；竖栏仍是窄条。
            assert program["left"] < preview["left"], state
            assert abs(program["top"] - preview["top"]) <= 1, state
            assert state["rail"]["width"] <= 70, state
        assert not errors, errors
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
    server, base = site(args.web)
    try:
        with sync_playwright() as playwright:
            with getattr(playwright, args.browser).launch(**options) as browser:
                print(json.dumps(run(browser, base, args.browser, args.evidence), indent=2))
    finally:
        server.shutdown()
        server.server_close()
