"""Saving a live agenda must never move a running cue onto a namesake."""
import unittest
from unittest.mock import patch

from host.brain import MeetingHost


class LiveAgendaIdentityTest(unittest.TestCase):
    def setUp(self):
        rows = [
            {"id": "a", "title": "嘉宾分享", "script": "甲的台词", "minutes": 5},
            {"id": "b", "title": "嘉宾分享", "script": "乙的台词", "minutes": 5},
            {"id": "c", "title": "收尾", "script": "收尾台词", "minutes": 5},
        ]
        with patch("host.brain.MinutesEngine", None), patch("host.brain.get_provider", None):
            self.host = MeetingHost("fixture", agenda=rows)
        self.addCleanup(self.host.release_speech_worker)
        self.host.state = "discussing"
        self.host.current = 1
        self.host.agenda[0]["status"] = "done"
        self.host.agenda[1]["status"] = "active"
        self.host.item_started_at = 123

    def test_legacy_editor_duration_change_keeps_both_namesakes(self):
        self.host.update_agenda([{"title": "嘉宾分享"}, {"title": "嘉宾分享", "minutes": 9},
                                 {"title": "收尾"}])
        self.assertEqual(self.host.current, 1)
        self.assertEqual(self.host.item_started_at, 123)
        self.assertEqual([(x["id"], x["script"], x["status"]) for x in self.host.agenda],
                         [("a","甲的台词","done"), ("b","乙的台词","active"), ("c","收尾台词","pending")])

    def test_edit_and_reorder_active_cue_follows_id_not_title_or_slot(self):
        self.host.update_agenda([{"id": "b", "title": "第二位嘉宾"}, {"id": "c", "title": "收尾"},
                                 {"id": "a", "title": "嘉宾分享"}])
        self.assertEqual(self.host.current, 0)
        self.assertEqual(self.host.item_started_at, 123)
        self.assertEqual(self.host.agenda[0]["script"], "乙的台词")
        self.assertEqual(self.host.agenda[2]["status"], "done")

    def test_new_same_named_cue_does_not_inherit_deleted_cue_script(self):
        self.host.update_agenda([{"id": "a", "title": "嘉宾分享"},
                                 {"id": "new", "title": "嘉宾分享"}, {"id": "c", "title": "收尾"}])
        self.assertEqual(self.host.current, 1)
        self.assertNotIn("script", self.host.agenda[1])
        self.assertNotEqual(self.host.item_started_at, 123)

    def test_mixed_edit_reserves_explicit_id_before_matching_legacy_row(self):
        self.host.update_agenda([{"title": "嘉宾分享"}, {"id": "a", "title": "嘉宾分享"},
                                 {"id": "c", "title": "收尾"}])
        self.assertEqual([item["id"] for item in self.host.agenda], ["b","a","c"])
        self.assertEqual(self.host.current, 0)
        self.assertEqual(self.host.agenda[0]["script"], "乙的台词")
