"""#236 问答台刷新态：真浏览器证据（只断言可见文本与元素状态，不看 console）。

路径按 issue 复现：打开 /event_host/web/qa-console.html → 点「刷新」→ 刷新中按钮
disabled + `is-busy`（spinner）→ 成功/失败后复位，并写「上次刷新 HH:MM:SS」
或「刷新失败 HH:MM:SS」；刷新中再点一次不再发请求。

接口用 Playwright 路由在本进程模拟（带 0.6s 延迟，异步不阻塞），不接触 150 真数据。
静态契约断言在 tests/test_qa_console_refresh.py 里作为第二层。
"""
import asyncio
import json
import re
import threading
import unittest
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

try:
    from playwright.async_api import async_playwright
except ImportError:  # 免服务静态门/裸 venv 没有 playwright
    async_playwright = None

ROOT = Path(__file__).resolve().parents[1]
PAGE = "/event_host/web/qa-console.html"
STAMP_RE = re.compile(r"(上次刷新|刷新失败) \d{2}:\d{2}:\d{2}")


class _Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(ROOT), **kwargs)

    def log_message(self, *args):  # keep test output clean
        pass


def _serve():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    return httpd, f"http://127.0.0.1:{httpd.server_address[1]}"


@unittest.skipIf(async_playwright is None, "playwright 未安装（由 venv/full 门覆盖）")
class QaConsoleRefreshBrowserTest(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd, cls.base = _serve()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()

    async def asyncSetUp(self):
        self._pw = await async_playwright().start()
        self.browser = await self._pw.chromium.launch()
        self.context = await self.browser.new_context()
        await self.context.route("**/api/event/**", self._api)
        self.list_calls = 0
        self.fail_list = False
        self.delay = 0.6
        self.page = await self.context.new_page()
        await self.page.goto(self.base + PAGE + "?pack=pack-a")
        await self.page.wait_for_function(
            "() => document.getElementById('packSelect').value === 'pack-a'")
        await self.page.wait_for_timeout(900)   # 让首轮自动轮询落定

    async def asyncTearDown(self):
        await self.context.close()
        await self.browser.close()
        await self._pw.stop()

    async def _api(self, route):
        url = route.request.url
        if "/qa/list" in url:
            self.list_calls += 1
        await asyncio.sleep(self.delay)
        if "/qa/list" in url:
            body = {"questions": []}
            if self.fail_list:
                await route.fulfill(status=500, content_type="application/json",
                                    body=json.dumps({"error": "boom"}))
                return
        elif "/qa/status" in url:
            body = {"pending": 0, "approved": 0, "answered": 0, "rejected": 0, "total": 0}
        elif "/packs" in url:
            body = {"data": {"items": [{"id": "pack-a", "title": "测试包"}]}}
        elif "/api/event/state" in url:
            body = {"data": {"pack": {"id": "pack-a", "title": "测试包"}}}
        else:
            body = {"ok": True}
        await route.fulfill(status=200, content_type="application/json",
                            body=json.dumps(body))

    async def _wait_enabled(self, timeout=4.0):
        deadline = asyncio.get_event_loop().time() + timeout
        while asyncio.get_event_loop().time() < deadline:
            disabled = await self.page.evaluate(
                "() => document.getElementById('refreshBtn').disabled")
            if not disabled:
                return
            await asyncio.sleep(0.1)
        raise AssertionError("刷新按钮一直 disabled")

    async def test_refresh_shows_busy_then_stamp_after_success(self):
        await self.page.click("#refreshBtn")
        # 请求在飞（0.6s）：按钮必须 disabled 且有 spinner 类
        await asyncio.sleep(0.25)
        self.assertTrue(await self.page.evaluate(
            "() => document.getElementById('refreshBtn').disabled"), "刷新中没有 disabled")
        self.assertIn("is-busy", await self.page.evaluate(
            "() => document.getElementById('refreshBtn').className"))
        await self._wait_enabled()
        text = (await self.page.inner_text("#lastRefresh")).strip()
        self.assertRegex(text, STAMP_RE)
        self.assertIn("上次刷新", text)
        self.assertNotIn("正在刷新", await self.page.inner_text("body"))

    async def test_refresh_failure_also_clears_and_stamps(self):
        self.fail_list = True
        await self.page.click("#refreshBtn")
        await self._wait_enabled()
        text = (await self.page.inner_text("#lastRefresh")).strip()
        self.assertRegex(text, STAMP_RE)
        self.assertIn("刷新失败", text)
        self.assertNotIn("正在刷新", await self.page.inner_text("body"))

    async def test_double_click_while_busy_sends_one_request(self):
        baseline = self.list_calls
        await self.page.click("#refreshBtn")
        await asyncio.sleep(0.05)
        # Playwright 的 click 会等按钮可用（disabled 时会排队），这里用 dispatchEvent
        # 直接触发监听器，专门验 state.refreshing 守卫（disabled 属性另有浏览器兜底）。
        await self.page.evaluate(
            "() => document.getElementById('refreshBtn')"
            ".dispatchEvent(new MouseEvent('click', {bubbles: true}))")
        await self._wait_enabled()
        self.assertEqual(self.list_calls - baseline, 1,
                         "刷新中再点不应发第二个 /qa/list 请求")
        self.assertFalse(await self.page.evaluate(
            "() => document.getElementById('refreshBtn').disabled"))


if __name__ == "__main__":
    unittest.main()
