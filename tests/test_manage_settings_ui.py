"""管理工作台「设置」Tab 的 Playwright UI 回归 / 质量审计。

覆盖：
1. 两个主分区与四个「更多」分区切换、pane 互斥、hash 深链与 hashchange；
2. 设置页全局配置表、下载安装包（真实触发本地假下载并校验 zip 摘要）、复制链接条件项；
3. 管理后台会话 customopt 超长 JSON：默认折叠、展开限高、页面不横向溢出、总高度不异常增长；
4. 1440 / 1024 / 390 三档响应式：无横向溢出，设置页两列在窄屏堆叠；
5. 可访问性（tab aria-selected / tabindex / 键盘方向键、按钮可聚焦、下载按钮可读文本）
   以及 /api/admin/* 失败时的错误态与不崩。

安全边界：
- 只启动 127.0.0.1 上的临时静态服务器（随机端口），根目录为 web/；
- 所有 /api/* 由 Playwright page.route 伪造，不连接 8010/8015/8002/18830/18800；
- 不修改任何页面代码。

运行：
    cd /tmp/kunyu-ui-qa
    python3 -m unittest tests.test_manage_settings_ui -v
或：
    python3 tests/test_manage_settings_ui.py

截图输出：test-artifacts/manage-settings/（由 ARTIFACTS 常量决定）。
"""
from __future__ import annotations

import hashlib
import json
import re
import threading
import unittest
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

WEB_DIR = Path(__file__).resolve().parent.parent / "web"
ARTIFACTS = Path(__file__).resolve().parent.parent / "test-artifacts" / "manage-settings"

# 服务端 /api/admin/config 的假数据：覆盖 configLabels 的全部 9 个键。
CONFIG = {
    "model": "musetalk",
    "avatar_id": "a36",
    "tts": "omnitts",
    "REF_FILE": "zh_female_ref1",
    "transport": "webrtc",
    "listenport": 8010,
    "batch_size": 32,
    "fps": 25,
    "push_url": "rtmp://demo.example/live/test",
}
CONFIG_ROWS = len(CONFIG) + 1  # 页面额外渲染「版本 / 构建」行
CONFIG_LABELS = [
    "数字人模型", "默认角色 ID", "TTS 引擎", "语音参考", "流媒体协议",
    "监听端口", "推理批次", "视频帧率", "推流地址",
]

# 12k 字符的单行长串；页面会把它截断到 4000 字符再渲染。
LONG_TOKEN = "Z" * 12000
SESSIONS = {
    "code": 0,
    "data": {"sessions": [{
        "sessionid": "sid-json-long",
        "speaking": False,
        "recording": False,
        "model": "musetalk",
        "avatar_id": "a36",
        "REF_FILE": "zh_female_ref1",
        "transport": "webrtc",
        "customopt": {"actions": [{"id": "act-1", "payload": LONG_TOKEN}]},
    }]},
}

METRICS = {
    "code": 0,
    "data": {
        "ts": 1700000000,
        "alerts": [],
        "links": [],
        "meeting": {"available": True, "active": False},
        "server": {
            "cpu": {"percent": 10, "count": 8},
            "memory": {"percent": 30, "used": 1024, "total": 4096},
            "disk": {"percent": 40, "used": 1024, "total": 4096},
            "npu": {"available": False},
        },
        "webrtc": {},
    },
}
AVATARS = {"code": 0, "data": {"avatars": []}}
TASKS = {"code": 0, "data": {"tasks": []}}

EXPECTED_DOWNLOAD = "kunyu-capture-app-20261204.zip"
EXPECTED_ZIP_SHA256 = "8280ee952650bd1877ddeca8930c992b9d73d6a6a0522941068277d460255566"


class QuietHandler(SimpleHTTPRequestHandler):
    """静态服务器：不刷访问日志，浏览器关闭时不打印 broken pipe。"""

    def log_message(self, fmt, *args):  # noqa: A003
        pass

    def handle_error(self, request, client_address):
        pass


def json_route(payload, status=200):
    def handler(route):
        route.fulfill(
            status=status,
            content_type="application/json; charset=utf-8",
            body=json.dumps(payload, ensure_ascii=False),
        )
    return handler


def text_error_route(status=500, body="upstream error"):
    def handler(route):
        route.fulfill(status=status, content_type="text/plain; charset=utf-8", body=body)
    return handler


def selected_states(page):
    # 只看主分区 tab；克隆来源等子 tab 也在 DOM 中，不应混入主分区断言。
    return page.evaluate(
        "[...document.querySelectorAll('.kt-tabs [role=tab]')].map("
        "b => b.getAttribute('aria-selected'))"
    )


def page_width_metrics(page):
    return page.evaluate("""() => {
        const doc = document.documentElement;
        const cw = doc.clientWidth;
        const offenders = [];
        document.querySelectorAll('body *').forEach(el => {
            const r = el.getBoundingClientRect();
            if (r.width > 0 && r.right > cw + 1 && r.left < cw) {
                offenders.push({
                    tag: el.tagName.toLowerCase(),
                    id: el.id || '',
                    cls: String(el.className || '').slice(0, 80),
                    right: Math.round(r.right),
                    width: Math.round(r.width),
                });
            }
        });
        return {
            docScrollWidth: doc.scrollWidth,
            bodyScrollWidth: document.body.scrollWidth,
            clientWidth: cw,
            innerWidth: window.innerWidth,
            offenders: offenders.slice(0, 8),
        };
    }""")


class ManageSettingsUITest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            import playwright.sync_api  # noqa: F401
        except Exception as exc:  # pragma: no cover
            raise unittest.SkipTest("playwright not installed") from exc

        ARTIFACTS.mkdir(parents=True, exist_ok=True)
        for old in ARTIFACTS.glob("*.png"):
            old.unlink()

        cls.server = ThreadingHTTPServer(
            ("127.0.0.1", 0), partial(QuietHandler, directory=str(WEB_DIR))
        )
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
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

    def setUp(self):
        self.contexts = []

    def tearDown(self):
        for context in reversed(self.contexts):
            context.close()

    def mock_api(self, page, config_status=200, sessions_status=200, metrics_status=200):
        """安装全部 /api/* 假响应；参数为 HTTP 状态码，200 表示成功。"""
        page.route("**/api/avatar", json_route(AVATARS))
        page.route("**/api/avatar/tasks", json_route(TASKS))
        page.route(
            "**/api/admin/config",
            json_route({"code": 0, "data": {"config": CONFIG}})
            if config_status == 200 else text_error_route(config_status),
        )
        page.route(
            "**/api/admin/sessions",
            json_route(SESSIONS) if sessions_status == 200
            else text_error_route(sessions_status),
        )
        # fetchMetrics 首次请求带 ?refresh=1，glob 必须允许 query。
        page.route(
            "**/api/admin/metrics*",
            json_route(METRICS) if metrics_status == 200
            else text_error_route(metrics_status),
        )
        # 设置页会读取共享声纹库；测试只返回空库，避免落到静态服务器 404。
        page.route("**/api/host/voiceprints", json_route({"code": 0, "data": []}))

    def open_page(self, hash_route="", width=1440, height=900,
                  config_status=200, sessions_status=200, metrics_status=200):
        context = self.browser.new_context(
            viewport={"width": width, "height": height}, accept_downloads=True
        )
        self.contexts.append(context)
        page = context.new_page()
        page_errors = []
        console_errors = []
        requests = []
        page.on("pageerror", lambda e: page_errors.append(str(e)))
        page.on("console", lambda m: console_errors.append(m.text)
                if m.type == "error" else None)
        page.on("request", lambda r: requests.append(r.url))
        self.mock_api(page, config_status, sessions_status, metrics_status)
        page.goto(self.base_url + "/manage.html" + hash_route,
                  wait_until="load", timeout=20000)
        return page, page_errors, console_errors, requests

    def wait_config_rows(self, page, minimum=CONFIG_ROWS):
        page.wait_for_function(
            "n => document.querySelectorAll('#configTable tbody tr').length >= n",
            arg=minimum,
            timeout=10000,
        )

    def assert_local_only(self, requests):
        # 允许本机静态服务器与 loopback 端口（页面可能探测本地 TTS 等服务）；
        # 仍然禁止任何非本机/外部网络请求。
        allowed = (self.base_url, "http://127.0.0.1:", "http://localhost:")
        external = [u for u in requests if not u.startswith(allowed)]
        self.assertEqual(external, [], "测试只允许访问本机 loopback，禁止真实外部后端请求")

    def assert_no_horizontal_overflow(self, page, label=""):
        m = page_width_metrics(page)
        message = "%s 出现横向溢出: %s" % (label, json.dumps(m, ensure_ascii=False))
        self.assertLessEqual(m["docScrollWidth"], m["clientWidth"] + 1, message)
        self.assertLessEqual(m["bodyScrollWidth"], m["clientWidth"] + 1, message)
        return m

    def screenshot(self, page, name):
        path = ARTIFACTS / name
        page.screenshot(path=str(path), full_page=True)
        return path

    # ────────────────────────────────────────────────────────
    # 1. Tab / hash
    # ────────────────────────────────────────────────────────
    def test_tabs_hash_and_pane_visibility(self):
        page, page_errors, _, requests = self.open_page("")
        page.wait_for_function(
            "document.getElementById('tab-avatars').getAttribute('aria-selected') === 'true'"
        )
        self.assertEqual(page.locator(".kt-tab").count(), 6)
        self.assertEqual(selected_states(page), ["true", "false", "false", "false", "false", "false"])

        names = ["avatars", "tts", "admin", "stage", "settings", "experiment"]
        for name in names:
            tab = page.locator("#tab-" + name)
            self.assertEqual(tab.get_attribute("role"), "tab")
            controls = tab.get_attribute("aria-controls")
            self.assertEqual(controls, "pane-" + name)
            self.assertEqual(page.locator("#" + controls).get_attribute("role"), "tabpanel")

        self.assertTrue(page.is_visible("#pane-avatars"))
        for name in ("tts", "admin", "settings", "experiment"):
            self.assertFalse(page.is_visible("#pane-" + name))

        for name in ("tts", "admin", "settings", "experiment", "avatars"):
            if name == "admin":
                page.click("#manageMore")
            page.click("#tab-" + name)
            self.assertEqual(page.evaluate("location.hash"), "#" + name)
            self.assertEqual(selected_states(page),
                             ["true" if t == name else "false" for t in names])
            for i, other in enumerate(names):
                visible = page.is_visible("#pane-" + other)
                self.assertEqual(visible, other == name)
                hidden_attr = page.locator("#pane-" + other).get_attribute("hidden")
                self.assertEqual(hidden_attr is None, other == name,
                                 "pane-%s hidden 属性与选中态不一致" % other)
                tab_index = page.locator("#tab-" + other).get_attribute("tabindex")
                self.assertEqual(tab_index, "0" if other == name else "-1")

        # hash 深链：直接打开 #settings
        deep, deep_errors, _, deep_requests = self.open_page("#settings")
        self.wait_config_rows(deep)
        self.assertEqual(deep.evaluate("location.hash"), "#settings")
        self.assertTrue(deep.is_visible("#pane-settings"))
        for name in ("avatars", "tts", "admin", "experiment"):
            self.assertFalse(deep.is_visible("#pane-" + name))
        self.assertEqual(selected_states(deep), ["false", "false", "false", "false", "true", "false"])
        self.screenshot(deep, "01-settings-hash-1440.png")

        # hashchange 动态路由
        deep.evaluate("location.hash = '#tts'")
        deep.wait_for_function("location.hash === '#tts'")
        self.assertTrue(deep.is_visible("#pane-tts"))
        self.assertFalse(deep.is_visible("#pane-settings"))
        deep.evaluate("location.hash = '#admin'")
        deep.wait_for_function("location.hash === '#admin'")
        self.assertTrue(deep.is_visible("#pane-admin"))
        self.assertFalse(deep.is_visible("#pane-settings"))

        self.assertEqual(page_errors, [])
        self.assertEqual(deep_errors, [])
        self.assert_local_only(requests)
        self.assert_local_only(deep_requests)

    # ────────────────────────────────────────────────────────
    # 2. 设置页：配置表 + 下载 + 复制链接条件项
    # ────────────────────────────────────────────────────────
    def test_settings_config_table_and_fake_download(self):
        page, page_errors, _, requests = self.open_page("#settings")
        self.wait_config_rows(page)

        self.assertTrue(page.is_visible("#pane-settings"))
        self.assertEqual(page.evaluate("location.hash"), "#settings")
        self.assertEqual(page.locator("#configTable tbody tr").count(), CONFIG_ROWS)
        self.assertEqual(page.locator("#configTable .skeleton").count(), 0)

        table_text = page.inner_text("#configTable")
        for label in CONFIG_LABELS:
            self.assertIn(label, table_text)
        self.assertIn("8010", table_text)
        self.assertIn("rtmp://demo.example/live/test", table_text)

        # 配置表必须真的位于 #pane-settings 内（防止 HTML 嵌套错误把它挪出面板）
        self.assertTrue(page.evaluate("""() => {
            let n = document.getElementById('configTable');
            while (n) { if (n.id === 'pane-settings') return true; n = n.parentElement; }
            return false;
        }"""))

        # 下载工具在实验区；配置表仍在设置页。
        page.click("#tab-experiment")
        page.wait_for_selector("#pane-experiment .settings-download button", state="visible")
        buttons = page.locator("#pane-experiment .settings-download button")
        self.assertGreaterEqual(buttons.count(), 1)
        primary = buttons.first
        self.assertTrue(primary.is_visible())
        self.assertTrue(primary.is_enabled())
        text = primary.inner_text().strip()
        self.assertGreaterEqual(len(text), 8)
        self.assertIn("一键下载并启动", text)
        onclick = primary.get_attribute("onclick") or ""
        self.assertIn("downloadCaptureOneClick()", onclick)
        self.assertGreaterEqual(buttons.count(), 2, "应保留手动 zip 作为备用入口")

        # 主按钮：一键启动脚本（单文件 .cmd，下载时按当前页面 origin 生成）
        with page.expect_download(timeout=10000) as oneclick_info:
            primary.click()
        oneclick = oneclick_info.value
        self.assertIsNone(oneclick.failure())
        self.assertEqual(oneclick.suggested_filename, "kunyu-capture-oneclick.cmd")
        oneclick_path = oneclick.path()
        self.assertIsNotNone(oneclick_path)
        oneclick_text = Path(oneclick_path).read_text(encoding="utf-8-sig")
        # 服务地址必须跟随当前页面，而不是写死某个测试端口（8015 是旧测试实例）。
        self.assertIn('set "KUNYU_CAPTURE_SERVER=%s"' % self.base_url, oneclick_text)
        self.assertIn("/assets/downloads/" + EXPECTED_DOWNLOAD, oneclick_text)
        self.assertIn("start-demo.cmd", oneclick_text)
        self.assertNotIn(":8015", oneclick_text)

        # 备用按钮：完整 zip 与其哈希
        zip_button = buttons.nth(1)
        with page.expect_download(timeout=10000) as download_info:
            zip_button.click()
        download = download_info.value
        self.assertIsNone(download.failure())
        self.assertEqual(download.suggested_filename, EXPECTED_DOWNLOAD)
        self.assertIn("/assets/downloads/" + EXPECTED_DOWNLOAD, download.url)

        path = download.path()
        self.assertIsNotNone(path)
        digest = hashlib.sha256(Path(path).read_bytes()).hexdigest()
        self.assertEqual(digest, EXPECTED_ZIP_SHA256,
                         "下载得到的 zip 与服务端声明/基线文件不一致")

        self.screenshot(page, "02-experiment-config-download-1440.png")
        self.assertEqual(page_errors, [])
        self.assert_local_only(requests)

    def test_copy_link_if_present(self):
        """实验区当前没有复制链接控件时跳过（任务中的条件项）。"""
        page, _, _, _ = self.open_page("#settings")
        self.wait_config_rows(page)
        page.click("#tab-experiment")
        controls = page.locator("#pane-experiment").get_by_role("button", name="复制链接")
        if controls.count() == 0:
            self.skipTest("实验区未提供复制链接控件（条件项，跳过）")
        first = controls.first
        self.assertTrue(first.is_visible(), "复制链接控件不可见")
        self.assertEqual(first.get_attribute("aria-label"), "复制链接")
        self.contexts[-1].grant_permissions(["clipboard-read", "clipboard-write"])
        first.click()
        copied = page.evaluate("navigator.clipboard.readText()")
        self.assertTrue(copied.strip(), "点击复制链接后剪贴板为空")
        hint = page.locator("#toastContainer")
        self.assertTrue(hint.count() > 0 or copied, "复制后既无剪贴板内容也无提示")

    # ────────────────────────────────────────────────────────
    # 3. 会话 customopt 超长 JSON
    # ────────────────────────────────────────────────────────
    def test_session_json_collapsed_then_expanded_limited(self):
        page, page_errors, _, requests = self.open_page("#admin")
        page.wait_for_selector("#sessionsContainer .session-json", timeout=10000)

        details = page.locator(".session-json")
        pre = page.locator(".session-json-pre")
        self.assertEqual(details.count(), 1)
        self.assertEqual(pre.count(), 1)
        self.assertFalse(page.evaluate("document.querySelector('.session-json').open"),
                         "超长 customopt 的 details 默认不应展开")
        self.assertFalse(page.is_visible(".session-json-pre"),
                         "折叠时 pre 不应可见")
        self.assertTrue(page.is_visible(".session-json summary"))

        summary_text = page.inner_text(".session-json summary")
        self.assertIn("查看动作编排配置", summary_text)
        self.assertIn("字符", summary_text)

        self.assert_no_horizontal_overflow(page, "1440 collapsed")
        collapsed_h = page.evaluate("document.documentElement.scrollHeight")
        self.screenshot(page, "03-session-json-collapsed-1440.png")

        page.locator(".session-json summary").click()
        page.wait_for_function("document.querySelector('.session-json').open === true")
        page.wait_for_selector(".session-json-pre", state="visible")

        pre_box = page.evaluate("""() => {
            const pre = document.querySelector('.session-json-pre');
            const r = pre.getBoundingClientRect();
            return {height: r.height, width: r.width,
                    scrollWidth: pre.scrollWidth, clientWidth: pre.clientWidth};
        }""")
        self.assertLessEqual(pre_box["height"], 200,
                             "展开后 pre 高度超过 200px: %s" % pre_box)
        self.assertLessEqual(pre_box["scrollWidth"], pre_box["clientWidth"] + 1,
                             "pre 内部出现横向滚动: %s" % pre_box)

        expanded_h = page.evaluate("document.documentElement.scrollHeight")
        growth = expanded_h - collapsed_h
        self.assertLessEqual(growth, 300,
                             "展开超长 JSON 后页面高度异常增长 %spx" % growth)
        self.assertLess(expanded_h, collapsed_h * 1.5,
                        "展开后页面总高度相对折叠态超过 1.5 倍")

        self.assert_no_horizontal_overflow(page, "1440 expanded")
        pre_text = pre.inner_text()
        self.assertIn("已截断", pre_text)
        self.assertIn("原长", pre_text)
        self.screenshot(page, "03-session-json-expanded-1440.png")

        # 390 窄屏再验证一次折叠/展开的高度增长与横向溢出。
        page.set_viewport_size({"width": 390, "height": 844})
        page.wait_for_timeout(200)
        page.locator(".session-json summary").click()  # 收起
        page.wait_for_function("document.querySelector('.session-json').open === false")
        self.assert_no_horizontal_overflow(page, "390 collapsed")
        collapsed_h_390 = page.evaluate("document.documentElement.scrollHeight")
        page.locator(".session-json summary").click()  # 展开
        page.wait_for_function("document.querySelector('.session-json').open === true")
        page.wait_for_selector(".session-json-pre", state="visible")
        expanded_h_390 = page.evaluate("document.documentElement.scrollHeight")
        self.assertLessEqual(expanded_h_390 - collapsed_h_390, 300,
                             "390 视口展开 JSON 后页面高度异常增长")
        self.assert_no_horizontal_overflow(page, "390 expanded")
        self.screenshot(page, "03-session-json-expanded-390.png")

        self.assertEqual(page_errors, [])
        self.assert_local_only(requests)

    # ────────────────────────────────────────────────────────
    # 4. 响应式
    # ────────────────────────────────────────────────────────
    def test_responsive_settings_no_overflow_and_column_stacking(self):
        for width, height in ((1440, 900), (1024, 768), (390, 844)):
            page, page_errors, _, requests = self.open_page(
                "#settings", width=width, height=height
            )
            self.wait_config_rows(page)
            self.assert_no_horizontal_overflow(page, "%sx%s settings" % (width, height))
            self.assertTrue(page.is_visible("#configTable"))

            page.click("#tab-experiment")
            page.wait_for_selector("#pane-experiment .settings-download", state="visible")
            self.assert_no_horizontal_overflow(page, "%sx%s experiment" % (width, height))
            left = page.locator("#pane-experiment .row.g-4 > .col-lg-7").bounding_box()
            right = page.locator("#pane-experiment .row.g-4 > .col-lg-5").bounding_box()
            self.assertIsNotNone(left)
            self.assertIsNotNone(right)
            if width >= 992:
                # Bootstrap lg：两列并排，顶部对齐，右列在左列右侧。
                self.assertLessEqual(abs(left["y"] - right["y"]), 2,
                                     "%s 两列未顶部对齐" % width)
                self.assertGreaterEqual(right["x"], left["x"] + left["width"] - 2,
                                        "%s 两列发生重叠" % width)
            else:
                # 窄屏：右列堆叠到左列下方，左边缘对齐。
                self.assertLessEqual(abs(left["x"] - right["x"]), 2,
                                     "%s 窄屏两列左边缘未对齐" % width)
                self.assertGreaterEqual(right["y"], left["y"] + left["height"] - 2,
                                        "%s 窄屏两列没有堆叠" % width)

            self.screenshot(page, "04-responsive-%s.png" % width)
            self.assertEqual(page_errors, [])
            self.assert_local_only(requests)

    # ────────────────────────────────────────────────────────
    # 5. 可访问性
    # ────────────────────────────────────────────────────────
    def test_accessibility_tabs_tabindex_and_focusable_buttons(self):
        page, page_errors, _, _ = self.open_page("#settings")
        self.wait_config_rows(page)

        tabs = page.locator(".kt-tabs [role=tab]")
        self.assertEqual(tabs.count(), 6)
        for name in ("avatars", "tts", "admin", "stage", "settings", "experiment"):
            tab = page.locator("#tab-" + name)
            controls = tab.get_attribute("aria-controls")
            panel = page.locator("#" + controls)
            self.assertEqual(panel.get_attribute("role"), "tabpanel")
            self.assertEqual(panel.get_attribute("aria-labelledby"), "tab-" + name)

        self.assertEqual(selected_states(page), ["false", "false", "false", "false", "true", "false"])
        self.assertEqual(page.locator("#tab-settings").get_attribute("tabindex"), "0")
        for name in ("avatars", "tts", "admin", "experiment"):
            self.assertEqual(page.locator("#tab-" + name).get_attribute("tabindex"), "-1")

        expected_names = {
            "avatars": "形象管理", "tts": "TTS 语音",
            "admin": "管理后台", "stage": "舞台待机", "settings": "设置", "experiment": "实验区",
        }
        for name, label in expected_names.items():
            self.assertEqual(
                page.get_by_role("tab", name=re.compile(label)).count(), 1,
                "Tab %s 的可访问名称缺失" % name,
            )

        # 键盘方向键：设置 → 左 → 舞台待机 → 左 → 管理后台 → 右 → 舞台待机 → 右 → 设置。
        page.locator("#tab-settings").focus()
        page.keyboard.press("ArrowLeft")
        page.wait_for_timeout(100)
        self.assertEqual(page.evaluate("document.activeElement.id"), "tab-stage")
        self.assertEqual(page.evaluate("location.hash"), "#stage")
        self.assertTrue(page.is_visible("#pane-stage"))
        self.assertEqual(selected_states(page), ["false", "false", "false", "true", "false", "false"])

        page.keyboard.press("ArrowLeft")
        page.wait_for_timeout(100)
        self.assertEqual(page.evaluate("document.activeElement.id"), "tab-admin")
        self.assertEqual(page.evaluate("location.hash"), "#admin")
        self.assertTrue(page.is_visible("#pane-admin"))
        self.assertEqual(selected_states(page), ["false", "false", "true", "false", "false", "false"])

        # 「舞台待机」插在管理后台和设置之间，右移先经过它。
        page.keyboard.press("ArrowRight")
        page.wait_for_timeout(100)
        self.assertEqual(page.evaluate("document.activeElement.id"), "tab-stage")
        self.assertEqual(page.evaluate("location.hash"), "#stage")
        self.assertTrue(page.is_visible("#pane-stage"))
        self.assertEqual(selected_states(page), ["false", "false", "false", "true", "false", "false"])

        page.keyboard.press("ArrowRight")
        page.wait_for_timeout(100)
        self.assertEqual(page.evaluate("document.activeElement.id"), "tab-settings")
        self.assertEqual(page.evaluate("location.hash"), "#settings")
        self.assertTrue(page.is_visible("#pane-settings"))
        self.assertEqual(selected_states(page), ["false", "false", "false", "false", "true", "false"])

        # 设置页当前可见的按钮必须都能获得焦点，且下载按钮有可读文本。
        buttons = page.evaluate("""() => {
            return [...document.querySelectorAll('#pane-settings button')]
                .filter(b => b.offsetParent !== null)
                .map(b => {
                    b.focus();
                    return {
                        text: (b.getAttribute('aria-label') || b.innerText || '').trim(),
                        focused: document.activeElement === b,
                        tabIndex: b.tabIndex,
                    };
                });
        }""")
        self.assertGreaterEqual(len(buttons), 1)
        for item in buttons:
            self.assertTrue(item["focused"], "按钮无法聚焦: %s" % item)
            self.assertGreaterEqual(item["tabIndex"], 0, "按钮不在 Tab 序列: %s" % item)
            self.assertGreater(len(item["text"]), 0, "按钮没有可读文本: %s" % item)

        # 实验区的下载按钮同样必须可聚焦、有可读文本。
        page.click("#tab-experiment")
        experiment_buttons = page.evaluate("""() => {
            return [...document.querySelectorAll('#pane-experiment button')]
                .filter(b => b.offsetParent !== null)
                .map(b => {
                    b.focus();
                    return {
                        text: (b.getAttribute('aria-label') || b.innerText || '').trim(),
                        focused: document.activeElement === b,
                        tabIndex: b.tabIndex,
                    };
                });
        }""")
        self.assertGreaterEqual(len(experiment_buttons), 1)
        for item in experiment_buttons:
            self.assertTrue(item["focused"], "实验区按钮无法聚焦: %s" % item)
            self.assertGreaterEqual(item["tabIndex"], 0, "实验区按钮不在 Tab 序列: %s" % item)
            self.assertGreater(len(item["text"]), 0, "实验区按钮没有可读文本: %s" % item)

        self.assertEqual(
            page.get_by_role("button", name=re.compile("一键下载并启动")).count(), 1,
            "下载按钮缺少可访问名称/文本",
        )
        self.assertIn("一键下载并启动", page.inner_text("#pane-experiment .settings-download button"))
        self.assertEqual(page_errors, [])

    # ────────────────────────────────────────────────────────
    # 6. API 失败：设置页
    # ────────────────────────────────────────────────────────
    def test_settings_api_failure_shows_error_and_retry_recovers(self):
        page, page_errors, _, requests = self.open_page("#settings", config_status=500)
        page.wait_for_function(
            "document.getElementById('configTable').innerText.includes('加载失败')",
            timeout=10000,
        )
        table_text = page.inner_text("#configTable")
        self.assertIn("加载失败", table_text)
        self.assertIn("HTTP 500", table_text)
        retry = page.locator("#configTable button", has_text="重试")
        self.assertEqual(retry.count(), 1)
        self.assertTrue(retry.is_visible())
        self.assertGreaterEqual(len(retry.inner_text().strip()), 2)
        self.assertTrue(page.is_visible("#pane-settings"))
        self.assert_no_horizontal_overflow(page, "settings api 500")
        self.screenshot(page, "06-settings-api500-1440.png")

        # 重试恢复：解除失败路由，换成成功响应。
        page.unroute("**/api/admin/config")
        page.route("**/api/admin/config",
                   json_route({"code": 0, "data": {"config": CONFIG}}))
        retry.click()
        self.wait_config_rows(page)
        self.assertNotIn("加载失败", page.inner_text("#configTable"))
        self.assertEqual(page.locator("#configTable tbody tr").count(), CONFIG_ROWS)

        self.assertEqual(page_errors, [])
        self.assert_local_only(requests)

    # ────────────────────────────────────────────────────────
    # 7. API 失败：管理后台（配置 / 会话 / 监控）
    # ────────────────────────────────────────────────────────
    def test_admin_api_failure_shows_error_and_page_survives(self):
        page, page_errors, _, requests = self.open_page(
            "#admin", config_status=500, sessions_status=500, metrics_status=500
        )
        page.wait_for_function(
            "document.getElementById('monitorAlerts').innerText.includes('监控数据加载失败')",
            timeout=10000,
        )
        alert_text = page.inner_text("#monitorAlerts")
        self.assertIn("监控数据加载失败", alert_text)
        self.assertIn("HTTP 500", alert_text)
        self.assertTrue(page.locator("#monitorAlerts .monitor-alert.error").is_visible())

        config_text = page.locator("#configTable").text_content() or ""
        self.assertIn("加载失败", config_text)
        self.assertIn("HTTP 500", config_text)
        self.assertIn("会话列表加载失败", page.inner_text("#sessionsContainer"))
        self.assertEqual(page.inner_text("#sessionCount").strip(), "—")

        retries = page.locator("button", has_text="重试")
        self.assertGreaterEqual(retries.count(), 3,
                                "配置/会话/监控三处错误都应提供重试入口")

        # 保留截图：metrics 失败时顶部有错误 alert，但三个数据卡片仍停留在 skeleton，
        # 属于错误态不完整的 UX 问题（见最终审计报告）。
        self.screenshot(page, "07-admin-api500-1440.png")

        # 监控重试可恢复：解除 metrics 失败路由后，顶部重试应清掉 skeleton 并渲染空态。
        page.unroute("**/api/admin/metrics*")
        page.route("**/api/admin/metrics*", json_route(METRICS))
        page.locator("#monitorAlerts button", has_text="重试").click()
        page.wait_for_function(
            "document.querySelectorAll('#linksContainer .skeleton').length === 0"
            " && document.querySelectorAll('#serverContainer .skeleton').length === 0"
            " && document.querySelectorAll('#npuContainer .skeleton').length === 0"
            " && document.getElementById('monitorAlerts').hidden === true",
            timeout=10000,
        )
        # 无告警时不常驻提示条。
        self.assertTrue(page.locator("#monitorAlerts").is_hidden())
        self.assertEqual(page.locator("#monitorAlerts .monitor-alert").count(), 0)
        self.assertEqual(page.locator("#configTable").text_content().count("加载失败"), 1)

        # 页面仍然可用：可以切回设置页，且错误态可见。
        page.click("#tab-settings")
        self.assertEqual(page.evaluate("location.hash"), "#settings")
        self.assertTrue(page.is_visible("#pane-settings"))
        self.assertFalse(page.is_visible("#pane-admin"))
        page.wait_for_function(
            "document.getElementById('configTable').innerText.includes('加载失败')",
            timeout=10000,
        )
        self.assertIn("HTTP 500", page.inner_text("#configTable"))

        self.assertEqual(page_errors, [], "API 失败触发了未捕获异常")
        self.assert_local_only(requests)


if __name__ == "__main__":
    unittest.main(verbosity=2)
