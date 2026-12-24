"""#251 收尾话术必须跟纪要实际内容一致：空会不许宣称「已整理结论和待办」。

复现：0 发言（transcript 为空、纪要五个分类全是「未识别到」）→ 收尾仍说
「已经把结论和待办整理到纪要里」。改后按本次实际产出分支，并保证有内容时
说清条数（结论/待办来自纪要同一份账本）。
"""
import os
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import host.brain as brain_module
from host.brain import HOST_ECHO_MARKERS, MeetingHost


class EmptyEngine:
    """Structured minutes stand-in: ledger empty, nothing pending."""

    def __init__(self, items=(), pending=0):
        self.items = list(items)
        self._pending_count = pending

    def status(self):
        return {"pending": self._pending_count, "items": len(self.items)}

    def flush_item(self, **kwargs):
        return True


class ClosingClaimTest(unittest.TestCase):
    def setUp(self):
        self._env = mock.patch.dict(os.environ, {
            "HOST_MINUTES_DISABLED": "1",
            "KB_ENABLED": "0",
            "HOST_STATE_RESUME": "0",
        })
        self._env.start()
        self.addCleanup(self._env.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.minutes_dir = Path(tmp.name)
        self._dir = mock.patch.object(brain_module, "MINUTES_DIR", self.minutes_dir)
        self._dir.start()
        self.addCleanup(self._dir.stop)
        # 1=第一条议程 收尾 1 条议程即可进 closing
        self._agenda = [{"title": "项目进展", "minutes": 1}]

    def _host(self, engine=None):
        host = MeetingHost("sid", self._agenda)
        host.state = "discussing"
        host.current = 0
        host.minutes_engine = engine
        host.spoken = []
        host.speak = lambda text, kind="host", interrupt=False, citations=None, turn=None, \
            display_text=None: host.spoken.append((kind, text))
        host._finalize_close = mock.Mock()          # 不写真纪要文件
        self.addCleanup(host.release_speech_worker)
        return host

    def _close(self, host):
        host.close_meeting(wait=False)
        # wait=False 的收尾驱动在后台等 flush 后再念收尾词；等它入 spoken。
        deadline = time.time() + 3
        while not host.spoken and time.time() < deadline:
            time.sleep(0.01)

    def _closing_line(self, host):
        self._close(host)
        kinds = [k for k, _t in host.spoken]
        self.assertEqual(kinds, ["closing"])
        return host.spoken[-1][1]

    def test_empty_meeting_does_not_claim_conclusions_and_actions(self):
        host = self._host(EmptyEngine())
        line = self._closing_line(host)
        self.assertNotIn("已经把结论和待办整理到纪要", line)
        self.assertIn("没有识别到结论或待办", line)
        self.assertIn("散会", line)

    def test_empty_meeting_without_structured_engine_is_honest_too(self):
        host = self._host(None)
        line = self._closing_line(host)
        self.assertNotIn("已经把结论和待办整理到纪要", line)
        self.assertIn("没有识别到结论或待办", line)

    def test_counts_come_from_the_minutes_ledger(self):
        engine = EmptyEngine(items=[{"type": "decision", "text": "联调验收定在周三"},
                                    {"type": "decision", "text": "上线时间不变"},
                                    {"type": "action", "text": "张工补验收报告"}])
        host = self._host(engine)
        line = self._closing_line(host)
        self.assertIn("2条结论", line)
        self.assertIn("1条待办", line)
        self.assertIn("纪要", line)

    def test_actions_only_are_named_as_actions(self):
        engine = EmptyEngine(items=[{"type": "action", "text": "张工补验收报告"}])
        host = self._host(engine)
        line = self._closing_line(host)
        self.assertIn("1条待办", line)
        self.assertNotIn("0条结论", line)

    def test_discussion_without_extracted_items_does_not_overclaim(self):
        # 有发言、但纪要没抽到结论/待办：不能说“已整理结论和待办”，也不能说空场。
        host = self._host(EmptyEngine())
        host.transcript = [{"t": 1.0, "text": "大家随便聊聊天气", "turn_id": "1"}]
        line = self._closing_line(host)
        self.assertNotIn("已经把结论和待办整理到纪要", line)
        self.assertIn("没有识别到明确的结论或待办", line)
        self.assertNotIn("空场", line)

    def test_structured_risk_only_meeting_uses_a_soft_claim(self):
        engine = EmptyEngine(items=[{"type": "risk", "text": "卡 6 偶发 507034"}])
        host = self._host(engine)
        line = self._closing_line(host)
        self.assertNotIn("已经把结论和待办整理到纪要", line)
        self.assertIn("纪要", line)
        self.assertIn("散会", line)

    def test_custom_event_closing_script_still_wins(self):
        host = self._host(EmptyEngine())
        host.event = {"closing": "今天的会议到这里，散会。"}
        line = self._closing_line(host)
        self.assertEqual(line, "今天的会议到这里，散会。")

    def test_generated_closing_lines_are_echo_guarded(self):
        for line in self._every_variant():
            with self.subTest(line=line):
                self.assertTrue(any(marker in line for marker in HOST_ECHO_MARKERS), line)

    def _every_variant(self):
        yield self._closing_line(self._host(EmptyEngine()))
        yield self._closing_line(self._host(EmptyEngine(
            items=[{"type": "decision", "text": "a"}, {"type": "action", "text": "b"}])))
        yield self._closing_line(self._host(EmptyEngine(
            items=[{"type": "risk", "text": "r"}])))
        host = self._host(EmptyEngine())
        host.transcript = [{"t": 1.0, "text": "随便聊聊", "turn_id": "1"}]
        yield self._closing_line(host)


if __name__ == "__main__":
    unittest.main()
