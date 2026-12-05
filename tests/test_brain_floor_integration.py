"""brain × FloorState 接线测试：fake clock、模拟 /human，不联网、不依赖 150。"""
import os
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from host import brain as brain_mod
from host.brain import MeetingHost, floor_priority
from host.floor import FALSE_INTERRUPT_TIMEOUT, FloorState, Playout, Turn
from host.runner import HostRunner

LONG_TEXT = "各位好，我是本次会议的主持鲲语。今天有三项议程：排期、风险、收尾。"


class FakeClock:
    def __init__(self, t=0.0):
        self.t = float(t)

    def __call__(self):
        return self.t


class FakeStopEvent:
    """Instant wait：让 _wait_speaking_done 的单测不真等 2.5s/0.5s。"""

    def __init__(self):
        self.flag = False

    def wait(self, timeout=None):
        return self.flag

    def is_set(self):
        return self.flag

    def set(self):
        self.flag = True

    def clear(self):
        self.flag = False


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def json(self):
        return self.payload


class BrainFloorTestBase(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.posts = []

    def make_host(self, floor_v2=True, agenda=None):
        env = {
            "HOST_FLOOR_V2": "1" if floor_v2 else "0",
            "HOST_MINUTES_DISABLED": "1",
            "KB_ENABLED": "0",
        }
        with patch.dict(os.environ, env, clear=False):
            host = MeetingHost(
                "test-session",
                agenda or [{"title": "项目进展同步", "minutes": 5},
                           {"title": "风险确认", "minutes": 5},
                           {"title": "收尾", "minutes": 2}],
            )
        host.state = "discussing"
        host.item_started_at = time.time()
        host._post = lambda path, payload: self.posts.append((path, dict(payload)))
        if floor_v2:
            host.floor = FloorState(clock=self.clock)
        return host

    def pause(self, host):
        host.floor.begin_speech(LONG_TEXT, now=0.0)
        host.floor.on_voice_activity(True, now=1.4)
        host.floor.on_voice_activity(True, now=1.9)
        self.assertIs(host.floor.playout, Playout.PAUSED)
        return host.floor.pause_deadline


class FloorToggleTest(BrainFloorTestBase):
    def test_default_off_keeps_legacy_yield(self):
        host = self.make_host(floor_v2=False)
        self.assertFalse(host.floor_v2)
        host._speaking = True
        host.on_final("我先补充一个风险点，联调排期可能来不及。")
        self.assertFalse(host._speaking)
        self.assertEqual([x["kind"] for x in host.host_log].count("yield"), 1)
        # 默认关：floor 状态机完全不参与
        self.assertEqual(len(host.floor.transitions), 0)
        self.assertEqual([p for p, _ in self.posts], ["/interrupt_talk"])

    def test_on_enables_floor(self):
        host = self.make_host(floor_v2=True)
        self.assertTrue(host.floor_v2)
        self.assertIsInstance(host.floor, FloorState)

    def test_priority_mapping_only_for_may_speak(self):
        self.assertEqual(floor_priority("closing"), 0)
        self.assertEqual(floor_priority("advance"), 0)
        self.assertEqual(floor_priority("time_check"), 0)
        self.assertEqual(floor_priority("answer"), 1)
        self.assertEqual(floor_priority("prompt"), 2)
        self.assertEqual(floor_priority("opening"), 1)


class PauseResumeWiringTest(BrainFloorTestBase):
    def test_pause_then_two_seconds_resumes_via_direct_human(self):
        host = self.make_host()
        self.pause(host)
        remaining = host.floor.resume_text()
        self.assertEqual(remaining, LONG_TEXT[4:])
        self.clock.t = host.floor.pause_deadline
        self.assertTrue(host._floor_tick())
        self.assertIs(host.floor.playout, Playout.RESUMING)
        path, payload = self.posts[-1]
        self.assertEqual(path, "/human")
        self.assertFalse(payload["interrupt"])
        self.assertEqual(payload["text"], remaining)
        self.assertEqual(payload["sessionid"], "test-session")
        # 续播不经过 say 队列，避免被当前 wait 阻塞
        self.assertEqual(host._say_queue.qsize(), 0)

    def test_tick_before_deadline_does_nothing(self):
        host = self.make_host()
        host.floor.begin_speech(LONG_TEXT, now=0.0)
        host.floor.on_voice_activity(True, now=1.4)
        host.floor.on_voice_activity(True, now=1.9)
        self.clock.t = host.floor.pause_deadline - 0.01
        self.assertFalse(host._floor_tick())
        self.assertEqual(self.posts, [])
        self.assertIs(host.floor.playout, Playout.PAUSED)

    def test_wait_speaking_done_calls_finish(self):
        host = self.make_host()
        host.floor.begin_speech("一句短主持词。", now=0.0)
        host._speech_stop = FakeStopEvent()
        responses = [FakeResponse({"code": 0, "data": True}),
                     FakeResponse({"code": 0, "data": False}),
                     FakeResponse({"code": 0, "data": False})]
        with patch.object(brain_mod.requests, "post", side_effect=responses):
            host._wait_speaking_done("test-session")
        self.assertIs(host.floor.playout, Playout.IDLE)
        self.assertIs(host.floor.turn, Turn.LISTENING)

    def test_say_worker_begins_speech_with_kind_priority(self):
        host = self.make_host()
        seen = []
        host._wait_speaking_done = lambda sid, timeout=60: seen.append(
            (host.floor.playout, host.floor.priority))
        host.speak("今天的会议到这里。", kind="closing")
        deadline = time.time() + 3
        while host._say_queue.unfinished_tasks and time.time() < deadline:
            time.sleep(0.01)
        self.assertTrue(seen)
        self.assertIs(seen[0][0], Playout.SPEAKING)
        self.assertEqual(seen[0][1], 0)


class FinalHandlingTest(BrainFloorTestBase):
    def test_backchannel_keeps_pause_and_deadline(self):
        host = self.make_host()
        deadline = self.pause(host)
        host.on_final("嗯，对。")
        self.assertEqual(self.posts, [])
        self.assertIs(host.floor.playout, Playout.PAUSED)
        self.assertEqual(host.floor.pause_deadline, deadline)
        self.assertEqual([x["kind"] for x in host.host_log].count("yield"), 0)

    def test_substantive_final_cancels_resume_and_yields(self):
        host = self.make_host()
        self.pause(host)
        host._speaking = True
        host.on_final("我先补充一个风险点，联调排期可能来不及。")
        self.assertIs(host.floor.playout, Playout.IDLE)
        self.assertIs(host.floor.turn, Turn.YIELDED)
        self.assertEqual(host.floor.resume_text(), "")
        self.assertFalse(host._speaking)
        self.assertEqual([p for p, _ in self.posts], ["/interrupt_talk"])
        self.assertEqual([x["kind"] for x in host.host_log].count("yield"), 1)

    def test_duplicate_final_is_idempotent(self):
        host = self.make_host()
        self.pause(host)
        host._speaking = True
        text = "我先补充一个风险点，联调排期可能来不及。"
        host.on_final(text)
        transitions = len(host.floor.transitions)
        host.on_final(text)
        self.assertEqual(len(host.floor.transitions), transitions)
        self.assertEqual([p for p, _ in self.posts], ["/interrupt_talk"])
        self.assertEqual([x["kind"] for x in host.host_log].count("yield"), 1)
        self.assertEqual(host.floor.last_final_outcome, "duplicate")

    def test_interrupt_cancels_pause_resume(self):
        host = self.make_host()
        self.pause(host)
        host._speaking = True
        host.interrupt()
        self.assertIs(host.floor.playout, Playout.IDLE)
        self.assertIs(host.floor.turn, Turn.YIELDED)
        self.assertEqual([p for p, _ in self.posts], ["/interrupt_talk"])
        self.assertFalse(host._speaking)

    def test_yield_floor_cancels_pause_resume(self):
        host = self.make_host()
        self.pause(host)
        host._speaking = True
        host._yield_floor("预算要再确认一下。")
        self.assertIs(host.floor.playout, Playout.IDLE)
        self.assertIs(host.floor.turn, Turn.YIELDED)
        self.assertEqual([p for p, _ in self.posts], ["/interrupt_talk"])


class FakeFloor:
    def __init__(self):
        self.voices = []

    def on_voice_activity(self, voiced, now=None, duration=None):
        self.voices.append(bool(voiced))
        return False


class FakeBrain:
    def __init__(self, floor_v2=True, speaking=False):
        self.floor_v2 = floor_v2
        self.floor = FakeFloor()
        self.speaking = speaking
        self.activity = 0

    def is_speaking(self):
        return self.speaking

    def note_audio_activity(self):
        self.activity += 1


class FakeASR:
    def __init__(self):
        self.pcm = []

    def send_pcm(self, pcm):
        self.pcm.append(pcm)


SILENCE = b"\x00\x00" * 1600


def pcm_frame(amplitude):
    import numpy as np
    return np.full(1600, amplitude, dtype=np.int16).tobytes()


class RunnerGateTest(unittest.TestCase):
    def setUp(self):
        self.runner = HostRunner()
        self.asr = FakeASR()
        self.runner.asr = self.asr

    def test_floor_v2_feeds_real_voiced_and_keeps_asr_gate(self):
        brain = FakeBrain(floor_v2=True, speaking=True)
        self.runner.brain = brain
        self.runner.mode = "loopback"
        self.runner._gated_frame(pcm_frame(8000))
        self.assertEqual(brain.floor.voices, [True])
        self.assertEqual(brain.activity, 1)
        # 播报中（含 PAUSED 时 brain.is_speaking 仍为 True）：ASR 仍是静音，不开真打断
        self.assertEqual(self.asr.pcm[-1], SILENCE)

    def test_silent_frame_reaches_floor_as_not_voiced(self):
        brain = FakeBrain(floor_v2=True, speaking=False)
        self.runner.brain = brain
        self.runner.mode = "loopback"
        low = pcm_frame(50)  # rms≈0.0015 < 0.004：不触发 voiced，但仍不是门控静音
        self.runner._gated_frame(low)
        self.assertEqual(brain.floor.voices, [False])
        self.assertEqual(brain.activity, 0)
        self.assertEqual(self.asr.pcm[-1], low)

    def test_floor_v2_off_does_not_feed_floor(self):
        brain = FakeBrain(floor_v2=False, speaking=True)
        self.runner.brain = brain
        self.runner.mode = "loopback"
        self.runner._gated_frame(pcm_frame(8000))
        self.assertEqual(brain.floor.voices, [])
        self.assertEqual(self.asr.pcm[-1], SILENCE)

    def test_wav_mode_bypasses_gate_but_still_feeds_floor(self):
        brain = FakeBrain(floor_v2=True, speaking=True)
        self.runner.brain = brain
        self.runner.mode = "wav"
        self.runner._gated_frame(pcm_frame(8000))
        self.assertEqual(brain.floor.voices, [True])
        self.assertNotEqual(self.asr.pcm[-1], SILENCE)


if __name__ == "__main__":
    unittest.main()
