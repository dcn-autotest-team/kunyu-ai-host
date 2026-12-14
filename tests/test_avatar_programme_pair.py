"""Paired avatar/voice changes: real HTTP handlers and on-disk settings; no venue/GPU."""
import io
import json
import os
import tempfile
import unittest
import wave
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from server import avatar_routes as avatar
from server import programme_routes, programme_state
from server.session_manager import session_manager


class AvatarProgrammePairTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        env = patch.dict(os.environ, {
            "KUNYU_PROGRAMME_PATH": str(self.base / "programme.json"),
            "KUNYU_CONTROL_TOKEN": "pair-test",
            "HOST_TTS_VOICE": "",
        })
        env.start()
        self.addCleanup(env.stop)
        self.library_status = 200
        self.spoken = []
        async def voices(request):
            return web.json_response({"voices": ["base", "alto", "tenor"]}, status=self.library_status)
        async def speech(request):
            body = await request.json()
            self.spoken.append(body.get("voice"))
            pcm = {"alto": b"\x01\x00", "tenor": b"\x02\x00", "base": b"\x03\x00"}[body["voice"]]
            out = io.BytesIO()
            with wave.open(out, "wb") as w:
                w.setparams((1, 2, 16000, 0, "NONE", ""))
                w.writeframes(pcm * 80)
            return web.Response(body=out.getvalue(), content_type="audio/wav")
        synth = web.Application()
        synth.router.add_get("/v1/audio/voices", voices)
        synth.router.add_post("/v1/audio/speech", speech)
        fake_tts = TestServer(synth)
        await fake_tts.start_server()
        self.addAsyncCleanup(fake_tts.close)
        self.opt = SimpleNamespace(model="remote_m150", avatar_id="tpl_old", REF_FILE="base",
                                   TTS_SERVER=str(fake_tts.make_url("/")).rstrip("/"))
        self.running = False
        host = SimpleNamespace(runner=SimpleNamespace(status=lambda: {"running": self.running}))
        fake_runner = patch.dict("sys.modules", {"host.runner": host})
        fake_runner.start()
        self.addCleanup(fake_runner.stop)
        self.render_voice = []
        async def render(url, face):
            self.render_voice.append(programme_state.programme_voice())
            return {"frames": 3}
        self.hot_swap = AsyncMock(side_effect=render)
        self.observed = []
        self.bridge_result = {"delivered": True, "acked": True}
        async def bridge(app):
            self.observed.append((self.opt.avatar_id, programme_state.programme_voice()))
            return self.bridge_result
        base = self.base
        templates = base / "templates"
        for face in ("tpl_old", "tpl_new"):
            folder = templates / face
            folder.mkdir(parents=True)
            (folder / "avatar_info.json").write_text('{"frame_count":3}')
        self.cfg, self.unit, self.drop = [base / k for k in ("config", "unit", "drop")]
        self.cfg.write_text("avatar_id: tpl_old\n")
        self.unit.write_text("ExecStart=run --avatar_id tpl_old\n")
        self.drop.write_text("old drop\n")
        self.rtc = SimpleNamespace(shutdown=AsyncMock(), _current_program_sid=lambda: "stage")
        self.active = {}
        sessions = patch.object(session_manager, "sessions", self.active)
        sessions.start()
        self.addCleanup(sessions.stop)
        self.wait = AsyncMock(return_value={"avatar_id": "tpl_old", "frames": 3})
        patcher = patch.multiple(avatar, _APP_ROOT=base, _MUSETALK_AVATARS=templates,
            _CONFIG_PATH=self.cfg, _APP_UNIT=self.unit, _RENDER_DROPIN=self.drop,
            _BACKUP_ROOT=base / "backups", _systemctl=Mock(), _render_hot_swap=self.hot_swap,
            _render_health=AsyncMock(return_value={"avatar_id": "tpl_new", "frames": 3}),
            _wait_render=self.wait, _reconnect_stage_after_switch=bridge)
        patcher.start()
        self.addCleanup(patcher.stop)
        app = web.Application()
        app["opt"] = self.opt
        app["rtc_manager"] = self.rtc
        from server.show_routes import SHOW_STATE
        self.stage_desired = "disconnected"
        self.stage_conn = "idle"
        app[SHOW_STATE] = SimpleNamespace(snapshot=lambda: {"avatar":{"desired":self.stage_desired,"conn":self.stage_conn}})
        app.router.add_post("/api/avatar/activate", avatar.activate_avatar)
        app.router.add_get("/api/programme", programme_routes.get_programme)
        app.router.add_post("/api/tts/preview", programme_routes.preview_tts)
        self.http = TestClient(TestServer(app))
        await self.http.start_server()
        self.addAsyncCleanup(self.http.close)
        programme_state.save("tenor", "existing")

    async def take(self, face, token=True, **fields):
        headers = {"X-Control-Token": "pair-test"} if token else {}
        async with self.http.post("/api/avatar/activate", json={"avatar_id": face, **fields}, headers=headers) as r:
            return r.status, await r.json()

    def unchanged(self):
        self.assertEqual((self.opt.avatar_id, programme_state.programme_voice()), ("tpl_old", "tenor"))
        self.assertEqual(self.observed, [])
        self.rtc.shutdown.assert_not_awaited()

    async def test_change_commits_both_before_reconnect_and_preview_synthesis(self):
        status, body = await self.take("tpl_new", voice="alto")
        self.assertEqual(status, 200)
        self.assertEqual((body["data"]["voice"], body["data"]["voice_changed"]), ("alto", True))
        self.assertEqual(self.render_voice, ["tenor"])
        self.assertEqual(self.observed, [("tpl_new", "alto")])
        self.rtc.shutdown.assert_awaited_once()
        async with self.http.get("/api/programme") as r:
            self.assertEqual((await r.json())["data"]["voice"], "alto")
        async with self.http.post("/api/tts/preview", json={"text": "新主持声音"}) as r:
            self.assertEqual(r.status, 200)
            with wave.open(io.BytesIO(await r.read()), "rb") as w:
                self.assertEqual(w.readframes(1), b"\x01\x00")
        self.assertEqual(self.spoken, ["alto"])

    async def test_same_face_voice_only_rebinds_without_render_or_global_shutdown(self):
        status, body = await self.take("tpl_old", voice="alto")
        self.assertEqual(status, 200)
        self.assertFalse(body["data"]["changed"])
        self.assertTrue(body["data"]["voice_changed"])
        self.hot_swap.assert_not_awaited()
        self.rtc.shutdown.assert_not_awaited()
        self.assertEqual(self.observed, [("tpl_old", "alto")])

    async def test_already_applied_pair_does_nothing(self):
        self.active["stage"] = SimpleNamespace(opt=SimpleNamespace(REF_FILE="tenor"))
        status, body = await self.take("tpl_old", voice="tenor")
        self.assertEqual(status, 200)
        self.assertFalse(body["data"]["voice_changed"])
        self.hot_swap.assert_not_awaited()
        self.unchanged()

    async def test_already_saved_but_stale_session_is_recovered(self):
        self.active["stage"] = SimpleNamespace(opt=SimpleNamespace(REF_FILE="alto"))
        status, body = await self.take("tpl_old", voice="tenor")
        self.assertEqual(status, 200)
        self.assertFalse(body["data"]["voice_changed"])
        self.assertEqual(self.observed, [("tpl_old", "tenor")])
        self.hot_swap.assert_not_awaited()

    async def test_omitted_voice_preserves_legacy_response_and_settings(self):
        status, body = await self.take("tpl_new", token=False)
        self.assertEqual(status, 200)
        self.assertNotIn("voice", body["data"])
        self.assertEqual(self.observed, [("tpl_new", "tenor")])

    async def test_explicit_default_clears_override_and_rebinds(self):
        status, body = await self.take("tpl_old", voice="")
        self.assertEqual(status, 200)
        self.assertEqual(body["data"]["voice"], "")
        self.assertEqual(self.observed, [("tpl_old", "")])
        async with self.http.post("/api/tts/preview", json={"text": "默认音色"}) as r:
            self.assertEqual(r.status, 200)
        self.assertEqual(self.spoken, ["base"])

    async def test_invalid_unknown_and_unverifiable_voice_keep_pair(self):
        for bad in (None, 1, [], "x" * 201, "missing"):
            status, _ = await self.take("tpl_new", voice=bad)
            self.assertEqual(status, 400, bad)
        self.library_status = 503
        status, _ = await self.take("tpl_new", voice="alto")
        self.assertEqual(status, 503)
        self.hot_swap.assert_not_awaited()
        self.unchanged()

    async def test_pair_rejects_unsafe_voice_even_if_advertised(self):
        with patch.object(programme_routes, "_known_voices", return_value=["vivian", "base"]) as catalog:
            for bad in ("vivian", "  "):
                with self.subTest(voice=bad):
                    self.assertEqual((await self.take("tpl_old", voice=bad))[0], 400)
                    self.unchanged()
            self.opt.REF_FILE = "vivian"
            self.assertEqual((await self.take("tpl_new", voice=""))[0], 400)
            catalog.assert_not_awaited()
        self.hot_swap.assert_not_awaited()
        self.unchanged()

    async def test_meeting_and_token_and_fixed_host_voice_gate_both(self):
        status, _ = await self.take("tpl_new", token=False, voice="alto")
        self.assertEqual(status, 401)
        self.running = True
        for face in ("tpl_new", "tpl_old"):
            status, _ = await self.take(face, voice="alto")
            self.assertEqual(status, 409)
        self.running = False
        with patch.dict(os.environ, {"HOST_TTS_VOICE": "tenor"}):
            status, _ = await self.take("tpl_new", voice="alto")
            self.assertEqual(status, 409)
        self.hot_swap.assert_not_awaited()
        self.unchanged()

    async def test_render_failure_never_changes_voice(self):
        self.hot_swap.side_effect = RuntimeError("no render")
        self.wait.side_effect = [None, {"avatar_id": "tpl_old", "frames": 3}]
        status, body = await self.take("tpl_new", voice="alto")
        self.assertEqual(status, 500)
        self.assertIn("已回滚", body["msg"])
        self.assertEqual(self.cfg.read_text(), "avatar_id: tpl_old\n")
        self.unchanged()

    async def test_voice_persistence_failure_rolls_back_face(self):
        with patch.object(programme_state, "save", side_effect=OSError("read-only")):
            status, body = await self.take("tpl_new", voice="alto")
        self.assertEqual(status, 500)
        self.assertIn("已回滚", body["msg"])
        self.assertEqual((self.cfg.read_text(), self.unit.read_text(), self.drop.read_text()),
                         ("avatar_id: tpl_old\n", "ExecStart=run --avatar_id tpl_old\n", "old drop\n"))
        self.unchanged()

    async def test_offline_stage_is_not_claimed_as_live(self):
        self.bridge_result = {"delivered": False, "acked": False}
        status, body = await self.take("tpl_old", voice="alto")
        self.assertEqual(status, 200)
        self.assertEqual(body["data"]["stage_reconnect"], {"delivered": False, "acked": False})

    async def test_connected_stage_blocks_face_switch_but_allows_voice_rebind(self):
        self.stage_desired = "connected"
        # 换形象要重启渲染：连接保留中仍拒绝（force 也不能绕过这条）。
        status, result = await self.take("tpl_new", voice="alto", force=True)
        self.assertEqual(status, 409)
        self.assertIn("结束会议", result.get("msg", ""))
        self.assertEqual(self.opt.avatar_id, "tpl_old")
        # 只换音色：不换形象、不重启渲染，保存音色并让舞台重绑媒体会话。
        status, body = await self.take("tpl_old", voice="alto")
        self.assertEqual(status, 200)
        self.assertTrue(body["data"]["voice_changed"])
        self.assertEqual(body["data"]["stage_reconnect"], {"delivered": True, "acked": True})
        self.assertEqual((self.opt.avatar_id, programme_state.programme_voice()), ("tpl_old", "alto"))
        self.assertEqual(self.observed, [("tpl_old", "alto")])
        self.hot_swap.assert_not_awaited()
        self.rtc.shutdown.assert_not_awaited()

    async def test_capture_only_can_prepare_two_profiles_without_a_live_programme(self):
        import sys
        status = sys.modules["host.runner"].runner
        status.status = lambda: {"running": True, "asr_connected": True, "brain": {"state": "closed"}}
        self.rtc.pcs = set()
        self.rtc._current_program_sid = lambda: None
        tpl = self.base / "templates" / "tpl_next"
        tpl.mkdir()
        (tpl / "avatar_info.json").write_text('{"frame_count":3}')
        for face, voice in (("tpl_new", "alto"), ("tpl_next", "base")):
            with patch.object(avatar, "_render_health", AsyncMock(return_value={"avatar_id":face,"frames":3})):
                code, body = await self.take(face, voice=voice)
            self.assertEqual(code, 200, body)
            self.assertEqual((self.opt.avatar_id, programme_state.programme_voice()), (face, voice))

    async def test_capture_only_never_overrides_owned_or_reconnecting_media(self):
        import sys
        status = sys.modules["host.runner"].runner
        status.status = lambda: {"running": True, "asr_connected": True, "brain": {"state":"closed"}}
        self.rtc.pcs = set()
        self.rtc._current_program_sid = lambda: None
        self.stage_desired = "connected"
        self.assertEqual((await self.take("tpl_new", voice="alto"))[0], 409)
        self.stage_desired = "disconnected"
        self.stage_conn = "unknown"
        self.assertEqual((await self.take("tpl_new", voice="alto"))[0], 409)
        self.stage_conn = "idle"
        self.rtc.pcs.add(object())
        self.assertEqual((await self.take("tpl_new", voice="alto"))[0], 409)
        self.rtc.pcs.clear()
        self.rtc._current_program_sid = lambda: "live-rtc"
        self.assertEqual((await self.take("tpl_new", voice="alto"))[0], 409)
        status.status = lambda: {"running": True, "asr_connected": True, "brain": {"state":"discussing"}}
        self.rtc._current_program_sid = lambda: None
        self.assertEqual((await self.take("tpl_new", voice="alto"))[0], 409)
        self.unchanged()

    async def test_capture_only_aborts_if_meeting_starts_during_voice_validation(self):
        import sys
        self.rtc.pcs = set()
        self.rtc._current_program_sid = lambda: None
        host = sys.modules["host.runner"].runner
        host.status = lambda: {"running":True, "asr_connected":True, "brain":{"state":"closed"}}
        async def catalog(_request):
            host.status = lambda: {"running":True, "asr_connected":True, "brain":{"state":"discussing"}}
            return ["alto"]
        with patch.object(programme_routes,"_known_voices",catalog):
            code, body = await self.take("tpl_new",voice="alto")
        self.assertEqual(code,409,body)
        self.assertIn("状态已变化", body["msg"])
        self.hot_swap.assert_not_awaited()
        self.unchanged()
