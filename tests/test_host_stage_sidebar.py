"""host.html 全屏屏幕资料侧栏的浏览器回归。

只连本机临时静态服务器并把 /api/* 全部 mock，不碰 8010/8002/18830。
验证：纯 Markdown（标题/有序列表/引用）在大屏模式下可见且已排版，关闭按钮
能收起侧栏，页面无脚本错误。
"""
import threading
import unittest
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

try:
    from playwright.sync_api import sync_playwright
except Exception:  # pragma: no cover - 环境没装 Playwright 时跳过
    sync_playwright = None

WEB_DIR = Path(__file__).resolve().parents[1] / "web"

MARKDOWN = ("## 交付安排\n\n"
            "1. **周三**完成联调\n"
            "2. `audit` 回归\n\n"
            "> 依据：资料1")

STATUS = {
    "running": True,
    "capture": "server",
    "agenda_editable": False,
    "brain": {
        "state": "discussing",
        "current": 0,
        "agenda": [{"title": "议程", "minutes": 10, "start_at": "09:00"}],
        "item_remaining_sec": 300,
        "next": None,
        "transcript": [],
        "partial": "",
        "speaking": False,
        "host_log": [{"t": 1, "kind": "answer", "text": MARKDOWN}],
    },
}


def _route(route):
    url = route.request.url
    if "/api/host/status" in url:
        route.fulfill(json={"code": 0, "data": STATUS})
    elif "/api/kb/status" in url:
        route.fulfill(json={"code": 0, "data": {"ready": False}})
    elif "/api/host/devices" in url:
        route.fulfill(json={"code": 0, "data": []})
    elif "/api/event/pack" in url:
        route.fulfill(json={"code": 0, "data": {}})
    else:
        route.fulfill(status=404, json={"code": "notfound"})


@unittest.skipUnless(sync_playwright, "playwright 未安装，跳过浏览器用例")
class HostStageSidebarBrowserTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            cls._pw = sync_playwright().start()
            cls.browser = cls._pw.chromium.launch(args=["--no-sandbox"])
        except Exception as exc:  # pragma: no cover
            cls._pw = None
            cls.browser = None
            raise unittest.SkipTest(f"Playwright/Chromium 不可用：{exc}")
        handler = partial(SimpleHTTPRequestHandler, directory=str(WEB_DIR))
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        cls.httpd.daemon_threads = True
        cls._thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls._thread.start()
        cls.base_url = f"http://127.0.0.1:{cls.httpd.server_address[1]}/host.html"

    @classmethod
    def tearDownClass(cls):
        if getattr(cls, "httpd", None) is not None:
            cls.httpd.shutdown()
            cls.httpd.server_close()
        if getattr(cls, "browser", None) is not None:
            cls.browser.close()
        if getattr(cls, "_pw", None) is not None:
            cls._pw.stop()

    def test_markdown_sidebar_is_visible_in_fullscreen_and_closes(self):
        page = self.browser.new_page(viewport={"width": 1366, "height": 768})
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.route("**/api/**", _route)
        try:
            page.goto(self.base_url, wait_until="domcontentloaded")
            page.wait_for_function(
                "!document.getElementById('hostStageSidebar').hidden", timeout=8000)
            # 窗口模式下只预填 DOM，真正显示要求 #stage:fullscreen。
            self.assertEqual(
                page.locator("#hostStageSidebar").evaluate(
                    "el => getComputedStyle(el).display"), "none")

            page.click("#btnStage")
            page.wait_for_function(
                "document.fullscreenElement === document.getElementById('stage')",
                timeout=6000)
            self.assertEqual(
                page.locator("#hostStageSidebar").evaluate(
                    "el => getComputedStyle(el).display"), "flex")
            self.assertIn("has-sidebar", page.locator("#stage").get_attribute("class") or "")

            body = page.inner_text("#hostStageSidebar [data-ss-body]")
            self.assertIn("交付安排", body)
            self.assertIn("周三完成联调", body)
            self.assertNotIn("##", body)
            self.assertNotIn("**", body)
            self.assertNotIn("`", body)
            self.assertEqual(page.inner_text("#hostStageSidebar [data-ss-kind]"), "资料")
            self.assertEqual(len(page.query_selector_all("#hostStageSidebar .ss-h")), 1)
            self.assertEqual(len(page.query_selector_all("#hostStageSidebar .ss-li")), 2)
            self.assertEqual(len(page.query_selector_all("#hostStageSidebar .ss-quote")), 1)
            self.assertEqual(len(page.query_selector_all("#hostStageSidebar .ss-table")), 0)

            video = page.locator("#video").bounding_box()
            self.assertGreaterEqual(video["width"], 1365)
            self.assertEqual(len(page.query_selector_all("#hostStageSidebar .ss-auto")), 1)
            self.assertEqual(
                page.get_attribute("#hostStageSidebar [data-ss-body]", "tabindex"), "0")

            page.click("#hostStageSidebar .ss-close")
            page.wait_for_function(
                "document.getElementById('hostStageSidebar').hidden === true")
            self.assertNotIn(
                "has-sidebar", page.locator("#stage").get_attribute("class") or "")
            self.assertEqual(errors, [])
        finally:
            page.close()


    def test_transient_status_failure_keeps_current_material(self):
        page = self.browser.new_page(viewport={"width": 1366, "height": 768})
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        calls = {"n": 0}

        def route_with_failure(route):
            if "/api/host/status" in route.request.url:
                calls["n"] += 1
                if calls["n"] == 2:
                    route.abort()
                    return
            _route(route)

        page.route("**/api/**", route_with_failure)
        try:
            page.goto(self.base_url, wait_until="domcontentloaded")
            page.wait_for_function(
                "!document.getElementById('hostStageSidebar').hidden", timeout=8000)
            page.wait_for_timeout(1600)  # 至少一次失败轮询
            self.assertFalse(page.evaluate(
                "document.getElementById('hostStageSidebar').hidden"))
            page.wait_for_timeout(900)  # 下一次成功轮询
            self.assertFalse(page.evaluate(
                "document.getElementById('hostStageSidebar').hidden"))
            self.assertEqual(errors, [])
        finally:
            page.close()


if __name__ == "__main__":
    unittest.main()
