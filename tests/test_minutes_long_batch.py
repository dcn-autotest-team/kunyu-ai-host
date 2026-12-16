"""Long-batch structured minutes: call count, attribution, fallback, dedup.

These tests are fully offline: a scripted fake LLM, a temporary SQLite DB,
and no audio/WebRTC. They run against the patched host/minutes tree.
"""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from host.minutes.engine import MinutesEngine


def _payload(items):
    return json.dumps({"items": items}, ensure_ascii=False)


class ScriptedLLM:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = 0
        self.messages = []

    def __call__(self, messages, max_tokens=600, timeout=10):
        self.calls += 1
        self.messages.append(messages)
        if not self.responses:
            return '{"items":[]}'
        value = self.responses.pop(0)
        if isinstance(value, Exception):
            raise value
        return value


def _engine(tmp, llm, agenda, **kwargs):
    # 套件级 MEETING_DB 会让各用例共享一行（#511 同 meeting_id+同秒判重）。
    with mock.patch.dict(os.environ, {"MEETING_DB": str(Path(tmp) / "meetings.db")}):
        return MinutesEngine(
            meeting_id="m1",
            agenda=agenda,
            root=tmp,
            llm=llm,
            long_batch=True,
            batch_seconds=0,
            max_calls_per_minute=10,
            max_failures=3,
            max_items=kwargs.pop("max_items", 24),
            max_tokens=kwargs.pop("max_tokens", 2000),
            timeout=kwargs.pop("timeout", 30),
            **kwargs,
        )


def _ingest(engine, rows):
    for turn_id, text, agenda_index, title in rows:
        engine.ingest_final(
            turn_id=turn_id, text=text, t=1700000000 + turn_id,
            agenda_index=agenda_index,
            agenda_item={"index": agenda_index, "title": title},
        )


class LongBatchTest(unittest.TestCase):
    def test_420_turns_use_three_calls(self):
        agenda = [
            {"title": "范围", "minutes": 10},
            {"title": "排期", "minutes": 10},
            {"title": "风险", "minutes": 10},
        ]
        rows = []
        for i in range(1, 421):
            index = 0 if i <= 140 else (1 if i <= 280 else 2)
            rows.append((i, f"第{i}条发言，讨论事项{i % 7}", index,
                         agenda[index]["title"]))
        with tempfile.TemporaryDirectory(prefix="long-") as tmp:
            llm = ScriptedLLM([])
            engine = _engine(tmp, llm, agenda, batch_size=180)
            _ingest(engine, rows)
            self.assertTrue(engine.flush_item("test", wait=True))
            self.assertTrue(engine.finalize())
            self.assertEqual(llm.calls, 3)
            self.assertEqual(engine.llm_calls, 3)
            system = llm.messages[0][0]["content"]
            self.assertIn("最多输出 24 条", system)
            engine.close()

    def test_cross_agenda_attribution_and_bad_quote_drop(self):
        agenda = [{"title": "范围", "minutes": 5}, {"title": "排期", "minutes": 5}]
        rows = [
            (1, "我们决定采用方案A", 0, "范围"),
            (2, "方案A下周上线", 0, "范围"),
            (3, "范围就先这样", 0, "范围"),
            (4, "张伟负责跟进方案B", 1, "排期"),
            (5, "方案B周三评审", 1, "排期"),
            (6, "大家同意方案B", 1, "排期"),
        ]
        response = _payload([
            {"type": "decision", "text": "采用方案A",
             "evidence": [{"turn_id": 1, "quote": "我们决定采用方案A"}]},
            {"type": "action", "text": "张伟跟进方案B", "owner": "张伟",
             "evidence": [{"turn_id": 4, "quote": "张伟负责跟进方案B"}]},
            {"type": "action", "text": "伪造条目", "owner": "张伟",
             "evidence": [{"turn_id": 2, "quote": "这句话不在原文里"}]},
        ])
        with tempfile.TemporaryDirectory(prefix="long-") as tmp:
            llm = ScriptedLLM([response])
            engine = _engine(tmp, llm, agenda, batch_size=6, max_items=8)
            _ingest(engine, rows)
            self.assertTrue(engine.flush_item("test", wait=True))
            self.assertTrue(engine.finalize())
            self.assertEqual(engine.llm_calls, 1)
            self.assertEqual(len(engine.items), 2)
            self.assertEqual(engine.dropped, 1)
            decision = next(x for x in engine.items if x["type"] == "decision")
            action = next(x for x in engine.items if x["type"] == "action")
            self.assertEqual(decision["agenda_index"], 0)
            self.assertEqual(decision["agenda_title"], "范围")
            self.assertEqual(action["agenda_index"], 1)
            self.assertEqual(action["agenda_title"], "排期")
            # multi-agenda prompt carries per-turn labels
            user = llm.messages[0][1]["content"]
            self.assertIn("[#1][范围]", user)
            self.assertIn("[#4][排期]", user)
            engine.close()

    def test_one_chunk_failure_falls_back_to_local_and_next_chunk_retries(self):
        agenda = [{"title": "项目", "minutes": 5}]
        rows = [
            (1, "张伟负责跟进接口", 0, "项目"),
            (2, "周三前完成", 0, "项目"),
            (3, "我们决定周四评审", 0, "项目"),
            (4, "李娜负责通知客户", 0, "项目"),
        ]
        good = _payload([{
            "type": "decision", "text": "周四评审",
            "evidence": [{"turn_id": 3, "quote": "我们决定周四评审"}],
        }])
        with tempfile.TemporaryDirectory(prefix="long-") as tmp:
            llm = ScriptedLLM([RuntimeError("llm down"), good])
            engine = _engine(tmp, llm, agenda, batch_size=2)
            _ingest(engine, rows)
            self.assertTrue(engine.flush_item("test", wait=True))
            self.assertTrue(engine.finalize())
            self.assertEqual(engine.llm_calls, 2)
            self.assertGreaterEqual(engine.llm_failures, 1)
            self.assertTrue(any(x["text"] == "张伟负责跟进接口" for x in engine.items))
            self.assertTrue(any(x["text"] == "周四评审" for x in engine.items))
            engine.close()

    def test_same_item_across_chunks_merges_and_prompt_has_known_items(self):
        agenda = [{"title": "范围", "minutes": 5}, {"title": "排期", "minutes": 5}]
        rows = [
            (1, "张伟负责跟进接口", 0, "范围"),
            (2, "接口下周联调", 0, "范围"),
            (3, "张伟继续跟进接口", 1, "排期"),
            (4, "联调改到周四", 1, "排期"),
        ]
        first = _payload([{
            "type": "action", "text": "张伟跟进接口", "owner": "张伟",
            "evidence": [{"turn_id": 1, "quote": "张伟负责跟进接口"}],
        }])
        second = _payload([{
            "type": "action", "text": "张伟跟进接口", "owner": "张伟",
            "evidence": [{"turn_id": 3, "quote": "张伟继续跟进接口"}],
        }])
        with tempfile.TemporaryDirectory(prefix="long-") as tmp:
            llm = ScriptedLLM([first, second])
            engine = _engine(tmp, llm, agenda, batch_size=2)
            _ingest(engine, rows)
            self.assertTrue(engine.flush_item("test", wait=True))
            self.assertTrue(engine.finalize())
            self.assertEqual(engine.llm_calls, 2)
            self.assertEqual(len(engine.items), 1)
            self.assertEqual(len(engine.items[0]["evidence"]), 2)
            second_user = llm.messages[1][1]["content"]
            self.assertIn("已抽取条目", second_user)
            self.assertIn("- action:张伟跟进接口", second_user)
            engine.close()


if __name__ == "__main__":
    unittest.main()
