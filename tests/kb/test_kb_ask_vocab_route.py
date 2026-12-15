"""#416: /api/kb/ask must cite what the glossary alias made retrievable.

The unit-level gate is covered in ``tests.kb.test_vocab_aliases``; this module
pins the HTTP endpoint, because the bug only showed on the ask route.

Run from repo root:
    python -m unittest tests.kb.test_kb_ask_vocab_route -v
"""
import os
import tempfile
import unittest
from functools import partial
from pathlib import Path
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from host import vocab
from host.kb.answer import answer_with_kb
from host.kb.local_pack import LocalPackProvider, invalidate_query_cache
from server.auth_middleware import control_auth_middleware
from server.kb_routes import setup_kb_routes

MID = "client-416"
QUESTION = "昆泰是谁"


class AskVocabAliasRouteTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="kb-ask-vocab-")
        self.root = Path(self.tmp.name)
        self.provider = LocalPackProvider(root=self.root / "kb", enable_brief=False,
                                          db_path=self.root / "meetings.db")
        source = self.root / "in" / f"{MID}.md"
        source.parent.mkdir()
        source.write_text("# 客户\n\n鲲泰是本项目的最终客户，负责年度维保验收。\n",
                          encoding="utf-8")
        self.assertTrue(self.provider.build(MID, [str(source)])["ready"])

        self.vocab_patch = patch.object(vocab, "VOCAB_DIR", self.root / "vocab")
        self.vocab_patch.start()
        self.addCleanup(self.vocab_patch.stop)
        invalidate_query_cache(None)
        self.addCleanup(invalidate_query_cache, None)

        self.app = web.Application(middlewares=[control_auth_middleware])
        setup_kb_routes(self.app)
        self.client = TestClient(TestServer(self.app))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)
        for target, kwargs in (("server.kb_routes._provider", {"return_value": self.provider}),
                               ("server.kb_routes.answer_with_kb",
                                {"new": partial(answer_with_kb, llm=False)})):
            # The route's answer path stays real; only the LLM call is skipped,
            # so no test touches 18010.
            patcher = patch(target, **kwargs)
            patcher.start()
            self.addCleanup(patcher.stop)
        env = patch.dict(os.environ, {
            "KUNYU_CONTROL_TOKEN": "", "EVENT_CONTROL_TOKEN": "",
            "MEETING_DB": str(self.root / "meetings.db"),
        })
        env.start()
        self.addCleanup(env.stop)

    async def asyncTearDown(self):
        self.tmp.cleanup()

    async def _ask(self, question, meeting_id=MID):
        return await self.client.post("/api/kb/ask",
                                      json={"meeting_id": meeting_id,
                                            "question": question})

    async def test_spoken_variant_is_refused_then_cited_once_the_term_exists(self):
        before = await self._ask(QUESTION)
        self.assertEqual(before.status, 200, await before.text())
        first = (await before.json())["data"]
        self.assertTrue(first["refused"])
        self.assertEqual(first["citations"], [])

        vocab.save_meeting(MID, [{"term": "鲲泰", "synonyms": ["昆泰"]}])
        invalidate_query_cache(MID)
        after = await self._ask(QUESTION)
        self.assertEqual(after.status, 200, await after.text())
        second = (await after.json())["data"]
        self.assertFalse(second["refused"])
        self.assertTrue(second["citations"])
        self.assertIn("鲲泰", second["answer"])
        self.assertTrue(second["citations"][0]["chunk_id"])

    async def test_empty_glossary_and_unrelated_question_stay_refused(self):
        empty = (await (await self._ask(QUESTION)).json())["data"]
        self.assertTrue(empty["refused"])

        vocab.save_meeting(MID, [{"term": "鲲泰", "synonyms": ["昆泰"]}])
        invalidate_query_cache(MID)
        unrelated = (await (await self._ask("预算总额是多少")).json())["data"]
        self.assertTrue(unrelated["refused"])

    async def test_invalid_parameters_are_still_400(self):
        for payload in ({"meeting_id": MID, "question": ""},
                        {"meeting_id": "bad id!", "question": QUESTION},
                        {"meeting_id": MID, "question": "？。"}):
            resp = await self.client.post("/api/kb/ask", json=payload)
            self.assertEqual(resp.status, 400, await resp.text())
