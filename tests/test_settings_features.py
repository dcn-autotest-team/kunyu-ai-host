"""设置页信息架构回归（只读/下载/声纹录入类）。

覆盖：
- 设置页三个分区：运行环境、声纹库、维护提示；
- 外挂采集器（下载、采集链接、连接状态）位于实验区；
- 采集页面链接按当前 host 生成，复制成功/失败均给出可见反馈；
- /api/host/status 只读展示 capture/source_frames，失败时友好提示并可重试；
- VERSION 版本行、站内文档/接口链接；
- 刷新/复制等只读操作不产生 POST；声纹库只在用户保存/删除时写入；
- 设置页不包含重启/停止/配置写入入口；
- 移动端 390px 单列、无横向溢出。

全部用本地静态服务器 + Playwright 路由假数据，不接触真实服务。
"""
import re
import unittest
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

WEB_DIR = Path(__file__).resolve().parent.parent / "web"
ROOT = Path(__file__).resolve().parent.parent
BASE_URL = None


class QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def handle_error(self, request, client_address):
        pass


def json_route(payload):
    import json

    def handler(route):
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(payload, ensure_ascii=False),
        )
    return handler


def text_route(body, status=200):
    def handler(route):
        route.fulfill(status=status, content_type="text/plain; charset=utf-8", body=body)
    return handler


CONFIG = {
    "code": 0,
    "data": {"config": {
        "model": "musetalk", "avatar_id": "a36", "tts": "omnitts",
        "REF_FILE": "zh_female_ref1", "listenport": 8010, "push_url": "",
    }},
}

STATUS_OK = {
    "code": 0,
    "data": {
        "capture": "app", "mode": "mic", "running": True,
        "source_frames": 120, "sessionid": "sid-settings-1",
        "brain": {"state": "discussing"},
    },
}

STATUS_BAD = {"code": -1, "msg": "采集状态暂不可用", "data": None}

VERSION_TEXT = "test-build-20261204"


def settings_routes(status=None, config=None, version=VERSION_TEXT):
    return [
        ("**/api/admin/config", json_route(config or CONFIG)),
        ("**/api/admin/profiles", json_route({"code": 0, "data": {
            "profiles": [], "active": None, "token": "test-token"}})),
        ("**/api/host/status", json_route(status or STATUS_OK)),
        # TTS 面板初始化时会读会议默认音色；设置页测试同样给假数据，保持不碰生产
        ("**/api/host/voices", json_route({"code": 0, "data": {
            "voices": [], "uploaded_voices": [], "default": "", "tts_server": ""}})),
        ("**/api/host/voiceprints", json_route({"code": 0, "data": []})),
        ("**/VERSION", text_route(version)),
    ]


class SettingsStaticTest(unittest.TestCase):
    def test_settings_sections_and_safe_controls(self):
        html = (WEB_DIR / "manage.html").read_text(encoding="utf-8")
        start = html.index('<section class="kt-pane" id="pane-settings"')
        stop = html.index("</section>", start)
        pane = html[start:stop]

        for marker in ("运行环境", "声纹库", "维护提示"):
            self.assertIn(marker, pane)
        for element_id in (
            "pane-settings", "configTable", "settingsDocLinks",
            "vpManageBadge", "vpManageList", "vpManageForm", "vpManageHint",
        ):
            self.assertIn('id="%s"' % element_id, pane)
        self.assertIn("版本 / 构建", html)

        # 外挂采集器属于实验区，不在设置页。
        exp_start = html.index('<section class="kt-pane" id="pane-experiment"')
        exp_stop = html.index("</section>", exp_start)
        experiment = html[exp_start:exp_stop]
        self.assertIn("实验区", experiment)
        self.assertIn("/api/host/status", experiment)
        for element_id in (
            "capturePageUrl", "captureStatusBadge", "captureModeValue",
            "captureFramesValue", "captureSessionValue",
        ):
            self.assertIn('id="%s"' % element_id, experiment)
        self.assertNotIn('id="capturePageUrl"', pane)

        # 只读边界：除声纹库录入外，设置页不出现重启/停止/配置写入入口。
        for dangerous in (
            "/api/host/start", "/api/host/stop", "/api/host/reboot",
            "method: 'POST'", 'method: "POST"', "重启服务</button>", "删除</button>",
        ):
            self.assertNotIn(dangerous, pane)
        self.assertIn("KunyuVoiceprintEnroll.openForm()", pane)
        # 录入入口已从会议页移除，避免会议中误操作
        host = (WEB_DIR / "host.html").read_text(encoding="utf-8")
        self.assertNotIn('id="btnVoiceprints"', host)
        self.assertNotIn('id="vpMask"', host)
        self.assertIn("/docs.html", pane)

        docs = (WEB_DIR / "docs.html").read_text(encoding="utf-8")
        self.assertIn("/api/host/status", docs)
        self.assertIn("安全边界", docs)
        self.assertIn("重启生效项", docs)

        # 静态版本文件随部署提供：发布构建与 web/VERSION 一致；
        # 150 的部署脚本用提交号标记 VERSION，此时以 web/VERSION 的发布号为准。
        web_version = (WEB_DIR / "VERSION").read_text(encoding="utf-8").strip()
        repo_version = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
        self.assertRegex(web_version, r"^v\d+\.\d+\.\d+$")
        if re.fullmatch(r"[0-9a-f]{40}", repo_version):
            pass  # 部署快照，不是发布号
        else:
            self.assertEqual(web_version, repo_version)


class SettingsPageTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        global BASE_URL
        try:
            import playwright.sync_api  # noqa: F401
        except Exception as exc:  # pragma: no cover - 环境无 playwright 时跳过
            raise unittest.SkipTest("playwright not installed") from exc
        cls.server = ThreadingHTTPServer(
            ("127.0.0.1", 0), partial(QuietHandler, directory=str(WEB_DIR))
        )
        cls.thread = __import__("threading").Thread(
            target=cls.server.serve_forever, daemon=True
        )
        cls.thread.start()
        BASE_URL = "http://127.0.0.1:%d" % cls.server.server_address[1]
        cls.base_url = BASE_URL

        from playwright.sync_api import sync_playwright
        cls._pw = sync_playwright().start()
        cls.browser = cls._pw.chromium.launch(headless=True)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls._pw.stop()
        cls.server.shutdown()
        cls.server.server_close()

    def open_settings(self, routes=None, viewport=None, clipboard_stub=False):
        context = self.browser.new_context(viewport=viewport or {"width": 1440, "height": 900})
        page = context.new_page()
        errors = []
        console_errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
        if clipboard_stub:
            page.add_init_script("""
                Object.defineProperty(navigator, 'clipboard', {
                  configurable: true,
                  value: { writeText: function (text) { window.__copiedText = text; return Promise.resolve(); } }
                });
            """)
        for pattern, handler in (routes if routes is not None else settings_routes()):
            page.route(pattern, handler)
        page.goto(self.base_url + "/manage.html#settings", wait_until="load", timeout=20000)
        return context, page, errors, console_errors

    def wait_settings_ready(self, page):
        page.wait_for_function(
            "document.getElementById('settingsVersionVal')"
            " && document.getElementById('settingsVersionVal').textContent === '%s'" % VERSION_TEXT,
            timeout=8000,
        )
        page.wait_for_function(
            "document.querySelectorAll('#configTable tbody tr').length === 7",
            timeout=8000,
        )

    def test_sections_render_and_copy_capture_link(self):
        context, page, page_errors, console_errors = self.open_settings(clipboard_stub=True)
        self.wait_settings_ready(page)

        headings = page.locator("#pane-settings .settings-section-head h3").all_inner_texts()
        self.assertEqual([h.strip() for h in headings],
                         ["运行环境", "声纹库", "维护提示"])

        # 外挂采集器已移到实验区。
        page.click("#tab-experiment")
        page.wait_for_function(
            "document.getElementById('captureStatusBadge').textContent.includes('已连接')",
            timeout=8000,
        )
        expected = self.base_url + "/host.html?capture=app"
        self.assertEqual(page.input_value("#capturePageUrl"), expected)

        page.locator("#captureStatusPanel").get_by_role("button", name="刷新连接状态").wait_for()
        self.assertEqual(page.inner_text("#captureStatusBadge").strip(), "已连接 · 收音频")
        self.assertEqual(page.inner_text("#captureModeValue").strip(), "外挂采集 (app)")
        self.assertEqual(page.inner_text("#captureFramesValue").strip(), "120 帧")
        self.assertEqual(page.inner_text("#captureSessionValue").strip(), "sid-settings-1")

        # 复制链接：写入剪贴板并给出成功提示；重复点击幂等。
        page.locator("#pane-experiment").get_by_role("button", name="复制链接", exact=True).click()
        page.wait_for_function("window.__copiedText === '%s'" % expected, timeout=3000)
        self.assertEqual(page.evaluate("window.__copiedText"), expected)
        self.assertIn("已复制", page.inner_text("#copyCaptureMsg"))
        page.locator("#pane-experiment").get_by_role("button", name="复制链接", exact=True).click()
        self.assertIn("已复制", page.inner_text("#copyCaptureMsg"))

        # 文档/接口链接
        links = page.locator("#settingsDocLinks a")
        self.assertEqual(links.count(), 1)
        hrefs = [links.nth(i).get_attribute("href") for i in range(links.count())]
        self.assertIn("/docs.html", hrefs)

        # 刷新/复制均为只读：页面不发生任何 POST 请求。
        posts = []
        page.on("request", lambda r: posts.append(r.url) if r.method == "POST" else None)
        page.click("#tab-settings")
        page.locator("#pane-settings").get_by_role("button", name="刷新只读信息", exact=True).click()
        page.click("#tab-experiment")
        page.locator("#captureStatusPanel").get_by_role("button", name="刷新连接状态").click()
        page.wait_for_timeout(500)
        self.assertEqual(posts, [])

        self.assertEqual(page_errors, [])
        self.assertEqual(console_errors, [])
        context.close()

    def test_status_failure_is_friendly_and_retry_recovers(self):
        routes = settings_routes(status=STATUS_BAD)
        context, page, page_errors, console_errors = self.open_settings(routes=routes)
        page.click("#tab-experiment")
        page.wait_for_function(
            "document.getElementById('captureStatusBadge').textContent === '状态不可用'",
            timeout=8000,
        )
        self.assertEqual(page.inner_text("#captureStatusBadge").strip(), "状态不可用")
        self.assertIn("采集状态暂不可用", page.inner_text("#captureStatusHint"))
        self.assertIn("下载与复制功能不受影响", page.inner_text("#captureStatusHint"))
        self.assertEqual(page.locator("#configTable tbody tr").count(), 7)

        # 状态失败不影响下载入口与复制功能。
        self.assertTrue(page.locator("#pane-experiment button", has_text="一键下载并启动").is_visible())
        self.assertEqual(
            page.input_value("#capturePageUrl"),
            self.base_url + "/host.html?capture=app",
        )

        # 恢复后点「刷新连接状态」即可回到正常展示。
        page.unroute("**/api/host/status")
        page.route("**/api/host/status", json_route(STATUS_OK))
        page.locator("#captureStatusPanel").get_by_role("button", name="刷新连接状态").click()
        page.wait_for_function(
            "document.getElementById('captureStatusBadge').textContent === '已连接 · 收音频'",
            timeout=5000,
        )
        self.assertEqual(page.inner_text("#captureModeValue").strip(), "外挂采集 (app)")
        self.assertEqual(page_errors, [])
        self.assertEqual(console_errors, [])
        context.close()

    def test_version_fallback_copy_fallback_and_docs_page(self):
        # /VERSION 返回空内容 -> 版本显示 —；复制 API 拒绝 -> 友好失败提示。
        context, page, page_errors, console_errors = self.open_settings(
            routes=settings_routes(status=STATUS_BAD, version=""),
            clipboard_stub=True,
        )
        page.wait_for_function(
            "document.getElementById('settingsVersionVal').textContent === '—'",
            timeout=8000,
        )
        self.assertEqual(page.evaluate("document.getElementById('settingsVersionVal').textContent"), "—")

        page.evaluate("""
            window.__copiedText = null;
            Object.defineProperty(navigator, 'clipboard', {
              configurable: true,
              value: { writeText: function () { return Promise.reject(new Error('denied')); } }
            });
            document.execCommand = function () { return false; };
        """)
        page.click("#tab-experiment")
        page.locator("#pane-experiment").get_by_role("button", name="复制链接", exact=True).click()
        page.wait_for_function(
            "document.getElementById('copyCaptureMsg').textContent.includes('复制失败')",
            timeout=3000,
        )
        self.assertIn("复制失败", page.inner_text("#copyCaptureMsg"))
        self.assertIn("Ctrl+C", page.inner_text("#copyCaptureMsg"))
        self.assertEqual(page_errors, [])
        context.close()

        context = self.browser.new_context(viewport={"width": 1440, "height": 900})
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(self.base_url + "/docs.html", wait_until="load", timeout=20000)
        self.assertIn("接口与运维速查", page.inner_text("h1"))
        self.assertEqual(errors, [])
        context.close()

    def test_mobile_single_column_no_horizontal_overflow(self):
        context, page, page_errors, console_errors = self.open_settings(
            viewport={"width": 390, "height": 844},
        )
        self.wait_settings_ready(page)

        page.click("#tab-experiment")
        rows = page.evaluate("""
            [...document.querySelectorAll('#pane-experiment .settings-kv')].map(el => {
              const r = el.getBoundingClientRect();
              return {x: Math.round(r.x), w: Math.round(r.width)};
            })
        """)
        self.assertGreaterEqual(len(rows), 3)
        for row in rows:
            self.assertGreaterEqual(row["x"], 0)
            self.assertLessEqual(row["x"] + row["w"], 390)
        self.assertEqual(
            page.evaluate(
                "getComputedStyle(document.querySelector('#configTable tbody tr')).display"
            ),
            "block",
        )

        overflow = page.evaluate(
            "document.documentElement.scrollWidth - window.innerWidth"
        )
        self.assertLessEqual(overflow, 1, "horizontal overflow: %s" % overflow)

        # 卡片宽度不超出视口。
        card_widths = page.evaluate("""
            [...document.querySelectorAll('#pane-settings .glass-card')]
              .map(el => Math.round(el.getBoundingClientRect().width))
        """)
        self.assertTrue(all(width <= 390 for width in card_widths), card_widths)
        self.assertEqual(page_errors, [])
        self.assertEqual(console_errors, [])
        context.close()


if __name__ == "__main__":
    unittest.main()
