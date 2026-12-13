"""形象/TTS 附属页面浏览器回归（avatar.html、minutes.html、旧地址跳转、voice.html）。

用本地静态服务器 + Playwright 路由模拟 GET，不接触 8010 上的真实任务与纪要。
"""
import json
import threading
import unittest
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

WEB_DIR = Path(__file__).resolve().parent.parent / "web"

TASKS = {
    "code": 0,
    "data": {"tasks": [
        {
            "task_id": "p1", "model_type": "musetalk", "avatar_id": "a",
            "status": "pending", "progress": 0, "start_time": 1796000000,
            "end_time": None, "error_msg": "",
        },
        {
            "task_id": "o'neil", "model_type": "wav2lip", "avatar_id": "b",
            "status": "pending", "progress": 12, "start_time": 1796000100,
            "end_time": None, "error_msg": "",
        },
        {
            "task_id": "c1", "model_type": "musetalk", "avatar_id": "c",
            "status": "completed", "progress": 100, "start_time": 1796000200,
            "end_time": None, "error_msg": "",
        },
        {
            "task_id": "f1", "model_type": "wav2lip", "avatar_id": "d",
            "status": "failed", "progress": 10, "start_time": None,
            "end_time": None, "error_msg": "<b>face not found</b>",
        },
    ]},
}

AVATARS = {
    "code": 0,
    "data": {"avatars": [{
        "avatar_id": "a36", "name": "默认形象", "description": "",
        "model_type": "musetalk", "status": "completed", "thumbnail": "",
    }]},
}

CONFIG = {"code": 0, "data": {"config": {"model": "musetalk", "avatar_id": "a36"}}}
SESSIONS = {"code": 0, "data": {"sessions": []}}
MINUTES_MD = "# 测试纪要 2026-12-04 10:00\n\n## 议程\n1. 开场（1分钟，done）\n"


class QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def handle_error(self, request, client_address):
        # 浏览器关闭时在途请求会中断连接，避免刷屏 traceback
        pass


def json_route(payload, status=200):
    def handler(route):
        route.fulfill(
            status=status,
            content_type="application/json",
            body=json.dumps(payload, ensure_ascii=False),
        )
    return handler


def text_error_route(status=500, body="boom"):
    def handler(route):
        route.fulfill(status=status, content_type="text/plain", body=body)
    return handler


class AvatarAndMinutesPageTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            import playwright.sync_api  # noqa: F401
        except Exception as exc:  # pragma: no cover
            raise unittest.SkipTest("playwright not installed") from exc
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

    def open_page(self, path, routes):
        context = self.browser.new_context(viewport={"width": 1280, "height": 900})
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        for pattern, handler in routes:
            page.route(pattern, handler)
        page.goto(self.base_url + path, wait_until="load", timeout=20000)
        return context, page, errors

    def base_routes(self):
        return [
            ("**/api/avatar/tasks", json_route(TASKS)),
            ("**/api/avatar", json_route(AVATARS)),
            ("**/api/admin/config", json_route(CONFIG)),
            ("**/api/admin/sessions", json_route(SESSIONS)),
            ("**/api/host/minutes", lambda route: route.fulfill(
                status=200, content_type="text/markdown", body=MINUTES_MD)),
        ]

    def test_avatar_task_list_renders_states_and_safe_cancel_ids(self):
        context, page, page_errors = self.open_page("/avatar.html", self.base_routes())
        page.wait_for_selector("#taskList .task-item", timeout=10000)
        text = page.inner_text("#taskList")
        self.assertIn("PENDING", text)
        self.assertIn("COMPLETED", text)
        self.assertIn("FAILED", text)
        self.assertIn("时间未知", text)
        self.assertEqual(
            page.locator("#taskList .alert-danger").inner_text(),
            "<b>face not found</b>",
        )
        # failed 任务不再显示会动的进度条，避免看起来还在生成
        failed_card = page.locator("#taskList .task-item").nth(3)
        self.assertEqual(failed_card.locator(".progress").count(), 0)
        self.assertEqual(page.locator("#taskList .progress").count(), 2)

        cancel_buttons = page.locator("#taskList button", has_text="取消任务")
        self.assertEqual(cancel_buttons.count(), 2)
        onclick_values = [cancel_buttons.nth(i).get_attribute("onclick") for i in range(2)]
        self.assertTrue(any("o%27neil" in value for value in onclick_values), onclick_values)

        deletes = []
        page.on("request", lambda r: deletes.append(r.url) if r.method == "DELETE" else None)
        cancel_buttons.nth(1).click()
        page.locator("dialog.ma-confirm[open] [data-a=no]").click()
        page.wait_for_timeout(300)
        self.assertEqual(deletes, [])
        self.assertEqual(page_errors, [])
        context.close()

    def test_avatar_task_api_failure_shows_error_and_retry(self):
        context, page, page_errors = self.open_page(
            "/avatar.html", [("**/api/avatar/tasks", text_error_route(500))]
        )
        page.wait_for_function(
            "document.getElementById('taskList').innerText.includes('任务列表加载失败')",
            timeout=5000,
        )
        self.assertIn("HTTP 500", page.inner_text("#taskList"))
        self.assertEqual(page.locator("#taskList button").count(), 1)

        page.unroute("**/api/avatar/tasks")
        page.route("**/api/avatar/tasks", json_route(TASKS))
        page.locator("#taskList button", has_text="重新加载").click()
        page.wait_for_selector("#taskList .task-item", timeout=5000)
        self.assertIn("COMPLETED", page.inner_text("#taskList"))
        self.assertEqual(page_errors, [])
        context.close()

    def test_minutes_page_404_is_readable_and_tabs_do_not_throw(self):
        context, page, page_errors = self.open_page(
            "/minutes.html",
            [("**/api/host/minutes/list", json_route({"code": 0, "data": {"items": []}})),
             ("**/api/host/minutes", json_route({"code": "invalid"}, 404))],
        )
        page.wait_for_function(
            "document.getElementById('paper').innerText.includes('还没有可显示的纪要')",
            timeout=5000,
        )
        # 缺少正文时，切换视图和导出均锁定，不能展示或打印其他会议的内容。
        self.assertEqual(page.locator(".tab").count(), 3)
        self.assertEqual(page.locator(".tab:disabled").count(), 3)
        self.assertTrue(page.locator("#downloadPdf").is_disabled())
        self.assertIn("还没有可显示的纪要", page.inner_text("#paper"))

        # 正文恢复后，实际点击三种视图并检查各自的内容。
        minutes = MINUTES_MD + "## 对话记录\n- 10:00:01 现场发言\n\n## 主持人动作\n- 10:00:02 [advance] 引导发言\n"
        page.unroute("**/api/host/minutes")
        page.route("**/api/host/minutes", lambda route: route.fulfill(
            status=200, content_type="text/markdown", body=minutes))
        page.reload()
        page.locator("#downloadPdf:enabled").wait_for(state="attached", timeout=5000)
        for label, expected in (("文字记录", "现场发言"), ("主持过程", "引导发言"), ("会议纪要", "开场")):
            tab = page.get_by_role("tab", name=label, exact=True)
            tab.click()
            self.assertEqual(tab.get_attribute("aria-selected"), "true")
            self.assertIn(expected, page.inner_text("#paper"))
        self.assertEqual(page_errors, [])
        context.close()

    def test_legacy_urls_redirect_to_manage_tab(self):
        for path, hash_value in (
            ("/avatars.html", "#avatars"),
            ("/admin.html", "#admin"),
            ("/tts/index.html", "#tts"),
        ):
            with self.subTest(path=path):
                context, page, page_errors = self.open_page(path, self.base_routes())
                page.wait_for_function(
                    "hash => location.pathname.endsWith('/manage.html') && location.hash === hash",
                    arg=hash_value,
                    timeout=5000,
                )
                self.assertIn("管理工作台", page.title())
                self.assertEqual(page_errors, [])
                context.close()

    def test_voice_page_special_voice_names_select_correctly(self):
        voices = {
            "voices": ["v&'q"],
            "uploaded_voices": [{"name": "c'1", "ref_text": "参考文本"}],
        }
        context, page, page_errors = self.open_page(
            "/tts/voice.html", [("**/v1/audio/voices", json_route(voices))]
        )
        page.locator("button", has_text="连接测试").click()
        page.wait_for_function(
            "document.getElementById('serverStatusText').textContent === '已连接'",
            timeout=5000,
        )
        self.assertEqual(page.locator(".voice-table tbody tr").count(), 2)

        special_row = page.locator(".voice-table tbody tr", has_text="v&'q")
        special_row.locator("button[title='选用此语音']").click()
        self.assertEqual(page.input_value("#synthVoice"), "v&'q")

        uploaded_row = page.locator(".voice-table tbody tr", has_text="c'1")
        uploaded_row.locator("button[title='选用此语音']").click()
        self.assertEqual(page.input_value("#synthVoice"), "c'1")
        self.assertEqual(page_errors, [])
        context.close()

    def test_voice_page_auto_connects_on_first_paint(self):
        """T-16：同源首屏自动连接并展示音色，无需点击「连接测试」。"""
        voices = {
            "voices": ["zh_meet_m01", "zh_fleurs_f02"],
            "uploaded_voices": [{"name": "yanwh", "ref_text": "参考文本"}],
        }
        context, page, page_errors = self.open_page(
            "/tts/voice.html", [("**/v1/audio/voices", json_route(voices))]
        )
        page.wait_for_function(
            "document.getElementById('serverStatusText').textContent === '已连接'",
            timeout=6000,
        )
        self.assertEqual(page.locator(".voice-table tbody tr").count(), 3)
        self.assertEqual(page.inner_text("#voiceCount").strip(), "3 个语音")
        # 不点击「刷新」也能看到列表；原按钮行为仍可用
        page.locator("button", has_text="刷新").click()
        page.wait_for_function(
            "document.getElementById('voiceCount').textContent.trim() === '3 个语音'",
            timeout=6000,
        )
        self.assertEqual(page.locator(".voice-table tbody tr").count(), 3)
        self.assertEqual(page_errors, [])
        context.close()

    def test_voice_page_auto_connect_failure_stays_silent(self):
        """T-16：自动连接失败时静默保持「未连接」，不弹 toast。"""
        context, page, page_errors = self.open_page(
            "/tts/voice.html", [("**/v1/audio/voices", text_error_route(503))]
        )
        page.wait_for_timeout(1500)
        self.assertEqual(page.inner_text("#serverStatusText").strip(), "未连接")
        self.assertEqual(page.locator(".voice-table tbody tr").count(), 0)
        self.assertEqual(page.locator(".custom-toast").count(), 0)
        self.assertEqual(page_errors, [])
        context.close()

    def test_voice_page_placeholder_and_check_failure(self):
        context, page, page_errors = self.open_page("/tts/voice.html", [])
        self.assertEqual(
            page.get_attribute("#cloneRefText", "placeholder"),
            "音频样本的准确转录文本，点击音频旁的「识别」按钮自动生成",
        )
        page.route("**/v1/audio/voices", text_error_route(500))
        page.locator("button", has_text="连接测试").click()
        page.wait_for_function(
            "document.getElementById('serverStatusText').textContent === '未连接'",
            timeout=5000,
        )
        self.assertEqual(page_errors, [])
        context.close()


if __name__ == "__main__":
    unittest.main()
