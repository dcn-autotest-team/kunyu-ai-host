"""Meeting title precedence for the minutes list and support hand-offs."""
import unittest

from host.brain import MeetingHost


def _host(**attrs):
    obj = MeetingHost.__new__(MeetingHost)
    obj.title_override = attrs.get("title_override", "")
    obj.event = attrs.get("event", {})
    obj.agenda = attrs.get("agenda", [])
    return obj


class MeetingTitleTest(unittest.TestCase):
    def test_user_title_wins(self):
        host = _host(title_override="客户启动会", event={"title": "活动包"},
                     agenda=[{"title": "议程 A"}])
        self.assertEqual(host.meeting_title(), "客户启动会")

    def test_event_title_is_fallback(self):
        host = _host(event={"title": "联调验收会"}, agenda=[{"title": "议程 A"}])
        self.assertEqual(host.meeting_title(), "联调验收会")

    def test_agenda_summary_is_last_resort(self):
        host = _host(agenda=[{"title": "进展"}, {"title": "风险"}, {"title": "排期"}])
        self.assertEqual(host.meeting_title(), "进展、风险 等3项")

    def test_empty_agenda_has_stable_default(self):
        self.assertEqual(_host().meeting_title(), "AI 主持会议")


if __name__ == "__main__":
    unittest.main()
