"""固定话术缓存覆盖接口（/api/host/cache-coverage）的离线回归。

只读 meta.json，按 voice 统计；坏 meta 跳过；未知形象返回空表；
形象名必须匹配白名单字符，避免路径穿越。
"""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from server import host_routes


class CacheCoverageTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.env = mock.patch.dict(
            os.environ, {"HOST_FIXED_CACHE_DIR": str(self.root)}, clear=False)
        self.env.start()
        app = web.Application()
        app.router.add_get("/api/host/cache-coverage", host_routes.cache_coverage)
        self.client = TestClient(TestServer(app))
        await self.client.start_server()

    async def asyncTearDown(self):
        await self.client.close()
        self.env.stop()
        self._tmp.cleanup()

    def _clip(self, avatar: str, key: str, voice: str) -> None:
        directory = self.root / "clips" / avatar / key
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "meta.json").write_text(
            json.dumps({"voice": voice}), encoding="utf-8")

    async def _get(self, query: str):
        async with self.client.get("/api/host/cache-coverage" + query) as resp:
            return resp.status, await resp.json()

    async def test_counts_by_voice_and_skips_broken_meta(self):
        self._clip("tpl_x", "a", "zh_meet_m01")
        self._clip("tpl_x", "b", "zh_meet_m01")
        self._clip("tpl_x", "c", "zh_spark_yanglan")
        broken = self.root / "clips" / "tpl_x" / "bad"
        broken.mkdir(parents=True, exist_ok=True)
        (broken / "meta.json").write_text("{oops", encoding="utf-8")
        status, payload = await self._get("?avatar=tpl_x")
        self.assertEqual(status, 200)
        self.assertEqual(payload["data"]["total"], 3)
        self.assertEqual(payload["data"]["voices"]["zh_meet_m01"], 2)
        self.assertEqual(payload["data"]["voices"]["zh_spark_yanglan"], 1)
        self.assertEqual(payload["data"]["avatar"], "tpl_x")

    async def test_unknown_avatar_is_empty(self):
        status, payload = await self._get("?avatar=tpl_missing")
        self.assertEqual(status, 200)
        self.assertEqual(payload["data"]["total"], 0)
        self.assertEqual(payload["data"]["voices"], {})

    async def test_missing_avatar_is_rejected(self):
        status, payload = await self._get("")
        self.assertEqual(status, 400)
        self.assertEqual(payload["code"], "invalid")

    async def test_path_traversal_avatar_is_rejected(self):
        for bad in ("..", "../etc", "a/b", "x" * 80):
            status, payload = await self._get("?avatar=" + bad)
            self.assertEqual(status, 400, bad)
            self.assertEqual(payload["code"], "invalid", bad)


if __name__ == "__main__":
    unittest.main()
