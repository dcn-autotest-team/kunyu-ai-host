"""Real-Magpie minutes E2E and LLM failure fallback.

The real test is skipped when local Magpie or the configured model is missing.
Failure-path tests monkeypatch the LLM, so they never touch the network.
"""
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from host.brain import MeetingHost
from host.minutes import schema
from host.minutes.engine import MinutesEngine
from scripts.run_minutes_e2e import DEFAULT_BASE_URL, DEFAULT_MODEL, RecordingLLM, magpie_status
from scripts.run_minutes_e2e import validate_document

REAL_TURNS = [
    (1, "今天是 2026 年 12 月 4 日，V2.3 启动会开始。"),
    (2, "V2.2 上季度验收，客户满意度 92%。"),
    (3, "实时字幕延迟目标建议 800 毫秒以内。"),
    (4, "我确认，V2.3 字幕延迟目标就定 800 毫秒。"),
    (5, "纪要字段由张伟负责在 12 月 10 日前输出文档。"),
    (6, "李娜负责在 12 月 12 日前整理客户资料清单。"),
    (7, "客户资料里有扫描件，OCR 质量可能不稳定。"),
    (8, "如果识别准确率不到 85%，知识库回答可信度会受影响。"),
    (9, "我们决定 OCR 验收线按 85%。"),
    (10, "硬件预算 18 万，GPU 服务器报价 16.8 万。"),
    (11, "机柜和网络设备还要 2.5 万，已经超过 18 万。"),
    (12, "硬件采购最终金额和供应商定了吗？"),
    (13, "还没定，等采购 12 月 8 日报价。"),
    (14, "客户验收参会人名单确认了吗？"),
    (15, "还没确认，客户 12 月 11 日给名单。"),
    (16, "12 月 20 日内部演示，王强负责组织。"),
    (17, "下次周会定在 12 月 11 日上午十点。"),
    (18, "好，会后把待办整理成纪要发群里。"),
]


class FakeLLM:
    def __init__(self, response):
        self.response = response
        self.calls = 0

    def __call__(self, messages, max_tokens=600, timeout=10):
        self.calls += 1
        return self.response


def _engine(root, llm, turns, **kwargs):
    engine = MinutesEngine(
        meeting_id="minutes-real-test",
        agenda=[{"index": 0, "title": "项目进展"}],
        root=root,
        llm=llm,
        llm_enabled=True,
        batch_size=len(turns),
        timeout=12,
        max_tokens=kwargs.pop("max_tokens", 800),
        max_calls_per_minute=100,
        # These cases assert one deterministic call per batch; the production
        # .env enables long-batch mode with a 60-turn minimum, which would skip
        # the call in an 18-turn fixture.
        long_batch=kwargs.pop("long_batch", False),
        **kwargs,
    )
    for turn_id, text in turns:
        engine.ingest_final(
            turn_id=turn_id,
            text=text,
            t=1796000000 + turn_id * 15,
            agenda_index=0,
            agenda_item={"index": 0, "title": "项目进展"},
        )
    return engine


class MagpieProbeMixin:
    @classmethod
    def setUpClass(cls):
        if os.getenv("KUNYU_REAL_LLM_TEST", "0").strip().lower() not in ("1", "true", "yes"):
            raise unittest.SkipTest(
                "live LLM minutes E2E is opt-in; set KUNYU_REAL_LLM_TEST=1")
        status = magpie_status(DEFAULT_BASE_URL, DEFAULT_MODEL, timeout=2.0)
        if not status.get("reachable"):
            raise unittest.SkipTest(f"Magpie unreachable: {status.get('error')}")
        if not status.get("model_available"):
            raise unittest.SkipTest(f"model {DEFAULT_MODEL} not served by Magpie")


class RealMagpieMinutesTest(MagpieProbeMixin, unittest.TestCase):
    def test_real_extract_and_write_minutes(self):
        started = time.perf_counter()
        llm = RecordingLLM(DEFAULT_BASE_URL, DEFAULT_MODEL, clock_origin=started, timeout=20)
        with tempfile.TemporaryDirectory(prefix="minutes-real-") as tmp:
            engine = _engine(tmp, llm, REAL_TURNS)
            self.assertTrue(engine.flush_item("real-test", wait=True, timeout=60))
            result = engine.write_minutes(context={
                "meeting": {"title_time": "2026-12-04 09:30"},
                "agenda": [{"title": "项目进展", "minutes": 20}],
                "sections": {},
            })
            self.assertTrue(result["ok"], result)
            self.assertGreaterEqual(engine.llm_calls, 1)
            self.assertEqual(engine.llm_failures, 0)
            self.assertEqual(len(llm.records), 1)
            record = llm.records[0]
            self.assertTrue(record["ok"], record)
            self.assertGreater(record["llm_ms"], 0)
            doc = engine.store.load_minutes()
            validation = validate_document(doc, REAL_TURNS)
            self.assertTrue(validation["passed"], validation)
            self.assertEqual(doc["llm"]["calls"], 1)
            self.assertFalse(doc["fallback"])
            self.assertTrue(doc["items"])
            text = Path(result["path"]).read_text(encoding="utf-8")
            for heading in ("## 结论（decision）", "## 待办（action）", "## 风险（risk）",
                            "## 待确认（open_question）", "## 对话记录",
                            "## 主持人动作", "## 资料依据", "## 资料缺口（待补）"):
                self.assertIn(heading, text)


class QuoteNormalizationTest(unittest.TestCase):
    def test_ascii_quote_maps_back_to_verbatim_source(self):
        source = "客户资料里有一部分是扫描件，识别质量可能不稳定，这是个风险。"
        evidence = schema.normalize_evidence(
            [{"turn_id": "#1", "quote": "有一部分是扫描件,识别质量可能不稳定"}],
            {"1": {"turn_id": 1, "t": 1.0, "text": source}},
        )
        self.assertEqual(len(evidence), 1)
        self.assertEqual(evidence[0]["quote"], "有一部分是扫描件，识别质量可能不稳定")
        self.assertIn(evidence[0]["quote"], source)
        self.assertEqual(evidence[0]["turn_id"], 1)


class FallbackPathTest(unittest.TestCase):
    TURNS = [
        (1, "我们决定12月20日上线。"),
        (2, "张伟负责跟进接口联调，周三前完成。"),
        (3, "联调排期可能来不及，这是个风险。"),
        (4, "预算金额谁来确认？"),
    ]

    def _run_brain(self, response):
        with tempfile.TemporaryDirectory(prefix="minutes-fallback-") as tmp:
            with mock.patch("host.brain.MINUTES_DIR", Path(tmp)):
                brain = MeetingHost("sid", [{"title": "项目进展", "minutes": 5}],
                                    meeting_id="m1")
                brain.state = "discussing"
                brain.transcript = [{"t": 1796000000 + tid, "text": text}
                                    for tid, text in self.TURNS]
                brain.host_log = [{
                    "t": time.time(), "kind": "answer", "text": "上线时间待定。",
                    "citations": [{"n": 1, "title": "排期", "section": "项目排期"}],
                }]
                brain.unresolved = [{"t": time.time(), "question": "合同金额是多少？",
                                     "reason": "no_evidence"}]
                llm = FakeLLM(response)
                engine = _engine(tmp, llm, self.TURNS)
                brain.minutes_engine = engine
                self.assertTrue(engine.flush_item("fallback-test", wait=True))
                self.assertEqual(llm.calls, 1)
                self.assertGreaterEqual(engine.llm_failures, 1)
                self.assertIn(engine.last_mode, ("local",))
                self.assertTrue(engine.items)
                brain.write_minutes()
                text = Path(brain.minutes_path).read_text(encoding="utf-8")
                for heading in ("## 结论（decision）", "## 待办（action）", "## 风险（risk）",
                                "## 待确认（open_question）", "## 对话记录",
                                "## 主持人动作", "## 资料依据", "## 资料缺口（待补）"):
                    self.assertIn(heading, text)
                self.assertIn("LLM 抽取曾失败，已使用本地规则回退", text)
                self.assertIn("张伟", text)
                self.assertIn("周三", text)
                engine.close()

    def test_non_json_response_falls_back_to_local(self):
        self._run_brain("抱歉，我无法输出结构化 JSON。")

    def test_empty_response_falls_back_to_local(self):
        self._run_brain("")


if __name__ == "__main__":
    unittest.main()
