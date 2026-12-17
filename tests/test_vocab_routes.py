"""HTTP contract tests for /api/vocab (issue #324).

Run from repo root:
    python -m unittest tests.test_vocab_routes -v
"""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from host import vocab
from host.kb.local_pack import _CACHE_LOCK, _QUERY_CACHE, invalidate_query_cache
from server.auth_middleware import control_auth_middleware
from server.vocab_routes import setup_vocab_routes


class VocabRoutesTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="vocab-routes-")
        self.patch = mock.patch.object(vocab, "VOCAB_DIR", Path(self.tmp.name))
        self.patch.start()
        vocab.set_active_meeting(None)
        invalidate_query_cache(None)
        app = web.Application(middlewares=[control_auth_middleware])
        setup_vocab_routes(app)
        self.client = TestClient(TestServer(app))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    async def asyncTearDown(self):
        with _CACHE_LOCK:
            _QUERY_CACHE.clear()
        vocab.set_active_meeting(None)
        self.patch.stop()
        self.tmp.cleanup()

    async def _put(self, body):
        return await self.client.put("/api/vocab", data=json.dumps(body))

    # ── read / write ────────────────────────────────────────────────
    async def test_empty_glossary_reads_as_empty(self):
        resp = await self.client.get("/api/vocab")
        self.assertEqual(resp.status, 200)
        data = (await resp.json())["data"]
        self.assertEqual(data["global_terms"], [])
        self.assertIsNone(data["meeting_terms"])
        self.assertEqual(data["hotwords"], [])
        self.assertEqual(data["limits"]["max_terms"], vocab.MAX_TERMS)

    async def test_global_write_then_meeting_override_then_clear(self):
        resp = await self._put({"scope": "global", "terms": [
            {"term": "鲲泰", "type": "公司", "synonyms": ["KunTai"]}]})
        self.assertEqual(resp.status, 200)
        self.assertEqual((await resp.json())["data"]["count"], 1)

        resp = await self._put({"scope": "meeting", "meeting_id": "m1", "terms": [
            {"term": "鲲泰", "synonyms": ["鲲台"]}]})
        self.assertEqual(resp.status, 200)
        self.assertEqual((await resp.json())["data"]["hotwords"], ["鲲泰", "鲲台"])

        read = (await (await self.client.get("/api/vocab?meeting_id=m1")).json())["data"]
        self.assertEqual([e["term"] for e in read["meeting_terms"]], ["鲲泰"])
        self.assertEqual(read["hotwords"], ["鲲泰", "鲲台"])

        resp = await self.client.delete("/api/vocab?scope=meeting&meeting_id=m1")
        self.assertEqual(resp.status, 200)
        data = (await resp.json())["data"]
        self.assertTrue(data["cleared"])
        self.assertEqual(data["hotwords"], ["鲲泰", "KunTai"])

    async def test_clear_global_empties_everything(self):
        await self._put({"scope": "global", "terms": [{"term": "鲲泰"}]})
        resp = await self.client.delete("/api/vocab?scope=global")
        self.assertEqual(resp.status, 200)
        self.assertTrue((await resp.json())["data"]["cleared"])
        read = (await (await self.client.get("/api/vocab")).json())["data"]
        self.assertEqual(read["global_terms"], [])
        self.assertEqual(read["hotwords"], [])

    # ── 400s ────────────────────────────────────────────────────────
    async def test_invalid_rows_are_rejected_with_a_message(self):
        cases = [
            ({"scope": "global", "terms": [{"term": "甲" * (vocab.MAX_TERM_CHARS + 1)}]},
             "超过"),
            ({"scope": "global", "terms": [{"term": "甲,乙"}]}, "非法字符"),
            ({"scope": "global", "terms": "不是数组"}, "terms 必须是数组"),
            ({"scope": "global",
              "terms": [{"term": f"词{i}"} for i in range(vocab.MAX_TERMS + 1)]},
             str(vocab.MAX_TERMS)),
            ({"scope": "team", "terms": [{"term": "甲"}]}, "scope"),
            ({"scope": "meeting", "terms": [{"term": "甲"}]}, "meeting_id is required"),
            ({"scope": "meeting", "meeting_id": "../x", "terms": [{"term": "甲"}]},
             "meeting_id"),
        ]
        for body, message in cases:
            with self.subTest(body=str(body)[:60]):
                resp = await self._put(body)
                self.assertEqual(resp.status, 400)
                payload = await resp.json()
                self.assertEqual(payload["code"], "invalid")
                self.assertIn(message, payload["message"])

    async def test_non_json_body_is_a_400(self):
        resp = await self.client.put("/api/vocab", data="not json")
        self.assertEqual(resp.status, 400)
        resp = await self.client.put("/api/vocab", data="[]")
        self.assertEqual(resp.status, 400)

    async def test_delete_meeting_without_id_is_a_400(self):
        resp = await self.client.delete("/api/vocab?scope=meeting")
        self.assertEqual(resp.status, 400)

    # ── 鉴权沿用中间件 ───────────────────────────────────────────────
    async def test_token_mode_rejects_unauthorized_calls(self):
        body = {"scope": "global", "terms": [{"term": "甲"}]}
        with mock.patch.dict(os.environ, {"KUNYU_CONTROL_TOKEN": "secret"}):
            resp = await self.client.get("/api/vocab")
            self.assertEqual(resp.status, 401)
            resp = await self._put(body)
            self.assertEqual(resp.status, 401)
            resp = await self.client.delete("/api/vocab?scope=global")
            self.assertEqual(resp.status, 401)
            resp = await self.client.get("/api/vocab", headers={"X-Control-Token": "secret"})
            self.assertEqual(resp.status, 200)
            resp = await self.client.put(
                "/api/vocab", data=json.dumps(body),
                headers={"X-Control-Token": "secret"})
            self.assertEqual(resp.status, 200)

    # ── 写入触发 KB 查询缓存失效 ─────────────────────────────────────
    async def test_write_drops_cached_queries_for_that_layer(self):
        key_m1 = ("root", "m1", "q", 4, 100, (), False)
        key_m2 = ("root", "m2", "q", 4, 100, (), False)
        with _CACHE_LOCK:
            _QUERY_CACHE[key_m1] = {"expires_at": 0, "items": []}
            _QUERY_CACHE[key_m2] = {"expires_at": 0, "items": []}
        resp = await self._put({"scope": "meeting", "meeting_id": "m1",
                                "terms": [{"term": "鲲泰"}]})
        self.assertEqual((await resp.json())["data"]["dropped_cached_queries"], 1)
        with _CACHE_LOCK:
            self.assertNotIn(key_m1, _QUERY_CACHE)
            self.assertIn(key_m2, _QUERY_CACHE)

    async def test_global_write_drops_every_cached_query(self):
        with _CACHE_LOCK:
            for mid in ("m1", "m2"):
                _QUERY_CACHE[("root", mid, "q", 4, 100, (), False)] = {
                    "expires_at": 0, "items": []}
        resp = await self._put({"scope": "global", "terms": [{"term": "鲲泰"}]})
        self.assertEqual((await resp.json())["data"]["dropped_cached_queries"], 2)
        with _CACHE_LOCK:
            self.assertEqual(_QUERY_CACHE, {})


if __name__ == "__main__":
    unittest.main()
