"""HTTP contract tests for /api/host/caption/translate (#328).

Run from repo root:
    python -m unittest tests.test_caption_translate_routes -v
"""
import json
import unittest
from types import SimpleNamespace
from unittest import mock

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from host import translate
from server import host_routes
from server.auth_middleware import control_auth_middleware
from server.translate_routes import ENGINE, setup_translate_routes


class FakeLLM:
    def __init__(self, replies=None, exc=None):
        self.calls = 0
        self.replies = list(replies or [])
        self.exc = exc

    def __call__(self, messages, timeout):
        self.calls += 1
        if self.exc:
            raise self.exc
        return self.replies.pop(0) if self.replies else "Kunyu is the host."


class TranslationRoutesTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.llm = FakeLLM()
        self.engine = translate.Translator(
            llm=self.llm,
            vocab_terms=lambda meeting: [
                {"term": "鲲语", "translations": {"en": "Kunyu"}},
            ],
            timeout=1.0,
        )
        app = web.Application(middlewares=[control_auth_middleware])
        setup_translate_routes(app, engine=self.engine)
        self.client = TestClient(TestServer(app))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    async def _post(self, body):
        return await self.client.post("/api/host/caption/translate", json=body)

    async def test_final_line_returns_bilingual_entry(self):
        resp = await self._post({
            "text": "鲲语是本次会议的主持人。", "lang": "en",
            "meeting_id": "m1", "final": True,
        })
        self.assertEqual(resp.status, 200)
        data = (await resp.json())["data"]
        self.assertEqual(data["original"], "鲲语是本次会议的主持人。")
        self.assertIn("Kunyu", data["translation"])
        self.assertTrue(data["terms_enforced"])
        self.assertFalse(data["translation_unavailable"])
        self.assertEqual(data["lang"], "en")
        self.assertEqual(self.llm.calls, 1)

    async def test_partial_line_is_not_translated(self):
        resp = await self._post({"text": "鲲语是", "lang": "en", "final": False})
        self.assertEqual(resp.status, 200)
        data = (await resp.json())["data"]
        self.assertTrue(data["translation_unavailable"])
        self.assertEqual(data["reason"], "partial_skipped")
        self.assertEqual(self.llm.calls, 0)

    async def test_invalid_lang_is_400(self):
        resp = await self._post({"text": "你好", "lang": "xx"})
        self.assertEqual(resp.status, 400)
        body = await resp.json()
        self.assertEqual(body["code"], "invalid")
        self.assertIn("lang", body["message"])
        self.assertEqual(self.llm.calls, 0)

    async def test_missing_or_empty_text_is_400(self):
        for body in ({"lang": "en"}, {"text": "  ", "lang": "en"}):
            resp = await self._post(body)
            self.assertEqual(resp.status, 400)
            self.assertIn("text", (await resp.json())["message"])

    async def test_unreachable_llm_is_200_with_original_and_flag(self):
        self.llm.exc = TimeoutError("connect timeout")
        resp = await self._post({"text": "鲲语是主持人。", "lang": "en"})
        self.assertEqual(resp.status, 200)
        data = (await resp.json())["data"]
        self.assertEqual(data["translation"], "")
        self.assertTrue(data["translation_unavailable"])
        self.assertEqual(data["original"], "鲲语是主持人。")
        self.assertEqual(data["reason"], "timeout")

    async def test_forwarded_bilingual_fields_survive_update(self):
        # 页面把翻译结果回传到同一 caption 消息时，状态机保留这些字段。
        from server.show_state import ShowState
        state = ShowState(state_path="", audit_path="")
        state.add_caption({
            "speaker": "你", "text": "鲲语是主持人。", "t": 1000, "final": True,
            "translation": "Kunyu is the host.", "lang": "en",
            "terms": [{"source": "鲲语", "term": "鲲语", "translation": "Kunyu"}],
            "translation_unavailable": False,
        })
        item = state.recent_captions()[-1]
        self.assertEqual(item["translation"], "Kunyu is the host.")
        self.assertEqual(item["lang"], "en")
        self.assertFalse(item["translation_unavailable"])


class HostStatusTranslationCircuitTest(unittest.IsolatedAsyncioTestCase):
    async def test_status_exposes_circuit_state(self):
        engine = translate.Translator(
            llm=FakeLLM(exc=RuntimeError("down")), failure_threshold=3)
        for i in range(3):
            engine.translate("第%d句。" % i, "en", meeting_id="m1")
        fake_runner = SimpleNamespace(status=lambda: {"state": "idle"})
        gate = SimpleNamespace(snapshot=lambda: {"pending": None})
        with mock.patch.object(host_routes, "runner", fake_runner), \
                mock.patch.object(host_routes, "get_voice_switch_gate", lambda: gate), \
                mock.patch.object(host_routes.share_token,
                                  "public_base_url", return_value=None), \
                mock.patch.object(translate, "_ENGINE", engine):
            resp = await host_routes.status(None)
        data = json.loads(resp.text)["data"]
        self.assertIn("translation_circuit", data)
        circuit = data["translation_circuit"]
        self.assertEqual(circuit["state"], "open")
        self.assertEqual(circuit["failures"], 3)
        self.assertEqual(circuit["threshold"], 3)


if __name__ == "__main__":
    unittest.main()
