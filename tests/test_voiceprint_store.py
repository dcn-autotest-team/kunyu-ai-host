"""Server-side voiceprint / speaker-label persistence tests."""
import json
import os
import tempfile
import unittest
from pathlib import Path

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from host.minutes.store import connect, touch_meeting
from server import voiceprint_store


def _embedding(value=0.01):
    return [value] * 192


class VoiceprintStoreTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "meetings.db"
        voiceprint_store.init_schema(self.db)
        touch_meeting("mk1", "mid1", db_path=self.db)
        conn = connect(self.db)
        try:
            conn.execute(
                "INSERT INTO minutes_turns "
                "(meeting_key, seq, turn_id, t, text, agenda_index, agenda_title) "
                "VALUES (?,?,?,?,?,?,?)",
                ("mk1", 1, "7", 1.0, "这是第一句", 0, ""),
            )
        finally:
            conn.close()

    def tearDown(self):
        self.tmp.cleanup()

    def test_voiceprint_crud(self):
        record = voiceprint_store.upsert_voiceprint({
            "id": "vp_test", "name": "张伟", "role": "产品",
            "embedding": _embedding(0.02),
        }, db_path=self.db)
        self.assertEqual(record["name"], "张伟")
        self.assertEqual(len(record["embedding"]), 192)
        self.assertEqual(voiceprint_store.get_voiceprint("vp_test", self.db)["role"], "产品")
        self.assertEqual(len(voiceprint_store.list_voiceprints(self.db)), 1)
        self.assertTrue(voiceprint_store.delete_voiceprint("vp_test", self.db))
        self.assertFalse(voiceprint_store.delete_voiceprint("vp_test", self.db))

    def test_embedding_validation(self):
        with self.assertRaises(ValueError):
            voiceprint_store.upsert_voiceprint({"name": "x", "embedding": [0.1] * 10}, db_path=self.db)
        with self.assertRaises(ValueError):
            voiceprint_store.upsert_voiceprint({"name": "", "embedding": _embedding()}, db_path=self.db)

    def test_speaker_label_mirrors_minutes_turn(self):
        out = voiceprint_store.upsert_speaker_label({
            "meeting_key": "mk1", "meeting_id": "mid1", "turn_id": "7",
            "speaker": {"id": "vp_test", "name": "张伟", "color": "#2563EB",
                        "matched": True, "score": 0.91},
        }, db_path=self.db)
        self.assertEqual(out["meeting_key"], "mk1")
        conn = connect(self.db)
        try:
            row = conn.execute(
                "SELECT speaker_name, speaker_color, speaker_score FROM minutes_turns "
                "WHERE meeting_key=? AND turn_id=?", ("mk1", "7")
            ).fetchone()
        finally:
            conn.close()
        self.assertEqual(row["speaker_name"], "张伟")
        self.assertEqual(row["speaker_color"], "#2563EB")
        self.assertAlmostEqual(row["speaker_score"], 0.91)
        labels = voiceprint_store.list_speaker_labels("mk1", db_path=self.db)
        self.assertEqual(labels[0]["speaker"]["name"], "张伟")

    def test_meeting_id_resolves_meeting_key(self):
        out = voiceprint_store.upsert_speaker_label({
            "meeting_id": "mid1", "turn_id": "7",
            "speaker": {"name": "李雷", "matched": True},
        }, db_path=self.db)
        self.assertEqual(out["meeting_key"], "mk1")


class VoiceprintRoutesTest(unittest.IsolatedAsyncioTestCase):
    async def test_http_crud_and_labels(self):
        tmp = tempfile.TemporaryDirectory()
        old = os.environ.get("MEETING_DB")
        os.environ["MEETING_DB"] = str(Path(tmp.name) / "meetings.db")
        try:
            from server.voiceprint_routes import setup_voiceprint_routes
            app = web.Application()
            setup_voiceprint_routes(app)
            touch_meeting("mk_http", "mid_http")
            conn = connect(os.environ["MEETING_DB"])
            try:
                conn.execute(
                    "INSERT INTO minutes_turns "
                    "(meeting_key, seq, turn_id, t, text, agenda_index, agenda_title) "
                    "VALUES (?,?,?,?,?,?,?)",
                    ("mk_http", 1, "3", 1.0, "hello", 0, ""),
                )
            finally:
                conn.close()
            async with TestClient(TestServer(app)) as client:
                resp = await client.get("/api/host/voiceprints")
                self.assertEqual(resp.status, 200)
                self.assertEqual((await resp.json())["data"], [])

                resp = await client.post("/api/host/voiceprints", json={
                    "id": "vp_http", "name": "王芳", "role": "测试",
                    "embedding": _embedding(0.03),
                })
                self.assertEqual(resp.status, 200)
                saved = (await resp.json())["data"]
                self.assertEqual(saved["name"], "王芳")

                resp = await client.post("/api/host/speaker-labels", json={
                    "meeting_key": "mk_http", "meeting_id": "mid_http", "turn_id": "3",
                    "speaker": {"id": "vp_http", "name": "王芳", "matched": True, "score": 0.8},
                })
                self.assertEqual(resp.status, 200)
                self.assertEqual((await resp.json())["data"]["saved"], 1)

                resp = await client.get("/api/host/speaker-labels")
                self.assertEqual(resp.status, 400)

                resp = await client.get("/api/host/speaker-labels?meeting_key=mk_http")
                labels = (await resp.json())["data"]
                self.assertEqual(labels[0]["speaker"]["name"], "王芳")

                resp = await client.delete("/api/host/voiceprints/vp_http")
                self.assertEqual(resp.status, 200)
                self.assertTrue((await resp.json())["data"]["deleted"])
        finally:
            if old is None:
                os.environ.pop("MEETING_DB", None)
            else:
                os.environ["MEETING_DB"] = old
            tmp.cleanup()


if __name__ == "__main__":
    unittest.main()
