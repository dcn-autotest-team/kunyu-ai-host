"""#344 拒答问题台账：去重、并发、只读接口与反向用例。

Run:
    python -m unittest tests.test_kb_open_questions -v
"""
import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from host.kb.answer import AnswerResult, answer_with_kb
from host.kb.local_pack import LocalPackProvider
from host.kb.pack_db import save_chunks, upsert_pack
from host.kb.refusals import (
    normalize_question,
    record_refusal,
    list_open_questions,
)
from server.auth_middleware import control_auth_middleware
from server.kb_open_question_routes import setup_kb_open_question_routes
from server.kb_routes import setup_kb_routes

MID = "client-344"
QUESTION = "量子计算机的交付日期是哪天？"


def _refused(text="资料里没有提到，我先记下来，会后确认。", **kwargs):
    return AnswerResult(text=text, refused=True, **kwargs)


class RecordRefusalTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="kb-oq-")
        self.db = Path(self.tmp.name) / "meetings.db"

    def tearDown(self):
        self.tmp.cleanup()

    def _list(self, **kwargs):
        return list_open_questions(MID, db_path=self.db, **kwargs)

    def test_same_normalized_question_accumulates_hits(self):
        first = record_refusal(MID, "合同金额是多少？", _refused(error="no_evidence"),
                               db_path=self.db)
        second = record_refusal(MID, "  合同金额是多少 ? ", _refused(error="no_evidence"),
                                db_path=self.db)
        self.assertEqual(first, second)
        data = self._list()
        self.assertEqual(data["total"], 1)
        self.assertEqual(data["total_hits"], 2)
        self.assertEqual(data["items"][0]["hit_count"], 2)
        self.assertEqual(data["items"][0]["refused_reason"], "no_kb_hit")

    def test_different_meeting_or_question_is_a_new_row(self):
        record_refusal(MID, QUESTION, _refused(error="no_evidence"), db_path=self.db)
        record_refusal("client-other", QUESTION, _refused(error="no_evidence"),
                       db_path=self.db)
        record_refusal(MID, "另一个问题是什么？", _refused(error="no_evidence"),
                       db_path=self.db)
        data = self._list()
        self.assertEqual(data["total"], 2)
        self.assertEqual({x["meeting_id"] for x in data["items"]}, {MID})

    def test_reason_mapping_and_citations(self):
        record_refusal(MID, "风险清单有吗？", _refused(
            error="unsupported_number",
            citations=[{"n": 1, "title": "资料", "section": "风险", "page": 2}],
        ), db_path=self.db)
        record_refusal(MID, "模型说没有？", _refused(
            text="资料里没有提到这个内容。"), db_path=self.db)
        record_refusal(MID, "生成失败？", _refused(error="empty_llm"), db_path=self.db)
        rows = {x["question"]: x for x in self._list()["items"]}
        self.assertEqual(rows["风险清单有吗？"]["refused_reason"], "low_confidence")
        self.assertEqual(rows["风险清单有吗？"]["citations"][0]["page"], 2)
        self.assertEqual(rows["模型说没有？"]["refused_reason"], "no_kb_hit")
        self.assertEqual(rows["生成失败？"]["refused_reason"], "llm_error")
        self.assertEqual(rows["生成失败？"]["citations"], [])

    def test_transient_build_states_are_not_recorded(self):
        for error in ("build_in_progress", "index_not_built"):
            record_refusal(MID, "解析中的问题？", _refused(error=error), db_path=self.db)
        self.assertEqual(self._list()["total"], 0)

    def test_non_refusal_and_empty_question_are_ignored(self):
        record_refusal(MID, "能答的问题", AnswerResult(text="能答", refused=False),
                       db_path=self.db)
        record_refusal(MID, "   ", _refused(), db_path=self.db)
        self.assertEqual(self._list()["total"], 0)

    def test_ten_concurrent_refusals_leave_one_row_with_ten_hits(self):
        def hit(_):
            return record_refusal(MID, "并发问题是什么？", _refused(error="no_evidence"),
                                  db_path=self.db)
        with ThreadPoolExecutor(max_workers=10) as pool:
            ids = list(pool.map(hit, range(10)))
        self.assertEqual(len(set(ids)), 1)
        data = self._list()
        self.assertEqual(data["total"], 1)
        self.assertEqual(data["items"][0]["hit_count"], 10)
        self.assertEqual(data["total_hits"], 10)

    def test_normalize_question_contract(self):
        self.assertEqual(normalize_question("  合同金额是多少？ "), "合同金额是多少")
        self.assertEqual(normalize_question("合同金额是多少"), "合同金额是多少")
        self.assertEqual(normalize_question("ＡＢＣ　１２３"), "abc 123")


class OpenQuestionRouteTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="kb-oq-http-")
        self.root = Path(self.tmp.name)
        self.db = self.root / "meetings.db"
        self.provider = LocalPackProvider(root=self.root / "kb", enable_brief=False,
                                          db_path=self.db)
        # Ready pack with an unrelated chunk: retrieval returns no evidence,
        # status is not "index_not_built", so /api/kb/ask reaches no_evidence
        # without any LLM call.
        upsert_pack(MID, self.db, provider="local", status="ready", chunk_count=1)
        save_chunks(MID, [{
            "chunk_id": "c1", "doc_id": "d1", "title": "资料",
            "section": "议程", "page": 1,
            "text": "会议讨论办公桌椅采购与场地布置。",
        }], self.db)
        self.app = web.Application(middlewares=[control_auth_middleware])
        setup_kb_routes(self.app)
        setup_kb_open_question_routes(self.app)
        self.client = TestClient(TestServer(self.app))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)
        self.env = patch.dict(os.environ, {
            "KUNYU_CONTROL_TOKEN": "", "EVENT_CONTROL_TOKEN": "",
            "MEETING_DB": str(self.db),
        })
        self.env.start()
        self.addCleanup(self.env.stop)
        patcher = patch("server.kb_routes._provider", return_value=self.provider)
        patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self):
        self.tmp.cleanup()

    async def _ask(self, question=QUESTION, meeting_id=MID):
        return await self.client.post("/api/kb/ask",
                                      json={"meeting_id": meeting_id,
                                            "question": question})

    async def _list(self, query):
        return await self.client.get("/api/kb/open-questions?" + query)

    async def test_two_refusals_persist_one_row_and_keep_the_answer_text(self):
        first = await self._ask()
        self.assertEqual(first.status, 200, await first.text())
        body = (await first.json())["data"]
        self.assertTrue(body["refused"])
        self.assertEqual(body["answer"], "资料里没有提到，我先记下来，会后确认。")
        second = await self._ask()
        self.assertEqual(second.status, 200, await second.text())
        # The real answer path ran twice; the mock provider only supplies state.
        result = answer_with_kb(self.provider, MID, QUESTION, llm=False)
        self.assertTrue(result.refused)
        listing = await self._list(f"meeting_id={MID}")
        self.assertEqual(listing.status, 200, await listing.text())
        data = (await listing.json())["data"]
        self.assertEqual(data["total"], 1)
        self.assertEqual(data["total_hits"], 2)
        self.assertEqual(data["items"][0]["hit_count"], 2,
                         "the two /api/kb/ask refusals must dedupe")
        self.assertEqual(data["items"][0]["question"], QUESTION)
        self.assertEqual(data["items"][0]["refused_reason"], "no_kb_hit")
        self.assertEqual(data["items"][0]["reason_label"], "资料未覆盖")

    async def test_index_not_built_is_not_recorded(self):
        other = LocalPackProvider(root=self.root / "kb2", enable_brief=False,
                                  db_path=self.db)
        with patch("server.kb_routes._provider", return_value=other):
            resp = await self._ask(meeting_id="client-empty")
            self.assertEqual(resp.status, 200, await resp.text())
            body = (await resp.json())["data"]
            self.assertTrue(body["refused"])
            self.assertIn("索引还没建好", body["answer"])
        listing = await self._list("meeting_id=client-empty")
        data = (await listing.json())["data"]
        self.assertEqual(data["total"], 0)

    async def test_missing_meeting_id_is_400(self):
        resp = await self._list("")
        self.assertEqual(resp.status, 400, await resp.text())

    async def test_invalid_reason_is_400(self):
        resp = await self._list(f"meeting_id={MID}&reason=out_of_scope")
        self.assertEqual(resp.status, 400, await resp.text())
        body = await resp.json()
        self.assertIn("reason", body["message"])

    async def test_unknown_meeting_is_empty_200(self):
        resp = await self._list("meeting_id=client-none")
        self.assertEqual(resp.status, 200, await resp.text())
        data = (await resp.json())["data"]
        self.assertEqual(data["total"], 0)
        self.assertEqual(data["items"], [])

    async def test_reason_filter(self):
        await self._ask()
        ok = await self._list(f"meeting_id={MID}&reason=no_kb_hit")
        self.assertEqual(ok.status, 200, await ok.text())
        self.assertEqual((await ok.json())["data"]["total"], 1)
        other = await self._list(f"meeting_id={MID}&reason=llm_error")
        self.assertEqual(other.status, 200, await other.text())
        self.assertEqual((await other.json())["data"]["total"], 0)

    async def test_limit_out_of_range_is_400(self):
        resp = await self._list(f"meeting_id={MID}&limit=0")
        self.assertEqual(resp.status, 400, await resp.text())


if __name__ == "__main__":
    unittest.main()
