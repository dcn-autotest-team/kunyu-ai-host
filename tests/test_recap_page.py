"""#237 复盘页要能按会议挑纪要，并在 390 档不把表格压成两字一行。

静态断言页面契约（真浏览器交互另由 venv/full 门/人工验收覆盖）：
1. 页面有第二个选择器 `meetingSelect`，选项来自 `/api/host/minutes/list`（只读）；
2. 生成复盘的请求会带 `&meeting=<meeting_id>`，不选会议就不带（不串场）；
3. 390 档渲染出来的表格整表横向滚动、单元格不换行。
"""
import re
import unittest
from pathlib import Path

PAGE = Path(__file__).resolve().parents[1] / "event_host" / "web" / "recap.html"


class RecapPageTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.page = PAGE.read_text(encoding="utf-8")

    def test_meeting_selector_is_fed_by_minutes_library(self):
        self.assertIn('id="meetingSelect"', self.page)
        self.assertIn("/api/host/minutes/list", self.page)
        self.assertIn("await loadMeetings()", self.page)

    def test_recap_request_carries_selected_meeting(self):
        self.assertIn("if (state.meetingId) recapUrl += '&meeting='", self.page)
        self.assertIn("setQueryMeeting(state.meetingId)", self.page)
        self.assertIn("params.get('meeting')", self.page)

    def test_mobile_table_does_not_squash_columns(self):
        self.assertRegex(self.page, r"\.rc-paper th, \.rc-paper td \{ white-space: nowrap; \}")
        self.assertIn("overflow-x: auto", self.page)

    def test_only_read_endpoints_are_used(self):
        endpoints = set(re.findall(r"/api/[a-zA-Z0-9/_?&=.-]+", self.page))
        self.assertIn("/api/event/recap", endpoints)
        self.assertIn("/api/host/minutes/list", endpoints)
        # 不写库：不该出现纪要写接口
        self.assertFalse([p for p in endpoints if p.rstrip("/").endswith("minutes/delete")])


if __name__ == "__main__":
    unittest.main()
