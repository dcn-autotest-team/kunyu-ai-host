"""#924 渲染降级服务端信号：归一化、探活/会话合成、host status 透出。"""
import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from server import host_routes
from server import render_health


class _App:
    def __init__(self, supervisor=None):
        self.supervisor = supervisor

    def get(self, key, default=None):
        return self.supervisor if key == "program_supervisor" else default


class NormalizeRenderHealthTest(unittest.TestCase):
    def test_default_and_healthy(self):
        self.assertEqual(render_health.normalize_render_health(None), {
            "ok": True, "degraded": False, "audio_only": False,
            "error": None, "probe_healthy": None,
        })
        healthy = render_health.normalize_render_health({"probe_healthy": True})
        self.assertTrue(healthy["ok"])
        self.assertFalse(healthy["degraded"])
        self.assertIs(healthy["probe_healthy"], True)

    def test_audio_only_and_error_mark_degraded(self):
        audio = render_health.normalize_render_health(
            {"audio_only": True, "error": "render failed: conn refused",
             "probe_healthy": True})
        self.assertFalse(audio["ok"])
        self.assertTrue(audio["degraded"])
        self.assertTrue(audio["audio_only"])
        self.assertEqual(audio["error"], "render failed: conn refused")

    def test_unhealthy_probe_alone_marks_degraded(self):
        probe = render_health.normalize_render_health(
            {"probe_healthy": False, "probe_error": "Cannot connect to host"})
        self.assertTrue(probe["degraded"])
        self.assertFalse(probe["audio_only"])
        self.assertEqual(probe["error"], "Cannot connect to host")
        generic = render_health.normalize_render_health({"probe_healthy": False})
        self.assertEqual(generic["error"], "渲染服务健康检查未通过")


class CurrentRenderHealthTest(unittest.TestCase):
    def test_combines_supervisor_probe_and_avatar_status(self):
        app = _App(SimpleNamespace(snapshot=lambda: {"healthy": True, "error": ""}))
        with patch.object(render_health, "_avatar_render_status",
                          return_value={"audio_only": True,
                                        "error": "render failed: HTTP 500"}):
            data = render_health.current_render_health(app)
        self.assertTrue(data["degraded"])
        self.assertTrue(data["audio_only"])
        self.assertEqual(data["error"], "render failed: HTTP 500")

    def test_include_avatar_false_reads_only_probe(self):
        app = _App(SimpleNamespace(snapshot=lambda: {"healthy": False, "error": "connect refused"}))
        with patch.object(render_health, "_avatar_render_status",
                          side_effect=AssertionError("avatar must not be read")):
            data = render_health.current_render_health(app, include_avatar=False)
        self.assertTrue(data["degraded"])
        self.assertEqual(data["error"], "connect refused")


class HostStatusRenderMergeTest(unittest.IsolatedAsyncioTestCase):
    async def _status(self, app, base):
        with patch.object(host_routes.runner, "status", return_value=dict(base)), \
             patch.object(host_routes, "get_voice_switch_gate",
                          return_value=SimpleNamespace(snapshot=lambda: {})), \
             patch.object(host_routes.share_token, "public_base_url",
                          return_value=None), \
             patch.object(host_routes.caption_translate, "get_engine",
                          return_value=SimpleNamespace(circuit_status=lambda: {})):
            response = await host_routes.status(SimpleNamespace(app=app))
        return json.loads(response.body)["data"]

    async def test_unhealthy_probe_surfaces_before_first_speech(self):
        app = _App(SimpleNamespace(snapshot=lambda: {"healthy": False, "error": "connect refused"}))
        data = await self._status(app, {
            "running": False, "render_audio_only": False, "render_error": None,
            "tts_error": None,
        })
        # 现有字段语义不变；新增降级字段与提前暴露的 render_error。
        self.assertEqual(data["render_error"], "connect refused")
        self.assertFalse(data["render_audio_only"])
        self.assertTrue(data["render_degraded"])
        self.assertIs(data["render_probe_healthy"], False)

    async def test_avatar_error_fields_are_not_overwritten_by_healthy_probe(self):
        app = _App(SimpleNamespace(snapshot=lambda: {"healthy": True, "error": ""}))
        data = await self._status(app, {
            "running": True, "render_audio_only": True,
            "render_error": "render failed: HTTP 500", "tts_error": None,
        })
        self.assertEqual(data["render_error"], "render failed: HTTP 500")
        self.assertTrue(data["render_audio_only"])
        self.assertTrue(data["render_degraded"])
        self.assertIs(data["render_probe_healthy"], True)


if __name__ == "__main__":
    unittest.main()
