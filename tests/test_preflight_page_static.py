"""#238 回归：会前预检页结论必须由 /api/show/preflight 决定。"""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class ShowPreflightGateTest(unittest.TestCase):
    def test_page_consumes_server_status(self):
        html = (ROOT / "event_host/web/preflight.html").read_text(encoding="utf-8")
        self.assertIn("API_SHOW_PREFLIGHT = '/api/show/preflight'", html)
        self.assertIn("serverStatus !== 'GO'", html)
        self.assertIn("服务端预检不可用，无法确认大会状态", html)
        self.assertIn("(state.showPreflight.checks || [])", html)


if __name__ == "__main__":
    unittest.main()
