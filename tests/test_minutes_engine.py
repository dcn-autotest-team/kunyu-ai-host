"""Structured minutes: evidence/owner/due validation, dedup, conflicts, fallback."""
import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from host.brain import MeetingHost
from host.minutes.engine import MinutesEngine

# optimization_gate 测试会 import scripts.bench_baseline，后者在 import 时
# load_dotenv(.env)，把 150 生产用的 long-batch 参数带进本模块测试。这里显式
# 清掉，保证单测验证的是普通（非 long-batch）路径；模块结束后恢复。
_LONG_BATCH_ENV = (
    "HOST_MINUTES_LONG_BATCH",
    "HOST_MINUTES_LONG_BATCH_TURNS",
    "HOST_MINUTES_LONG_BATCH_SECONDS",
    "HOST_MINUTES_LONG_MAX_CHARS",
    "HOST_MINUTES_LONG_MIN_CALL_TURNS",
)
_SAVED_ENV = {}


def setUpModule():
    for key in _LONG_BATCH_ENV:
        if key in os.environ:
            _SAVED_ENV[key] = os.environ.pop(key)


def tearDownModule():
    for key, value in _SAVED_ENV.items():
        os.environ[key] = value


def _payload(items):
    return json.dumps({"items": items}, ensure_ascii=False)


class FakeLLM:
    def __init__(self, responses, delay=0.0):
        self.responses = list(responses)
        self.delay = delay
        self.calls = 0
        self.entered = threading.Event()
        self.release = threading.Event()
        self.release.set()

    def __call__(self, messages, max_tokens=600, timeout=10):
        self.calls += 1
        self.entered.set()
        self.release.wait(self.delay)
        if not self.responses:
            return '{"items":[]}'
        value = self.responses.pop(0)
        if isinstance(value, Exception):
            raise value
        return value


class FakeOpenAIChat:
    """像 LLMPool 一样只暴露 .chat.completions.create 的门面。"""

    def __init__(self, payload):
        self.payload = payload
        self.calls = 0
        outer = self

        class _Completions:
            def create(self, **kwargs):
                outer.calls += 1
                return mock.Mock(choices=[mock.Mock(message=mock.Mock(content=outer.payload))])

        self.chat = mock.Mock(completions=_Completions())


def _isolated_db(tmp):
    """One meetings DB per test tmp dir (#511).

    The suite-wide MEETING_DB made every engine in this module share one DB;
    all engines use meeting_id "m1" and start in the same second, so #511
    idempotency correctly treats them as one run. Tests instead get the real
    per-test isolation they already assume.
    """
    return mock.patch.dict(os.environ, {"MEETING_DB": str(Path(tmp) / "meetings.db")})


def _engine(tmp, llm=None, **kwargs):
    with _isolated_db(tmp):
        return MinutesEngine(
            meeting_id="m1",
            agenda=[{"title": "项目进展", "minutes": 5}],
            root=tmp,
            llm=llm,
            batch_size=kwargs.pop("batch_size", 4),
            **kwargs,
        )


def _ingest(engine, turns):
    for turn_id, text in turns:
        engine.ingest_final(
            turn_id=turn_id, text=text, t=1700000000 + turn_id,
            agenda_index=0, agenda_item={"index": 0, "title": "项目进展"},
        )


class LLMFacadeTest(unittest.TestCase):
    def test_openai_like_facade_is_used_for_extraction(self):
        with tempfile.TemporaryDirectory(prefix="minutes-") as tmp:
            llm = FakeOpenAIChat(_payload([{
                "type": "action", "text": "确认联调时间", "owner": "张伟",
                "evidence": [{"turn_id": 1, "quote": "联调时间还没定"}],
            }]))
            engine = _engine(tmp, llm=llm, max_calls_per_minute=10)
            _ingest(engine, [(1, "联调时间还没定")])
            self.assertTrue(engine.flush_item("test", wait=True))
            self.assertEqual(llm.calls, 1)
            self.assertEqual([x["text"] for x in engine.items], ["确认联调时间"])


class SchemaValidationTest(unittest.TestCase):
    def test_evidence_owner_due_are_enforced(self):
        with tempfile.TemporaryDirectory(prefix="minutes-") as tmp:
            llm = FakeLLM([_payload([
                {"type": "decision", "text": "12月20日上线", "owner": "张伟",
                 "due": "12月20日",
                 "evidence": [{"turn_id": 1,
                               "quote": "我们决定12月20日上线，张伟负责跟进"}]},
                {"type": "risk", "text": "联调可能来不及", "owner": "李娜",
                 "due": "尽快",
                 "evidence": [{"turn_id": 2, "quote": "李娜说风险是联调可能来不及"}]},
                {"type": "action", "text": "确认截止时间", "owner": "王五",
                 "due": "月底前",
                 "evidence": [{"turn_id": 2, "quote": "截止时间还没定"}]},
                {"type": "action", "text": "编造的待办", "owner": "王五",
                 "evidence": [{"turn_id": 3, "quote": "这句话不在原文里"}]},
            ])])
            engine = _engine(tmp, llm=llm, max_calls_per_minute=10)
            _ingest(engine, [
                (1, "我们决定12月20日上线，张伟负责跟进"),
                (2, "李娜说风险是联调可能来不及，截止时间还没定"),
                (3, "今天天气不错"),
            ])
            self.assertTrue(engine.flush_item("test", wait=True))
            self.assertEqual(len(engine.items), 3)
            self.assertEqual(engine.dropped, 1)  # fabricated quote rejected
            decision = next(x for x in engine.items if x["type"] == "decision")
            self.assertEqual(decision["owner"], "张伟")
            self.assertFalse(decision["due_unparsed"])
            self.assertTrue(decision["due_iso"])
            self.assertEqual(decision["evidence"][0]["turn_id"], 1)
            self.assertIn("我们决定12月20日上线", decision["evidence"][0]["quote"])
            risk = next(x for x in engine.items if x["type"] == "risk")
            self.assertEqual(risk["due"], "尽快")
            self.assertTrue(risk["due_unparsed"])
            action = next(x for x in engine.items if x["type"] == "action")
            self.assertEqual(action["owner"], "待确认")
            self.assertFalse(action["due_unparsed"])
            engine.close()

    def test_owner_missing_from_source_becomes_pending(self):
        with tempfile.TemporaryDirectory(prefix="minutes-") as tmp:
            engine = _engine(tmp, llm=FakeLLM([_payload([
                {"type": "action", "text": "把接口文档发出来", "owner": "赵六",
                 "evidence": [{"turn_id": 1, "quote": "接口文档要发出来"}]},
            ])]), max_calls_per_minute=10)
            _ingest(engine, [(1, "接口文档要发出来")])
            engine.flush_item("test", wait=True)
            self.assertEqual(engine.items[0]["owner"], "待确认")
            engine.close()


class DedupAndConflictTest(unittest.TestCase):
    def test_same_type_owner_action_merges_evidence(self):
        with tempfile.TemporaryDirectory(prefix="minutes-") as tmp:
            llm = FakeLLM([_payload([
                {"type": "action", "text": "张伟跟进接口联调", "owner": "张伟",
                 "evidence": [{"turn_id": 1, "quote": "张伟负责跟进接口联调"}]},
                {"type": "action", "text": "张伟跟进接口联调", "owner": "张伟",
                 "evidence": [{"turn_id": 2, "quote": "张伟继续跟进接口联调"}]},
            ])])
            engine = _engine(tmp, llm=llm, max_calls_per_minute=10)
            _ingest(engine, [
                (1, "张伟负责跟进接口联调"),
                (2, "张伟继续跟进接口联调"),
            ])
            engine.flush_item("test", wait=True)
            self.assertEqual(len(engine.items), 1)
            self.assertEqual(len(engine.items[0]["evidence"]), 2)
            engine.close()

    def test_conflicting_due_marks_both_disputed(self):
        with tempfile.TemporaryDirectory(prefix="minutes-") as tmp:
            llm = FakeLLM([_payload([
                {"type": "decision", "text": "上线时间定在12月20日", "owner": "张伟",
                 "due": "12月20日",
                 "evidence": [{"turn_id": 1, "quote": "上线时间定在12月20日"}]},
                {"type": "decision", "text": "上线时间改到12月27日", "owner": "张伟",
                 "due": "12月27日",
                 "evidence": [{"turn_id": 2, "quote": "上线时间改到12月27日"}]},
            ])])
            engine = _engine(tmp, llm=llm, max_calls_per_minute=10)
            _ingest(engine, [(1, "上线时间定在12月20日"), (2, "上线时间改到12月27日")])
            engine.flush_item("test", wait=True)
            self.assertEqual(len(engine.items), 2)
            for item in engine.items:
                self.assertEqual(item["status"], "disputed")
                self.assertTrue(item["conflicts_with"])
            engine.close()


class FallbackTest(unittest.TestCase):
    def test_llm_failure_uses_local_items(self):
        with tempfile.TemporaryDirectory(prefix="minutes-") as tmp:
            llm = FakeLLM([RuntimeError("llm down")])
            engine = _engine(tmp, llm=llm, max_calls_per_minute=10)
            _ingest(engine, [(1, "张伟负责跟进接口，周三前完成。")])
            engine.flush_item("test", wait=True)
            self.assertTrue(engine.items)
            self.assertGreaterEqual(engine.llm_failures, 1)
            action = next(x for x in engine.items if x["type"] == "action")
            self.assertEqual(action["owner"], "张伟")
            self.assertEqual(action["due"], "周三")
            engine.close()

    def test_llm_disabled_never_calls_model(self):
        with tempfile.TemporaryDirectory(prefix="minutes-") as tmp:
            llm = FakeLLM([RuntimeError("must not be called")])
            engine = _engine(tmp, llm=llm, llm_enabled=False)
            _ingest(engine, [(1, "我们决定本周五上线。")])
            engine.flush_item("test", wait=True)
            self.assertEqual(llm.calls, 0)
            self.assertTrue(engine.items)
            engine.close()

    def test_llm_budget_allows_one_call_per_minute(self):
        with tempfile.TemporaryDirectory(prefix="minutes-") as tmp:
            llm = FakeLLM([_payload([]), _payload([])])
            engine = _engine(tmp, llm=llm, max_calls_per_minute=1)
            _ingest(engine, [(1, "先讨论第一件事")])
            engine.flush_item("first", wait=True)
            _ingest(engine, [(2, "再讨论第二件事")])
            engine.flush_item("second", wait=True)
            self.assertEqual(llm.calls, 1)
            self.assertGreaterEqual(engine.budget_skipped, 1)
            engine.close()

    def test_store_recovery_loads_ledger(self):
        with tempfile.TemporaryDirectory(prefix="minutes-") as tmp:
            llm = FakeLLM([_payload([{"type": "decision", "text": "本周五上线",
                                      "evidence": [{"turn_id": 1, "quote": "我们决定本周五上线"}]}])])
            first = _engine(tmp, llm=llm, max_calls_per_minute=10)
            _ingest(first, [(1, "我们决定本周五上线")])
            first.flush_item("test", wait=True)
            session = first.store.session_dir
            first.close()
            with _isolated_db(tmp):
                second = MinutesEngine(meeting_id="m1", root=tmp,
                                       session_dir=session, llm=llm)
            self.assertEqual(len(second.turns), 1)
            self.assertEqual(len(second.items), 1)
            second.close()


class MinutesLifecycleTest(unittest.TestCase):
    def test_finalization_timeout_does_not_publish_a_partial_snapshot(self):
        llm = FakeLLM([_payload([])], delay=5)
        llm.release.clear()
        with tempfile.TemporaryDirectory() as tmp:
            engine = _engine(tmp, llm=llm, llm_enabled=True)
            _ingest(engine, [(1, "我们决定周五上线")])
            engine.finalize_timeout = 0.05
            try:
                result = engine.write_minutes()
                self.assertTrue(llm.entered.is_set())
                self.assertFalse(result["ok"])
                self.assertFalse(engine.markdown_path.exists())
                self.assertEqual(engine.store.load_minutes(), {})
            finally:
                llm.release.set()
                engine._worker.join(2)

    def test_transient_append_failure_keeps_extraction_alive(self):
        with tempfile.TemporaryDirectory() as tmp:
            engine = _engine(tmp, llm_enabled=False)
            real = engine.store.append_turn
            calls = {"n": 0}

            def flaky(turn):
                calls["n"] += 1
                if calls["n"] == 1:
                    raise RuntimeError("database is locked")
                return real(turn)

            with mock.patch.object(engine.store, "append_turn", new=flaky):
                _ingest(engine, [(1, "我们决定周五上线"), (2, "风险是联调可能来不及")])
                self.assertTrue(engine.flush_item("test", wait=True))
                result = engine.write_minutes()
                self.assertTrue(result["ok"], result)
                self.assertEqual(engine._worker_error, "")
                self.assertEqual(len(engine.turns), 2)
                self.assertTrue(engine.markdown_path.exists())
            engine.close()

    def test_finalization_timeout_can_be_retried(self):
        llm = FakeLLM([_payload([])], delay=5)
        llm.release.clear()
        with tempfile.TemporaryDirectory() as tmp:
            engine = _engine(tmp, llm=llm, llm_enabled=True)
            _ingest(engine, [(1, "我们决定周五上线")])
            engine.finalize_timeout = 0.05
            try:
                first = engine.write_minutes()
                self.assertFalse(first["ok"])
                self.assertFalse(engine._closed)
                llm.release.set()
                self.assertTrue(engine._finalize_event.wait(3))
                self.assertTrue(engine.finalize())
                second = engine.write_minutes()
                self.assertTrue(second["ok"], second)
                self.assertTrue(engine.markdown_path.exists())
            finally:
                llm.release.set()
                engine.close()

    def test_recovery_replays_unprocessed_turns(self):
        with tempfile.TemporaryDirectory() as tmp:
            first = _engine(tmp, llm_enabled=False)
            _ingest(first, [(1, "我们决定周五上线")])
            first.close()

            with _isolated_db(tmp):
                resumed = MinutesEngine(root=tmp,
                                        session_dir=first.store.session_dir,
                                        llm_enabled=False)
            _ingest(resumed, [(2, "我们决定周六评审")])
            self.assertTrue(resumed.finalize())
            # turn_id 是标识符，库里按 TEXT 存，读回即字符串
            self.assertEqual([t["turn_id"] for t in resumed.store.load_turns()], ["1", "2"])
            self.assertEqual(resumed.store.load_ledger()["processed_turns"], 2)
            resumed.close()


class BrainIntegrationTest(unittest.TestCase):
    def test_host_init_mounts_engine(self):
        with tempfile.TemporaryDirectory(prefix="minutes-") as tmp:
            with mock.patch("host.brain.MINUTES_DIR", Path(tmp)), _isolated_db(tmp):
                brain = MeetingHost("sid", [{"title": "项目进展", "minutes": 5}], meeting_id="m1")
                self.assertIsNotNone(brain.minutes_engine)
                self.assertTrue(brain.minutes_engine.status()["enabled"])
                brain.minutes_engine.close()

    def test_on_final_returns_before_llm(self):
        fake = FakeLLM(['{"items":[]}'], delay=0.6)
        fake.release.clear()
        with tempfile.TemporaryDirectory(prefix="minutes-") as tmp:
            with mock.patch("host.brain.MINUTES_DIR", Path(tmp)), _isolated_db(tmp):
                brain = MeetingHost("sid", [{"title": "项目进展", "minutes": 5}], meeting_id="m1")
                brain.state = "discussing"
                engine = MinutesEngine(
                    meeting_id="m1", agenda=brain.agenda, root=tmp, llm=fake,
                    batch_size=4, max_calls_per_minute=10,
                )
                brain.minutes_engine = engine
                started = time.time()
                for i in range(1, 5):
                    brain.on_final(f"第{i}条项目进展的补充说明")
                self.assertLess(time.time() - started, 0.3)
                self.assertTrue(fake.entered.wait(2))
                fake.release.set()
                self.assertTrue(engine.flush_item("test", wait=True))
                self.assertEqual(engine.status()["llm_calls"], 1)
                engine.close()

    def test_structured_minutes_keep_legacy_sections(self):
        fake = FakeLLM([_payload([{
            "type": "decision", "text": "评审定在12月28日",
            "evidence": [{"turn_id": 1, "quote": "评审定在12月28日"}],
        }])])
        with tempfile.TemporaryDirectory(prefix="minutes-") as tmp:
            with mock.patch("host.brain.MINUTES_DIR", Path(tmp)), _isolated_db(tmp):
                brain = MeetingHost("sid", [{"title": "排期", "minutes": 3}], meeting_id="m1")
                brain.transcript = [{"t": time.time(), "text": "评审定在12月28日"}]
                brain.host_log = [{
                    "t": time.time(), "kind": "answer", "text": "评审在 12 月 28 日。",
                    "citations": [{"n": 1, "title": "排期", "section": "项目排期"}],
                }]
                brain.unresolved = [{"t": time.time(), "question": "合同金额是多少？",
                                     "reason": "no_evidence"}]
                brain.minutes_engine = MinutesEngine(
                    meeting_id="m1", agenda=brain.agenda, root=tmp, llm=fake,
                    batch_size=4, max_calls_per_minute=10,
                )
                brain.minutes_engine.ingest_final(
                    turn_id=1, text="评审定在12月28日", t=time.time(),
                    agenda_index=0, agenda_item={"index": 0, "title": "排期"},
                )
                brain.write_minutes()
                text = Path(brain.minutes_path).read_text(encoding="utf-8")
                self.assertIn("## 结论（decision）", text)
                self.assertIn("## 对话记录", text)
                self.assertIn("## 主持人动作", text)
                self.assertIn("## 资料依据", text)
                self.assertIn("排期 › 项目排期", text)
                self.assertIn("## 资料缺口", text)
                self.assertIn("评审定在12月28日", text)

    def test_close_failure_still_writes_legacy_minutes(self):
        class BrokenEngine:
            def __init__(self, markdown_path):
                self.markdown_path = markdown_path

            def finalize(self):
                raise RuntimeError("finalize failed")

            def write_minutes(self, context=None):
                raise RuntimeError("structured write failed")

        with tempfile.TemporaryDirectory(prefix="minutes-") as tmp:
            with mock.patch("host.brain.MINUTES_DIR", Path(tmp)), _isolated_db(tmp):
                brain = MeetingHost("sid", [{"title": "a", "minutes": 2}], meeting_id="m1")
                brain.state = "discussing"
                brain.speak = lambda *args, **kwargs: None
                brain.transcript = [{"t": time.time(), "text": "我们决定周四上线"}]
                brain.host_log = [{"t": time.time(), "kind": "closing", "text": "散会"}]
                brain.minutes_engine = BrokenEngine(Path(tmp) / "broken.md")
                brain.close_meeting()
                self.assertEqual(brain.state, "closed")
                text = Path(brain.minutes_path).read_text(encoding="utf-8")
                self.assertIn("## 对话记录", text)
                self.assertIn("## 主持人动作", text)
                self.assertIn("## 资料依据", text)
                self.assertIn("## 资料缺口", text)
                self.assertIn("结论与待办", text)

    def test_stop_twice_is_idempotent_and_writes_one_minutes_file(self):
        with tempfile.TemporaryDirectory(prefix="minutes-") as tmp, \
                mock.patch("host.brain.MINUTES_DIR", Path(tmp)), \
                mock.patch.dict("os.environ", {
                    "HOST_MINUTES_LLM": "0", "KB_ENABLED": "0",
                    "MEETING_DB": str(Path(tmp) / "meetings.db"),
                }):
            brain = MeetingHost("sid", [{"title": "项目进展", "minutes": 5}], meeting_id="m1")
            brain._post = lambda *args, **kwargs: None
            brain._wait_speaking_done = lambda sid, timeout=60: None
            brain.start()
            brain.on_final("我们决定周五上线")
            brain.stop()
            first = brain.minutes_path
            brain.stop()
            files = list(Path(tmp).glob("*.md"))
            self.assertEqual(len(files), 1)
            self.assertEqual(brain.minutes_path, first)
            self.assertEqual(Path(first).resolve(), files[0].resolve())
            self.assertEqual(brain.state, "closed")


if __name__ == "__main__":
    unittest.main()
