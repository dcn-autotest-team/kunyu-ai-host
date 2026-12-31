"""QwenTTS 可选云 TTS 的连接/回复等待隔离测试。

不连接真实 DashScope，不产生音频：用最小假 SDK 模拟 WebSocket 回调，
覆盖音色切换时旧连接 on_close、旧连接延迟 response.done、同连接错配
回复 ID，以及 error/close/timeout 不得算成功。
"""
import base64
import sys
import threading
import time
import types
import unittest
from unittest.mock import patch

import numpy as np


def _install_dashscope_stub():
    """dashscope 是可选依赖；测试环境未安装时注入最小桩。"""
    try:
        import dashscope.audio.qwen_tts_realtime  # noqa: F401
        return
    except Exception:
        pass

    dashscope = types.ModuleType("dashscope")
    audio = types.ModuleType("dashscope.audio")
    realtime = types.ModuleType("dashscope.audio.qwen_tts_realtime")

    class QwenTtsRealtimeCallback:
        def on_open(self) -> None:
            pass

        def on_close(self, close_status_code, close_msg) -> None:
            pass

        def on_event(self, response: dict) -> None:
            pass

    class QwenTtsRealtime:
        def __init__(self, *args, **kwargs):
            raise RuntimeError("tests must patch QwenTtsRealtime")

    class AudioFormat:
        PCM_24000HZ_MONO_16BIT = "pcm16"

    realtime.QwenTtsRealtime = QwenTtsRealtime
    realtime.QwenTtsRealtimeCallback = QwenTtsRealtimeCallback
    realtime.AudioFormat = AudioFormat
    dashscope.audio = audio
    audio.qwen_tts_realtime = realtime
    sys.modules.setdefault("dashscope", dashscope)
    sys.modules.setdefault("dashscope.audio", audio)
    sys.modules.setdefault("dashscope.audio.qwen_tts_realtime", realtime)


_install_dashscope_stub()
from tts import qwentts  # noqa: E402


class _FakeAudioFormat:
    PCM_24000HZ_MONO_16BIT = "pcm16"


class _FakeClient:
    instances = []
    hook = None

    def __init__(self, model=None, callback=None, url=None):
        self.model = model
        self.callback = callback
        self.url = url
        self.connected = False
        self.closed = False
        self.voice = None
        self.texts = []
        self.commits = 0
        _FakeClient.instances.append(self)

    def connect(self):
        self.connected = True
        self.callback.on_open()

    def update_session(self, **kwargs):
        self.voice = kwargs.get("voice")

    def append_text(self, text):
        self.texts.append(text)

    def commit(self):
        self.commits += 1
        hook = _FakeClient.hook
        if hook is not None:
            hook(self, self.commits)

    def close(self):
        if self.closed:
            return
        self.closed = True
        self.connected = False
        self.callback.on_close(1000, "closed")


class _Opt:
    fps = 25
    REF_FILE = "voice-A"
    dashscope_api_key = "test-key"


class _Parent:
    def __init__(self):
        self.frames = []
        self.events = []

    def put_audio_frame(self, frame, eventpoint):
        self.frames.append(np.asarray(frame))
        self.events.append(dict(eventpoint))


def _audio_b64(samples=640):
    pcm = np.zeros(samples, dtype=np.int16).tobytes()
    return base64.b64encode(pcm).decode("ascii")


def _emit_response(client, response_id, delay=0.0, done=True, audio=True):
    def send():
        client.callback.on_event({
            "type": "response.created",
            "response": {"id": response_id},
        })
        if audio:
            client.callback.on_event({
                "type": "response.audio.delta",
                "response_id": response_id,
                "delta": _audio_b64(),
            })
        if done:
            client.callback.on_event({
                "type": "response.done",
                "response": {"id": response_id},
            })

    if delay:
        timer = threading.Timer(delay, send)
        timer.daemon = True
        timer.start()
    else:
        send()


class QwenTtsConnectionIsolationTest(unittest.TestCase):
    def setUp(self):
        _FakeClient.instances = []
        _FakeClient.hook = None
        self.parent = _Parent()
        patcher = patch.multiple(
            qwentts,
            QwenTtsRealtime=_FakeClient,
            AudioFormat=_FakeAudioFormat,
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        self.tts = qwentts.QwenTTS(_Opt(), self.parent)
        self.initial_client = _FakeClient.instances[0]

    def tearDown(self):
        _FakeClient.hook = None
        try:
            self.tts.stop_tts()
        except Exception:
            pass

    def _end_events(self):
        return [e for e in self.parent.events if e.get("status") == "end"]

    def test_voice_switch_waits_for_new_response_not_old_close(self):
        """A→B 切音色：旧连接同步 on_close 不能提前完成 B 句等待。"""
        first_done = threading.Event()

        def hook(client, commit_no):
            text = client.texts[-1]
            if text == "第一句":
                timer = threading.Timer(0.01, lambda: (
                    _emit_response(client, "resp-A"),
                    first_done.set(),
                ))
                timer.daemon = True
                timer.start()
            elif text == "第二句":
                _emit_response(client, "resp-B", delay=0.15)

        _FakeClient.hook = hook
        self.assertTrue(self.tts.txt_to_audio(("第一句", {})))
        self.assertTrue(first_done.wait(0.5))

        started = time.monotonic()
        result = self.tts.txt_to_audio(("第二句", {"tts": {"ref_file": "voice-B"}}))
        elapsed = time.monotonic() - started

        self.assertTrue(result)
        self.assertGreaterEqual(elapsed, 0.12)
        self.assertEqual(self.tts.voice, "voice-B")
        self.assertTrue(self.initial_client.closed)
        self.assertEqual(len(self._end_events()), 2)

    def test_stale_old_connection_done_cannot_complete_new_sentence(self):
        """旧连接延迟到达的 response.done 不能被新连接的新句接受。"""
        def hook(client, commit_no):
            text = client.texts[-1]
            if text == "旧句":
                _emit_response(client, "old-resp", delay=0.01)
            elif text == "新句":
                # 旧连接在关闭后仍送达旧句 done；新连接自己的 done 在 0.15s
                old_client = self.initial_client
                old_timer = threading.Timer(0.03, lambda: old_client.callback.on_event({
                    "type": "response.done",
                    "response": {"id": "old-resp"},
                }))
                old_timer.daemon = True
                old_timer.start()
                _emit_response(client, "new-resp", delay=0.15)

        _FakeClient.hook = hook
        self.assertTrue(self.tts.txt_to_audio(("旧句", {})))
        started = time.monotonic()
        result = self.tts.txt_to_audio(("新句", {"tts": {"ref_file": "voice-B"}}))
        elapsed = time.monotonic() - started

        self.assertTrue(result)
        self.assertGreaterEqual(elapsed, 0.12)
        self.assertEqual(len(self._end_events()), 2)

    def test_same_connection_wrong_response_id_is_ignored(self):
        """同连接上旧回复 ID 的 done 不能完成新回复。"""
        def hook(client, commit_no):
            text = client.texts[-1]
            if text == "句一":
                _emit_response(client, "resp-1", delay=0.01)
            elif text == "句二":
                client.callback.on_event({
                    "type": "response.created",
                    "response": {"id": "resp-2"},
                })
                old_done = threading.Timer(0.02, lambda: client.callback.on_event({
                    "type": "response.done",
                    "response": {"id": "resp-1"},
                }))
                old_done.daemon = True
                old_done.start()
                _emit_response(client, "resp-2", delay=0.15)

        _FakeClient.hook = hook
        self.assertTrue(self.tts.txt_to_audio(("句一", {})))
        started = time.monotonic()
        result = self.tts.txt_to_audio(("句二", {}))
        elapsed = time.monotonic() - started

        self.assertTrue(result)
        self.assertGreaterEqual(elapsed, 0.12)
        self.assertEqual(len(self._end_events()), 2)

    def test_timeout_retires_connection_so_late_old_done_cannot_complete_next(self):
        """超时后同音色续用：旧连接的迟到 created/done 不能算新句成功。"""
        self.tts.response_timeout = 0.05
        self.assertIs(self.tts.txt_to_audio(("超时句", {})), False)
        old = self.initial_client
        self.assertTrue(old.closed)
        self.tts.response_timeout = 0.5

        def hook(client, commit_no):
            # Late events from the retired connection arrive after B starts.
            def late():
                old.callback.on_event({
                    "type": "response.created",
                    "response": {"id": "resp-A"},
                })
                old.callback.on_event({
                    "type": "response.done",
                    "response": {"id": "resp-A"},
                })

            timer = threading.Timer(0.01, late)
            timer.daemon = True
            timer.start()
            _emit_response(client, "resp-B", delay=0.15)

        _FakeClient.hook = hook
        started = time.monotonic()
        result = self.tts.txt_to_audio(("新句同音色", {}))
        elapsed = time.monotonic() - started

        self.assertTrue(result)
        self.assertGreaterEqual(elapsed, 0.12)
        self.assertNotIn(_FakeClient.instances[0], _FakeClient.instances[1:])
        self.assertEqual(len(_FakeClient.instances), 2)
        self.assertEqual(len(self._end_events()), 1)

    def test_error_close_and_timeout_are_not_success(self):
        """error / 当前连接 close / timeout 都必须返回失败且不伪造 end。"""
        def hook(client, commit_no):
            text = client.texts[-1]
            if text == "错误句":
                client.callback.on_event({"type": "error", "message": "boom"})
            elif text == "断连句":
                client.callback.on_close(1006, "connection lost")
            # 超时句：不回调

        _FakeClient.hook = hook
        self.tts.response_timeout = 0.05

        self.assertIs(self.tts.txt_to_audio(("错误句", {})), False)
        self.assertIs(self.tts.txt_to_audio(("断连句", {})), False)
        self.assertIs(self.tts.txt_to_audio(("超时句", {})), False)
        self.assertEqual(self._end_events(), [])

    def test_normal_long_sentence_and_normal_voice_switch(self):
        """正常长句（多音频包）与正常音色切换仍完整播放/完成。"""
        def hook(client, commit_no):
            text = client.texts[-1]
            rid = f"resp-{text}-{commit_no}"
            client.callback.on_event({
                "type": "response.created",
                "response": {"id": rid},
            })
            for _ in range(8):
                client.callback.on_event({
                    "type": "response.audio.delta",
                    "response_id": rid,
                    "delta": _audio_b64(),
                })
            _emit_response(client, rid, delay=0.02, audio=False)

        _FakeClient.hook = hook
        self.assertTrue(self.tts.txt_to_audio(("长句甲", {})))
        self.assertTrue(self.tts.txt_to_audio(("长句乙", {"tts": {"ref_file": "voice-B"}})))
        self.assertEqual(self.tts.voice, "voice-B")
        self.assertEqual(len(self._end_events()), 2)
        # 8 个 640 样本音频包（每包 >= 2 个 chunk）都会产生音频帧
        self.assertGreaterEqual(len(self.parent.frames), 16)


if __name__ == "__main__":
    unittest.main()
