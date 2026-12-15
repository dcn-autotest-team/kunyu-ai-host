"""Manage avatar history: count real click targets, not just CSS boxes (#458)."""
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
import threading
import unittest
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright, expect


WEB = Path(__file__).resolve().parents[1] / "web"
AVATARS = [
    {"avatar_id": "wave_stage_man_v1", "name": "历史样本一", "status": "completed"},
    {"avatar_id": "wave_stage_man_v2", "name": "历史样本二", "status": "completed"},
    {"avatar_id": "wave_stage_man_v3", "name": "历史样本三", "status": "completed"},
    {"avatar_id": "wave_stage_man", "name": "当前形象", "status": "completed", "in_use": True},
]


class _Fixture(SimpleHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_GET(self):
        path = urlsplit(self.path).path
        if not path.startswith("/api/"):
            super().do_GET()
            return
        data = {"avatars": AVATARS} if path == "/api/avatar" else {}
        body = json.dumps({"code": 0, "data": data}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _reject_write(self):
        self.server.writes.append((self.command, self.path))
        self.send_error(405)

    do_DELETE = do_POST = do_PUT = do_PATCH = _reject_write


class ManageHistoryHitBrowser(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), partial(_Fixture, directory=str(WEB)))
        cls.server.writes = []
        cls.addClassCleanup(cls.server.server_close)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.addClassCleanup(cls.server.shutdown)
        cls.base = f"http://127.0.0.1:{cls.server.server_port}"
        cls.pw = sync_playwright().start()
        cls.addClassCleanup(cls.pw.stop)
        cls.browser = cls.pw.chromium.launch()
        cls.addClassCleanup(cls.browser.close)

    def test_open_summary_outer_edges_and_adjacent_actions(self):
        for width in (390, 821, 1440):
            for theme in ("light", "dark"):
                with self.subTest(width=width, theme=theme):
                    context = self.browser.new_context(viewport={"width": width, "height": 900},
                                                       reduced_motion="reduce")
                    try:
                        context.route("**/*", lambda r: r.continue_()
                                      if r.request.url.startswith(self.base + "/") else r.abort())
                        context.add_init_script("localStorage.setItem('kunyu_theme', %r)" % theme)
                        page = context.new_page()
                        errors = []
                        page.on("pageerror", lambda e: errors.append(str(e)))
                        page.goto(self.base + "/manage.html#avatars", wait_until="load")
                        expect(page.locator("html")).to_have_attribute("data-theme", theme)
                        details = page.locator("#pane-avatars .avatar-history")
                        summary = details.locator("summary")
                        expect(summary).to_have_text("版本历史（3）")
                        summary.scroll_into_view_if_needed()
                        rect = summary.bounding_box()
                        self.assertIsNotNone(rect)
                        self.assertGreaterEqual(rect["height"], 44)
                        page.mouse.click(rect["x"] + rect["width"] / 2, rect["y"] + 4)
                        self.assertTrue(details.evaluate("(node) => node.open"))

                        # After opening, the next row used to cover the last few
                        # pixels even though the summary reported a 44px box.
                        summary.scroll_into_view_if_needed()
                        lower = summary.evaluate("""node => {
                            const r = node.getBoundingClientRect();
                            return [r.left + r.width / 2, Math.floor(r.bottom - .1)];
                        }""")
                        self.assertTrue(page.evaluate(
                            "([x, y]) => !!document.elementFromPoint(x, y)?.closest('.avatar-history summary')",
                            lower,
                        ))
                        page.mouse.click(*lower)
                        self.assertFalse(details.evaluate("(node) => node.open"))

                        summary.press("Enter")
                        details.get_by_role("button", name="编辑 v3").click()
                        edit = page.locator("#editModal")
                        expect(edit).to_be_visible()
                        expect(edit.locator("[name=avatar_id]")).to_have_value("wave_stage_man_v3")
                        edit.get_by_role("button", name="取消").click()
                        expect(edit).not_to_be_visible()
                        self.assertTrue(details.evaluate("(node) => node.open"))

                        details.get_by_role("button", name="删除 v3").click()
                        dialog = page.locator("#actionDialog")
                        expect(dialog.locator("#actionDetail")).to_contain_text("历史样本三")
                        dialog.get_by_role("button", name="取消").click()
                        expect(dialog).not_to_be_visible()
                        self.assertTrue(details.evaluate("(node) => node.open"))
                        summary.press("Space")
                        self.assertFalse(details.evaluate("(node) => node.open"))
                        self.assertEqual(errors, [])
                    finally:
                        context.close()
        self.assertEqual(self.server.writes, [])
