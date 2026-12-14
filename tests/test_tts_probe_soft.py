"""#142 补：会前出声探针必须区分「不确定」与「确定毒化」。

调用方（/api/meeting/start）按 soft 决定放行还是 503：
- soft=True：连不上、超时、代理层 5xx（无引擎错误体）→ 记 warning 放行；
- soft=False：音色非法、引擎明确报错（JSON/4xx/5xx 带错误体）、返回非音频、
  音频过短 → 硬拒。
默认超时压到 8s（探针在开会同步路径上）。
"""
import os
import unittest
from unittest import mock

from host import tts_probe


def _res(status=200, ctype="audio/wav", body=b"RIFF" + b"0" * 4000):
    r = mock.Mock()
    r.status_code = status
    r.content = body
    r.headers = {"Content-Type": ctype}
    return r


class ProbeVerdictTest(unittest.TestCase):
    def test_connection_error_is_soft(self):
        sess = mock.Mock()
        sess.post.side_effect = ConnectionError("connection refused")
        out = tts_probe.probe_tts("http://127.0.0.1:8004", "zh_meet_m01", session=sess)
        self.assertFalse(out["ok"])
        self.assertTrue(out["soft"])
        self.assertIn("连不上", out["error"])

    def test_timeout_is_soft(self):
        sess = mock.Mock()
        sess.post.side_effect = TimeoutError("read timed out")
        out = tts_probe.probe_tts("http://127.0.0.1:8004", "zh_meet_m01", session=sess)
        self.assertFalse(out["ok"])
        self.assertTrue(out["soft"])

    def test_gateway_5xx_without_error_body_is_soft(self):
        sess = mock.Mock()
        sess.post.return_value = _res(status=503, ctype="text/html", body=b"<html>busy</html>")
        out = tts_probe.probe_tts("http://127.0.0.1:8004", "zh_meet_m01", session=sess)
        self.assertFalse(out["ok"])
        self.assertTrue(out["soft"])

    def test_engine_error_body_is_hard(self):
        sess = mock.Mock()
        sess.post.return_value = _res(status=500, ctype="application/json",
                                     body=b'{"error":"EngineDeadError"}')
        out = tts_probe.probe_tts("http://127.0.0.1:8004", "zh_meet_m01", session=sess)
        self.assertFalse(out["ok"])
        self.assertFalse(out["soft"])
        self.assertIn("HTTP 500", out["error"])

    def test_invalid_voice_is_hard(self):
        sess = mock.Mock()
        out = tts_probe.probe_tts("http://127.0.0.1:8004", "vivian", session=sess)
        self.assertFalse(out["ok"])
        self.assertFalse(out["soft"])
        sess.post.assert_not_called()

    def test_json_body_with_200_is_hard(self):
        sess = mock.Mock()
        sess.post.return_value = _res(status=200, ctype="application/json",
                                     body=b'{"error":"no audio"}')
        out = tts_probe.probe_tts("http://127.0.0.1:8004", "zh_meet_m01", session=sess)
        self.assertFalse(out["ok"])
        self.assertFalse(out["soft"])

    def test_short_audio_is_hard(self):
        sess = mock.Mock()
        sess.post.return_value = _res(body=b"RIFF" + b"0" * 100)
        out = tts_probe.probe_tts("http://127.0.0.1:8004", "zh_meet_m01", session=sess)
        self.assertFalse(out["ok"])
        self.assertFalse(out["soft"])

    def test_default_timeout_is_eight_seconds(self):
        sess = mock.Mock()
        sess.post.return_value = _res()
        with mock.patch.dict(os.environ, {"HOST_TTS_PROBE_TIMEOUT": ""}):
            tts_probe.probe_tts("http://127.0.0.1:8004", "zh_meet_m01", session=sess)
        self.assertEqual(sess.post.call_args.kwargs["timeout"], (5.0, 8.0))

    def test_timeout_env_override(self):
        sess = mock.Mock()
        sess.post.return_value = _res()
        with mock.patch.dict(os.environ, {"HOST_TTS_PROBE_TIMEOUT": "3"}):
            tts_probe.probe_tts("http://127.0.0.1:8004", "zh_meet_m01", session=sess)
        self.assertEqual(sess.post.call_args.kwargs["timeout"], (3.0, 3.0))


if __name__ == "__main__":
    unittest.main()
