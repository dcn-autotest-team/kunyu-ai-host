"""#923 语音合成失败/全静音服务端信号：归一化、直播门控、Show State 与 host status。"""
import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from host import runner as runner_mod
from server import host_routes, speech_health
from server.show_state import ShowState
from tts import status as tts_status


class NormalizeSpeechHealthTest(unittest.TestCase):
    def test_default_and_normal(self):
        self.assertEqual(speech_health.normalize_speech_health(None), {
            "ok": True, "degraded": False, "error": None, "silent": False,
        })
        normal = speech_health.normalize_speech_health({"degraded": False})
        self.assertTrue(normal["ok"])
        self.assertFalse(normal["degraded"])
        self.assertFalse(normal["silent"])

    def test_error_marks_degraded_and_silence_is_detected(self):
        failed = speech_health.normalize_speech_health(
            {"error": "开场音色不可用，本句未播。请检查音色后再播。"})
        self.assertFalse(failed["ok"])
        self.assertTrue(failed["degraded"])
        self.assertEqual(failed["error"], "开场音色不可用，本句未播。请检查音色后再播。")
        self.assertFalse(failed["silent"])

        silent = speech_health.normalize_speech_health({"error": "语音只输出了静音"})
        self.assertTrue(silent["degraded"])
        self.assertTrue(silent["silent"])


class CurrentSpeechHealthTest(unittest.TestCase):
    def test_stale_error_is_hidden_outside_live_meeting(self):
        with patch.object(speech_health, "_runner_brain",
                          return_value=SimpleNamespace(state="idle")), \
             patch("tts.status.last_error", return_value="残留错误"):
            data = speech_health.current_speech_health()
        self.assertTrue(data["ok"])
        self.assertFalse(data["degraded"])
        self.assertIsNone(data["error"])

    def test_live_meeting_exposes_tts_error_and_silence(self):
        for state in ("discussing", "closing"):
            with self.subTest(state=state), \
                 patch.object(speech_health, "_runner_brain",
                              return_value=SimpleNamespace(state=state)), \
                 patch("tts.status.last_error", return_value="语音只输出了静音"):
                data = speech_health.current_speech_health()
            self.assertTrue(data["degraded"])
            self.assertTrue(data["silent"])
            self.assertEqual(data["error"], "语音只输出了静音")

    def test_live_meeting_without_error_is_ok(self):
        with patch.object(speech_health, "_runner_brain",
                          return_value=SimpleNamespace(state="discussing")), \
             patch("tts.status.last_error", return_value=None):
            data = speech_health.current_speech_health()
        self.assertTrue(data["ok"])
        self.assertFalse(data["degraded"])


class ShowStateSpeechHealthTest(unittest.TestCase):
    def setUp(self):
        self.state = ShowState(state_path="", audit_path="")

    def test_snapshot_and_preflight_report_speech_failure(self):
        self.state.speech_health_provider = lambda: {
            "degraded": True, "error": "语音只输出了静音", "silent": True,
        }
        snap = self.state.snapshot()
        expected = {"ok": False, "degraded": True, "error": "语音只输出了静音",
                    "silent": True}
        self.assertEqual(snap["speech"], expected)
        self.assertEqual(snap["preflight"]["speech"], expected)
        by_id = {item["id"]: item for item in snap["preflight"]["checks"]}
        self.assertFalse(by_id["audio"]["ok"])
        self.assertIn("语音只输出了静音", by_id["audio"]["detail"])
        # 语音失败不冒充渲染降级（#924）。
        self.assertFalse(snap["render"]["degraded"])
        self.assertTrue(by_id["audio"]["critical"] is False)

    def test_tts_500_without_silent_flag_uses_generic_failure_copy(self):
        self.state.speech_health_provider = lambda: {
            "degraded": True, "error": "开场音色不可用，本句未播。请检查音色后再播。",
            "silent": False,
        }
        preflight = self.state.preflight()
        by_id = {item["id"]: item for item in preflight["checks"]}
        self.assertFalse(by_id["audio"]["ok"])
        self.assertIn("语音合成失败", by_id["audio"]["detail"])
        self.assertIn("本句未播", by_id["audio"]["detail"])

    def test_render_degraded_keeps_speech_normal(self):
        self.state.render_health_provider = lambda: {
            "degraded": True, "audio_only": True,
            "error": "render failed: Connection refused", "probe_healthy": False,
        }
        snap = self.state.snapshot()
        self.assertTrue(snap["render"]["degraded"])
        self.assertTrue(snap["speech"]["ok"])
        self.assertFalse(snap["speech"]["degraded"])
        by_id = {item["id"]: item for item in snap["preflight"]["checks"]}
        self.assertFalse(by_id["avatar"]["ok"])
        self.assertTrue(by_id["audio"]["ok"])
        self.assertEqual(by_id["audio"]["detail"], "声音输出正常")

    def test_speech_recovers_and_bad_provider_cannot_break_snapshot(self):
        self.state.speech_health_provider = lambda: {
            "degraded": True, "error": "语音只输出了静音", "silent": True,
        }
        self.assertTrue(self.state.preflight()["speech"]["degraded"])
        self.state.speech_health_provider = None
        recovered = self.state.preflight()
        by_id = {item["id"]: item for item in recovered["checks"]}
        self.assertTrue(by_id["audio"]["ok"])
        self.assertEqual(by_id["audio"]["detail"], "声音输出正常")
        self.assertTrue(recovered["speech"]["ok"])
        self.state.speech_health_provider = lambda: (
            _ for _ in ()).throw(RuntimeError("broken"))
        snap = self.state.snapshot()
        self.assertTrue(snap["speech"]["ok"])
        self.assertFalse(snap["speech"]["degraded"])


class HostStatusSpeechTest(unittest.IsolatedAsyncioTestCase):
    async def _status(self, base):
        with patch.object(host_routes.runner, "status", return_value=dict(base)), \
             patch.object(host_routes, "get_voice_switch_gate",
                          return_value=SimpleNamespace(snapshot=lambda: {})), \
             patch.object(host_routes.share_token, "public_base_url",
                          return_value=None), \
             patch.object(host_routes.caption_translate, "get_engine",
                          return_value=SimpleNamespace(circuit_status=lambda: {})):
            response = await host_routes.status(
                SimpleNamespace(app=SimpleNamespace(get=lambda *a, **k: None)))
        return json.loads(response.body)["data"]

    async def test_host_status_passes_tts_error_and_degraded_flag(self):
        data = await self._status({
            "running": True, "tts_error": "开场音色不可用，本句未播。请检查音色后再播。",
            "tts_degraded": True, "render_audio_only": False, "render_error": None,
        })
        self.assertEqual(data["tts_error"], "开场音色不可用，本句未播。请检查音色后再播。")
        self.assertTrue(data["tts_degraded"])
        self.assertFalse(data["render_degraded"])

    async def test_host_status_normal_speech_is_not_degraded(self):
        data = await self._status({
            "running": False, "tts_error": None, "tts_degraded": False,
            "render_audio_only": False, "render_error": None,
        })
        self.assertIsNone(data["tts_error"])
        self.assertFalse(data["tts_degraded"])
        self.assertFalse(data["render_degraded"])


class RunnerSpeechStatusTest(unittest.TestCase):
    def _status(self, tts_err):
        r = runner_mod.HostRunner()
        r.capture = "none"
        r.brain = None
        r.asr = None
        r.source = None
        with patch("tts.status.last_error", return_value=tts_err):
            return r.status()

    def test_runner_marks_tts_degraded_from_shared_error(self):
        data = self._status("主语音与兜底全部失败，未播出音频")
        self.assertEqual(data["tts_error"], "主语音与兜底全部失败，未播出音频")
        self.assertTrue(data["tts_degraded"])
        normal = self._status(None)
        self.assertIsNone(normal["tts_error"])
        self.assertFalse(normal["tts_degraded"])

    def test_new_meeting_start_clears_previous_tts_error(self):
        tts_status.mark_error("上一场残留")
        self.addCleanup(tts_status.mark_ok)
        runner_mod.reset_tts_status()
        self.assertIsNone(tts_status.last_error())


class ExplicitRetryResetsFailoverTest(unittest.TestCase):
    def test_omni_and_kuntai_reset_failover_cooldown(self):
        import time
        from tts.kuntai import KuntaiTTS
        from tts.omnitts import OmniTTS
        omni = OmniTTS.__new__(OmniTTS)
        omni._omni_down_until = time.time() + 60
        fb = SimpleNamespace(reset_failover=lambda: setattr(fb, "called", True), called=False)
        omni.fallback = fb
        omni.reset_failover()
        self.assertEqual(omni._omni_down_until, 0.0)
        self.assertTrue(fb.called)
        kuntai = KuntaiTTS.__new__(KuntaiTTS)
        kuntai._fallback_until = time.time() + 60
        kuntai._primary_ok_until = time.time() + 30
        kuntai._last_primary_error = "previous"
        kuntai.reset_failover()
        self.assertEqual(kuntai._fallback_until, 0.0)
        self.assertEqual(kuntai._primary_ok_until, 0.0)
        self.assertIsNone(kuntai._last_primary_error)

    def test_host_speak_retry_resets_avatar_tts_failover(self):
        tts = SimpleNamespace(reset_failover=lambda: setattr(tts, "called", True), called=False)
        avatar = SimpleNamespace(tts=tts)
        sm = SimpleNamespace(get_session=lambda sid: avatar if sid == "sid-retry" else None)
        with patch("server.session_manager.session_manager", sm):
            self.assertTrue(host_routes._reset_tts_failover(
                SimpleNamespace(sessionid="sid-retry")))
            self.assertFalse(host_routes._reset_tts_failover(
                SimpleNamespace(sessionid="other")))
        self.assertTrue(tts.called)


if __name__ == "__main__":
    unittest.main()
