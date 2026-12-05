"""FloorState 单测：fake clock，无网络、无 sleep。"""
import sys
import threading
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from host.floor import (  # noqa: E402
    FALSE_INTERRUPT_TIMEOUT,
    Playout,
    Turn,
    FloorState,
)

# 约 41 个字，按 5 字/秒估算整句 8.2s：首 1.0s、尾 1.0s 保护区之外有足够空间。
LONG_TEXT = "各位好，我是本次会议的主持鲲语。今天有三项议程：排期、风险、收尾。现在开始第一项。"


class FakeClock:
    def __init__(self, t: float = 0.0):
        self.t = float(t)

    def __call__(self) -> float:
        return self.t

    def advance(self, dt: float) -> float:
        self.t += dt
        return self.t


class FloorTestBase(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.floor = FloorState(clock=self.clock, chars_per_second=5.0)

    def pause_floor(self, begin: float = 0.0, first: float = 1.4,
                    second: float = 1.9, text: str = LONG_TEXT) -> FloorState:
        self.floor.begin_speech(text, now=begin)
        self.floor.on_voice_activity(True, now=first)
        self.floor.on_voice_activity(True, now=second)
        return self.floor


class VoiceInterruptionTest(FloorTestBase):
    def test_voice_half_second_pauses_without_destroying_line(self):
        f = self.pause_floor()  # 1.4 -> 1.9 = 0.5s
        self.assertIs(f.playout, Playout.PAUSED)
        self.assertIs(f.turn, Turn.WAITING)
        self.assertEqual(f.pause_deadline, 1.9 + FALSE_INTERRUPT_TIMEOUT)
        self.assertEqual(f.resume_text(), LONG_TEXT[4:])  # 第一个完整分句“各位好，”之后
        self.assertTrue(len(f.resume_text()) < len(LONG_TEXT))

    def test_voice_shorter_than_half_second_does_not_pause(self):
        f = self.floor
        f.begin_speech(LONG_TEXT, now=0.0)
        f.on_voice_activity(True, now=1.4)
        f.on_voice_activity(True, now=1.8)  # 0.4s
        self.assertIs(f.playout, Playout.SPEAKING)
        self.assertIs(f.turn, Turn.THINKING)
        self.assertIsNone(f.pause_deadline)

    def test_silence_resets_voice_run(self):
        f = self.floor
        f.begin_speech(LONG_TEXT, now=0.0)
        for onset, end in ((1.4, 1.6), (1.8, 2.0), (2.2, 2.4)):
            f.on_voice_activity(True, now=onset)
            f.on_voice_activity(False, now=end)
        self.assertIs(f.playout, Playout.SPEAKING)

    def test_explicit_voice_run_pauses(self):
        f = self.floor
        f.begin_speech(LONG_TEXT, now=0.0)
        self.assertTrue(f.on_voice_run(0.5, now=2.0))
        self.assertIs(f.playout, Playout.PAUSED)
        self.assertEqual(f.pause_deadline, 2.0 + FALSE_INTERRUPT_TIMEOUT)


class PauseResumeTest(FloorTestBase):
    def test_resumes_after_two_seconds_without_substantive_final(self):
        f = self.pause_floor()
        deadline = f.pause_deadline
        self.assertFalse(f.tick(now=deadline - 0.01))
        self.assertIs(f.playout, Playout.PAUSED)
        self.assertTrue(f.tick(now=deadline))
        self.assertIs(f.playout, Playout.RESUMING)
        self.assertIs(f.turn, Turn.THINKING)
        self.assertIsNone(f.pause_deadline)
        remaining = f.resume_text()
        self.assertEqual(remaining, LONG_TEXT[4:])
        self.assertFalse(remaining.startswith("各位好"))

    def test_backchannel_keeps_waiting_with_same_deadline(self):
        f = self.pause_floor()
        deadline = f.pause_deadline
        self.assertFalse(f.on_final("嗯，对。", now=2.4))
        self.assertIs(f.playout, Playout.PAUSED)
        self.assertIs(f.turn, Turn.WAITING)
        self.assertEqual(f.pause_deadline, deadline)
        self.assertEqual(f.last_final_outcome, "backchannel_kept")
        # 停顿到点仍按原 deadline 续播
        self.assertTrue(f.tick(now=deadline))

    def test_short_follow_up_question_yields_instead_of_waiting(self):
        f = self.pause_floor()
        self.assertTrue(f.on_final("然后呢", now=2.4))
        self.assertIs(f.playout, Playout.IDLE)
        self.assertIs(f.turn, Turn.YIELDED)

    def test_substantive_final_during_pause_cancels_resume(self):
        f = self.pause_floor()
        self.assertTrue(f.on_final("我先补充一个风险点，联调排期可能来不及。", now=2.5))
        self.assertIs(f.playout, Playout.IDLE)
        self.assertIs(f.turn, Turn.YIELDED)
        self.assertIsNone(f.pause_deadline)
        self.assertEqual(f.resume_text(), "")
        self.assertFalse(f.tick(now=10.0))
        self.assertEqual(f.playout, Playout.IDLE)

    def test_second_pause_is_idempotent(self):
        f = self.pause_floor()
        deadline = f.pause_deadline
        self.assertFalse(f.pause(now=2.2))
        self.assertEqual(f.pause_deadline, deadline)
        self.assertEqual(
            len([x for x in f.transitions if x["reason"] == "voice_interrupt"]), 1)

    def test_finish_resets_but_keeps_yielded_turn(self):
        f = self.pause_floor()
        f.on_final("我补充一点预算的问题。", now=2.5)
        self.assertFalse(f.finish(now=2.6))
        self.assertIs(f.turn, Turn.YIELDED)
        f.begin_speech("好的，我记一下。", now=5.0)
        self.assertIs(f.turn, Turn.THINKING)
        self.assertTrue(f.finish(now=6.0))
        self.assertIs(f.playout, Playout.IDLE)
        self.assertIs(f.turn, Turn.LISTENING)


class InterruptionBoundaryTest(FloorTestBase):
    def test_voice_inside_first_guard_does_not_pause(self):
        f = self.floor
        f.begin_speech(LONG_TEXT, now=0.0)
        f.on_voice_activity(True, now=0.9)   # 首 1.0s 内
        f.on_voice_activity(True, now=1.4)   # 持续 0.5s
        self.assertIs(f.playout, Playout.SPEAKING)

    def test_voice_after_first_guard_pauses(self):
        f = self.floor
        f.begin_speech(LONG_TEXT, now=0.0)
        f.on_voice_activity(True, now=1.05)
        f.on_voice_activity(True, now=1.55)
        self.assertIs(f.playout, Playout.PAUSED)

    def test_voice_inside_tail_guard_does_not_pause(self):
        text = "我们看一下下周的联调排期。"  # 13 字 -> 2.6s，尾部保护区从 1.6s 起
        f = self.floor
        f.begin_speech(text, now=0.0)
        f.on_voice_activity(True, now=1.7)
        f.on_voice_activity(True, now=2.2)
        self.assertIs(f.playout, Playout.SPEAKING)

    def test_voice_starting_before_tail_guard_pauses(self):
        text = "我们看一下下周的联调排期。"
        f = self.floor
        f.begin_speech(text, now=0.0)
        f.on_voice_activity(True, now=1.2)
        f.on_voice_activity(True, now=1.7)
        self.assertIs(f.playout, Playout.PAUSED)

    def test_leading_grace_before_host_speaks(self):
        f = self.floor
        f.on_voice_activity(True, now=-0.2)  # 开口前 0.2s 已经在说（IDLE 不触发）
        f.begin_speech(LONG_TEXT, now=0.0)
        f.on_voice_activity(True, now=0.3)   # 连续 0.5s，起点在 -0.25s 宽限内
        self.assertIs(f.playout, Playout.SPEAKING)

    def test_voice_older_than_leading_grace_pauses(self):
        f = self.floor
        f.on_voice_activity(True, now=-0.4)
        f.begin_speech(LONG_TEXT, now=0.0)
        f.on_voice_activity(True, now=0.1)   # 连续 0.5s，起点早于宽限
        self.assertIs(f.playout, Playout.PAUSED)


class ResumeTextTest(FloorTestBase):
    TEXT = "第一句。第二句。第三句。"

    def test_returns_text_after_last_completed_clause(self):
        f = self.floor
        f.begin_speech(self.TEXT, now=0.0)
        f.pause(now=0.0, played_chars=8.0)  # 前两句（0..7）已完整播完
        self.assertEqual(f.resume_text(), "第三句。")
        self.assertNotIn("第一句", f.resume_text())
        self.assertNotIn("第二句", f.resume_text())

    def test_partial_clause_is_restarted_from_its_boundary(self):
        f = self.floor
        f.begin_speech(self.TEXT, now=0.0)
        f.pause(now=0.0, played_chars=4.2)  # “第二句”只播了 0.2 字
        self.assertEqual(f.resume_text(), "第二句。第三句。")
        self.assertNotIn("第一句", f.resume_text())

    def test_before_any_complete_clause_keeps_whole_text(self):
        f = self.floor
        f.begin_speech(self.TEXT, now=0.0)
        f.pause(now=0.0, played_chars=1.5)
        self.assertEqual(f.resume_text(), self.TEXT)

    def test_no_resume_text_while_plain_speaking_or_after_yield(self):
        f = self.floor
        f.begin_speech(self.TEXT, now=0.0)
        self.assertEqual(f.resume_text(), "")
        f.cancel_resume(now=0.5)
        self.assertEqual(f.resume_text(), "")

    def test_resume_keeps_same_remaining_text(self):
        f = self.floor
        f.begin_speech(self.TEXT, now=0.0)
        f.pause(now=0.0, played_chars=4.0)
        before = f.resume_text()
        self.assertTrue(f.tick(now=2.0))
        self.assertEqual(f.resume_text(), before)


class MaySpeakTest(FloorTestBase):
    def test_p2_cannot_interrupt_self(self):
        f = self.floor
        f.begin_speech(LONG_TEXT, now=0.0)
        reason = f.may_speak_reason(now=10.0, last_voice_at=0.0, partial_age=9.0,
                                    speaking=True, priority=2)
        self.assertEqual(reason, "priority")
        self.assertFalse(f.may_speak(now=10.0, last_voice_at=0.0, partial_age=9.0,
                                    speaking=True, priority=2))

    def test_p2_may_speak_when_idle(self):
        f = self.floor
        self.assertTrue(f.may_speak(now=10.0, last_voice_at=0.0, partial_age=9.0,
                                    speaking=False, priority=2))

    def test_p0_can_interrupt_self(self):
        f = self.floor
        f.begin_speech(LONG_TEXT, now=0.0)
        self.assertTrue(f.may_speak(now=10.0, last_voice_at=0.0, partial_age=9.0,
                                    speaking=True, priority=0))

    def test_turn_gap_uses_grace_plus_gap(self):
        f = self.floor
        now = 10.0
        self.assertEqual(
            f.may_speak_reason(now=now, last_voice_at=now - 1.4, partial_age=9.0,
                               speaking=False, priority=1), "turn_gap")
        self.assertIsNone(
            f.may_speak_reason(now=now, last_voice_at=now - 1.5, partial_age=9.0,
                               speaking=False, priority=1))

    def test_unstable_partial_blocks(self):
        f = self.floor
        self.assertEqual(
            f.may_speak_reason(now=10.0, last_voice_at=0.0, partial_age=0.2),
            "partial")
        self.assertIsNone(
            f.may_speak_reason(now=10.0, last_voice_at=0.0, partial_age=0.5))

    def test_gate_order_priority_before_gap_and_partial(self):
        f = self.floor
        f.begin_speech(LONG_TEXT, now=0.0)
        reason = f.may_speak_reason(now=10.0, last_voice_at=9.9, partial_age=0.1,
                                    speaking=True, priority=3)
        self.assertEqual(reason, "priority")

    def test_gate_order_gap_before_partial(self):
        f = self.floor
        reason = f.may_speak_reason(now=10.0, last_voice_at=9.9, partial_age=0.1,
                                    speaking=False, priority=1)
        self.assertEqual(reason, "turn_gap")

    def test_paused_blocks_new_line_until_resolved(self):
        f = self.pause_floor()
        # 语音间隔已满足、partial 稳定，仍被“暂停未判定”挡住
        self.assertEqual(
            f.may_speak_reason(now=1.95, last_voice_at=1.95 - 5.0, partial_age=9.0,
                               speaking=False, priority=0), "paused")

    def test_defaults_use_injected_clock(self):
        f = self.floor
        self.clock.t = 10.0
        f.on_voice_activity(True, now=9.0)
        self.assertFalse(f.may_speak(partial_age=None, speaking=False, priority=1))
        self.assertTrue(f.may_speak(now=11.0, last_voice_at=9.0,
                                    partial_age=None, speaking=False, priority=1))


class IdempotencyTest(FloorTestBase):
    def test_same_event_id_is_processed_once(self):
        f = self.pause_floor()
        self.assertTrue(f.on_final("我先补充一个风险点。", now=2.4, event_id="e1"))
        self.assertIs(f.turn, Turn.YIELDED)
        count = len(f.transitions)
        self.assertFalse(f.on_final("我先补充一个风险点。", now=2.6, event_id="e1"))
        self.assertEqual(len(f.transitions), count)
        self.assertEqual(f.last_final_outcome, "duplicate")

    def test_repeated_final_after_yield_is_noop(self):
        f = self.pause_floor()
        self.assertTrue(f.on_final("我先补充一个风险点。", now=2.4))
        count = len(f.transitions)
        self.assertFalse(f.on_final("我先补充一个风险点。", now=5.0))
        self.assertEqual(len(f.transitions), count)
        self.assertIs(f.turn, Turn.YIELDED)

    def test_repeated_final_within_dedupe_window_is_ignored(self):
        f = self.floor
        f.begin_speech(LONG_TEXT, now=0.0)
        self.assertTrue(f.on_final("我先补充一个风险点。", now=2.0))
        self.assertFalse(f.on_final("我先补充一个风险点。", now=2.2))
        self.assertIs(f.playout, Playout.IDLE)

    def test_concurrent_voice_frames_pause_once(self):
        f = self.floor
        f.begin_speech(LONG_TEXT, now=0.0)
        f.on_voice_activity(True, now=1.4)
        barrier = threading.Barrier(8)
        errors = []

        def worker():
            try:
                barrier.wait()
                f.on_voice_activity(True, now=1.9)
            except Exception as exc:  # pragma: no cover - 失败时给断言用
                errors.append(exc)

        threads = [threading.Thread(target=worker) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertFalse(errors)
        pauses = [x for x in f.transitions if x["reason"] == "voice_interrupt"]
        self.assertEqual(len(pauses), 1)
        self.assertIs(f.playout, Playout.PAUSED)

    def test_concurrent_tick_resumes_once(self):
        f = self.pause_floor()
        deadline = f.pause_deadline
        barrier = threading.Barrier(8)
        results = []
        errors = []

        def worker():
            try:
                barrier.wait()
                results.append(f.tick(now=deadline))
            except Exception as exc:  # pragma: no cover
                errors.append(exc)

        threads = [threading.Thread(target=worker) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertFalse(errors)
        self.assertEqual(sum(1 for x in results if x), 1)
        resumes = [x for x in f.transitions if x["reason"] == "false_interrupt_timeout"]
        self.assertEqual(len(resumes), 1)
        self.assertIs(f.playout, Playout.RESUMING)


if __name__ == "__main__":
    unittest.main()
