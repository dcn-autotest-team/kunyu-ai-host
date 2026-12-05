"""活动控制与问答的离线路由测试。

可用 ``python -B test_experience_event_controls.py <测试类> -v`` 单独运行
EventControlCompatibilityTest 或 EventControlTargetTest。设置
KUNYU_EXPERIENCE_SOURCE_ROOT 可选择待测源码目录，测试数据在临时目录构造。
场次标识与重复动作的请求契约确定后再补对应断言。
"""

import json
import logging
import os
import sys
import tempfile
import time
import unittest
from contextlib import ExitStack
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer


PACK_A = "experience-event-a"
PACK_B = "experience-event-b"


def setUpModule():
    root = Path(__file__).resolve().parents[1]
    configured_root = os.environ.get("KUNYU_EXPERIENCE_SOURCE_ROOT")
    if configured_root:
        root = Path(configured_root).expanduser().resolve()
    elif not (root / "event_host").is_dir():
        root = Path("/root/kunyu-app")
    if not (root / "event_host" / "routes.py").is_file():
        raise RuntimeError(f"KUNYU_EXPERIENCE_SOURCE_ROOT 未找到活动路由源码：{root}")
    loaded = sys.modules.get("event_host")
    if loaded is not None and Path(loaded.__file__).resolve().parent != root / "event_host":
        raise RuntimeError("event_host 已从另一份源码加载，请用独立进程运行测试")

    isolation = ExitStack()
    unittest.addModuleCleanup(isolation.close)
    isolation.enter_context(patch.object(sys, "dont_write_bytecode", True))
    isolation.enter_context(patch.object(sys, "path", [str(root), *sys.path]))
    log_dir = isolation.enter_context(tempfile.TemporaryDirectory(prefix="kunyu-event-logs-"))
    isolation.enter_context(patch.dict(os.environ, {"KUNYU_LOG_DIR": log_dir}))
    logger = logging.getLogger("utils.logger")
    isolation.enter_context(patch.object(logger, "disabled", True))
    from utils import logger as log_module

    for handler in logger.handlers:
        if getattr(handler, "baseFilename", None) == str(Path(log_dir) / log_module.LOG_NAME):
            isolation.callback(handler.close)
            isolation.callback(logger.removeHandler, handler)


def make_pack(schema, pack_id, label):
    return {
        "schema": schema,
        "id": pack_id,
        "title": f"活动 {label}",
        "meeting_id": f"experience-meeting-{label.lower()}",
        "qa": {"collect": True},
        "agenda": [
            {"id": "opening", "title": f"{label} 场开场", "minutes": 5,
             "status": "pending", "script": f"欢迎各位参加 {label} 场活动。"},
            {"id": "closing", "title": f"{label} 场收尾", "minutes": 3,
             "status": "pending", "script": f"{label} 场活动到此结束。"},
        ],
    }


class FakeBrain:
    def __init__(self, pack):
        self.event = deepcopy(pack)
        self.meeting_id = pack["meeting_id"]
        self.state = "discussing"
        self.current = 0
        self.agenda = deepcopy(pack["agenda"])
        self.agenda[0]["status"] = "active"
        self.item_started_at = time.time() - 30
        self.muted = False
        self.advances = []
        self.spoken = []
        self.drafts = []

    def status(self):
        return {
            "event_id": self.event["id"],
            "meeting_id": self.meeting_id,
            "state": self.state,
            "current": self.current,
            "agenda": deepcopy(self.agenda),
            "speaking": False,
            "muted": self.muted,
        }

    def advance(self, reason="host"):
        self.advances.append(reason)
        self.agenda[self.current]["status"] = "done"
        self.current += 1
        self.agenda[self.current]["status"] = "active"
        self.item_started_at = time.time()

    def speak(self, text, kind="host", interrupt=False, citations=None, force=False):
        self.spoken.append({
            "text": text,
            "kind": kind,
            "interrupt": interrupt,
            "citations": list(citations or []),
            "force": force,
        })

    def draft_answer(self, question):
        self.drafts.append(question)
        return {"text": "只应由当前活动生成的草稿。", "citations": []}


class FakeRunner:
    def __init__(self, brain):
        self.brain = brain

    def status(self):
        return {
            "running": self.brain.state in ("discussing", "closing"),
            "meeting_id": self.brain.meeting_id,
            "brain": self.brain.status(),
        }


class _EventCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        fixtures = ExitStack()
        self.addCleanup(fixtures.close)
        tmp = Path(fixtures.enter_context(tempfile.TemporaryDirectory(prefix="kunyu-event-")))
        fixtures.enter_context(patch.dict(os.environ, {
            "EVENT_PACK_DIR": str(tmp / "events"),
            "EVENT_QA_DIR": str(tmp / "qa"),
            "EVENT_CONTROL_TOKEN": "",
        }))
        from event_host import qa, qa_routes, routes, store
        from event_host.schema import SCHEMA_ID

        self.qa = qa
        self.packs = {}
        self.questions = {}
        for pack_id, label in ((PACK_A, "A"), (PACK_B, "B")):
            pack = make_pack(SCHEMA_ID, pack_id, label)
            store.save_pack(pack)
            self.packs[pack_id] = pack
            question, _ = qa.add_question(pack_id, f"{label} 场资料在哪里？")
            qa.moderate(pack_id, question["id"], "approve")
            self.questions[pack_id] = qa.save_draft(
                pack_id, question["id"], f"请查阅 {label} 场手册。",
                [{"n": 1, "title": f"{label} 场手册"}],
            )

        self.brain = FakeBrain(self.packs[PACK_B])
        runner = FakeRunner(self.brain)
        fixtures.enter_context(patch.object(routes, "_current_runner", return_value=runner))
        fixtures.enter_context(patch.object(qa_routes, "_current_runner", return_value=runner))
        app = web.Application()
        routes.setup_event_routes(app)
        qa_routes.setup_qa_routes(app)
        self.client = TestClient(TestServer(app))
        self.addAsyncCleanup(self.client.close)
        await self.client.start_server()

    async def get_state(self, pack_id):
        response = await self.client.get("/api/event/state", params={"name": pack_id})
        body = await response.json()
        self.assertEqual(response.status, 200, body)
        self.assertEqual(body["code"], 0, body)
        return body["data"]

    async def control(self, pack_id, action, **fields):
        response = await self.client.post(
            "/api/event/control", json={"action": action, "pack": pack_id,
                                        "name": pack_id, **fields},
        )
        return response.status, await response.json()

    async def speak_question(self, pack_id):
        response = await self.client.post(
            "/api/event/qa/speak",
            json={"pack": pack_id, "id": self.questions[pack_id]["id"]},
        )
        return response.status, await response.json()

    def stored_question(self, pack_id):
        return self.qa.find_question(pack_id, self.questions[pack_id]["id"])


class EventControlCompatibilityTest(_EventCase):
    async def test_running_pack_state_shows_live_agenda(self):
        data = await self.get_state(PACK_B)
        self.assertEqual(data["pack"]["id"], PACK_B)
        live = data["live"]
        self.assertIs(live["available"], True)
        self.assertIs(live["running"], True)
        self.assertEqual(live["meeting_id"], self.packs[PACK_B]["meeting_id"])
        self.assertEqual(live["state"], "discussing")
        self.assertEqual(live["current"], 0)
        self.assertEqual(live["item"]["title"], self.brain.agenda[0]["title"])
        self.assertEqual(live["item"]["status"], "active")

    async def test_running_pack_advance_updates_live_agenda(self):
        status, body = await self.control(PACK_B, "advance")
        self.assertEqual(status, 200, body)
        self.assertEqual(body["code"], 0)
        self.assertEqual(self.brain.advances, ["manual"])
        self.assertEqual(self.brain.current, 1)
        live = body["data"]["live"]
        self.assertEqual(live["current"], 1)
        self.assertEqual([item["status"] for item in live["agenda"]], ["done", "active"])

    async def test_running_pack_can_speak_its_script(self):
        status, body = await self.control(PACK_B, "speak_script", index=0)
        self.assertEqual(status, 200, body)
        self.assertEqual(body["code"], 0)
        self.assertEqual(self.brain.spoken, [{
            "text": self.packs[PACK_B]["agenda"][0]["script"],
            "kind": "manual", "interrupt": True, "citations": [], "force": True,
        }])

    async def test_running_pack_can_speak_and_record_its_answer(self):
        status, body = await self.speak_question(PACK_B)
        question = self.questions[PACK_B]
        self.assertEqual(status, 200, body)
        self.assertIs(body["spoken"], True)
        self.assertEqual(body["id"], question["id"])
        self.assertEqual(body["status"], "answered")
        self.assertEqual(self.brain.spoken, [{
            "text": question["answer"], "kind": "answer", "interrupt": True,
            "citations": question["citations"], "force": True,
        }])
        saved = self.stored_question(PACK_B)
        self.assertEqual(saved["status"], "answered")
        self.assertEqual(saved["answer"], question["answer"])
        self.assertTrue(saved["answered_at"])
        self.assertEqual(self.stored_question(PACK_A), self.questions[PACK_A])

    async def test_muted_running_pack_rejects_qa_speech(self):
        self.brain.muted = True
        status, body = await self.speak_question(PACK_B)
        self.assertEqual(status, 400, body)
        self.assertEqual(body["code"], "invalid")
        self.assertIn("静音", body["message"])
        self.assertEqual(self.brain.spoken, [])
        self.assertEqual(self.stored_question(PACK_B), self.questions[PACK_B])


class EventControlTargetTest(_EventCase):
    async def test_other_pack_state_does_not_show_running_pack(self):
        data = await self.get_state(PACK_A)
        self.assertEqual(data["pack"]["id"], PACK_A)
        self.assertEqual(data["pack"]["agenda"], self.packs[PACK_A]["agenda"])
        live = data.get("live") or {}
        self.assertFalse(live.get("available"), live)
        self.assertFalse(live.get("running"), live)
        snapshot = json.dumps(live, ensure_ascii=False)
        self.assertNotIn(self.brain.meeting_id, snapshot)
        for item in self.brain.agenda:
            self.assertNotIn(item["title"], snapshot)

    async def test_other_pack_cannot_advance_running_pack(self):
        before = self.brain.status()
        status, body = await self.control(PACK_A, "advance")
        self.assertEqual(self.brain.advances, [], body)
        self.assertEqual(self.brain.status(), before)
        self.assertIn(status, range(400, 500), body)

    async def test_other_pack_cannot_send_its_script_to_running_pack(self):
        status, body = await self.control(PACK_A, "speak_script", index=0)
        self.assertEqual(self.brain.spoken, [], body)
        self.assertIn(status, range(400, 500), body)

    async def test_other_pack_cannot_speak_or_record_answer_in_running_pack(self):
        status, body = await self.speak_question(PACK_A)
        self.assertEqual(self.brain.spoken, [], body)
        self.assertEqual(self.stored_question(PACK_A), self.questions[PACK_A])
        self.assertEqual(self.stored_question(PACK_B), self.questions[PACK_B])
        self.assertIn(status, range(400, 500), body)

    async def test_other_pack_cannot_generate_a_draft_in_running_pack(self):
        response = await self.client.post(
            "/api/event/qa/draft",
            json={"pack": PACK_A, "id": self.questions[PACK_A]["id"]},
        )
        body = await response.json()
        self.assertEqual(self.brain.drafts, [], body)
        self.assertEqual(self.stored_question(PACK_A), self.questions[PACK_A])
        self.assertIn(response.status, range(400, 500), body)


if __name__ == "__main__":
    unittest.main()
