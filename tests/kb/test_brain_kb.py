"""Brain integration: citations, refusal bookkeeping, minutes sections."""
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from host.brain import MeetingHost
from host.kb.answer import AnswerResult


def _host_for_question():
    host = MeetingHost.__new__(MeetingHost)
    host.meeting_id = "m1"
    host.kb = object()
    host.transcript = [{"t": 1.0, "text": "上一个议题是报价"}]
    host.unresolved = []
    host._lock = __import__("threading").Lock()
    host.spoken = []
    host.event = {}
    host._muted = False
    host._standby = False
    host._speech_rewrite_cache = {}
    host._rewrite_for_speech = lambda text: text
    host.speak = lambda text, kind="host", interrupt=False, citations=None, turn=None, display_text=None: host.spoken.append(
        (text, kind, citations)
    )
    return host


class BrainKbTest(unittest.TestCase):
    def test_answer_passes_citations_to_speak(self):
        host = _host_for_question()
        result = AnswerResult(
            text="评审在 12 月 28 日。",
            citations=[{"n": 1, "chunk_id": "c1", "title": "排期", "section": "项目排期"}],
        )
        with mock.patch("host.brain.answer_with_kb", return_value=result):
            host.answer_question("评审是哪天？")
        self.assertEqual(host.spoken[-1][0], "评审在 12 月 28 日。")
        self.assertEqual(host.spoken[-1][2][0]["title"], "排期")
        self.assertEqual(host.unresolved, [])

    def test_refused_answer_is_recorded(self):
        host = _host_for_question()
        result = AnswerResult(text="资料里没有提到，我先记下来。", refused=True, error="no_evidence")
        with mock.patch("host.brain.answer_with_kb", return_value=result):
            host.answer_question("合同金额是多少？")
        self.assertEqual(len(host.unresolved), 1)
        self.assertEqual(host.unresolved[0]["question"], "合同金额是多少？")

    def test_build_in_progress_is_spoken_without_common_sense_fallback(self):
        host = _host_for_question()
        result = AnswerResult(text="资料还在解析中，等解析完成再问这个问题。",
                              refused=True, error="build_in_progress")
        with mock.patch("host.brain.answer_with_kb", return_value=result):
            host.answer_question("评审时间是什么时候？")
        self.assertEqual(host.spoken[-1][0], result.text)
        self.assertEqual(host.unresolved, [])

    def test_minutes_include_sources_and_gaps(self):
        host = MeetingHost.__new__(MeetingHost)
        host.agenda = [{"title": "排期", "minutes": 3, "status": "done"}]
        host.transcript = [{"t": time.time(), "text": "评审定在 12 月 28 日"}]
        host.host_log = [{
            "t": time.time(), "kind": "answer", "text": "评审在 12 月 28 日。",
            "citations": [{"n": 1, "chunk_id": "c1", "title": "排期", "section": "项目排期"}],
        }]
        host.unresolved = [{"t": time.time(), "question": "合同金额是多少？", "reason": "no_evidence"}]
        host.minutes_path = ""
        host.error = None
        host._finalize_lock = __import__("threading").RLock()
        host._minutes_written = False
        host._close_finalized = False
        with tempfile.TemporaryDirectory(prefix="kb-minutes-") as tmp:
            with mock.patch("host.brain.MINUTES_DIR", Path(tmp)):
                host.write_minutes()
            text = Path(host.minutes_path).read_text(encoding="utf-8")
        self.assertIn("## 资料依据", text)
        self.assertIn("排期 › 项目排期", text)
        self.assertIn("## 资料缺口", text)
        self.assertIn("合同金额是多少？", text)


if __name__ == "__main__":
    unittest.main()
