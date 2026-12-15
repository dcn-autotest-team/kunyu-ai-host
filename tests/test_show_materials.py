"""Director research against real local packs; no model, media or production data."""
import asyncio
import os
import tempfile
import threading
import unittest
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from event_host import store
from host import vocab
from host.kb.local_pack import LocalPackProvider, invalidate_query_cache
from server import kb_routes, show_materials
from server.show_routes import setup_show_routes

WEB = Path(__file__).resolve().parents[1] / "web"
PATH = "/api/show/materials"
HEADERS = {"X-Control-Token": "desk-test"}
QUESTION = "联调验收定在哪一天？"
ANSWER = "联调验收定在周三。"


class MaterialsFixture(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        stack.enter_context(patch.dict(os.environ, {
            "KUNYU_CONTROL_TOKEN": "desk-test", "EVENT_PACK_DIR": str(self.root / "events"),
            "KB_BRIEF": "0", "KB_ENABLED": "1", "KB_PROVIDER": "local",
            "MEETING_DB": str(self.root / "test.db"),
        }))
        stack.enter_context(patch("host.kb.local_pack.KB_DIR", self.root / "kb"))
        stack.enter_context(patch.object(vocab, "VOCAB_DIR", self.root / "vocab"))
        self.provider = LocalPackProvider()
        self.host = SimpleNamespace(kb=self.provider, started_at=12, meeting_id="morning",
                                    event={"title": "上午场"})
        stack.enter_context(patch.object(show_materials, "_active_host", side_effect=lambda: self.host))
        self.seed_meeting("morning", ANSWER)
        self.seed_meeting("afternoon", "联调验收改在周五。")
        app = web.Application()
        self.state = setup_show_routes(app, state_path=str(self.root / "show.json"),
                                       audit_path=str(self.root / "audit.jsonl"))
        app.router.add_post("/api/kb/ask", kb_routes.ask)
        app.router.add_static("/", WEB)
        self.client = TestClient(TestServer(app))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    def seed_meeting(self, meeting_id, answer):
        doc = self.root / "现场手册.md"
        doc.write_text("# 验收安排\n\n请随身携带工作证。" + answer, encoding="utf-8")
        self.provider.build(meeting_id, [str(doc)])

    def seed_reference(self):
        # A rare city/venue match and a high-scoring schedule must not drown
        # out a different field. Put the responsible people in another chunk.
        doc = self.root / "演练手册.md"
        doc.write_text(
            "# 地点\n示例生态大会（2026-12-05，北京·国家会议中心）。\n"
            "# 日程\n联调验收定在周三下午三点，地点为会议室。\n"
            "# 分工\n张伟负责权限与审计，李娜负责验收记录。\n"
            "# 签到\n请带好工作证。\n"
            "# 会务\n茶歇由王强负责。\n"
            "# 评审\n项目评审时间：2026-12-28 上午 9:30。\n", encoding="utf-8")
        self.provider.build("demo", [str(doc)])

    def add_pack(self, name, meeting, title):
        pack = store.default_pack()
        pack.update(id=name, meeting_id=meeting, title=title)
        store.save_pack(pack)

    async def query(self, question=QUESTION, **params):
        resp = await self.client.post(PATH, params=params, json={"question": question}, headers=HEADERS)
        self.assertEqual(resp.status, 200)
        return (await resp.json())["data"]


class MaterialsTest(MaterialsFixture):
    async def test_director_and_ask_share_evidence_before_generation(self):
        self.seed_reference()
        self.host.meeting_id = "demo"

        async def ask(question):
            response = await self.client.post("/api/kb/ask", headers=HEADERS,
                                              json={"meeting_id": "demo", "question": question})
            self.assertEqual(response.status, 200)
            return (await response.json())["data"]

        # Stub only the model. Both HTTP handlers use real retrieval, local
        # storage and citation checks. Rejected questions must never reach it.
        client = Mock()
        message = SimpleNamespace(content="李娜负责验收记录。[资料1]")
        client.return_value.chat.completions.create.return_value.choices = [SimpleNamespace(message=message)]
        with patch.dict("sys.modules", {"openai": SimpleNamespace(OpenAI=client)}):
            for q in ("会议室 WiFi 密码是多少？", "今天北京的天气怎么样？", "请背一首李白的诗",
                      "公司股票代码是什么？", "联调验收会议室的电话是多少？", "联调验收预算多少？"):
                with self.subTest(question=q):
                    self.assertEqual(await self.query(q), {"status": "no_match"})
                    result = await ask(q)
                    self.assertTrue(result["refused"])
                    self.assertEqual(result["citations"], [])
            client.assert_not_called()
            q = "联调验收谁负责？"
            found, result = await self.query(q), await ask(q)
            self.assertEqual(found["excerpt"], "张伟负责权限与审计，李娜负责验收记录。")
            self.assertIn(found["excerpt"], found["text"])
            self.assertEqual(found["citation"]["section"], "分工")
            self.assertFalse(result["refused"])
            self.assertEqual(result["citations"][0]["section"], "分工")
            client.assert_called_once()
        self.assertEqual(self.state.audit_items(), [])

    async def test_ask_rejects_oversized_and_punctuation_only_questions(self):
        """#249：8000 字/纯标点直接 400，不进入检索；200 字边界仍可用。"""
        calls = []

        def fake_answer(provider, meeting_id, question, transcript=""):
            calls.append(question)
            return SimpleNamespace(text="资料里没有提到…", citations=[], refused=True,
                                   verified=False, error="no_evidence", timings={})

        with patch.object(kb_routes, "answer_with_kb", side_effect=fake_answer):
            async def ask(question):
                return await self.client.post(
                    "/api/kb/ask", headers=HEADERS,
                    json={"meeting_id": "morning", "question": question})

            resp = await ask("长" * 8000)
            self.assertEqual(resp.status, 400)
            self.assertIn("最多 200 字", (await resp.json())["message"])
            self.assertEqual(calls, [])

            resp = await ask("？？？？")
            self.assertEqual(resp.status, 400)
            self.assertIn("文字内容", (await resp.json())["message"])
            self.assertEqual(calls, [])

            resp = await ask("长" * 200)
            self.assertEqual(resp.status, 200)
            self.assertEqual(calls, ["长" * 200])

    async def test_short_queries_variants_and_explicit_evidence(self):
        self.seed_reference()
        self.host.meeting_id = "demo"
        for q, word in [(QUESTION, "周三"), ("谁负责联调验收", "李娜"), ("联调验收负责人是谁", "李娜"),
                        ("联调验收由谁来负责", "李娜"), ("联调验收由哪位同事负责？", "李娜"),
                        ("联调验收的负责人姓名", "李娜"), ("联调验收在什么地方？", "会议室"),
                        ("联调验收改在周几？", "周三"), ("茶歇责任人", "王强"), ("北京", "会议中心"),
                        ("验收", "验收"), ("评审的具体时间", "9:30"), ("什么时候评审", "9:30")]:
            with self.subTest(question=q):
                hit = await self.query(q)
                self.assertEqual(hit["status"], "found")
                self.assertIn(word, hit["excerpt"])
        self.seed_meeting("details", "会议室 WiFi 密码：演练专用。今天北京的天气晴朗。")
        self.host.meeting_id = "details"
        self.assertIn("演练专用", (await self.query("会议室 WiFi 密码是多少？"))["excerpt"])
        self.assertIn("晴朗", (await self.query("今天北京的天气怎么样？"))["excerpt"])
        self.assertEqual(await self.query("联调验收谁负责？"), {"status": "no_match"})

    async def test_shared_noun_is_not_a_subject_or_identifier(self):
        self.seed_meeting("only", "联调验收周三进行，地点在二楼会议室。李娜负责验收记录。"
                          "参会名单周二中午前提交。会议室投屏密码：本地演练。")
        self.host.meeting_id = "only"
        for q in ("安全验收谁负责？", "设备验收时间？", "员工名单什么时候提交？",
                  "会议室 WiFi 密码是多少？"):
            with self.subTest(question=q):
                self.assertEqual(await self.query(q), {"status": "no_match"})
        for q, word in [("联调验收地址在哪里？", "二楼"), ("参会名单提交截止时间？", "周二"),
                        ("验收记录谁负责？", "李娜")]:
            with self.subTest(question=q):
                self.assertIn(word, (await self.query(q))["excerpt"])

    async def test_no_unrelated_person_from_same_chunk(self):
        self.seed_meeting("same", ANSWER + "王强负责茶歇。")
        self.host.meeting_id = "same"
        self.assertEqual(await self.query("联调验收谁负责？"), {"status": "no_match"})
        self.assertEqual((await self.query())["excerpt"], ANSWER)

    async def test_live_uses_current_meeting_no_lease_or_effects(self):
        before = self.state.snapshot()
        response = await self.client.get(PATH, headers=HEADERS)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        ctx = (await response.json())["data"]
        self.assertEqual(ctx["title"], "上午场")
        result = await self.query(scope=ctx["scope"], meeting_id="afternoon")
        self.assertEqual(result["status"], "found")
        self.assertEqual(result["excerpt"], ANSWER)
        self.assertIn(result["excerpt"], result["text"])
        self.assertEqual(result["citation"], {"n": 1, "title": "现场手册", "section": "验收安排", "page": None})
        self.assertNotIn("周五", result["text"])
        after = self.state.snapshot()
        for key in ("lease", "revision", "program", "graphic", "audio", "avatar"):
            self.assertEqual(after[key], before[key])
        self.assertEqual(self.state.audit_items(), [])

    async def test_glossary_alias_reaches_the_material_excerpt(self):
        """#419: a spoken variant must return the material and a usable excerpt."""
        self.seed_meeting("client", "鲲泰是本项目的最终客户，负责年度维保验收。")
        self.host.meeting_id = "client"
        self.host.event = {"title": "客户会"}
        self.assertEqual(await self.query("昆泰是谁"), {"status": "no_match"})

        vocab.save_meeting("client", [{"term": "鲲泰", "synonyms": ["昆泰"]}])
        invalidate_query_cache("client")
        found = await self.query("昆泰是谁")
        self.assertEqual(found["status"], "found")
        self.assertIn("鲲泰是本项目的最终客户", found["excerpt"])
        self.assertIn(found["excerpt"], found["text"])
        # The alias must expand the query, not blanket-match every question.
        self.assertEqual(await self.query("预算总额是多少"), {"status": "no_match"})

    async def test_no_leak_on_refusal_or_meeting_change(self):
        self.assertEqual(await self.query("海豚游泳"), {"status": "no_match"})
        self.assertEqual(await self.query(pack="another"), {"status": "changed"})
        self.assertEqual(await self.query(scope="previous"), {"status": "changed"})
        with patch.object(LocalPackProvider, "status", return_value={"building": True}):
            self.assertEqual(await self.query(), {"status": "building"})
        self.host.meeting_id = "new"
        self.assertEqual(await self.query(), {"status": "empty"})
        self.host.meeting_id = "default"
        self.assertEqual(await self.query(), {"status": "unbound"})
        self.host.meeting_id = "morning"
        real = LocalPackProvider.retrieve

        def change(provider, *args, **kwargs):
            self.host.started_at += 1
            return real(provider, *args, **kwargs)

        with patch.object(LocalPackProvider, "retrieve", change):
            self.assertEqual(await self.query(), {"status": "changed"})

    async def test_before_meeting_requires_explicit_named_pack(self):
        self.host = None
        self.assertEqual((await self.query())["status"], "no_meeting")
        self.assertFalse((self.root / "events").exists(), "a private lookup must not create a sample event")
        self.add_pack("pm", "afternoon", "下午场")
        self.add_pack("am", "morning", "上午场")
        choice = await self.query()
        self.assertEqual(choice["status"], "choose_pack")
        self.assertEqual({item["title"] for item in choice["packs"]}, {"上午场", "下午场"})
        self.assertEqual((await self.query(pack="pm"))["excerpt"], "联调验收改在周五。")
        self.assertEqual(await self.query(pack="../morning"), {"status": "changed"})
        with patch.dict(os.environ, {"KB_ENABLED": "0"}):
            self.assertEqual(await self.query(pack="am"), {"status": "unavailable"})

    async def test_auth_and_bounded_question(self):
        for method in (self.client.get, self.client.post):
            self.assertEqual((await method(PATH)).status, 401)
        for obj in ([], {}, {"question": True}, {"question": " "}, {"question": "字" * 201}):
            self.assertEqual((await self.client.post(PATH, json=obj, headers=HEADERS)).status, 400)

    async def test_slow_lookup_does_not_block_control_or_queue_more_work(self):
        entered, release, done = threading.Event(), threading.Event(), threading.Event()

        def slow(*args, **kwargs):
            entered.set()
            try:
                release.wait(8)
                return []
            finally:
                done.set()

        with patch.object(LocalPackProvider, "retrieve", slow):
            task = asyncio.create_task(self.query())
            try:
                self.assertTrue(await asyncio.to_thread(entered.wait, 2))
                state = await asyncio.wait_for(self.client.get("/api/show/state"), timeout=1)
                self.assertEqual(state.status, 200)
                self.assertEqual(await self.query(), {"status": "busy"})
                self.assertEqual(await asyncio.wait_for(task, 5), {"status": "timeout"})
                self.assertEqual(await self.query(), {"status": "busy"})
            finally:
                release.set()
                self.assertTrue(await asyncio.to_thread(done.wait, 2))
        self.assertEqual(self.state.audit_items(), [])

    def test_table_is_not_a_spoken_answer(self):
        self.assertEqual(show_materials._spoken_excerpt(QUESTION, "| 项目 | 日期 |\n| 联调验收 | 周三 |"), "")
