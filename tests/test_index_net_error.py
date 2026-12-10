"""index.html 网络层失败提示回归。

服务端没起或重启中时，浏览器 fetch 只会抛 TypeError: Failed to fetch。
页面必须把它换成能照着做的中文提示，并复位到「未连接」，不能把英文原文
直接显示在错误框里。
"""
import threading
import unittest
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

WEB_DIR = Path(__file__).resolve().parent.parent / "web"

INIT_SCRIPT = r"""
window.fetch = (url, opts) => {
  if (String(url).indexOf('/offer') >= 0) {
    return Promise.reject(new TypeError('Failed to fetch'));
  }
  return Promise.resolve(new Response('{}', {
    status: 200, headers: { 'Content-Type': 'application/json' }
  }));
};
"""


class IndexNetErrorTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            import playwright.sync_api  # noqa: F401
        except Exception as exc:  # pragma: no cover - 环境无 playwright 时跳过
            raise unittest.SkipTest("playwright not installed") from exc
        cls.server = ThreadingHTTPServer(
            ("127.0.0.1", 0),
            partial(SimpleHTTPRequestHandler, directory=str(WEB_DIR)),
        )
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base_url = "http://127.0.0.1:%d" % cls.server.server_address[1]

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def test_failed_to_fetch_shows_actionable_chinese_hint(self):
        from playwright.sync_api import sync_playwright

        page_errors = []
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page()
            page.add_init_script(INIT_SCRIPT)
            page.on("pageerror", lambda e: page_errors.append(str(e)))
            # Show Control 接管（探测 /api/show/state 返回 200）时舞台页收起「开始连接」，
            # 网络失败提示只属于本地/回滚入口，所以显式走 ?show_control=0。
            page.goto(self.base_url + "/index.html?show_control=0", wait_until="domcontentloaded")
            page.click("#btnStart")
            page.wait_for_function(
                "document.getElementById('offerError').style.display === 'block'",
                timeout=5000,
            )
            msg = page.inner_text("#offerError")
            status = page.inner_text("#statusBadge")
            browser.close()

        self.assertIn("8010", msg)
        self.assertIn("重新点「开始连接」", msg)
        self.assertNotIn("Failed to fetch", msg)
        self.assertIn("未连接", status)
        self.assertEqual(page_errors, [])


if __name__ == "__main__":
    unittest.main()
