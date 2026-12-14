"""部署侧守卫的单测：音色代理改写规则 + 守护决策矩阵（离线）。

运行：
    python -m unittest tests.test_tts_guard_deploy -v
"""

import asyncio
import importlib.util
import json
import pathlib
import unittest

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

_ROOT = pathlib.Path(__file__).resolve().parents[1]


def _load(module_name: str, rel_path: str):
    spec = importlib.util.spec_from_file_location(module_name, _ROOT / rel_path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


proxy = _load("kunyu_voice_proxy", "deploy/tts/voice_proxy.py")
supervisor = _load("kunyu_tts_supervisor", "deploy/tts/tts_supervisor.py")


class SanitizeSpeechRequestTest(unittest.TestCase):
    def test_empty_voice_rewritten_to_default(self):
        body, notes = proxy.sanitize_speech_request({"input": "你好"}, "zh_meet_m01")
        self.assertEqual(body["voice"], "zh_meet_m01")
        self.assertTrue(any("不合法" in n for n in notes))

    def test_placeholder_voice_rewritten(self):
        for bad in ("default", "vivian", "  ", None):
            body, notes = proxy.sanitize_speech_request({"input": "x", "voice": bad}, "zh_meet_m01")
            self.assertEqual(body["voice"], "zh_meet_m01", msg=f"bad={bad!r}")
            self.assertTrue(notes)

    def test_valid_voice_kept(self):
        body, notes = proxy.sanitize_speech_request({"input": "x", "voice": "zh_spark_yanglan"}, "zh_meet_m01")
        self.assertEqual(body["voice"], "zh_spark_yanglan")
        self.assertFalse(any("voice" in n for n in notes))

    def test_pcm_format_rewritten_to_wav(self):
        body, notes = proxy.sanitize_speech_request(
            {"input": "x", "voice": "zh_meet_m01", "response_format": "pcm"}, "zh_meet_m01")
        self.assertEqual(body["response_format"], "wav")
        self.assertTrue(any("response_format" in n for n in notes))

    def test_supported_format_kept(self):
        body, notes = proxy.sanitize_speech_request(
            {"input": "x", "voice": "zh_meet_m01", "response_format": "mp3"}, "zh_meet_m01")
        self.assertEqual(body["response_format"], "mp3")
        self.assertFalse(notes)

    def test_bad_default_voice_raises(self):
        with self.assertRaises(ValueError):
            proxy.sanitize_speech_request({"input": "x"}, "vivian")

    def test_non_dict_payload_is_flagged(self):
        body, notes = proxy.sanitize_speech_request(["not", "a", "dict"], "zh_meet_m01")
        self.assertEqual(body, {})
        self.assertTrue(notes)


class SupervisorDecideTest(unittest.TestCase):
    def _decide(self, **kw):
        base = dict(health_ok=False, engine_alive=False, in_meeting=False,
                    restarts_last_hour=0, seconds_since_restart=1e9)
        base.update(kw)
        return supervisor.decide(**base)

    def test_healthy_is_noop(self):
        self.assertEqual(self._decide(health_ok=True, engine_alive=True), "ok")

    def test_health_ok_but_engine_dead_triggers_restart(self):
        # 这正是事故发生后的形态：端口/健康在、引擎已死
        self.assertEqual(self._decide(health_ok=True, engine_alive=False), "restart")

    def test_dead_engine_and_dead_health_restarts(self):
        self.assertEqual(self._decide(), "restart")

    def test_meeting_in_progress_defers(self):
        self.assertEqual(self._decide(in_meeting=True), "wait-meeting")

    def test_meeting_restart_can_be_allowed(self):
        self.assertEqual(
            supervisor.decide(health_ok=False, engine_alive=False, in_meeting=True,
                              restarts_last_hour=0, seconds_since_restart=1e9,
                              restart_in_meeting=True),
            "restart")

    def test_hourly_cap_backs_off(self):
        self.assertEqual(self._decide(restarts_last_hour=3, max_per_hour=3), "backoff")

    def test_min_gap_backs_off(self):
        self.assertEqual(self._decide(seconds_since_restart=10, min_gap=90), "backoff")


class ProxyEndToEndTest(unittest.TestCase):
    """真起两个 aiohttp 服务（假上游 + 代理），验证语音请求被改写后再转发。"""

    def test_empty_voice_is_rewritten_downstream(self):
        seen = {}

        async def upstream_speech(request):
            seen.update(await request.json())
            return web.Response(body=b"RIFF" + b"0" * 4000, content_type="audio/wav")

        async def upstream_health(request):
            return web.json_response({"status": "ok"})

        async def run():
            upstream_app = web.Application()
            upstream_app.router.add_post("/v1/audio/speech", upstream_speech)
            upstream_app.router.add_get("/health", upstream_health)
            upstream_server = TestServer(upstream_app)
            await upstream_server.start_server()
            proxy.UPSTREAM = str(upstream_server.make_url("")).rstrip("/")
            proxy_app = proxy.build_app()
            client = TestClient(TestServer(proxy_app))
            await client.start_server()
            try:
                res = await client.post("/v1/audio/speech",
                                        json={"input": "你好", "response_format": "pcm"})
                self.assertEqual(res.status, 200)
                self.assertEqual(seen["voice"], proxy.DEFAULT_VOICE)
                self.assertEqual(seen["response_format"], "wav")
            finally:
                await client.close()
                await upstream_server.close()

        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
