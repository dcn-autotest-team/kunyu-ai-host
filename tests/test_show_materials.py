"""Director research against real local packs; no model, media or production data."""
import asyncio
import os
import tempfile
import threading
import unittest
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from event_host import store
from host.kb.local_pack import LocalPackProvider
from server import show_materials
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
        self.provider = LocalPackProvider()
        self.host = SimpleNamespace(kb=self.provider, started_at=12, meeting_id="morning",
                                    event={"title": "上午场"})
        stack.enter_context(patch.object(show_materials, "_active_host", side_effect=lambda: self.host))
        self.seed_meeting("morning", ANSWER)
        self.seed_meeting("afternoon", "联调验收改在周五。")
        app = web.Application()
        self.state = setup_show_routes(app, state_path=str(self.root / "show.json"),
                                       audit_path=str(self.root / "audit.jsonl"))
        app.router.add_static("/", WEB)
        self.client = TestClient(TestServer(app))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    def seed_meeting(self, meeting_id, answer):
        doc = self.root / "现场手册.md"
        doc.write_text("# 验收安排\n\n请随身携带工作证。" + answer, encoding="utf-8")
        self.provider.build(meeting_id, [str(doc)])

    def add_pack(self, name, meeting, title):
        pack = store.default_pack()
        pack.update(id=name, meeting_id=meeting, title=title)
        store.save_pack(pack)

    async def query(self, question=QUESTION, **params):
        resp = await self.client.post(PATH, params=params, json={"question": question}, headers=HEADERS)
        self.assertEqual(resp.status, 200)
        return (await resp.json())["data"]


class MaterialsTest(MaterialsFixture):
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
