"""ShowState 会议阶段字段（phase/starts_at/share_url）白名单回归。

观众端 index.html 直接读 ShowState.meeting：开始态与结束卡都依赖这三个字段。
本用例只做纯内存 ShowState，不联网、不写生产 state.json。
"""
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from server.show_state import ShowState


class MeetingPhaseWhitelistTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.state = ShowState(state_path="", audit_path="")

    def tearDown(self):
        self._tmp.cleanup()

    def test_defaults_expose_phase_fields(self):
        meeting = self.state.snapshot()["meeting"]
        for key in ("phase", "starts_at", "share_url", "title"):
            self.assertIn(key, meeting)
            self.assertIsNone(meeting[key])

    def test_update_meeting_persists_phase_and_share_url(self):
        self.state.update_meeting({
            "running": False,
            "state": "starting",
            "phase": "starting",
            "starts_at": 1796967600000,
            "title": "2026 年度启动会",
            "instance_id": "meet_start_0001",
        })
        meeting = self.state.snapshot()["meeting"]
        self.assertEqual(meeting["state"], "starting")
        self.assertEqual(meeting["phase"], "starting")
        self.assertEqual(meeting["starts_at"], 1796967600000)
        self.assertEqual(meeting["title"], "2026 年度启动会")

    def test_update_meeting_clears_phase_with_none(self):
        self.state.update_meeting({
            "running": True, "state": "discussing", "phase": "starting",
            "starts_at": 1, "share_url": "https://x/after-meeting.html?t=v1.a.b",
        })
        self.state.update_meeting({
            "running": True, "state": "discussing", "phase": None,
            "starts_at": None, "share_url": None,
        })
        meeting = self.state.snapshot()["meeting"]
        self.assertIsNone(meeting["phase"])
        self.assertIsNone(meeting["starts_at"])
        self.assertIsNone(meeting["share_url"])

    def test_closed_overlay_data_survives_reset_after_meeting(self):
        self.state.update_meeting({
            "running": False,
            "state": "closed",
            "phase": None,
            "title": "客户交付会",
            "started_at": 1796967000000,
            "ended_at": 1796967600000,
            "share_url": "https://example.test/after-meeting.html?t=v1.token.sig",
        })
        self.state.reset_after_meeting()
        meeting = self.state.snapshot()["meeting"]
        # reset_after_meeting 收的是节目/图形层，不能把结束卡要用的会议信息清掉。
        self.assertEqual(meeting["state"], "closed")
        self.assertEqual(meeting["title"], "客户交付会")
        self.assertEqual(meeting["share_url"], "https://example.test/after-meeting.html?t=v1.token.sig")

    def test_starts_at_bad_value_degrades_to_none(self):
        self.state.update_meeting({"starts_at": "not-a-number"})
        self.assertIsNone(self.state.snapshot()["meeting"]["starts_at"])

    def test_share_url_rejects_unsafe_protocols(self):
        bad_urls = (
            "javascript:alert(1)",
            "JavaScript:alert(document.cookie)",
            "data:text/html,<script>alert(1)</script>",
            "vbscript:msgbox(1)",
            "//evil.example/after-meeting.html",
            "/\\evil.example/after-meeting.html",
            "http:after-meeting.html",
            "https:/after-meeting.html",
            " javascript:alert(1)",
        )
        for url in bad_urls:
            with self.subTest(url=url):
                self.state.update_meeting({"share_url": url})
                self.assertIsNone(self.state.snapshot()["meeting"]["share_url"])

    def test_share_url_accepts_http_https_and_root_relative(self):
        good_urls = (
            "https://meeting.example/after-meeting.html?t=v1.a.b",
            "http://127.0.0.1:8010/after-meeting.html?t=abc",
            "HTTPS://meeting.example/after-meeting.html?t=upper",
            "/after-meeting.html?t=abc",
            "/kunyu/after-meeting.html?t=abc",
        )
        for url in good_urls:
            with self.subTest(url=url):
                self.state.update_meeting({"share_url": url})
                self.assertEqual(self.state.snapshot()["meeting"]["share_url"], url)

    def test_stage_status_cannot_inject_unsafe_share_url(self):
        self.state.update_stage_status({
            "meeting": {"state": "closed", "share_url": "javascript:alert(1)"},
        })
        self.assertIsNone(self.state.snapshot()["meeting"]["share_url"])
        self.state.update_stage_status({
            "meeting": {"state": "closed", "share_url": "/after-meeting.html?t=v1.rel"},
        })
        self.assertEqual(self.state.snapshot()["meeting"]["share_url"],
                         "/after-meeting.html?t=v1.rel")


if __name__ == "__main__":
    unittest.main()
