"""纪要目录项：只列真正有纪要的会议，并给出时长/议程供页面展示。"""
import unittest

from server.host_routes import _minutes_agenda, _minutes_item, _minutes_items


def row(**kwargs):
    base = {
        "meeting_key": "k1", "meeting_id": "default", "title": "", "status": "closed",
        "started_at": "2026-12-10T19:20:37", "ended_at": "2026-12-10T19:23:27",
        "updated_at": "2026-12-10T19:23:27", "md_name": "20261210-192037.md",
        "size": 1458, "agenda_json": '[]',
    }
    base.update(kwargs)
    return base


class MinutesItemTest(unittest.TestCase):
    def test_meeting_without_minutes_is_not_listed(self):
        self.assertIsNone(_minutes_item(row(md_name=None, size=None)))
        self.assertIsNone(_minutes_item(row(md_name="")))
        self.assertEqual(_minutes_items([row(md_name=None), row()])[0]["file"],
                         row()["md_name"])

    def test_item_carries_clock_duration_and_agenda(self):
        item = _minutes_item(row(agenda_json=(
            '[{"title": "项目进展", "minutes": 1, "status": "done"},'
            ' {"title": "联调风险", "minutes": 1, "status": "done"}]'
        )))
        self.assertEqual(item["file"], "20261210-192037.md")
        self.assertEqual(item["time"], "12-10 19:23")
        self.assertEqual(item["date"], "2026-12-10")
        self.assertEqual(item["clock"], "19:23")
        self.assertEqual(item["duration_s"], 170)
        self.assertEqual(item["agenda"], ["项目进展", "联调风险"])

    def test_broken_duration_is_zero_not_negative(self):
        item = _minutes_item(row(
            started_at="2026-12-10T19:20:37", ended_at="2026-12-10T11:03:53"))
        self.assertEqual(item["duration_s"], 0)

    def test_legacy_epoch_timestamps_still_sort(self):
        epoch = "1796901807.0"
        self.assertEqual(_minutes_item(row(ended_at=epoch))["date"], "2026-12-10")

    def test_duplicate_files_are_kept_once(self):
        items = _minutes_items([
            row(meeting_key="a", md_name="same.md", ended_at="2026-12-10T19:23:27"),
            row(meeting_key="b", md_name="same.md", ended_at="2026-12-10T19:23:27"),
            row(meeting_key="c", md_name="other.md", ended_at="2026-12-10T18:00:00"),
        ])
        self.assertEqual([i["file"] for i in items], ["same.md", "other.md"])

    def test_newest_first_and_latest_flag(self):
        items = _minutes_items([
            row(meeting_key="old", md_name="old.md", ended_at="2026-12-09T10:00:00"),
            row(meeting_key="new", md_name="new.md", ended_at="2026-12-10T19:23:27"),
        ])
        self.assertEqual(items[0]["file"], "new.md")
        self.assertTrue(items[0]["latest"])
        self.assertFalse(items[1]["latest"])

    def test_limit_applies_after_filtering_so_empty_rows_do_not_crowd_out(self):
        rows = [row(meeting_key=f"empty{i}", md_name=None) for i in range(30)]
        rows += [row(meeting_key="doc", md_name="doc.md")]
        items = _minutes_items(rows, limit=30)
        self.assertEqual([i["file"] for i in items], ["doc.md"])

    def test_agenda_tolerates_strings_and_garbage(self):
        self.assertEqual(_minutes_agenda('["签到", " 收款 "]'), ["签到", "收款"])
        self.assertEqual(_minutes_agenda("not json"), [])
        self.assertEqual(_minutes_agenda('{"title": "x"}'), [])


if __name__ == "__main__":
    unittest.main()
