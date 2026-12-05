"""停顿探针（pause-probe）语音打断：合成 PCM + 假输出，无真实音频/网络。"""
import asyncio
import math
import os
import time
import unittest
from fractions import Fraction
from unittest import mock

import numpy as np

from host.bargein import (
    ACTION_CONFIRMED,
    ACTION_DUCK_UNAVAILABLE,
    ACTION_ECHO,
    BargeInConfig,
    PauseProbe,
    bargein_enabled,
)
from host.runner import HostRunner

FRAME_SAMPLES = 1600  # 100ms @ 16k


def pcm_frame(level):
    """恒定幅度 PCM：RMS ≈ level（归一化 0..1）。"""
    value = int(round(float(level) * 32767.0))
    return np.full(FRAME_SAMPLES, value, dtype=np.int16).tobytes()


def config(**overrides):
    values = dict(
        enabled=True,
        voice_floor=0.02,
        margin=0.01,
        playback_min=0.005,
        playback_max_age=0.50,
        ratio_min=0.0,
        ratio_max=1.5,
        ratio_alpha=0.85,
        calib_frames=12,
        ratio_dev_max=0.35,
        trigger_ms=300.0,
        duck_ms=200.0,
        duck_skip_ms=60.0,
        duck_keep_ratio=0.55,
        cooldown_s=2.0,
        max_probes=2,
    )
    values.update(overrides)
    return BargeInConfig(**values)


class FakeClock:
    def __init__(self, start=100.0):
        self.t = float(start)

    def __call__(self):
        return self.t

    def advance_ms(self, ms):
        self.t += float(ms) / 1000.0


class FakeOutput:
    """只实现停顿探针要用的两个接口；duck 会真的“打断”声学回声。"""

    def __init__(self, clock, available=True):
        self.clock = clock
        self.available = available
        self.duck_calls = []
        self.duck_times = []
        self.duck_until = 0.0

    def duck(self, ms):
        self.duck_calls.append(float(ms))
        self.duck_times.append(self.clock())
        if not self.available:
            return False
        self.duck_until = self.clock() + float(ms) / 1000.0
        return True

    def active(self):
        return self.clock() < self.duck_until


class FakeBrain:
    def __init__(self, clock):
        self.clock = clock
        self.speaking = True
        self.interrupts = []

    def is_speaking(self):
        return self.speaking

    def interrupt(self):
        self.interrupts.append(self.clock())
        self.speaking = False

    # 以下接口让 HostRunner._gated_frame 的原有逻辑可运行
    def note_audio_activity(self):
        pass


class SyntheticRoom:
    """input_rms = sqrt((echo_ratio*playback)^2 + voice^2)；duck 时回声记为 0。"""

    def __init__(self, clock, output, playback_rms=0.3, echo_ratio=0.10):
        self.clock = clock
        self.output = output
        self.playback_rms = playback_rms
        self.echo_ratio = echo_ratio
        self.voice_rms = 0.0

    def frame(self):
        echo = 0.0 if self.output.active() else self.echo_ratio * self.playback_rms
        level = math.sqrt(echo * echo + self.voice_rms * self.voice_rms)
        return pcm_frame(level)


def drive(probe, room, brain, clock, frames):
    actions = []
    for _ in range(frames):
        actions.append(probe.observe(room.frame(), speaking=brain.is_speaking(), mode="mic"))
        clock.advance_ms(100)
    return actions


class PauseProbeScenarioTest(unittest.TestCase):
    def make_probe(self, cfg=None, available=True):
        clock = FakeClock()
        output = FakeOutput(clock, available=available)
        brain = FakeBrain(clock)
        room = SyntheticRoom(clock, output)
        probe = PauseProbe(
            cfg or config(),
            playback_level=lambda: (room.playback_rms, clock()),
            duck=output.duck,
            interrupt=brain.interrupt,
            clock=clock,
        )
        return probe, room, brain, output, clock

    def test_pure_echo_never_interrupts(self):
        probe, room, brain, output, clock = self.make_probe()
        room.voice_rms = 0.0
        # 12 帧校准 + 60 帧纯回声（6s）
        drive(probe, room, brain, clock, 12)
        actions = drive(probe, room, brain, clock, 60)
        stats = probe.stats()
        self.assertTrue(stats["calibrated"])
        self.assertAlmostEqual(stats["ratio"], 0.1, places=2)
        self.assertEqual(brain.interrupts, [])
        self.assertEqual(output.duck_calls, [])
        self.assertEqual(stats["probe_count"], 0)
        self.assertNotIn(ACTION_CONFIRMED, actions)

    def test_echo_plus_voice_interrupts(self):
        probe, room, brain, output, clock = self.make_probe()
        drive(probe, room, brain, clock, 12)      # 纯回声校准
        room.voice_rms = 0.15                     # 用户插话叠加在回声上
        actions = drive(probe, room, brain, clock, 10)
        self.assertEqual(len(brain.interrupts), 1, actions)
        self.assertEqual(output.duck_calls, [200.0])
        self.assertEqual(probe.stats()["interrupt_count"], 1)
        self.assertIn(ACTION_CONFIRMED, actions)

    def test_voice_alone_interrupts(self):
        # 无回声（ratio≈0）：阈值退化为绝对人声下限，人声仍要能打断。
        probe, room, brain, output, clock = self.make_probe()
        room.echo_ratio = 0.0
        drive(probe, room, brain, clock, 12)      # 播报中但房间无回声，ratio=0
        room.voice_rms = 0.15
        actions = drive(probe, room, brain, clock, 10)
        self.assertTrue(probe.stats()["calibrated"])
        self.assertEqual(len(brain.interrupts), 1, actions)
        self.assertEqual(len(output.duck_calls), 1)
        self.assertIn(ACTION_CONFIRMED, actions)

    def test_echo_surge_does_not_false_interrupt(self):
        probe, room, brain, output, clock = self.make_probe()
        drive(probe, room, brain, clock, 12)
        # 回声耦合突然从 0.10 跳到 0.25（播放音量没变）：duck 后回声消失 → 不能打断
        room.echo_ratio = 0.25
        actions = drive(probe, room, brain, clock, 50)
        self.assertEqual(brain.interrupts, [])
        stats = probe.stats()
        # 单句最多 2 次探测，且两次之间至少隔 2s 冷却
        self.assertEqual(stats["probe_count"], 2)
        self.assertEqual(len(output.duck_calls), 2)
        self.assertNotIn(ACTION_CONFIRMED, actions)
        self.assertIn(ACTION_ECHO, actions)
        self.assertGreaterEqual(output.duck_times[1] - output.duck_times[0], 2.0)
        self.assertEqual(output.duck_calls, [200.0, 200.0])

    def test_duck_unavailable_falls_back_without_interrupt(self):
        probe, room, brain, output, clock = self.make_probe(available=False)
        drive(probe, room, brain, clock, 12)
        room.voice_rms = 0.15
        actions = drive(probe, room, brain, clock, 20)
        self.assertEqual(brain.interrupts, [])
        self.assertEqual(len(output.duck_calls), 1)
        self.assertTrue(probe.stats()["duck_unavailable"])
        self.assertEqual(probe.stats()["probe_count"], 0)
        self.assertIn(ACTION_DUCK_UNAVAILABLE, actions)
        self.assertNotIn(ACTION_CONFIRMED, actions)

    def test_unstable_coupling_never_judges(self):
        # 播报能量太低：耦合比无法校准，即使人声很大也不能打断。
        probe, room, brain, output, clock = self.make_probe()
        room.playback_rms = 0.001
        room.voice_rms = 0.3
        actions = drive(probe, room, brain, clock, 30)
        self.assertEqual(brain.interrupts, [])
        self.assertEqual(output.duck_calls, [])
        self.assertFalse(probe.stats()["calibrated"])


class SwitchOffRunnerTest(unittest.TestCase):
    def setUp(self):
        self.runner = HostRunner()
        self.asr_calls = []

        class Asr:
            connected = True
            error = None

            def send_pcm(inner, pcm):
                self.asr_calls.append(pcm)

        self.asr = Asr()
        self.runner.asr = self.asr
        self.runner.brain = FakeBrain(FakeClock())
        self.runner.mode = "mic"

    def test_switch_off_keeps_baseline_zero_gate_and_no_probe(self):
        with mock.patch.dict(os.environ, {"BARGEIN_ENABLE": "0", "BARGERIN_ENABLE": ""}, clear=False):
            self.assertFalse(bargein_enabled())
            self.runner._setup_bargein("mic")
            self.assertIsNone(self.runner.bargein)
            pcm = pcm_frame(0.2)
            self.runner._gated_frame(pcm, input_state=(self.asr, self.runner.brain, "mic"))
        # 与基线逐字节一致：播报中送 ASR 的是等长全零
        self.assertEqual(self.asr_calls[-1], bytes(len(pcm)))
        self.assertIsNone(self.runner.bargein)
        self.assertEqual(self.runner.brain.interrupts, [])

    def test_switch_on_only_for_mic_mode(self):
        with mock.patch.dict(os.environ, {"BARGEIN_ENABLE": "1"}, clear=False):
            self.runner._setup_bargein("loopback")
            self.assertIsNone(self.runner.bargein)
            self.runner._setup_bargein("mic")
            self.assertIsNotNone(self.runner.bargein)
            self.assertTrue(self.runner.bargein.config.enabled)
        self.runner.bargein = None

    def test_observe_receives_raw_pcm_but_asr_still_gated(self):
        class Probe:
            def __init__(self):
                self.seen = []

            def observe(self, pcm, input_rms=None, speaking=False, mode="mic"):
                self.seen.append((pcm, input_rms, speaking, mode))

        probe = Probe()
        self.runner.bargein = probe
        pcm = pcm_frame(0.2)
        self.runner._gated_frame(pcm, input_state=(self.asr, self.runner.brain, "mic"))
        self.assertEqual(probe.seen[-1][0], pcm)       # 探针看原始帧
        self.assertEqual(probe.seen[-1][3], "mic")
        self.assertEqual(self.asr_calls[-1], bytes(len(pcm)))  # ASR 仍是门控静音


class OutputDuckTest(unittest.TestCase):
    def _frame(self, value=1000):
        from av import AudioFrame
        frame = AudioFrame(format="s16", layout="mono", samples=320)
        frame.sample_rate = 16000
        frame.planes[0].update(np.full(320, value, dtype=np.int16).tobytes())
        return frame

    class Player:
        def __init__(self):
            self.events = []
            self.levels = []
            self.started = []

        def _start(self, track):
            self.started.append(track.kind)

        def _stop(self, track):
            pass

        def notify(self, event):
            self.events.append(event)

        def report_playback(self, rms):
            self.levels.append(rms)

        def playback_level(self):
            return (self.levels[-1] if self.levels else 0.0, time.monotonic())

        def _start_player(self):
            pass

    def test_audio_duck_mutes_samples_and_keeps_event(self):
        from server.webrtc import PlayerStreamTrack

        player = self.Player()
        track = PlayerStreamTrack(player, "audio")
        self.assertTrue(track.duck(200))
        frame = self._frame()
        self.assertTrue(track._apply_duck(frame))
        out = np.frombuffer(frame.to_ndarray().tobytes(), dtype=np.int16)
        self.assertTrue(np.all(out == 0))
        self.assertEqual(frame.samples, 320)          # 帧/时长不变
        self.assertEqual(track.ducked_frames, 1)
        # 事件通知是 recv 负责的，duck 本身绝不能吞掉/转发事件
        self.assertEqual(player.events, [])

    def test_video_track_ignores_duck(self):
        from server.webrtc import PlayerStreamTrack

        track = PlayerStreamTrack(self.Player(), "video")
        self.assertFalse(track.duck(200))
        self.assertFalse(track.duck_active())
        self.assertEqual(track.ducked_frames, 0)

    def test_duck_expires_and_flush_clears(self):
        from server.webrtc import PlayerStreamTrack

        track = PlayerStreamTrack(self.Player(), "audio")
        self.assertTrue(track.duck(30))
        self.assertTrue(track.duck_active())
        time.sleep(0.05)
        self.assertFalse(track.duck_active())
        self.assertTrue(track.duck(500))
        track.flush_pending()
        self.assertFalse(track.duck_active())

    def test_duck_safe_with_full_queue_and_no_consumer(self):
        from server.webrtc import PlayerStreamTrack

        track = PlayerStreamTrack(self.Player(), "audio")
        for _ in range(100):
            self.assertTrue(track.enqueue(self._frame()))
        self.assertFalse(track.enqueue(self._frame(), {"status": "end"}))
        # 队列满时 duck 只设截止时间：不阻塞、不丢 end 事件、不改队列
        self.assertTrue(track.duck(200))
        self.assertEqual(track._queue.qsize(), 100)
        # 新基线监控 stats 与 duck 共存：快照仍可读，且 duck 不改计数/队列
        stats = track.stats()
        self.assertEqual(stats["kind"], "audio")
        self.assertIn("fps", stats)
        self.assertEqual(stats["queue_depth"], 100)
        self.assertEqual(track.ducked_frames, 0)
        track.flush_pending()
        self.assertTrue(track.enqueue(self._frame(), {"status": "end"}))

    def test_output_passthrough_without_player_is_safe(self):
        from streamout.webrtc import WebRTCOutput

        output = WebRTCOutput(opt=None, parent=None)
        self.assertFalse(output.duck(200))
        self.assertIsNone(output.playback_level())

    def test_output_passthrough_with_player(self):
        from streamout.webrtc import WebRTCOutput

        player = self.Player()
        player.duck = lambda ms: True
        output = WebRTCOutput(opt=None, parent=None)
        output._player = player
        self.assertTrue(output.duck(200))
        self.assertEqual(output.playback_level()[0], 0.0)


class TrackRecvDuckTest(unittest.IsolatedAsyncioTestCase):
    async def test_recv_mutes_ducked_audio_and_notifies_once(self):
        from server.webrtc import PlayerStreamTrack
        from av import AudioFrame

        class Player:
            def __init__(self):
                self.events = []
                self.levels = []

            def _start(self, track):
                pass

            def notify(self, event):
                self.events.append(event)

            def report_playback(self, rms):
                self.levels.append(rms)

        player = Player()
        track = PlayerStreamTrack(player, "audio")
        track._start = lambda _track: None

        async def timestamp():
            return 320, Fraction(1, 16000)

        track.next_timestamp = timestamp
        frame = AudioFrame(format="s16", layout="mono", samples=320)
        frame.planes[0].update(np.full(320, 1000, dtype=np.int16).tobytes())
        self.assertTrue(track.enqueue(frame, {"status": "start", "text": "主持"}))
        self.assertTrue(track.duck(200))

        out = await asyncio.wait_for(track.recv(), 1)
        samples = np.frombuffer(out.to_ndarray().tobytes(), dtype=np.int16)
        self.assertTrue(np.all(samples == 0))
        # 句子事件照旧：duck 不吞字幕/start/end
        self.assertEqual([e["status"] for e in player.events], ["start"])
        # 真正播出的 RMS 报 0，探针不会把 duck 静音当成“播报能量”
        self.assertEqual(player.levels[-1], 0.0)
        self.assertEqual(track.ducked_frames, 1)


if __name__ == "__main__":
    unittest.main()
