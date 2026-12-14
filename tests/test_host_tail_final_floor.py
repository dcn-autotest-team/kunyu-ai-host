"""#244 收音结束后到达的最后一句不能静默丢弃。

复现（单元级，不用真 ASR）：终句被 brain 接受 → 答案排进 ANSWER_WORKER →
同句尾 partial（或采集停止后的收尾 partial）把 `_turn_id` 顶掉 →
答案执行时 `_has_floor` 为假 → 不回答也不记任何动作。

改后：终句的有效性按「最近一次被接受的 final」判定，partial churn 不再吞答案；
但更新的 final（新一句话）、操作员打断、议程切换仍然作废旧答案。
"""
import os
import types
import time
import unittest
from unittest import mock

import host.brain as brain_module
from host.brain import MeetingHost
from host.kb.answer import AnswerResult


class TailFinalFloorTest(unittest.TestCase):
    def setUp(self):
        self._env = patch_dict(os.environ, {
            "HOST_MINUTES_DISABLED": "1",
            "KB_ENABLED": "0",
            "HOST_STATE_RESUME": "0",
        })
        self.pending = []

    def _host(self, agenda=None):
        host = MeetingHost("sid", agenda or [{"title": "联调验收", "minutes": 2}])
        host.state = "discussing"
        host.item_started_at = time.time()
        host.spoken = []
        host.speak = lambda text, kind="host", interrupt=False, citations=None, turn=None, \
            display_text=None: host.spoken.append((kind, text, turn))
        host.addCleanup = None
        self.addCleanup(host.release_speech_worker)
        return host

    def _defer_answers(self, host):
        """把 ANSWER_WORKER 提交的任务截下来，由测试决定何时执行。"""
        host.kb = object()
        real = brain_module.ANSWER_WORKER.submit
        submit = mock.patch.object(
            brain_module.ANSWER_WORKER, "submit",
            side_effect=lambda fn, *a: self.pending.append((fn, a)))
        submit.start()
        self.addCleanup(submit.stop)
        self.addCleanup(lambda: setattr(brain_module.ANSWER_WORKER, "submit", real))
        return host

    def _answer(self, text="联调验收定在周三下午三点，负责人是张工。"):
        result = AnswerResult(text=text, citations=[
            {"n": 1, "chunk_id": "manual-000", "title": "资料卡", "section": "联调验收"}])
        return mock.patch("host.brain.answer_with_kb", return_value=result)

    def test_tail_partial_after_final_does_not_swallow_the_answer(self):
        # 改前：_turn_id 被同句尾 partial 顶掉，答案直接静默返回，host_log 只有 opening。
        host = self._defer_answers(self._host())
        with self._answer():
            host.on_final("鲲语，联调验收定在什么时候？")
            host.on_delta("联调验收定在什么时候")      # 同一句的迟到 partial
            self.assertEqual(len(self.pending), 1)
            self.pending[0][0](*self.pending[0][1])
        self.assertEqual([k for k, _t, _turn in host.spoken], ["answer"])
        self.assertEqual(host.unresolved, [])

    def test_answer_still_plays_when_audio_has_stopped(self):
        # 输入已停（wav_completed / running=false）对 brain 不可见，终句必须照答。
        host = self._defer_answers(self._host())
        with self._answer():
            host.on_final("鲲语，联调验收定在什么时候？")
            host.on_delta("联调验收定在什么时候")
            host.on_delta("联调验收定在什么时候？")     # 收尾 flush 又推了一次 partial
            self.pending[0][0](*self.pending[0][1])
        self.assertEqual(host.spoken[-1][0], "answer")

    def test_a_newer_final_still_invalidates_the_stale_answer(self):
        host = self._defer_answers(self._host())
        with self._answer():
            host.on_final("鲲语，联调验收定在什么时候？")
            host.on_final("鲲语，材料谁准备？")          # 更新的一句
            self.pending[0][0](*self.pending[0][1])     # 旧答案
            self.pending[1][0](*self.pending[1][1])
        self.assertEqual([t for _k, t, _turn in host.spoken],
                         ["联调验收定在周三下午三点，负责人是张工。"])

    def test_operator_interrupt_invalidates_a_pending_answer(self):
        host = self._defer_answers(self._host())
        host._post = mock.Mock()
        with self._answer():
            host.on_final("鲲语，联调验收定在什么时候？")
            host.interrupt()
            self.pending[0][0](*self.pending[0][1])
        self.assertEqual(host.spoken, [])

    def test_closing_meeting_invalidates_a_pending_answer(self):
        host = self._defer_answers(self._host())
        with self._answer():
            host.on_final("鲲语，联调验收定在什么时候？")
            host.state = "closing"
            self.pending[0][0](*self.pending[0][1])
        self.assertEqual(host.spoken, [])

    def test_final_still_accepts_transcript_before_the_answer_check(self):
        # 转写与纪要摄取不受答案有效性影响：终句一定进 transcript。
        host = self._host()
        host.state = "discussing"
        host.on_final("鲲语，联调验收定在什么时候？")
        self.assertEqual([x["text"] for x in host.transcript], ["鲲语，联调验收定在什么时候？"])

    def test_only_answer_lines_get_the_tail_partial_grace(self):
        # 待播的“还有补充吗”（prompt）仍要被新 partial 取消：真的有人接话，
        # 主持人不能抢着说完（tests/test_brain_rules.py 的旧规矩）。
        host = self._host()
        host.state = "discussing"
        host.on_final("我说完了。")
        prompt_kind, _text, prompt_turn = host.spoken[-1]
        self.assertEqual(prompt_kind, "prompt")
        host.on_delta("我还想补充一点")
        self.assertFalse(host._has_floor(prompt_turn, "prompt"))
        self.assertTrue(host._has_floor(prompt_turn, "answer"))

    def test_queued_answer_still_reaches_the_speaker_after_a_tail_partial(self):
        # 完整链路：答案进 say 队列 → 尾巴 partial 顶掉 _turn_id → say worker
        # 仍要把 /human 发出去（否则现场就是“转写有、声音没有”）。
        host = self._host()
        host._post = mock.Mock()
        with mock.patch.object(brain_module.ANSWER_WORKER, "submit",
                               side_effect=lambda fn, *a: None), \
                mock.patch.object(brain_module, "SETTLE_SECONDS", 0.01), \
                mock.patch.object(brain_module, "NO_START_GIVE_UP_SECONDS", 0.05), \
                mock.patch.object(brain_module, "POLL_INTERVAL_SECONDS", 0.01), \
                mock.patch.object(brain_module, "TURN_GAP", 0.01), \
                mock.patch.object(brain_module, "local_post",
                                  side_effect=lambda *a, **k: types.SimpleNamespace(
                                      json=lambda: {"code": 0, "data": False})):
            host.on_final("鲲语，联调验收定在什么时候？")
            turn = host._last_final_turn
            host.on_delta("联调验收定在什么时候")
            host.speak = MeetingHost.speak.__get__(host, MeetingHost)
            host.speak("联调验收定在周三下午三点 [资料1]。", kind="answer", turn=turn,
                       citations=[{"n": 1, "title": "资料卡"}])
            host._say_queue.join()
        self.assertEqual([c[0][0] for c in host._post.call_args_list], ["/human"])
        self.assertTrue(any(x.get("kind") == "answer" and x.get("citations")
                            for x in host.host_log), host.host_log)


def patch_dict(env, values):
    return mock.patch.dict(env, values)


if __name__ == "__main__":
    unittest.main()
