"""console-legacy.html 屏幕资料（DSK）交互回归。

用本地静态服务器 + 内存里的 ShowState 桩，验证：
- 「屏幕资料」是独立信号源，打开抽屉可编辑/预览；
- 预览走 graphic_preview，TAKE 走 graphic_take；
- 8 行表格自动分成 2 页，翻页走 graphic_page；
- 资料上屏后常驻，不依赖 host_log 轮询。
"""
import copy
import threading
import time
import unittest
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

try:
    from playwright.sync_api import sync_playwright
except Exception:  # pragma: no cover
    sync_playwright = None

WEB_DIR = Path(__file__).resolve().parents[1] / "web"
ACTOR = "director"
LEASE_ID = "lease-test"


def _state():
    now = int(time.time() * 1000)
    return {
        "revision": 0,
        "mode": "live",
        "program": {"scene": "avatar_live", "data": {}, "since": now, "prev": []},
        "preview": {"scene": "avatar_live", "data": {}},
        "captions": {"visible": True, "mode": "all", "recent": []},
        "audio": {"muted": False},
        "display": {"bigscreen": False},
        "graphic": {"preview": None, "program": None},
        "avatar": {"desired": "disconnected", "sessionid": None, "conn": "idle",
                   "speaking": False, "recording": False, "stalled": False,
                   "video": {"width": 0, "height": 0, "frames": 0,
                             "dropped": 0, "last_frame_age_ms": 0}},
        "meeting": {"running": False, "state": None, "item_title": None,
                    "remaining_sec": None},
        "stage": {"online": True, "connected": True, "stale": False,
                  "page": "index.html", "last_seen_age_sec": 1,
                  "frame": {"available": False, "ts": None, "age_sec": None,
                            "width": 0, "height": 0},
                  "monitor_active": False, "monitor_seq": 0,
                  "applied_revision": 0, "viewport": {"width": 1920, "height": 1080}},
        "lease": {"id": LEASE_ID, "actor": ACTOR, "expires_at": now + 300000,
                  "heartbeat_at": now, "ttl_sec": 300},
        "preflight": {"status": "NO-GO", "checks": []},
    }


@unittest.skipUnless(sync_playwright, "playwright 未安装")
class ConsoleGraphicTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._pw = sync_playwright().start()
        cls.browser = cls._pw.chromium.launch(args=["--no-sandbox"])
        handler = partial(SimpleHTTPRequestHandler, directory=str(WEB_DIR))
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        cls.base = "http://127.0.0.1:%d/console-legacy.html" % cls.httpd.server_address[1]

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls._pw.stop()
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def test_graphic_preview_take_and_page(self):
        fake = {"state": _state(), "commands": []}
        page = self.browser.new_page(viewport={"width": 1600, "height": 1000})
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))

        def route(route):
            url = route.request.url
            if "/api/show/state" in url:
                route.fulfill(json={"code": 0, "data": copy.deepcopy(fake["state"])})
            elif "/api/show/preflight" in url:
                route.fulfill(json={"code": 0, "data": {"status": "NO-GO", "checks": []}})
            elif "/api/show/audit" in url:
                route.fulfill(json={"code": 0, "data": {"items": []}})
            elif "/api/show/frame" in url:
                route.fulfill(status=404, json={"code": "notfound"})
            elif "/api/host/status" in url:
                route.fulfill(json={"code": 0, "data": {"brain": None}})
            elif "/api/host/last-chat" in url:
                route.fulfill(json={"code": 0, "data": {
                    "text": "## 最近回答\n\n| 项目 | 状态 |\n| --- | --- |\n| 联调 | 完成 |",
                    "chars": 40, "spoken_chars": 0, "capped": True,
                    "ts": 1, "prompt": "介绍项目",
                }})
            elif "/api/show/command" in url:
                body = route.request.post_data_json
                action = body.get("action")
                args = body.get("args") or {}
                fake["commands"].append({"action": action, "args": args})
                state = fake["state"]
                state["revision"] += 1
                if action == "graphic_preview":
                    g = copy.deepcopy(args)
                    g["taken_at"] = None
                    state["graphic"]["preview"] = g
                elif action == "graphic_take":
                    state["graphic"]["program"] = copy.deepcopy(
                        state["graphic"]["preview"])
                    state["graphic"]["program"]["taken_at"] = int(time.time() * 1000)
                elif action == "graphic_clear":
                    target = args.get("target", "program")
                    if target in ("program", "all"):
                        state["graphic"]["program"] = None
                    if target in ("preview", "all"):
                        state["graphic"]["preview"] = None
                elif action == "graphic_page":
                    target = args.get("target", "program")
                    g = state["graphic"].get(target)
                    if isinstance(g, dict):
                        g["page"] = args.get("page", 1)
                state["stage"]["applied_revision"] = state["revision"]
                state["lease"]["expires_at"] = int(time.time() * 1000) + 300000
                route.fulfill(json={"code": 0, "data": {
                    "revision": state["revision"], "state": copy.deepcopy(state),
                    "duplicate": False, "degraded": False,
                    "ack": {"stage_online": True, "delivered": True,
                            "acked": True, "effect_ms": 3, "error": None},
                }})
            else:
                route.fulfill(status=404, json={"code": "notfound"})

        page.add_init_script(
            """(() => {
                if (window !== window.top) return; // Fixture belongs to the desk, not its sandboxed rehearsal iframe.
                localStorage.setItem('kunyu_show_actor_v1', 'director');
                localStorage.setItem('kunyu_show_lease_v1',
                    JSON.stringify({id: 'lease-test', actor: 'director', at: Date.now()}));
            })();"""
        )
        page.route("**/api/**", route)
        try:
            page.goto(self.base + "?actor=director", wait_until="domcontentloaded")
            page.wait_for_timeout(800)
            page.click("#btnGraphicSource")
            page.wait_for_function(
                "!document.getElementById('consoleDrawer').hidden")
            # host_log 没有答疑时，回退到 /api/host/last-chat（长文 chat 的
            # “只显示不朗读”完整回答）。
            page.click("#btnGraphicGrab")
            page.wait_for_function(
                "document.getElementById('graphicText').value.includes('最近回答')")
            self.assertIn("联调",
                          page.input_value("#graphicText"))
            rows = "\n".join("| 项目%d | 完成 | 张三 |" % i for i in range(1, 9))
            text = "| 项目 | 状态 | 负责人 |\n| --- | --- | --- |\n" + rows
            page.fill("#graphicTitle", "联调验收")
            page.fill("#graphicText", text)
            page.select_option("#graphicLayout", "side")
            page.click("#btnGraphicPreview")
            page.wait_for_function(
                "document.getElementById('graphicStatus').textContent.includes('预览就绪')")
            preview = [c for c in fake["commands"] if c["action"] == "graphic_preview"]
            self.assertEqual(len(preview), 1)
            self.assertEqual(preview[0]["args"]["title"], "联调验收")
            self.assertEqual(preview[0]["args"]["layout"], "side")
            self.assertEqual(preview[0]["args"]["pages"], 2)
            self.assertEqual(preview[0]["args"]["page"], 1)

            page.click("#btnGraphicTake")
            page.wait_for_function(
                "document.getElementById('btnGraphicSource').dataset.program === 'true'")
            take = [c for c in fake["commands"] if c["action"] == "graphic_take"]
            self.assertEqual(len(take), 1)
            self.assertEqual(fake["state"]["graphic"]["program"]["title"], "联调验收")
            self.assertEqual(fake["state"]["graphic"]["program"]["page"], 1)

            page.click("#btnGraphicSource")
            page.wait_for_function(
                "!document.getElementById('consoleDrawer').hidden")
            page.click("#btnGraphicNext")
            page.wait_for_function(
                "document.getElementById('graphicPageLabel').textContent.includes('2 / 2')")
            pages = [c for c in fake["commands"] if c["action"] == "graphic_page"]
            self.assertEqual(len(pages), 1)
            self.assertEqual(pages[0]["args"]["page"], 2)
            self.assertEqual(pages[0]["args"]["target"], "program")
            self.assertEqual(errors, [])
        finally:
            page.close()


if __name__ == "__main__":
    unittest.main()
