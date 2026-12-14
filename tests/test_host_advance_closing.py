"""#243 收尾阶段再点「推进」不能打断送别词，也不能假装成功。

复现：单项议程 → 第一次 advance 进 closing 并播送别词 → 收尾播报期间再 advance。
改前：advance 无条件先 interrupt()，正在播的送别词被掐掉，`_finalize_close`
看到队列空/不说话就立刻置 closed，host_log 末尾多一条 `interrupt:（已停止播报）`。
改后：closing/closed 期间的推进被拒（返回原因串 + 一条可见的 advance 记录），
送别词继续播；议程指针停在最后一项，不越界成 agendaN。
"""
import os
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from host.brain import MeetingHost


class ClosingAdvanceTest(unittest.TestCase):
    def setUp(self):
        self._env = patch.dict(os.environ, {
            "HOST_MINUTES_DISABLED": "1",
            "KB_ENABLED": "0",
            "HOST_STATE_RESUME": "0",
        })
        self._env.start()
        self.addCleanup(self._env.stop)

    def _host(self, agenda=None):
        host = MeetingHost("sid", agenda or [{"title": "收尾项", "minutes": 1}])
        host.state = "discussing"
        host.item_started_at = time.time()
        host._post = Mock()
        host.addCleanup = None
        self.addCleanup(host.release_speech_worker)
        return host

    def _closing(self, host):
        """把会议推进到「收尾播报中」：送别词已发出、还没落定。"""
        host.state = "closing"
        host._closing = True
        host._speaking = True

    def test_advance_during_closing_does_not_interrupt_the_farewell(self):
        host = self._host()
        self._closing(host)
        before = list(host.host_log)
        host.advance("operator")
        # 送别词不能被掐：没有 /interrupt_talk，也没有 interrupt 记录。
        host._post.assert_not_called()
        self.assertTrue(host._speaking)
        self.assertEqual(host.state, "closing")
        interrupted = [x for x in host.host_log[len(before):] if x.get("kind") == "interrupt"]
        self.assertEqual(interrupted, [])
        self.assertEqual(host.transcript, [])

    def test_advance_during_closing_reports_a_refusal_and_is_visible(self):
        host = self._host()
        self._closing(host)
        refused = host.advance("operator")
        self.assertEqual(refused, "closing")
        notes = [x for x in host.host_log if x.get("kind") == "advance"]
        self.assertEqual(len(notes), 1)
        self.assertIn("收尾", notes[0]["text"])
        # 连点两下也只记一条，不刷屏。
        host.advance("operator")
        self.assertEqual(len([x for x in host.host_log if x.get("kind") == "advance"]), 1)

    def test_advance_after_close_is_refused_without_touching_anything(self):
        host = self._host()
        host.state = "closed"
        host._closing = False
        self.assertEqual(host.advance("operator"), "closed")
        host._post.assert_not_called()
        self.assertEqual(host.state, "closed")

    def test_advance_on_last_item_keeps_pointer_inside_the_agenda(self):
        host = self._host()
        host.speak = Mock()
        host.close_meeting = Mock()
        host.advance("operator")
        self.assertEqual(host.agenda[0]["status"], "done")
        self.assertEqual(host.current, 0)      # 不许越界成 len(agenda) == 1
        status = host.status()
        self.assertIsNone(status["next"])
        self.assertEqual(status["current"], 0)
        host.close_meeting.assert_called_once()

    def test_advance_during_discussion_still_preempts_a_long_answer(self):
        # 旧行为保留：讨论中推进仍先停掉正在播的长回答，否则换项台词要排队整句。
        host = self._host([{"title": "a", "minutes": 1}, {"title": "b", "minutes": 1}])
        host.speak = Mock()
        host._speaking = True
        host.advance("operator")
        host._post.assert_called_once()
        self.assertEqual([x.get("kind") for x in host.host_log if x.get("kind") == "interrupt"],
                         ["interrupt"])
        self.assertEqual(host.current, 1)
        self.assertEqual(host.agenda[1]["status"], "active")


if __name__ == "__main__":
    unittest.main()
