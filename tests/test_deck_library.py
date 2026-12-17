"""Deck library contract: metadata, auth, duplicate uploads, delete (#301)."""
import hashlib
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from aiohttp import FormData, web
from aiohttp.test_utils import TestClient, TestServer

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from server import deck_routes


class DeckLibraryTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from server.deck_routes import setup_deck_routes
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name) / "decks"
        app = web.Application()
        setup_deck_routes(app, lambda req: True, self.root)
        # Production mounts the root static directory after show routes; the
        # explicit GET must keep winning over this prefix resource.
        app.router.add_static("/", path=str(REPO_ROOT / "web"))
        self.client = TestClient(TestServer(app))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    def deck(self, deck_id, meta, mtime=None):
        path = self.root / deck_id
        path.mkdir(parents=True)
        (path / "meta.json").write_text(
            meta if isinstance(meta, str) else json.dumps(meta), encoding="utf-8")
        if mtime is not None:
            os.utime(path / "meta.json", (mtime, mtime))
        (path / "1.jpg").write_bytes(b"jpeg")
        return path
    async def test_json_body_is_415_with_structured_detail_and_no_stack(self):
        long_json = '{"head":"' + "A" * 4000 + 'TAIL"}'
        with self.assertLogs("utils.logger", level="WARNING") as logs:
            for body, prefix in [("{}", "{}"), ("{not json", "{not json"), (long_json, None)]:
                resp = await self.client.post(
                    "/api/show/decks", data=body, headers={"Content-Type": "application/json"})
                self.assertEqual(resp.status, 415)
                payload = await resp.json()
                self.assertEqual(payload["code"], "unsupported_media_type")
                self.assertEqual(payload["error"], "unsupported_media_type")
                self.assertNotEqual(payload["code"], "internal")
                self.assertEqual(payload["field"], "file")
                self.assertTrue(payload["detail"])
                self.assertEqual(payload["message"], payload["detail"])
                record = logs.records[-1]
                self.assertEqual(record.levelname, "WARNING")
                self.assertIsNone(record.exc_info)
                self.assertNotIn("Traceback", record.getMessage())
                if prefix is None:
                    self.assertIn("length=%d" % len(long_json), record.getMessage())
                    self.assertNotIn("TAIL", record.getMessage())
                    self.assertLessEqual(record.getMessage().count("A"), 80)
                else:
                    self.assertIn("prefix=%r" % prefix, record.getMessage())
        self.assertEqual(len(logs.records), 3)

    async def test_malformed_multipart_is_400_with_structured_detail(self):
        with self.assertLogs("utils.logger", level="WARNING") as logs:
            resp = await self.client.post(
                "/api/show/decks", data="not-a-multipart",
                headers={"Content-Type": "multipart/form-data"})
        self.assertEqual(resp.status, 400)
        payload = await resp.json()
        self.assertEqual(payload["error"], "invalid_multipart")
        self.assertEqual(payload["field"], "file")
        self.assertTrue(payload["detail"])
        record = logs.records[-1]
        self.assertEqual(record.levelname, "WARNING")
        self.assertIsNone(record.exc_info)
        self.assertIn("reason=malformed_multipart", record.getMessage())
        self.assertFalse(self.root.exists() and any(self.root.iterdir()))

    async def test_oversized_file_is_rejected_before_conversion(self):
        with patch.object(deck_routes, "MAX_INPUT", 8):
            data = FormData()
            data.add_field("file", b"x" * 16, filename="大稿.pdf")
            resp = await self.client.post("/api/show/decks", data=data)
        self.assertEqual(resp.status, 422)
        self.assertEqual((await resp.json())["message"], "单个文件不得超过 32 MB。")
        self.assertFalse(self.root.exists() and any(self.root.iterdir()))


    async def test_empty_library_is_200_not_405(self):
        resp = await self.client.get("/api/show/decks")
        self.assertEqual(resp.status, 200)
        self.assertEqual(await resp.json(), {"decks": []})
        self.assertEqual(resp.headers.get("Cache-Control"), "no-store")
        self.assertIsNone(resp.headers.get("Allow"))
        # 集合级 DELETE 仍 405：删除按 id。
        self.assertEqual((await self.client.delete("/api/show/decks")).status, 405)

    async def test_list_is_sorted_and_skips_broken_entries(self):
        self.deck("a" * 32, {"id": "a" * 32, "title": "旧稿", "pages": 2,
                             "created_at": "2026-12-10T08:00:00Z"})
        self.deck("b" * 32, {"id": "b" * 32, "title": "新稿", "pages": 3,
                             "created_at": "2026-12-11T08:00:00Z",
                             "cueId": "cue-1", "cueTitle": "开场", "speaker": "甲",
                             "rundownId": "run-1"})
        # Old meta from before this change: created_at comes from the file mtime.
        self.deck("c" * 32, {"id": "c" * 32, "title": "无时间", "pages": 1},
                 mtime=1764547200.0)  # 2025-12-01T00:00:00Z
        self.deck("d" * 32, "{not json")
        self.deck("e" * 32, {"id": "e" * 32, "title": "坏页数", "pages": "9"})
        self.deck("f" * 32, {"id": "f" * 32, "title": "零页", "pages": 0})
        self.deck("not-a-deck", {"id": "x", "title": "坏目录", "pages": 1})
        resp = await self.client.get("/api/show/decks")
        self.assertEqual(resp.status, 200)
        body = await resp.json()
        ids = [deck["id"] for deck in body["decks"]]
        self.assertEqual(ids, ["b" * 32, "a" * 32, "c" * 32])
        newest = body["decks"][0]
        self.assertEqual(newest, {"id": "b" * 32, "title": "新稿", "pages": 3,
                                  "created_at": "2026-12-11T08:00:00Z",
                                  "cueId": "cue-1", "cueTitle": "开场",
                                  "speaker": "甲", "rundownId": "run-1", "bytes": 4})
        legacy = body["decks"][2]
        self.assertEqual(legacy["created_at"], "2025-12-01T00:00:00Z")
        self.assertNotIn(str(self.root), await resp.text())

    async def test_library_is_capped_at_200(self):
        for i in range(205):
            deck_id = ("%032x" % i)
            self.deck(deck_id, {"id": deck_id, "title": "稿%d" % i, "pages": 1,
                                "created_at": "2026-12-11T08:%02d:%02dZ" % divmod(i, 60)})
        resp = await self.client.get("/api/show/decks")
        body = await resp.json()
        self.assertEqual(len(body["decks"]), 200)
        self.assertEqual(body["decks"][0]["title"], "稿204")
        self.assertEqual(body["decks"][-1]["title"], "稿5")

    async def test_image_route_still_serves(self):
        path = self.deck("a" * 32, {"id": "a" * 32, "title": "稿", "pages": 1})
        resp = await self.client.get("/api/show/decks/" + "a" * 32 + "/1.jpg")
        self.assertEqual(resp.status, 200)
        self.assertEqual((await resp.read()), b"jpeg")
        self.assertEqual((await self.client.get("/api/show/decks/" + "a" * 32 + "/2.jpg")).status, 404)

    async def test_upload_adds_created_at_and_appears_in_list(self):
        async def converted(job, _ext):
            pages = [job / "slide-1.jpg", job / "slide-2.jpg"]
            for i, page in enumerate(pages, 1):
                page.write_bytes(bytes([i]))
            return pages
        with patch.object(deck_routes, "convert", converted):
            data = FormData()
            data.add_field("file", b"%PDF-fixture", filename="季度回顾.pdf")
            resp = await self.client.post("/api/show/decks", data=data)
        self.assertEqual(resp.status, 201)
        entry = await resp.json()
        self.assertRegex(entry["created_at"], r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:]{8}Z$")
        meta = json.loads((self.root / entry["id"] / "meta.json").read_text(encoding="utf-8"))
        self.assertEqual(meta["created_at"], entry["created_at"])
        self.assertEqual(entry["sha256"], hashlib.sha256(b"%PDF-fixture").hexdigest())
        self.assertEqual(entry["bytes"], 2)
        listed = await (await self.client.get("/api/show/decks")).json()
        self.assertEqual(listed["decks"], [entry])

    async def test_word_upload_is_still_rejected(self):
        data = FormData()
        data.add_field("file", b"docx-bytes", filename="讲稿.docx")
        resp = await self.client.post("/api/show/decks", data=data)
        self.assertEqual(resp.status, 422)
        self.assertEqual((await resp.json())["message"], "请选择 PPT、PPTX 或 PDF。")
        self.assertFalse((self.root).exists() and any(self.root.iterdir()))

    async def test_converter_status_134_retries_once_with_new_profile(self):
        calls = []

        async def fake_run(job, argv, timeout):
            if argv[0].endswith("soffice"):
                calls.append(argv[1])
                if len(calls) == 1:
                    raise deck_routes._ConverterExit("转换器未能读取文件", 134)
                (job / "input.pdf").write_bytes(b"%PDF-1.4")
                return b""
            if argv[0] == "pdfinfo":
                return b"Pages:           1\n"
            (job / "slide-1.jpg").write_bytes(b"jpeg")
            return b""

        job = Path(self._tmp.name) / "retry-job"
        job.mkdir()
        (job / "input.pptx").write_bytes(b"pptx")
        with patch.object(deck_routes, "_run", fake_run):
            images = await deck_routes.convert(job, ".pptx")
        self.assertEqual([p.name for p in images], ["slide-1.jpg"])
        self.assertEqual(calls, ["-env:UserInstallation=file:///tmp/lo",
                                 "-env:UserInstallation=file:///tmp/lo-retry"])

    async def test_same_title_and_pages_are_distinguishable(self):
        common = {"title": "季度回顾", "pages": 2}
        older = self.deck("a" * 32, {**common, "id": "a" * 32,
                                     "created_at": "2026-12-10T15:01:38Z"})
        (older / "1.jpg").write_bytes(b"x" * 100)
        newer = self.deck("b" * 32, {**common, "id": "b" * 32,
                                     "created_at": "2026-12-10T19:58:30Z",
                                     "sha256": "1" * 64})
        (newer / "1.jpg").write_bytes(b"y" * 200)
        body = await (await self.client.get("/api/show/decks")).json()
        newest, legacy = body["decks"]
        self.assertEqual(newest["id"], "b" * 32)
        self.assertEqual((newest["title"], newest["pages"]), (legacy["title"], legacy["pages"]))
        self.assertNotEqual((newest["created_at"], newest["bytes"]),
                            (legacy["created_at"], legacy["bytes"]))
        self.assertEqual((newest["bytes"], legacy["bytes"]), (200, 100))
        self.assertEqual(newest["sha256"], "1" * 64)
        self.assertNotIn("sha256", legacy)

    async def test_delete_removes_files_and_index_entry(self):
        self.deck("a" * 32, {"id": "a" * 32, "title": "季度回顾", "pages": 1,
                             "created_at": "2026-12-10T15:01:38Z"})
        resp = await self.client.delete("/api/show/decks/" + "a" * 32)
        self.assertEqual(resp.status, 200)
        body = await resp.json()
        self.assertEqual(body["code"], 0)
        self.assertEqual(body["deleted"]["id"], "a" * 32)
        self.assertEqual(body["deleted"]["bytes"], 4)
        self.assertFalse((self.root / ("a" * 32)).exists())
        self.assertEqual(await (await self.client.get("/api/show/decks")).json(),
                         {"decks": []})
        resp = await self.client.delete("/api/show/decks/" + "a" * 32)
        self.assertEqual(resp.status, 404)
        self.assertEqual((await resp.json())["code"], "not_found")

    async def test_delete_unknown_or_malformed_id_is_404(self):
        for deck_id in ("b" * 32, "A" * 32, "a" * 31, "..%2F..%2Fetc"):
            resp = await self.client.delete("/api/show/decks/" + deck_id)
            self.assertEqual(resp.status, 404, deck_id)
            self.assertEqual((await resp.json())["code"], "not_found")

    async def test_delete_refuses_deck_in_use_and_keeps_it(self):
        self.deck("a" * 32, {"id": "a" * 32, "title": "在用稿", "pages": 1,
                             "created_at": "2026-12-10T15:01:38Z"})
        self.deck("b" * 32, {"id": "b" * 32, "title": "旧稿", "pages": 1,
                             "created_at": "2026-12-10T15:01:39Z"})
        seen = []

        def in_use(deck_id):
            seen.append(deck_id)
            return ["已上屏"] if deck_id == "a" * 32 else []

        app = web.Application()
        deck_routes.setup_deck_routes(app, lambda req: True, self.root, deck_in_use=in_use)
        client = TestClient(TestServer(app))
        await client.start_server()
        self.addAsyncCleanup(client.close)
        resp = await client.delete("/api/show/decks/" + "a" * 32)
        self.assertEqual(resp.status, 409)
        body = await resp.json()
        self.assertEqual(body["code"], "in_use")
        self.assertEqual(body["reasons"], ["已上屏"])
        self.assertIn("已上屏", body["message"])
        self.assertTrue((self.root / ("a" * 32) / "meta.json").is_file())
        self.assertEqual((await client.delete("/api/show/decks/" + "b" * 32)).status, 200)
        self.assertEqual(seen, ["a" * 32, "b" * 32])

    async def test_delete_refuses_when_reference_check_fails(self):
        self.deck("a" * 32, {"id": "a" * 32, "title": "稿", "pages": 1})

        def in_use(_deck_id):
            raise sqlite3.OperationalError("database is locked")

        app = web.Application()
        deck_routes.setup_deck_routes(app, lambda req: True, self.root, deck_in_use=in_use)
        client = TestClient(TestServer(app))
        await client.start_server()
        self.addAsyncCleanup(client.close)
        resp = await client.delete("/api/show/decks/" + "a" * 32)
        self.assertEqual(resp.status, 503)
        self.assertEqual((await resp.json())["code"], "unavailable")
        self.assertTrue((self.root / ("a" * 32) / "meta.json").is_file())

    async def test_same_source_bytes_second_upload_is_409(self):
        async def converted(job, _ext):
            page = job / "slide-1.jpg"
            page.write_bytes(b"jpeg")
            return [page]

        with patch.object(deck_routes, "convert", converted):
            for expected in (201, 409):
                data = FormData()
                data.add_field("file", b"%PDF-fixture", filename="季度回顾.pdf")
                resp = await self.client.post("/api/show/decks", data=data)
                self.assertEqual(resp.status, expected)
        self.assertEqual(len(list(self.root.glob("*/meta.json"))), 1)
        first = await resp.json()
        self.assertEqual(first["code"], "duplicate")
        self.assertEqual(first["deck"]["id"], next(self.root.glob("*/meta.json")).parent.name)
        self.assertEqual((await (await self.client.get("/api/show/decks")).json())["decks"],
                         [first["deck"]])


class DeckLibraryAuthTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from server.deck_routes import setup_deck_routes
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        root = Path(self._tmp.name)
        app = web.Application()
        setup_deck_routes(app, lambda req: req.headers.get("X-Control-Token") == "s3cret", root)
        self.client = TestClient(TestServer(app))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    async def test_get_requires_control_token(self):
        resp = await self.client.get("/api/show/decks")
        self.assertEqual(resp.status, 401)
        resp = await self.client.get("/api/show/decks", headers={"X-Control-Token": "s3cret"})
        self.assertEqual(resp.status, 200)
        self.assertEqual(await resp.json(), {"decks": []})

    async def test_delete_requires_control_token(self):
        self.assertEqual((await self.client.delete("/api/show/decks/" + "a" * 32)).status, 401)


class DeckReferenceTest(unittest.TestCase):
    """Delete guard inputs wired into setup_show_routes (#301)."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db = Path(self._tmp.name) / "meetings.db"

    def save_plan(self, key, deck_id):
        from host.minutes import director, store
        store.init_db(self.db)
        store.touch_meeting(key, db_path=self.db)
        with director.transaction(self.db, key) as con:
            con.execute("UPDATE meeting_director SET plan_json=? WHERE meeting_key=?",
                        (json.dumps({"cues": [{"id": "c1", "minutes": 3,
                                               "deck": {"id": deck_id, "pages": 2}}]}), key))

    def test_plan_cue_binds_the_deck(self):
        from server.rundown_advance import deck_in_plan
        self.save_plan("run-1", "a" * 32)
        self.assertTrue(deck_in_plan(self.db, "run-1", "a" * 32))
        self.assertFalse(deck_in_plan(self.db, "run-1", "b" * 32))
        self.assertFalse(deck_in_plan(self.db, "missing-run", "a" * 32))

    def test_live_graphic_and_plan_both_report_reasons(self):
        from types import SimpleNamespace
        from server import meeting_session
        from server.show_routes import _deck_in_use
        self.save_plan("run-1", "a" * 32)
        state = SimpleNamespace(snapshot=lambda: {"graphic": {
            "program": {"kind": "deck", "id": "a" * 32}, "preview": None}})
        with patch.object(meeting_session, "live_context",
                          return_value=(None, self.db, "run-1")):
            self.assertEqual(_deck_in_use(state)("a" * 32), ["已上屏", "本场节目单"])
        other = SimpleNamespace(snapshot=lambda: {"graphic": {"program": {"scene": "avatar_live"}}})
        with patch.object(meeting_session, "live_context", return_value=None):
            self.assertEqual(_deck_in_use(other)("a" * 32), [])


if __name__ == "__main__":
    unittest.main()
