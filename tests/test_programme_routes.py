"""节目设置（/api/programme）与持久化回归。

覆盖：
- 默认无文件时返回空音色 + 服务端默认音色；
- POST 写入 meeting_host/show/programme.json（原子写），GET 能回读；
- 配置了 KUNYU_CONTROL_TOKEN 时 POST 必须带 X-Control-Token；
- JSON 损坏时读回默认值，不影响 /offer 建会话。
"""
import json
import os
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path
from types import SimpleNamespace

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from server import programme_state
from server.programme_routes import setup_programme_routes


class ProgrammeRoutesTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = Path(self._tmp.name) / "show" / "programme.json"
        self.env = mock.patch.dict(
            os.environ, {"KUNYU_PROGRAMME_PATH": str(self.path)}, clear=False)
        self.env.start()
        self.app = web.Application()
        self.app["opt"] = SimpleNamespace(REF_FILE="zh_meet_m01")
        setup_programme_routes(self.app)
        self.server = TestServer(self.app)
        self.client = TestClient(self.server)
        await self.client.start_server()

    async def asyncTearDown(self):
        await self.client.close()
        self.env.stop()
        self._tmp.cleanup()

    async def test_default_programme_when_file_missing(self):
        async with self.client.get("/api/programme") as resp:
            self.assertEqual(resp.status, 200)
            payload = await resp.json()
        self.assertEqual(payload["code"], 0)
        self.assertEqual(payload["data"]["voice"], "")
        self.assertEqual(payload["data"]["default_voice"], "zh_meet_m01")
        self.assertFalse(self.path.exists())

    async def test_post_persists_voice_and_get_reads_it_back(self):
        async with self.client.post("/api/programme",
                                    json={"voice": "zh_meet_m01", "actor": "director"}) as resp:
            self.assertEqual(resp.status, 200)
            payload = await resp.json()
        self.assertEqual(payload["data"]["voice"], "zh_meet_m01")
        self.assertEqual(payload["data"]["updated_by"], "director")

        raw = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(raw["voice"], "zh_meet_m01")
        self.assertEqual(raw["version"], 1)

        async with self.client.get("/api/programme") as resp:
            payload = await resp.json()
        self.assertEqual(payload["data"]["voice"], "zh_meet_m01")

    async def test_empty_voice_clears_override(self):
        async with self.client.post("/api/programme", json={"voice": "clone_1"}) as resp:
            self.assertEqual(resp.status, 200)
        async with self.client.post("/api/programme", json={"voice": ""}) as resp:
            self.assertEqual(resp.status, 200)
            payload = await resp.json()
        self.assertEqual(payload["data"]["voice"], "")

    async def test_control_token_required_when_configured(self):
        with mock.patch.dict(os.environ, {"KUNYU_CONTROL_TOKEN": "secret"}, clear=False):
            async with self.client.post("/api/programme", json={"voice": "clone_1"}) as resp:
                self.assertEqual(resp.status, 401)
            async with self.client.post(
                    "/api/programme", json={"voice": "clone_1"},
                    headers={"X-Control-Token": "secret"}) as resp:
                self.assertEqual(resp.status, 200)
                payload = await resp.json()
            self.assertEqual(payload["data"]["voice"], "clone_1")

    async def test_unknown_voice_is_rejected_when_library_is_available(self):
        with mock.patch("server.programme_routes._known_voices",
                        new=mock.AsyncMock(return_value=["zh_meet_m01"])):
            async with self.client.post("/api/programme",
                                        json={"voice": "clone_1"}) as resp:
                self.assertEqual(resp.status, 400)
                payload = await resp.json()
            self.assertEqual(payload["code"], "unknown_voice")
            async with self.client.post("/api/programme",
                                        json={"voice": "zh_meet_m01"}) as resp:
                self.assertEqual(resp.status, 200)
                payload = await resp.json()
            self.assertEqual(payload["data"]["voice"], "zh_meet_m01")

    async def test_voice_check_fails_open_when_tts_unreachable(self):
        with mock.patch("server.programme_routes._known_voices",
                        new=mock.AsyncMock(return_value=None)):
            async with self.client.post("/api/programme",
                                        json={"voice": "clone_1"}) as resp:
                self.assertEqual(resp.status, 200)
                payload = await resp.json()
            self.assertEqual(payload["data"]["voice"], "clone_1")

    async def test_corrupt_file_falls_back_to_defaults(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text("{not json", encoding="utf-8")
        self.assertEqual(programme_state.load()["voice"], "")
        self.assertEqual(programme_state.programme_voice(), "")

    async def test_voice_name_length_is_bounded(self):
        async with self.client.post("/api/programme",
                                    json={"voice": "x" * 300}) as resp:
            self.assertEqual(resp.status, 400)
            payload = await resp.json()
        self.assertEqual(payload["code"], "invalid")


if __name__ == "__main__":
    unittest.main()
