"""会议实例注册表：纯磁盘/内存，不连任何服务。"""
import json
import tempfile
import unittest
from pathlib import Path

from server.meeting_registry import MeetingRegistry


class MeetingRegistryTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.now = [1_000.0]
        self.registry = MeetingRegistry(root=self.root, clock=lambda: self.now[0])

    def test_create_defaults(self):
        record = self.registry.create()
        iid = record["instance_id"]
        self.assertEqual(len(iid), 32)
        self.assertEqual(record["program_session_id"], iid)
        self.assertEqual(record["state"], "live")
        self.assertEqual(record["started_at"], 1_000_000)
        self.assertIsNone(record["ended_at"])
        self.assertIsNone(record["event_id"])
        self.assertEqual(self.registry.get(iid), record)

    def test_create_explicit_ids_and_title(self):
        record = self.registry.create(
            event_id="EVT-1", instance_id="meeting_01",
            program_session_id="meeting_01", agenda={"title": " 联调验收 "})
        self.assertEqual(record["instance_id"], "meeting_01")
        self.assertEqual(record["program_session_id"], "meeting_01")
        self.assertEqual(record["event_id"], "EVT-1")
        self.assertEqual(record["title"], "联调验收")
        self.assertEqual(self.registry.create(instance_id="meeting_02", event_id="E2")["title"], "E2")

    def test_program_session_defaults_to_instance_id(self):
        record = self.registry.create(instance_id="customid123")
        self.assertEqual(record["program_session_id"], "customid123")

    def test_duplicate_id_rejected_in_any_state(self):
        self.registry.create(instance_id="dupid1234")
        with self.assertRaisesRegex(ValueError, "already exists"):
            self.registry.create(instance_id="dupid1234")
        self.registry.close("dupid1234")
        with self.assertRaisesRegex(ValueError, "already exists"):
            self.registry.create(instance_id="dupid1234")

    def test_invalid_ids_rejected(self):
        for bad in ("short", "bad id!", "", "x" * 65, "ok-id-but.bad"):
            with self.assertRaises(ValueError):
                self.registry.create(instance_id=bad)
        with self.assertRaises(ValueError):
            self.registry.create(instance_id="goodid123", program_session_id="bad id")

    def test_get_missing_and_invalid(self):
        self.assertIsNone(self.registry.get("nope1234"))
        self.assertIsNone(self.registry.get("bad id"))

    def test_active_and_list(self):
        self.assertIsNone(self.registry.active())
        first = self.registry.create(instance_id="first_001")
        self.now[0] += 1
        second = self.registry.create(instance_id="second_01")
        self.assertEqual(self.registry.active()["instance_id"], "second_01")
        self.assertEqual([r["instance_id"] for r in self.registry.list(2)],
                         ["second_01", "first_001"])
        self.assertEqual(self.registry.list(0), [])
        self.now[0] += 1
        self.registry.close("second_01", state="closing")
        self.assertEqual(self.registry.active()["instance_id"], "second_01")
        self.registry.close("second_01")
        self.assertEqual(self.registry.active()["instance_id"], "first_001")
        self.registry.close("first_001")
        self.assertIsNone(self.registry.active())

    def test_close_idempotent_and_fields(self):
        record = self.registry.create(instance_id="closeme01")
        self.now[0] = 2_000.0
        closed = self.registry.close("closeme01")
        self.assertEqual(closed["state"], "closed")
        self.assertEqual(closed["ended_at"], 2_000_000)
        self.now[0] = 3_000.0
        again = self.registry.close("closeme01")
        self.assertEqual(again, closed)  # 已 closed 幂等，ended_at 不被改写

    def test_close_errors(self):
        with self.assertRaisesRegex(ValueError, "不存在"):
            self.registry.close("missing01")
        self.registry.create(instance_id="bogusstat1")
        with self.assertRaises(ValueError):
            self.registry.close("bogusstat1", state="live")
        self.registry.create(instance_id="failed001")
        self.assertEqual(self.registry.close("failed001", state="failed")["state"], "failed")

    def test_atomic_write_and_cross_instance_read(self):
        record = self.registry.create(instance_id="atomic001", agenda={"title": "A"})
        leftovers = sorted(p.name for p in self.root.iterdir() if p.name != "atomic001.json")
        self.assertEqual(leftovers, [])
        raw = json.loads((self.root / "atomic001.json").read_text(encoding="utf-8"))
        self.assertEqual(raw, record)
        other = MeetingRegistry(root=self.root)
        self.assertEqual(other.get("atomic001"), record)
        self.assertEqual(len(other.list(50)), 1)

    def test_list_ignores_foreign_files(self):
        self.registry.create(instance_id="valid001")
        (self.root / "notes.txt").write_text("x", encoding="utf-8")
        (self.root / "broken.json").write_text("{not json", encoding="utf-8")
        (self.root / "short.json").write_text("{}", encoding="utf-8")
        self.assertEqual(len(self.registry.list(50)), 1)


if __name__ == "__main__":
    unittest.main()
