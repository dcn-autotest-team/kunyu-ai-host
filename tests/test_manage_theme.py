"""管理工作台主题系统回归（功能版 manage.html）。

覆盖：
- 设置页「界面主题」三选一，点击即时切换 data-theme；
- 选择写入 localStorage（kunyu_manage_theme），刷新后保持；
- URL ?theme= 优先于 localStorage，且不破坏已保存的选择；
- 三个主题各出一张设置页 1440px 截图（仅用于回归留档）。

全部用本地静态服务器 + Playwright 假接口，不接触真实服务。
"""
import json
import unittest
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

WEB_DIR = Path(__file__).resolve().parent.parent / "web"
SHOT_DIR = Path("/tmp/kunyu-ui-theme/shots")
STORAGE_KEY = "kunyu_manage_theme"
VERSION_TEXT = "theme-test-20261204"


class QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def handle_error(self, request, client_address):
        pass


def json_route(payload):
    def handler(route):
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(payload, ensure_ascii=False),
        )
    return handler


def text_route(body):
    def handler(route):
        route.fulfill(status=200, content_type="text/plain; charset=utf-8", body=body)
    return handler


CONFIG = {
    "code": 0,
    "data": {"config": {
        "model": "musetalk", "avatar_id": "a36", "tts": "omnitts",
        "REF_FILE": "zh_female_ref1", "listenport": 8010, "push_url": "",
    }},
}

STATUS = {
    "code": 0,
    "data": {
        "capture": "app", "mode": "mic", "running": True,
        "source_frames": 120, "sessionid": "sid-theme-1",
        "brain": {"state": "discussing"},
    },
}

LABELS = {"light": "明亮专业", "dark": "深色演播", "minimal": "品牌红极简"}


class ManageThemeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            import playwright.sync_api  # noqa: F401
        except Exception as exc:  # pragma: no cover
            raise unittest.SkipTest("playwright not installed") from exc
        cls.server = ThreadingHTTPServer(
            ("127.0.0.1", 0), partial(QuietHandler, directory=str(WEB_DIR))
        )
        cls.thread = __import__("threading").Thread(
            target=cls.server.serve_forever, daemon=True
        )
        cls.thread.start()
        cls.base_url = "http://127.0.0.1:%d" % cls.server.server_address[1]

        from playwright.sync_api import sync_playwright
        cls._pw = sync_playwright().start()
        cls.browser = cls._pw.chromium.launch(headless=True)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls._pw.stop()
        cls.server.shutdown()
        cls.server.server_close()

    def open_page(self, context=None):
        context = context or self.browser.new_context(
            viewport={"width": 1440, "height": 900}
        )
        page = context.new_page()
        errors = []
        console_errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on(
            "console",
            lambda m: console_errors.append(m.text) if m.type == "error" else None,
        )
        page.route("**/api/admin/config", json_route(CONFIG))
        page.route("**/api/admin/metrics/history*", json_route({"code": 0, "data": {"history": []}}))
        page.route("**/api/admin/profiles", json_route({"code": 0, "data": {"profiles": [], "active": None, "token": "test-token"}}))
        page.route("**/api/host/status", json_route(STATUS))
        page.route("**/VERSION", text_route(VERSION_TEXT))
        return context, page, errors, console_errors

    def wait_ready(self, page):
        page.wait_for_function(
            "document.getElementById('settingsVersionVal')"
            " && document.getElementById('settingsVersionVal').textContent === '%s'"
            % VERSION_TEXT,
            timeout=8000,
        )
        page.wait_for_function(
            "document.querySelectorAll('#configTable tbody tr').length === 7",
            timeout=8000,
        )
        page.wait_for_function(
            "document.getElementById('captureStatusBadge').textContent.includes('已连接')",
            timeout=8000,
        )

    def goto(self, page, query=""):
        page.goto(self.base_url + "/manage.html" + query + "#settings",
                  wait_until="load", timeout=20000)
        self.wait_ready(page)

    def assert_theme_ui(self, page, theme):
        self.assertEqual(page.evaluate("document.documentElement.dataset.theme"), theme)
        self.assertEqual(
            page.inner_text("#themeCurrentBadge").strip(), LABELS[theme]
        )
        pressed = page.locator(
            '[data-theme-choice="%s"]' % theme
        ).get_attribute("aria-pressed")
        self.assertEqual(pressed, "true")
        for other in LABELS:
            if other != theme:
                self.assertEqual(
                    page.locator('[data-theme-choice="%s"]' % other)
                    .get_attribute("aria-pressed"),
                    "false",
                )

    def test_theme_click_switch_persist_and_reload(self):
        context, page, errors, console_errors = self.open_page()
        self.goto(page)
        self.assert_theme_ui(page, "light")
        self.assertEqual(
            page.evaluate("localStorage.getItem('%s')" % STORAGE_KEY), None
        )

        page.locator('[data-theme-choice="dark"]').click()
        self.assert_theme_ui(page, "dark")
        self.assertEqual(
            page.evaluate("localStorage.getItem('%s')" % STORAGE_KEY), "dark"
        )

        # 无 ?theme= 刷新，选择从 localStorage 恢复
        page.reload(wait_until="load")
        self.wait_ready(page)
        self.assert_theme_ui(page, "dark")

        page.locator('[data-theme-choice="minimal"]').click()
        self.assert_theme_ui(page, "minimal")
        self.assertEqual(
            page.evaluate("localStorage.getItem('%s')" % STORAGE_KEY), "minimal"
        )

        page.locator('[data-theme-choice="light"]').click()
        self.assert_theme_ui(page, "light")
        self.assertEqual(
            page.evaluate("localStorage.getItem('%s')" % STORAGE_KEY), "light"
        )

        self.assertEqual(errors, [])
        self.assertEqual(console_errors, [])
        context.close()

    def test_url_theme_takes_priority_without_clobbering_storage(self):
        context, page, errors, console_errors = self.open_page()
        self.goto(page)
        page.locator('[data-theme-choice="dark"]').click()
        self.assertEqual(
            page.evaluate("localStorage.getItem('%s')" % STORAGE_KEY), "dark"
        )

        # URL 优先：页面显示 minimal，但不改写已保存的 dark
        self.goto(page, "?theme=minimal")
        self.assert_theme_ui(page, "minimal")
        self.assertEqual(
            page.evaluate("localStorage.getItem('%s')" % STORAGE_KEY), "dark"
        )

        # 去掉 URL 后回到 localStorage 的 dark
        self.goto(page)
        self.assert_theme_ui(page, "dark")

        self.assertEqual(errors, [])
        self.assertEqual(console_errors, [])
        context.close()

    def test_three_theme_settings_screenshots(self):
        SHOT_DIR.mkdir(parents=True, exist_ok=True)
        context, page, errors, console_errors = self.open_page()
        for theme in ("light", "dark", "minimal"):
            self.goto(page, "?theme=%s" % theme)
            self.assert_theme_ui(page, theme)
            page.add_style_tag(content="""
                *, *::before, *::after {
                    animation-duration: 0s !important;
                    animation-delay: 0s !important;
                    transition-duration: 0s !important;
                }
            """)
            page.wait_for_timeout(250)
            page.screenshot(
                path=str(SHOT_DIR / ("theme-test-%s-settings-1440.png" % theme)),
                full_page=True,
            )
        self.assertEqual(errors, [])
        self.assertEqual(console_errors, [])
        context.close()


if __name__ == "__main__":
    unittest.main()
