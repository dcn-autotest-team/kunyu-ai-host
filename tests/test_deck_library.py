"""GET /api/show/decks library contract: persistent metadata, auth, bad-entry isolation."""
import json
import os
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

    async def test_empty_library_is_200_not_405(self):
        resp = await self.client.get("/api/show/decks")
        self.assertEqual(resp.status, 200)
        self.assertEqual(await resp.json(), {"decks": []})
        self.assertEqual(resp.headers.get("Cache-Control"), "no-store")
        self.assertIsNone(resp.headers.get("Allow"))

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
                                  "speaker": "甲", "rundownId": "run-1"})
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


if __name__ == "__main__":
    unittest.main()
