"""TTS 音色守卫 + 健康探针的单测（离线，不碰网络、不起服务）。

覆盖 2026-12-13 线上事故链条上的四个点：
1. 空/占位音色（default、vivian）不能当成合法音色下发；
2. OmniTTS 构造时配置缺失要本地失败，而不是悄悄用 "default"；
3. 请求体里的 voice 必须非空且非占位值，非法时不得发出 HTTP 请求；
4. 健康探针能识别「端口通但没出声」的四种失败形态。

运行：
    python -m unittest tests.test_tts_voice_guard -v
"""

import unittest
from types import SimpleNamespace
from unittest import mock

from tts import voice_guard
from host import tts_probe
from tts import omnitts


class VoiceGuardTest(unittest.TestCase):
    def test_clean_accepts_real_voice(self):
        self.assertEqual(voice_guard.clean_voice("zh_meet_m01"), "zh_meet_m01")
        self.assertEqual(voice_guard.clean_voice("  zh_meet_f01  "), "zh_meet_f01")

    def test_clean_rejects_placeholders_and_empty(self):
        for bad in (None, "", "   ", "default", "DEFAULT", "vivian", "none", "null", "auto", "a"):
            self.assertEqual(voice_guard.clean_voice(bad), "", msg=f"bad={bad!r}")

    def test_require_voice_raises_with_config_hint(self):
        with self.assertRaises(ValueError) as ctx:
            voice_guard.require_voice("", source="REF_FILE")
        msg = str(ctx.exception)
        self.assertIn("REF_FILE", msg)
        self.assertIn("zh_meet_m01", msg)

    def test_require_voice_explains_placeholder(self):
        with self.assertRaises(ValueError) as ctx:
            voice_guard.require_voice("vivian", source="tts.ref_file")
        self.assertIn("占位音色", str(ctx.exception))


class OmniVoiceConfigTest(unittest.TestCase):
    def test_empty_ref_file_fails_fast(self):
        with self.assertRaises(RuntimeError):
            omnitts._resolve_voice(SimpleNamespace(REF_FILE=""))

    def test_placeholder_ref_file_fails_fast(self):
        with self.assertRaises(RuntimeError):
            omnitts._resolve_voice(SimpleNamespace(REF_FILE="default"))

    def test_valid_ref_file_passes(self):
        self.assertEqual(omnitts._resolve_voice(SimpleNamespace(REF_FILE="zh_meet_m01")), "zh_meet_m01")


def _bare_omni(voice="zh_meet_m01"):
    """构造一个只够跑 _synthesize 的 OmniTTS，避开 BaseTTS 的线程与网络。"""
    inst = omnitts.OmniTTS.__new__(omnitts.OmniTTS)
    inst.server_url = "http://127.0.0.1:8002"
    inst.voice = voice
    inst.language = "Auto"
    inst.speed = 1.0
    inst.response_format = "wav"
    inst.task_type = "CustomVoice"
    inst.instructions = ""
    inst.initial_frames = 0
    return inst


class SynthesizeVoiceTest(unittest.TestCase):
    def test_invalid_voice_never_reaches_http(self):
        inst = _bare_omni()
        with mock.patch.object(omnitts.requests, "post") as post:
            with self.assertRaises(ValueError):
                # _synthesize 是生成器：消费第一项才会执行到校验/请求
                list(inst._synthesize(text="你好", voice="vivian", language="Auto",
                                      speed=1.0, instructions="", task_type="CustomVoice"))
        post.assert_not_called()

    def test_empty_voice_never_reaches_http(self):
        inst = _bare_omni()
        with mock.patch.object(omnitts.requests, "post") as post:
            with self.assertRaises(ValueError):
                list(inst._synthesize(text="你好", voice="", language="Auto",
                                      speed=1.0, instructions="", task_type="CustomVoice"))
        post.assert_not_called()

    def test_valid_voice_is_sent_in_body(self):
        inst = _bare_omni()
        captured = {}

        def fake_post(url, **kwargs):
            captured["url"] = url
            captured["json"] = kwargs.get("json")
            raise RuntimeError("stop-here")

        with mock.patch.object(omnitts.requests, "post", side_effect=fake_post):
            # _synthesize 内部对传输异常有兜底（转 failover），所以不期待异常冒出
            list(inst._synthesize(text="你好", voice="zh_meet_m01", language="Auto",
                                  speed=1.0, instructions="", task_type="CustomVoice"))

        self.assertEqual(captured["url"], "http://127.0.0.1:8002/v1/audio/speech")
        self.assertEqual(captured["json"]["voice"], "zh_meet_m01")
        self.assertEqual(captured["json"]["response_format"], "wav")


class TtsProbeTest(unittest.TestCase):
    def _res(self, status=200, ctype="audio/wav", body=b"RIFF" + b"0" * 4000):
        r = mock.Mock()
        r.status_code = status
        r.content = body
        r.headers = {"Content-Type": ctype}
        return r

    def test_ok_when_audio_returned(self):
        sess = mock.Mock()
        sess.post.return_value = self._res()
        out = tts_probe.probe_tts("http://127.0.0.1:8002", "zh_meet_m01", session=sess)
        self.assertTrue(out["ok"])
        self.assertEqual(out["voice"], "zh_meet_m01")
        # 探针请求必须带显式 voice（事故的直接原因就是没带）
        self.assertEqual(sess.post.call_args.kwargs["json"]["voice"], "zh_meet_m01")

    def test_invalid_voice_fails_without_http(self):
        sess = mock.Mock()
        out = tts_probe.probe_tts("http://127.0.0.1:8002", "vivian", session=sess)
        self.assertFalse(out["ok"])
        sess.post.assert_not_called()

    def test_http_500_reports_engine_dead_hint(self):
        sess = mock.Mock()
        sess.post.return_value = self._res(status=500, ctype="application/json",
                                           body=b'{"error":"EngineDead"}')
        out = tts_probe.probe_tts("http://127.0.0.1:8002", "zh_meet_m01", session=sess)
        self.assertFalse(out["ok"])
        self.assertEqual(out["status"], 500)
        self.assertIn("HTTP 500", out["error"])

    def test_json_body_with_200_is_not_ok(self):
        sess = mock.Mock()
        sess.post.return_value = self._res(status=200, ctype="application/json",
                                           body=b'{"error":"no audio"}')
        out = tts_probe.probe_tts("http://127.0.0.1:8002", "zh_meet_m01", session=sess)
        self.assertFalse(out["ok"])
        self.assertIn("不是音频", out["error"])

    def test_short_audio_is_not_ok(self):
        sess = mock.Mock()
        sess.post.return_value = self._res(body=b"RIFF" + b"0" * 100)
        out = tts_probe.probe_tts("http://127.0.0.1:8002", "zh_meet_m01", session=sess)
        self.assertFalse(out["ok"])
        self.assertIn("过短", out["error"])

    def test_connection_error_is_reported(self):
        sess = mock.Mock()
        sess.post.side_effect = ConnectionError("connection refused")
        out = tts_probe.probe_tts("http://127.0.0.1:8002", "zh_meet_m01", session=sess)
        self.assertFalse(out["ok"])
        self.assertIn("连不上", out["error"])


if __name__ == "__main__":
    unittest.main()
