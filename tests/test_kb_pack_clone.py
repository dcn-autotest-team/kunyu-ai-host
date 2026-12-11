"""Event-pack KB is copied into the per-meeting instance namespace."""
import tempfile
import unittest
from pathlib import Path

from host.kb import pack_db


class KbPackCloneTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Path(self.tmp.name) / "meetings.db"

    def test_clone_copies_metadata_and_chunks(self):
        pack_db.upsert_pack(
            "event-001", db_path=self.db, provider="local", status="ready",
            docs=[{"doc_id": "manual", "title": "资料卡"}],
            raw={"manual": "manual.md"}, manual_md="# 资料卡", chunk_count=2,
            brief_ready=True, brief_md="brief", started_at=1.0, queue_at=2.0,
        )
        pack_db.save_chunks("event-001", [
            {"chunk_id": "manual-000", "doc_id": "manual", "title": "资料卡",
             "section": "资料卡", "page": 0, "text": "联调验收定在周三。"},
            {"chunk_id": "manual-001", "doc_id": "manual", "title": "资料卡",
             "section": "资料卡", "page": 1, "text": "张伟负责权限与审计。"},
        ], db_path=self.db)

        self.assertEqual(pack_db.clone_pack("event-001", "meet-instance", db_path=self.db), 2)
        cloned = pack_db.get_pack("meet-instance", db_path=self.db)
        self.assertEqual(cloned["status"], "ready")
        self.assertTrue(cloned["brief_ready"])
        self.assertEqual(cloned["docs"][0]["doc_id"], "manual")
        chunks = pack_db.load_chunks("meet-instance", db_path=self.db)
        self.assertEqual([c["chunk_id"] for c in chunks], ["manual-000", "manual-001"])
        self.assertIn("周三", chunks[0]["text"])

    def test_clone_missing_source_is_noop(self):
        self.assertEqual(pack_db.clone_pack("missing", "meet-instance", db_path=self.db), 0)
        self.assertEqual(pack_db.get_pack("meet-instance", db_path=self.db), {})

    def test_clone_same_id_is_noop(self):
        pack_db.upsert_pack("same", db_path=self.db, status="ready", chunk_count=1)
        pack_db.save_chunks("same", [{"chunk_id": "c1", "text": "x"}], db_path=self.db)
        self.assertEqual(pack_db.clone_pack("same", "same", db_path=self.db), 0)
        self.assertEqual(pack_db.get_pack("same", db_path=self.db)["chunk_count"], 1)


if __name__ == "__main__":
    unittest.main()
