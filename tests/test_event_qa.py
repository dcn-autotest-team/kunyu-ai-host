"""大会观众问答（Q&A）单元测试：文件存储 + HTTP API。

全部离线运行，不依赖 150 服务、不创建 WebRTC、不联网。
运行方式（项目无 pytest）：:

    cd /root/kunyu-app && PYTHONPATH=. venv/bin/python -m unittest tests.test_event_qa -v
"""
import json
import os
import shutil
import tempfile
import unittest
from datetime import datetime, timedelta
from html.parser import HTMLParser
from pathlib import Path
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from event_host import qa, qa_routes, store
from event_host.schema import PackValidationError, SCHEMA_ID

PACK_ID = "qa-demo"


def make_pack(pack_id=PACK_ID, collect=True, with_qa=True):
    pack = {
        "schema": SCHEMA_ID,
        "id": pack_id,
        "title": "问答测试大会",
        "subtitle": "AI 联合主持 · 测试场",
        "date": "2026-12-05",
        "venue": "北京·国家会议中心",
        "meeting_id": pack_id,
        "start_at_index": 0,
        "agenda": [
            {"id": "01", "title": "开场致辞", "minutes": 10, "status": "pending"},
            {"id": "02", "title": "主题分享", "minutes": 20, "status": "pending"},
        ],
    }
    if with_qa:
        pack["qa"] = {
            "mode": "strict",
            "faq": [],
            "sensitive_topics": [],
            "collect": collect,
        }
    return pack


class TempEnvMixin:
    """每个测试独立的 EVENT_PACK_DIR / EVENT_QA_DIR，结束后恢复环境变量。"""

    def setUp(self):
        super().setUp()
        self.tmpdir = tempfile.mkdtemp(prefix="kunyu-qa-")
        self.addCleanup(shutil.rmtree, self.tmpdir, True)
        self._saved_env = {
            key: os.environ.get(key)
            for key in ("EVENT_PACK_DIR", "EVENT_QA_DIR", "EVENT_CONTROL_TOKEN")
        }
        self.addCleanup(self._restore_env)
        os.environ["EVENT_PACK_DIR"] = str(Path(self.tmpdir) / "events")
        os.environ["EVENT_QA_DIR"] = str(Path(self.tmpdir) / "events" / "qa")
        os.environ.pop("EVENT_CONTROL_TOKEN", None)
        qa_routes.reset_rate_limits()

    def _restore_env(self):
        for key, value in self._saved_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def qa_file(self, pack_id=PACK_ID):
        return qa.qa_path(pack_id)


class TestQaStore(TempEnvMixin, unittest.TestCase):
    def test_add_and_load_question(self):
        question, count = qa.add_question(PACK_ID, "平台什么时候开放试用？", name="张三")
        self.assertEqual(count, 1)
        self.assertTrue(question["id"].startswith("q-"))
        self.assertEqual(question["status"], "pending")
        self.assertEqual(question["name"], "张三")
        self.assertEqual(question["source"], "audience")
        self.assertEqual(question["answer"], "")
        self.assertEqual(question["citations"], [])
        self.assertEqual(question["answered_at"], "")
        datetime.fromisoformat(question["created_at"])  # 合法 ISO

        items, warnings = qa.load_questions(PACK_ID)
        self.assertEqual(warnings, [])
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["text"], "平台什么时候开放试用？")

    def test_name_optional_and_text_limits(self):
        question, _ = qa.add_question(PACK_ID, "没有姓名的问题")
        self.assertEqual(question["name"], "")

        qa.add_question(PACK_ID, "字" * 300)  # 恰好 300 字可接受
        with self.assertRaises(qa.QAError):
            qa.add_question(PACK_ID, "字" * 301)
        with self.assertRaises(qa.QAError):
            qa.add_question(PACK_ID, "   ")
        with self.assertRaises(qa.QAError):
            qa.add_question(PACK_ID, "问题", name="名" * 41)
        with self.assertRaises(qa.QAError):
            qa.add_question(PACK_ID, "问题", name=123)

    def test_sort_pending_first_then_newest(self):
        base = datetime(2026, 12, 5, 9, 0, 0)
        qa.add_question(PACK_ID, "最早的问题", now=base)
        qa.add_question(PACK_ID, "中间的问题", now=base + timedelta(minutes=1))
        qa.add_question(PACK_ID, "最新问题", now=base + timedelta(minutes=2))

        items, _ = qa.load_questions(PACK_ID)
        self.assertEqual(
            [item["text"] for item in items],
            ["最新问题", "中间的问题", "最早的问题"],
        )

        # 通过一个问题后，pending 永远排在 approved 前面
        middle = next(item for item in items if item["text"] == "中间的问题")
        qa.moderate(PACK_ID, middle["id"], "approve")
        items, _ = qa.load_questions(PACK_ID)
        self.assertEqual([item["text"] for item in items[:2]],
                         ["最新问题", "最早的问题"])
        self.assertEqual(items[2]["status"], "approved")

        filtered, _ = qa.load_questions(PACK_ID, "approved")
        self.assertEqual(len(filtered), 1)
        self.assertEqual(filtered[0]["text"], "中间的问题")
        with self.assertRaises(qa.QAError):
            qa.load_questions(PACK_ID, "bogus")

    def test_status_transitions_and_answer_fields(self):
        question, _ = qa.add_question(PACK_ID, "价格是多少？", now=datetime(2026, 12, 5, 9))
        qid = question["id"]

        approved = qa.moderate(PACK_ID, qid, "approve", now=datetime(2026, 12, 5, 9, 1))
        self.assertEqual(approved["status"], "approved")
        self.assertTrue(approved["updated_at"] > question["updated_at"])

        rejected = qa.moderate(PACK_ID, qid, "reject")
        self.assertEqual(rejected["status"], "rejected")

        # 草稿只写 answer/citations，不改状态
        drafted = qa.save_draft(
            PACK_ID, qid, "暂不对外公开。",
            [{"n": 1, "title": "大会资料", "section": "第 2 章"}],
        )
        self.assertEqual(drafted["status"], "rejected")
        self.assertEqual(drafted["answer"], "暂不对外公开。")
        self.assertEqual(drafted["citations"][0]["title"], "大会资料")

        answered = qa.save_answer(
            PACK_ID, qid, "暂不对外公开。",
            [{"n": 1, "title": "大会资料", "section": "第 2 章"}],
            now=datetime(2026, 12, 5, 9, 3),
        )
        self.assertEqual(answered["status"], "answered")
        self.assertTrue(answered["answered_at"])
        self.assertEqual(answered["answer"], "暂不对外公开。")

        reset = qa.moderate(PACK_ID, qid, "reset")
        self.assertEqual(reset["status"], "pending")
        self.assertEqual(reset["answer"], "")
        self.assertEqual(reset["citations"], [])
        self.assertEqual(reset["answered_at"], "")

        counts = qa.status_counts(PACK_ID)
        self.assertEqual(counts["pending"], 1)
        self.assertEqual(counts["total"], 1)

        with self.assertRaises(qa.QuestionNotFound):
            qa.moderate(PACK_ID, "q-missing", "approve")
        with self.assertRaises(qa.QAError):
            qa.moderate(PACK_ID, qid, "bogus")

    def test_answer_limits_and_citations_normalization(self):
        question, _ = qa.add_question(PACK_ID, "有资料依据吗？")
        qid = question["id"]
        with self.assertRaises(qa.QAError):
            qa.save_draft(PACK_ID, qid, "字" * (qa.MAX_ANSWER_CHARS + 1))
        with self.assertRaises(qa.QAError):
            qa.save_draft(PACK_ID, qid, "回答", citations={"n": 1})
        saved = qa.save_draft(PACK_ID, qid, "回答", citations=[
            {"n": 1, "title": "白皮书", "section": "第 1 章", "url": "http://x", "x": object()},
            "口头说明",
            {"nested": {"bad": True}},
        ])
        self.assertEqual(len(saved["citations"]), 3)
        self.assertEqual(saved["citations"][0]["title"], "白皮书")
        self.assertEqual(saved["citations"][1], {"title": "口头说明"})
        self.assertEqual(saved["citations"][2], {})

    def test_path_traversal_rejected(self):
        for bad in ("../evil", "a/b", "/etc/passwd", "", "x.json", "..", "a" * 65):
            with self.assertRaises(PackValidationError):
                qa.qa_path(bad)
        with self.assertRaises(PackValidationError):
            qa.add_question("../evil", "越权问题")
        with self.assertRaises(PackValidationError):
            qa.load_questions("../../etc/passwd")
        self.assertFalse((Path(self.tmpdir) / "evil.json").exists())

    def test_max_questions_limit(self):
        with patch.object(qa, "MAX_QUESTIONS", 3):
            for index in range(3):
                qa.add_question(PACK_ID, "问题 %d" % index)
            with self.assertRaises(qa.QAError):
                qa.add_question(PACK_ID, "第四条")
        self.assertEqual(qa.status_counts(PACK_ID)["total"], 3)

    def test_corrupted_file_returns_empty_with_warning(self):
        path = self.qa_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{not-json", encoding="utf-8")

        items, warnings = qa.load_questions(PACK_ID)
        self.assertEqual(items, [])
        self.assertTrue(any("合法 JSON" in warning for warning in warnings))
        self.assertEqual(qa.status_counts(PACK_ID)["total"], 0)

        # 损坏文件不阻塞后续写入
        question, count = qa.add_question(PACK_ID, "坏文件后的新问题")
        self.assertEqual(count, 1)
        raw = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(raw["schema"], qa.QA_SCHEMA_ID)
        self.assertEqual(raw["pack_id"], PACK_ID)
        self.assertEqual(raw["questions"][0]["text"], "坏文件后的新问题")
        self.assertTrue(question["id"].startswith("q-"))

    def test_non_object_root_and_bad_questions(self):
        path = self.qa_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps([1, 2, 3]), encoding="utf-8")
        items, warnings = qa.load_questions(PACK_ID)
        self.assertEqual(items, [])
        self.assertTrue(warnings)

        path.write_text(json.dumps({
            "schema": qa.QA_SCHEMA_ID,
            "pack_id": PACK_ID,
            "questions": [
                {"id": "ok", "text": "正常问题", "status": "pending"},
                {"text": "缺 id"},
                {"id": "no-text"},
                {"id": "ok", "text": "重复 id"},
                "not-an-object",
            ],
        }, ensure_ascii=False), encoding="utf-8")
        items, warnings = qa.load_questions(PACK_ID)
        self.assertEqual([item["id"] for item in items], ["ok"])
        self.assertEqual(items[0]["status"], "pending")
        self.assertEqual(items[0]["source"], "audience")
        self.assertGreaterEqual(len(warnings), 3)

    def test_unknown_fields_preserved(self):
        path = self.qa_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({
            "schema": qa.QA_SCHEMA_ID,
            "pack_id": PACK_ID,
            "owner": "ops-team",
            "export_hint": {"lang": "zh"},
            "questions": [{
                "id": "q-fixed",
                "name": "观众甲",
                "text": "原始问题",
                "status": "pending",
                "created_at": "2026-12-05T09:00:00",
                "updated_at": "2026-12-05T09:00:00",
                "answer": "",
                "citations": [],
                "answered_at": "",
                "source": "audience",
                "audience_id": "seat-17",
            }],
        }, ensure_ascii=False), encoding="utf-8")

        qa.moderate(PACK_ID, "q-fixed", "approve")
        raw = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(raw["owner"], "ops-team")
        self.assertEqual(raw["export_hint"], {"lang": "zh"})
        self.assertEqual(raw["questions"][0]["audience_id"], "seat-17")
        self.assertEqual(raw["questions"][0]["status"], "approved")

    def test_atomic_write_keeps_previous_file_on_replace_failure(self):
        qa.add_question(PACK_ID, "第一条")
        path = self.qa_file()
        before = path.read_text(encoding="utf-8")

        with patch.object(qa.os, "replace", side_effect=OSError("replace failed")):
            with self.assertRaises(OSError):
                qa.add_question(PACK_ID, "第二条")

        self.assertEqual(path.read_text(encoding="utf-8"), before)
        self.assertEqual(len(list(path.parent.glob(".*.tmp"))), 0)
        self.assertEqual(qa.status_counts(PACK_ID)["total"], 1)

    def test_missing_file_is_empty_not_error(self):
        items, warnings = qa.load_questions(PACK_ID)
        self.assertEqual(items, [])
        self.assertEqual(warnings, [])
        self.assertEqual(qa.status_counts(PACK_ID)["total"], 0)
        self.assertIsNone(qa.find_question(PACK_ID, "q-nope"))

    def test_export_markdown(self):
        first, _ = qa.add_question(PACK_ID, "平台支持哪些行业？", name="李四",
                                   now=datetime(2026, 12, 5, 9, 0, 0))
        second, _ = qa.add_question(PACK_ID, "资料在哪里下载？", now=datetime(2026, 12, 5, 9, 1, 0))
        qa.moderate(PACK_ID, first["id"], "approve")
        qa.save_answer(PACK_ID, second["id"], "会后通过官方渠道发送。",
                       [{"n": 3, "title": "大会手册", "section": "资料获取"}])

        text = qa.export_markdown(
            PACK_ID,
            {"title": "问答测试大会", "date": "2026-12-05",
             "venue": "北京·国家会议中心"},
        )
        self.assertIn("# 问答测试大会 · 观众问答", text)
        self.assertIn("平台支持哪些行业？", text)
        self.assertIn("资料在哪里下载？", text)
        self.assertIn("已回答", text)
        self.assertIn("会后通过官方渠道发送。", text)
        self.assertIn("[资料3] 大会手册 › 资料获取", text)
        self.assertIn("已通过 1", text)
        self.assertIn("已回答 1", text)
        self.assertEqual(len(list(self.qa_file().parent.glob("*.json"))), 1)

        # 空问答导出也可用
        empty = qa.export_markdown("empty-pack", {"title": "空大会"})
        self.assertIn("暂无观众提问", empty)


class FakeRunner:
    def __init__(self, brain):
        self.brain = brain


class FakeBrain:
    """模拟已扩展的核心 brain：draft_answer + speak(citations/force)。"""

    def __init__(self, state="discussing", draft_result=None):
        self.state = state
        self.draft_result = draft_result if draft_result is not None else (
            "这是草稿回答。",
            [{"n": 1, "title": "大会手册", "section": "第 2 章"}],
        )
        self.drafted = []
        self.spoken = []
        self.muted = False

    def draft_answer(self, question):
        self.drafted.append(question)
        return self.draft_result

    def speak(self, text, kind="host", interrupt=False, citations=None,
              turn=None, force=False):
        self.spoken.append({
            "text": text,
            "kind": kind,
            "interrupt": interrupt,
            "citations": list(citations or []),
            "force": force,
        })
        return None


class NoDraftBrain:
    """核心尚未扩展 draft_answer：只有 speak。"""

    state = "discussing"

    def __init__(self):
        self.spoken = []

    def speak(self, text, kind="host", interrupt=False, citations=None, force=False):
        self.spoken.append(text)


class LegacySpeakBrain(FakeBrain):
    """老式 speak：只接受 text/kind，用于验证降级。"""

    def speak(self, text, kind="host"):
        self.spoken.append({"text": text, "kind": kind})


class FalseSpeakBrain(FakeBrain):
    def speak(self, text, **kwargs):
        self.spoken.append({"text": text, "kwargs": kwargs})
        return False


class TestQaRoutes(TempEnvMixin, unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        store.save_pack(make_pack(PACK_ID))
        self.brain = FakeBrain()
        self.runner = FakeRunner(self.brain)
        self.runner_patch = patch.object(
            qa_routes, "_current_runner", return_value=self.runner
        )
        self.runner_patch.start()
        self.addCleanup(self.runner_patch.stop)

        self.app = web.Application()
        qa_routes.setup_qa_routes(self.app)
        self.client = TestClient(TestServer(self.app))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    async def submit(self, question="平台什么时候开放试用？", name="张三",
                     pack_id=PACK_ID, expect=200):
        response = await self.client.post(
            "/api/event/qa/submit",
            json={"pack": pack_id, "name": name, "question": question},
        )
        body = await response.json()
        self.assertEqual(response.status, expect, body)
        return body

    async def list_questions(self, status=None, headers=None, pack_id=PACK_ID):
        params = {"pack": pack_id}
        if status is not None:
            params["status"] = status
        response = await self.client.get(
            "/api/event/qa/list", params=params, headers=headers or {}
        )
        return response, await response.json()

    async def test_submit_creates_pending_question(self):
        body = await self.submit()
        self.assertTrue(body["id"].startswith("q-"))
        self.assertEqual(body["status"], "pending")
        self.assertEqual(body["count"], 1)

        response, payload = await self.list_questions()
        self.assertEqual(response.status, 200)
        self.assertEqual(payload["count"], 1)
        question = payload["questions"][0]
        self.assertEqual(question["id"], body["id"])
        self.assertEqual(question["name"], "张三")
        self.assertEqual(question["text"], "平台什么时候开放试用？")

        raw = json.loads(self.qa_file().read_text(encoding="utf-8"))
        self.assertEqual(raw["schema"], "kunyu.event_qa.v1")
        self.assertEqual(raw["pack_id"], PACK_ID)

    async def test_submit_without_name_and_collect_default_true(self):
        store.save_pack(make_pack(PACK_ID, with_qa=False))
        body = await self.submit(name="", question="没有 qa 配置也能提问吗？")
        self.assertEqual(body["status"], "pending")
        self.assertEqual(body["count"], 1)

    async def test_submit_pack_missing_or_unknown(self):
        response = await self.client.post(
            "/api/event/qa/submit", json={"question": "缺少 pack"}
        )
        self.assertEqual(response.status, 400)
        self.assertEqual((await response.json())["code"], "invalid")

        response = await self.client.post(
            "/api/event/qa/submit",
            json={"pack": "no-such-pack", "question": "大会存在吗？"},
        )
        self.assertEqual(response.status, 404)
        self.assertEqual((await response.json())["code"], "not_found")

        response = await self.client.post(
            "/api/event/qa/submit",
            json={"pack": "../evil", "question": "路径穿越"},
        )
        self.assertEqual(response.status, 400)

    async def test_submit_collect_false(self):
        store.save_pack(make_pack(PACK_ID, collect=False))
        response = await self.client.post(
            "/api/event/qa/submit",
            json={"pack": PACK_ID, "question": "本场能提问吗？"},
        )
        body = await response.json()
        self.assertEqual(response.status, 400)
        self.assertEqual(body["code"], "invalid")
        self.assertIn("未开放观众提问", body["message"])

    async def test_submit_validation(self):
        cases = [
            {"pack": PACK_ID, "question": ""},
            {"pack": PACK_ID, "question": "字" * 301},
            {"pack": PACK_ID, "question": "正常问题", "name": "名" * 41},
            {"pack": PACK_ID, "question": 123},
            {"pack": PACK_ID, "question": "正常问题", "name": 9},
        ]
        for payload in cases:
            response = await self.client.post("/api/event/qa/submit", json=payload)
            self.assertEqual(response.status, 400, payload)
            self.assertEqual((await response.json())["code"], "invalid")

        response = await self.client.post(
            "/api/event/qa/submit", data="not-json",
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(response.status, 400)
        self.assertEqual((await response.json())["code"], "invalid")

        response = await self.client.post(
            "/api/event/qa/submit", json=["not", "an", "object"]
        )
        self.assertEqual(response.status, 400)

    async def test_submit_rate_limit_per_ip(self):
        qa_routes.reset_rate_limits()
        with patch.object(qa_routes, "RATE_LIMIT_MAX", 2):
            await self.submit("第一条")
            await self.submit("第二条")
            response = await self.client.post(
                "/api/event/qa/submit",
                json={"pack": PACK_ID, "question": "第三条"},
            )
            body = await response.json()
            self.assertEqual(response.status, 400)
            self.assertIn("频繁", body["message"])
        self.assertEqual(qa.status_counts(PACK_ID)["total"], 2)

        # 另一个 IP 不受前一个 IP 影响（直接测内存限流函数）
        qa_routes.reset_rate_limits()
        with patch.object(qa_routes, "RATE_LIMIT_MAX", 1):
            self.assertTrue(qa_routes._rate_allow("10.0.0.1", now=100.0))
            self.assertFalse(qa_routes._rate_allow("10.0.0.1", now=101.0))
            self.assertTrue(qa_routes._rate_allow("10.0.0.2", now=101.0))
            self.assertTrue(qa_routes._rate_allow("10.0.0.1", now=161.0))

    async def test_list_status_filter_and_moderation(self):
        first = await self.submit("第一个问题")
        second = await self.submit("第二个问题")

        response = await self.client.post(
            "/api/event/qa/moderate",
            json={"pack": PACK_ID, "id": first["id"], "action": "approve"},
        )
        body = await response.json()
        self.assertEqual(response.status, 200)
        self.assertEqual(body["status"], "approved")

        response, payload = await self.list_questions("pending")
        self.assertEqual(response.status, 200)
        self.assertEqual(payload["count"], 1)
        self.assertEqual(payload["questions"][0]["id"], second["id"])

        response, payload = await self.list_questions("approved")
        self.assertEqual(payload["questions"][0]["id"], first["id"])

        response, payload = await self.list_questions("all")
        self.assertEqual(payload["count"], 2)
        # pending 优先
        self.assertEqual(payload["questions"][0]["status"], "pending")

        response, payload = await self.list_questions("bogus")
        self.assertEqual(response.status, 400)

        response = await self.client.post(
            "/api/event/qa/moderate",
            json={"pack": PACK_ID, "id": first["id"], "action": "reject"},
        )
        self.assertEqual((await response.json())["status"], "rejected")
        response = await self.client.post(
            "/api/event/qa/moderate",
            json={"pack": PACK_ID, "id": first["id"], "action": "reset"},
        )
        self.assertEqual((await response.json())["status"], "pending")

        response = await self.client.post(
            "/api/event/qa/moderate",
            json={"pack": PACK_ID, "id": "q-missing", "action": "approve"},
        )
        self.assertEqual(response.status, 404)
        self.assertEqual((await response.json())["code"], "not_found")

        response = await self.client.post(
            "/api/event/qa/moderate",
            json={"pack": PACK_ID, "id": first["id"], "action": "explode"},
        )
        self.assertEqual(response.status, 400)

    async def test_draft_unsupported_without_core_method(self):
        question = await self.submit("未实现 draft_answer 时会怎样？")
        brain = NoDraftBrain()
        with patch.object(qa_routes, "_current_runner",
                          return_value=FakeRunner(brain)):
            response = await self.client.post(
                "/api/event/qa/draft",
                json={"pack": PACK_ID, "id": question["id"]},
            )
        body = await response.json()
        self.assertEqual(response.status, 400)
        self.assertEqual(body["code"], "unsupported")
        self.assertIn("draft_answer", body["message"])

        stored = qa.find_question(PACK_ID, question["id"])
        self.assertEqual(stored["status"], "pending")
        self.assertEqual(stored["answer"], "")

    async def test_draft_with_fake_brain(self):
        question = await self.submit("平台支持哪些行业？")
        response = await self.client.post(
            "/api/event/qa/draft",
            json={"pack": PACK_ID, "id": question["id"]},
        )
        body = await response.json()
        self.assertEqual(response.status, 200)
        self.assertEqual(body["text"], "这是草稿回答。")
        self.assertEqual(body["citations"][0]["title"], "大会手册")
        self.assertEqual(body["status"], "pending")
        self.assertEqual(self.brain.drafted, ["平台支持哪些行业？"])

        stored = qa.find_question(PACK_ID, question["id"])
        self.assertEqual(stored["status"], "pending")  # 生成草稿不改状态
        self.assertEqual(stored["answer"], "这是草稿回答。")
        self.assertTrue(stored["updated_at"])

        response, payload = await self.list_questions()
        self.assertEqual(payload["questions"][0]["answer"], "这是草稿回答。")

    async def test_draft_dict_result_and_rejected_guard(self):
        self.brain.draft_result = {"text": "字典草稿", "citations": []}
        question = await self.submit("字典返回值？")
        response = await self.client.post(
            "/api/event/qa/draft",
            json={"pack": PACK_ID, "id": question["id"]},
        )
        self.assertEqual((await response.json())["text"], "字典草稿")

        await self.client.post(
            "/api/event/qa/moderate",
            json={"pack": PACK_ID, "id": question["id"], "action": "reject"},
        )
        response = await self.client.post(
            "/api/event/qa/draft",
            json={"pack": PACK_ID, "id": question["id"]},
        )
        body = await response.json()
        self.assertEqual(response.status, 400)
        self.assertIn("已拒绝", body["message"])

    async def test_draft_requires_live_brain(self):
        question = await self.submit("会议没开始时能生成回答吗？")
        idle = FakeBrain(state="idle")
        with patch.object(qa_routes, "_current_runner",
                          return_value=FakeRunner(idle)):
            response = await self.client.post(
                "/api/event/qa/draft",
                json={"pack": PACK_ID, "id": question["id"]},
            )
        body = await response.json()
        self.assertEqual(response.status, 400)
        self.assertEqual(body["code"], "invalid")
        self.assertIn("host is not running", body["message"])

    async def test_speak_uses_draft_and_marks_answered(self):
        question = await self.submit("平台什么时候开放？")
        await self.client.post(
            "/api/event/qa/draft",
            json={"pack": PACK_ID, "id": question["id"]},
        )
        self.brain.spoken.clear()

        response = await self.client.post(
            "/api/event/qa/speak",
            json={"pack": PACK_ID, "id": question["id"]},
        )
        body = await response.json()
        self.assertEqual(response.status, 200)
        self.assertTrue(body["spoken"])
        self.assertEqual(body["id"], question["id"])
        self.assertEqual(body["status"], "answered")
        self.assertFalse(body["degraded"])
        self.assertEqual(len(self.brain.spoken), 1)
        call = self.brain.spoken[0]
        self.assertEqual(call["text"], "这是草稿回答。")
        self.assertEqual(call["kind"], "answer")
        self.assertTrue(call["interrupt"])
        self.assertTrue(call["force"])
        self.assertEqual(call["citations"][0]["title"], "大会手册")

        stored = qa.find_question(PACK_ID, question["id"])
        self.assertEqual(stored["status"], "answered")
        self.assertEqual(stored["answer"], "这是草稿回答。")
        self.assertGreater(len(stored["answered_at"]), 0)
        counts = qa.status_counts(PACK_ID)
        self.assertEqual(counts["answered"], 1)
        self.assertEqual(counts["pending"], 0)

    async def test_speak_text_override_without_draft(self):
        question = await self.submit("能直接播报吗？")
        response = await self.client.post(
            "/api/event/qa/speak",
            json={"pack": PACK_ID, "id": question["id"],
                  "text": "这是主持人现场补充的回答。"},
        )
        body = await response.json()
        self.assertEqual(response.status, 200)
        self.assertEqual(self.brain.spoken[0]["text"], "这是主持人现场补充的回答。")
        stored = qa.find_question(PACK_ID, question["id"])
        self.assertEqual(stored["status"], "answered")
        self.assertEqual(stored["answer"], "这是主持人现场补充的回答。")

    async def test_speak_without_text_or_draft(self):
        question = await self.submit("还没有草稿的问题")
        response = await self.client.post(
            "/api/event/qa/speak",
            json={"pack": PACK_ID, "id": question["id"]},
        )
        body = await response.json()
        self.assertEqual(response.status, 400)
        self.assertIn("草稿", body["message"])
        self.assertEqual(qa.find_question(PACK_ID, question["id"])["status"], "pending")

    async def test_speak_degrades_when_citations_unsupported(self):
        legacy = LegacySpeakBrain()
        question = await self.submit("老式 speak 能播报吗？")
        qa.save_draft(PACK_ID, question["id"], "旧版回答", [{"title": "资料"}])

        with patch.object(qa_routes, "_current_runner",
                          return_value=FakeRunner(legacy)):
            response = await self.client.post(
                "/api/event/qa/speak",
                json={"pack": PACK_ID, "id": question["id"]},
            )
        body = await response.json()
        self.assertEqual(response.status, 200)
        self.assertTrue(body["degraded"])
        self.assertIn("降级", body["message"])
        self.assertEqual(legacy.spoken[0]["kind"], "answer")
        self.assertEqual(qa.find_question(PACK_ID, question["id"])["status"], "answered")

    async def test_speak_false_result_does_not_mark_answered(self):
        question = await self.submit("播报被拒绝的问题")
        qa.save_draft(PACK_ID, question["id"], "回答", [])
        with patch.object(qa_routes, "_current_runner",
                          return_value=FakeRunner(FalseSpeakBrain())):
            response = await self.client.post(
                "/api/event/qa/speak",
                json={"pack": PACK_ID, "id": question["id"]},
            )
        self.assertEqual(response.status, 400)
        self.assertEqual(qa.find_question(PACK_ID, question["id"])["status"], "pending")

    async def test_status_counts_endpoint(self):
        first = await self.submit("第一个")
        second = await self.submit("第二个")
        third = await self.submit("第三个")
        await self.client.post("/api/event/qa/moderate",
                               json={"pack": PACK_ID, "id": first["id"], "action": "approve"})
        await self.client.post("/api/event/qa/moderate",
                               json={"pack": PACK_ID, "id": second["id"], "action": "reject"})
        qa.save_answer(PACK_ID, third["id"], "第三个的回答", [])

        response = await self.client.get(
            "/api/event/qa/status", params={"pack": PACK_ID}
        )
        body = await response.json()
        self.assertEqual(response.status, 200)
        self.assertEqual(body["pending"], 0)
        self.assertEqual(body["approved"], 1)
        self.assertEqual(body["answered"], 1)
        self.assertEqual(body["rejected"], 1)
        self.assertEqual(body["total"], 3)

    async def test_export_markdown_endpoint(self):
        question = await self.submit("资料在哪里下载？")
        await self.client.post(
            "/api/event/qa/draft", json={"pack": PACK_ID, "id": question["id"]}
        )
        await self.client.post(
            "/api/event/qa/speak", json={"pack": PACK_ID, "id": question["id"]}
        )

        response = await self.client.get(
            "/api/event/qa/export", params={"pack": PACK_ID}
        )
        text = await response.text()
        self.assertEqual(response.status, 200)
        self.assertIn("text/markdown", response.headers.get("Content-Type", ""))
        self.assertIn("attachment", response.headers.get("Content-Disposition", ""))
        self.assertIn("问答测试大会", text)
        self.assertIn("资料在哪里下载？", text)
        self.assertIn("已回答", text)
        self.assertIn("这是草稿回答。", text)
        self.assertIn("[资料1] 大会手册 › 第 2 章", text)

    async def test_token_required_for_operator_endpoints(self):
        question = await self.submit("令牌测试问题")
        with patch.dict(os.environ, {"EVENT_CONTROL_TOKEN": "s3cret"}):
            response = await self.client.get(
                "/api/event/qa/list", params={"pack": PACK_ID}
            )
            self.assertEqual(response.status, 401)
            self.assertEqual((await response.json())["code"], "unauthorized")

            response = await self.client.get(
                "/api/event/qa/list", params={"pack": PACK_ID},
                headers={"X-Event-Token": "wrong"},
            )
            self.assertEqual(response.status, 401)

            response = await self.client.get(
                "/api/event/qa/list", params={"pack": PACK_ID},
                headers={"X-Event-Token": "s3cret"},
            )
            self.assertEqual(response.status, 200)

            response = await self.client.get(
                "/api/event/qa/status", params={"pack": PACK_ID}
            )
            self.assertEqual(response.status, 401)

            response = await self.client.get(
                "/api/event/qa/export", params={"pack": PACK_ID}
            )
            self.assertEqual(response.status, 401)

            response = await self.client.post(
                "/api/event/qa/moderate",
                json={"pack": PACK_ID, "id": question["id"], "action": "approve"},
            )
            self.assertEqual(response.status, 401)

            # 观众提交不要求 token
            response = await self.client.post(
                "/api/event/qa/submit",
                json={"pack": PACK_ID, "question": "带 token 时观众还能提交吗？"},
            )
            self.assertEqual(response.status, 200)
            self.assertEqual((await response.json())["status"], "pending")

    async def test_unknown_pack_returns_404_for_operator_endpoints(self):
        response = await self.client.get(
            "/api/event/qa/list", params={"pack": "missing-pack"}
        )
        self.assertEqual(response.status, 404)
        self.assertEqual((await response.json())["code"], "not_found")

        response = await self.client.get(
            "/api/event/qa/status", params={"pack": "missing-pack"}
        )
        self.assertEqual(response.status, 404)

        response = await self.client.get(
            "/api/event/qa/export", params={"pack": "missing-pack"}
        )
        self.assertEqual(response.status, 404)

        response = await self.client.post(
            "/api/event/qa/moderate",
            json={"pack": "missing-pack", "id": "q-x", "action": "approve"},
        )
        self.assertEqual(response.status, 404)

        response = await self.client.post(
            "/api/event/qa/draft",
            json={"pack": "missing-pack", "id": "q-x"},
        )
        self.assertEqual(response.status, 404)

        response = await self.client.post(
            "/api/event/qa/speak",
            json={"pack": "missing-pack", "id": "q-x"},
        )
        self.assertEqual(response.status, 404)

    async def test_corrupted_qa_file_never_500(self):
        path = self.qa_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("<<< broken json >>>", encoding="utf-8")

        response, payload = await self.list_questions()
        self.assertEqual(response.status, 200)
        self.assertEqual(payload["count"], 0)
        self.assertTrue(payload.get("warning"))

        response = await self.client.get(
            "/api/event/qa/status", params={"pack": PACK_ID}
        )
        body = await response.json()
        self.assertEqual(response.status, 200)
        self.assertEqual(body["total"], 0)

        response = await self.client.get(
            "/api/event/qa/export", params={"pack": PACK_ID}
        )
        text = await response.text()
        self.assertEqual(response.status, 200)
        self.assertIn("注意", text)
        self.assertIn("暂无观众提问", text)

        # 写入会自动修复坏文件
        body = await self.submit("坏文件之后的新问题")
        self.assertEqual(body["count"], 1)
        raw = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(raw["questions"][0]["text"], "坏文件之后的新问题")

    async def test_missing_pack_name_is_400(self):
        response = await self.client.get("/api/event/qa/list")
        self.assertEqual(response.status, 400)
        self.assertEqual((await response.json())["code"], "invalid")

        response = await self.client.get("/api/event/qa/status")
        self.assertEqual(response.status, 400)
        response = await self.client.get("/api/event/qa/export")
        self.assertEqual(response.status, 400)

        response = await self.client.post("/api/event/qa/moderate", json={})
        self.assertEqual(response.status, 400)


class _QaScripts(HTMLParser):
    def __init__(self):
        super().__init__()
        self.sources = []

    def handle_starttag(self, tag, attrs):
        if tag == "script":
            script = dict(attrs)
            if "src" in script:
                self.sources.append((script["src"] or "").partition("?")[0])


class TestQaPages(unittest.TestCase):
    """观众端纯内联，管理端仅复用本地确认框；都不依赖外网、WebRTC 或 host 启动接口。"""

    @classmethod
    def setUpClass(cls):
        cls.web_dir = Path(__file__).resolve().parents[1] / "event_host" / "web"
        cls.qa_page = (cls.web_dir / "qa.html").read_text(encoding="utf-8")
        cls.console_page = (cls.web_dir / "qa-console.html").read_text(encoding="utf-8")

    def test_audience_page_contract(self):
        self.assertIn("已提交，请等待主持人", self.qa_page)
        self.assertIn("本场未开放观众提问", self.qa_page)
        self.assertIn("问题会经主持人审核，未必全部回答", self.qa_page)
        self.assertIn("/api/event/qa/submit", self.qa_page)
        self.assertIn("/api/event/pack?name=", self.qa_page)
        self.assertIn('href="/assets/brand.css"', self.qa_page)
        self.assertIn('src="/assets/kutai-logo.png"', self.qa_page)
        self.assertIn('maxlength="300"', self.qa_page)
        self.assertIn('maxlength="40"', self.qa_page)

    def test_console_page_contract(self):
        self.assertIn("kunyu_event_token_v1", self.console_page)
        self.assertIn("X-Event-Token", self.console_page)
        self.assertIn("/api/event/qa/list", self.console_page)
        self.assertIn("/api/event/qa/status", self.console_page)
        self.assertIn("/api/event/qa/moderate", self.console_page)
        self.assertIn("/api/event/qa/draft", self.console_page)
        self.assertIn("/api/event/qa/speak", self.console_page)
        self.assertIn("/api/event/qa/export", self.console_page)
        self.assertIn("/event/console.html?pack=", self.console_page)
        self.assertIn("/event/rundown.html?pack=", self.console_page)
        self.assertIn("请先在 ", self.console_page)
        self.assertIn("host.html", self.console_page)
        self.assertIn("POLL_MS = 3000", self.console_page)
        self.assertIn('href="/assets/brand.css"', self.console_page)

    def test_pages_are_self_contained(self):
        for name, page, allowed in (
            ("qa.html", self.qa_page, []),
            ("qa-console.html", self.console_page, ["/assets/js/action-dialog.js"]),
        ):
            parser = _QaScripts()
            parser.feed(page)
            parser.close()
            self.assertEqual(parser.sources, allowed, name)
            # 新依赖不能成为例外：把共享脚本也纳入下面的离线与无媒体检查。
            for src in allowed:
                page += (self.web_dir.parents[1] / "web" / src.lstrip("/")).read_text(encoding="utf-8")
            self.assertNotIn("http://", page, name)
            self.assertNotIn("https://", page, name)
            for forbidden in (
                "RTCPeerConnection", "getUserMedia", "getDisplayMedia",
                "/api/host/start", "/api/host/audio", "/api/host/rebind",
                "/offer",
            ):
                self.assertNotIn(forbidden, page, "%s 不应引用 %s" % (name, forbidden))

    def test_store_defaults(self):
        self.assertEqual(qa.MAX_QUESTIONS, 500)
        self.assertEqual(qa.MAX_QUESTION_CHARS, 300)
        self.assertEqual(qa.MAX_NAME_CHARS, 40)
        self.assertEqual(qa.QA_SCHEMA_ID, "kunyu.event_qa.v1")
        with patch.dict(os.environ, {"EVENT_PACK_DIR": "/tmp/kunyu-events",
                                     "EVENT_QA_DIR": ""}):
            self.assertEqual(str(qa.qa_dir()), "/tmp/kunyu-events/qa")


if __name__ == "__main__":
    unittest.main(verbosity=2)
