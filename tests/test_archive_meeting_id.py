"""#427 归档 meeting_id 解析：语法净化 + 拒绝共享键 default（纯逻辑，免服务）。

归档接口拿到的 `meeting_id` 必须指向具体一场会；`default` 是早期客户端
的缺省值，被成千上万场会共用（线上实测 8278 场），不能静默挑一场。
"""
import unittest

from server.archive_ids import (
    MEETING_ID_MAX, SHARED_MEETING_ID, ArchiveIdError, SharedMeetingIdError,
    archive_meeting_id, normalize_meeting_id,
)


class NormalizeMeetingIdTest(unittest.TestCase):
    def test_strips_whitespace_and_keeps_real_ids(self):
        self.assertEqual(normalize_meeting_id(" a1b2c3 "), "a1b2c3")
        self.assertEqual(normalize_meeting_id("a1b2c3d4e5f6a7b8"), "a1b2c3d4e5f6a7b8")

    def test_syntax_errors_carry_invalid_code(self):
        for raw in (None, 42, "", "   ", "a/b", "a\\b", "..", "x" * (MEETING_ID_MAX + 1),
                    "a\x00b", "a\u200bb"):
            with self.assertRaises(ArchiveIdError) as ctx:
                normalize_meeting_id(raw)
            self.assertEqual(ctx.exception.code, "invalid", raw)


class ArchiveMeetingIdTest(unittest.TestCase):
    def test_shared_key_is_rejected_with_stable_code_and_field(self):
        for raw in (SHARED_MEETING_ID, " default ", "\tdefault\n"):
            with self.assertRaises(SharedMeetingIdError) as ctx:
                archive_meeting_id(raw)
            self.assertEqual(ctx.exception.code, "meeting_id_default")
            self.assertIn("meeting_id", str(ctx.exception))

    def test_other_ids_pass(self):
        # 只有剥空白后完全等于共享键才拒绝；大小写与相似名都不是共享键。
        for raw, expected in (
            ("a1b2c3d4e5f6a7b8c9d0e1f2a3b4c5d6", "a1b2c3d4e5f6a7b8c9d0e1f2a3b4c5d6"),
            (" Default ", "Default"),
            ("default2", "default2"),
        ):
            self.assertEqual(archive_meeting_id(raw), expected)

    def test_syntax_errors_stay_invalid(self):
        for raw in (None, "", "  ", "a/b", "x" * (MEETING_ID_MAX + 1)):
            with self.assertRaises(ArchiveIdError) as ctx:
                archive_meeting_id(raw)
            self.assertNotIsInstance(ctx.exception, SharedMeetingIdError, raw)
            self.assertEqual(ctx.exception.code, "invalid", raw)


if __name__ == "__main__":
    unittest.main()
