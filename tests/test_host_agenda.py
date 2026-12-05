"""Unit tests for live agenda adjustments."""
import time
import unittest

from host.brain import MeetingHost, _agenda_from


class AgendaUpdateTest(unittest.TestCase):
    def setUp(self):
        self.host = MeetingHost("test-session")
        self.host.state = "discussing"
        self.host.agenda = _agenda_from(None)
        self.host.current = 1
        self.host.agenda[0]["status"] = "done"
        self.host.agenda[1]["status"] = "active"
        self.host.item_started_at = time.time()

    def test_keeps_current_item_and_done_state(self):
        self.host.update_agenda([
            {"title": "开场与议程说明", "minutes": 2},
            {"title": "临时插入", "minutes": 3},
            {"title": "项目进展同步", "minutes": 5},
        ])
        self.assertEqual(self.host.agenda[self.host.current]["title"], "项目进展同步")
        self.assertEqual(self.host.agenda[0]["status"], "done")
        self.assertIn("agenda", [x.get("kind") for x in self.host.host_log])

    def test_blank_update_is_rejected_and_keeps_original_agenda(self):
        before = [dict(x) for x in self.host.agenda]
        with self.assertRaises(ValueError):
            self.host.update_agenda([{"title": "   ", "minutes": 3}])
        self.assertEqual([x["title"] for x in self.host.agenda],
                         [x["title"] for x in before])

    def test_removed_current_falls_to_next_position(self):
        self.host.update_agenda([
            {"title": "开场与议程说明", "minutes": 2},
            {"title": "风险确认", "minutes": 5},
        ])
        self.assertLess(self.host.current, len(self.host.agenda))
        self.assertEqual(self.host.agenda[self.host.current]["status"], "active")

    def test_agenda_keeps_goal_and_done_when(self):
        items = _agenda_from([{
            "title": "风险确认",
            "minutes": 5,
            "goal": "确认联调风险",
            "done_when": ["风险有负责人", "给出时间点"],
            "owner": "张伟",
            "timebox_min": 7,
        }])
        self.assertEqual(items[0]["goal"], "确认联调风险")
        self.assertEqual(items[0]["done_when"], ["风险有负责人", "给出时间点"])
        self.assertEqual(items[0]["owner"], "张伟")
        self.assertEqual(items[0]["timebox_min"], 7)

    def test_agenda_update_preserves_goal_when_editor_omits_it(self):
        self.host.agenda[1]["goal"] = "确认联调风险"
        self.host.agenda[1]["done_when"] = ["给出时间点"]
        self.host.update_agenda([
            {"title": "开场与议程说明", "minutes": 2},
            {"title": "项目进展同步", "minutes": 6},
        ])
        current = self.host.agenda[self.host.current]
        self.assertEqual(current["goal"], "确认联调风险")
        self.assertEqual(current["done_when"], ["给出时间点"])


if __name__ == "__main__":
    unittest.main()
