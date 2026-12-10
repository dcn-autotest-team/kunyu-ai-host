"""待机轮播图接口：上传、排序、删除、恢复默认与只读读取。"""
import io
import os
import tempfile
import unittest
from pathlib import Path

from PIL import Image
from aiohttp import FormData, web
from aiohttp.test_utils import AioHTTPTestCase, TestClient, TestServer

import server.stage_cover_routes as covers


def _png(width=1280, height=720, color=(30, 60, 120)):
    buf = io.BytesIO()
    Image.new("RGB", (width, height), color).save(buf, "PNG")
    return buf.getvalue()


class StageCoverRoutes(AioHTTPTestCase):
    async def get_application(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        os.environ["KUNYU_STAGE_COVERS_DIR"] = str(Path(self._tmp.name) / "covers")
        self.addCleanup(os.environ.pop, "KUNYU_STAGE_COVERS_DIR", None)
        app = web.Application()
        covers.setup_stage_cover_routes(app)
        return app

    async def _upload(self):
        form = FormData()
        form.add_field("file", _png(), filename="a.png", content_type="image/png")
        resp = await self.client.post("/api/stage/covers/upload", data=form)
        self.assertEqual(resp.status, 200, await resp.text())
        return (await resp.json())["data"]["slide"]

    async def test_empty_manifest_means_builtin_covers(self):
        resp = await self.client.get("/api/stage/covers")
        self.assertEqual(resp.status, 200)
        self.assertEqual((await resp.json())["data"]["slides"], [])

    async def test_upload_normalizes_saves_and_serves_webp(self):
        slide = await self._upload()
        self.assertTrue(slide["id"].endswith(".webp"))
        resp = await self.client.post("/api/stage/covers", json={"slides": [slide["id"]]})
        self.assertEqual((await resp.json())["data"]["slides"], [slide])
        image = await self.client.get(slide["url"])
        self.assertEqual(image.status, 200)
        self.assertEqual(image.content_type, "image/webp")
        self.assertGreater(len(await image.read()), 100)

    async def test_order_is_kept_and_reset_falls_back(self):
        first, second = await self._upload(), await self._upload()
        await self.client.post("/api/stage/covers", json={"slides": [first["id"], second["id"]]})
        resp = await self.client.post("/api/stage/covers", json={"slides": [second["id"], first["id"]]})
        self.assertEqual([s["id"] for s in (await resp.json())["data"]["slides"]], [second["id"], first["id"]])
        resp = await self.client.post("/api/stage/covers/reset")
        self.assertEqual((await resp.json())["data"]["slides"], [])
        # 恢复默认不删文件，重新保存还能用
        resp = await self.client.post("/api/stage/covers", json={"slides": [first["id"]]})
        self.assertEqual(resp.status, 200)

    async def test_mixed_manifest_round_trip(self):
        slide = await self._upload()
        ids = ["builtin-3", slide["id"], "builtin-1"]
        saved = await self.client.post("/api/stage/covers", json={"slides": ids})
        self.assertEqual(saved.status, 200)
        data = (await (await self.client.get("/api/stage/covers")).json())["data"]
        self.assertEqual([item["id"] for item in data["slides"]], ids)
        self.assertEqual(data["slides"][0]["url"], "/assets/templates/stage-covers/cover-3.webp")
        rejected = await self.client.post("/api/stage/covers", json={"slides": ["builtin-4"]})
        self.assertEqual(rejected.status, 400)

    async def test_delete_removes_file_and_manifest_entry(self):
        slide = await self._upload()
        await self.client.post("/api/stage/covers", json={"slides": [slide["id"]]})
        resp = await self.client.delete("/api/stage/covers/" + slide["id"])
        self.assertEqual((await resp.json())["data"]["slides"], [])
        self.assertEqual((await self.client.get(slide["url"])).status, 404)

    async def test_rejects_traversal_and_bad_uploads(self):
        self.assertEqual((await self.client.get("/api/stage/covers/file/../../config.yaml")).status, 404)
        resp = await self.client.post("/api/stage/covers", json={"slides": ["../config.yaml"]})
        self.assertEqual(resp.status, 400)
        form = FormData()
        form.add_field("file", b"not-an-image", filename="x.png", content_type="image/png")
        resp = await self.client.post("/api/stage/covers/upload", data=form)
        self.assertEqual(resp.status, 400)
        form = FormData()
        form.add_field("file", _png(320, 180), filename="tiny.png", content_type="image/png")
        resp = await self.client.post("/api/stage/covers/upload", data=form)
        self.assertEqual(resp.status, 400)


if __name__ == "__main__":
    unittest.main()
