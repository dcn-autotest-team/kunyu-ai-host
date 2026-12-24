"""节目设置（/api/programme）与持久化回归。

覆盖：
- 默认无文件时返回空音色 + 服务端默认音色；
- POST 写入 meeting_host/show/programme.json（原子写），GET 能回读；
- 配置了 KUNYU_CONTROL_TOKEN 时 POST 必须带 X-Control-Token；
- JSON 损坏时读回默认值，不影响 /offer 建会话。
"""
import json
import os
import sys
import tempfile
import types
import unittest
from unittest import mock
from pathlib import Path
from types import SimpleNamespace

import numpy as np

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

try:  # Windows 开发机没有 fcntl；fixed cache 的写锁只在 Linux 真实生效
    import fcntl  # noqa: F401
except ImportError:  # pragma: no cover - only on Windows dev boxes
    sys.modules["fcntl"] = types.SimpleNamespace(
        LOCK_EX=1, LOCK_UN=2, flock=lambda *args, **kwargs: None)

from server import programme_state
from server.programme_routes import setup_programme_routes


async def registered_voices(request):
    return web.json_response({"voices": ["zh_meet_m01", "zh_spark_yanglan"],
                              "uploaded_voices": [{"name": "clone_1"}]})


class ProgrammeRoutesTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = Path(self._tmp.name) / "show" / "programme.json"
        self.env = mock.patch.dict(
            os.environ, {"KUNYU_PROGRAMME_PATH": str(self.path)}, clear=False)
        self.env.start()
        self.app = web.Application()
        catalogue = web.Application()
        catalogue.router.add_get("/v1/audio/voices", registered_voices)
        library = TestServer(catalogue)
        await library.start_server()
        self.addAsyncCleanup(library.close)
        self.app["opt"] = SimpleNamespace(REF_FILE="zh_meet_m01", TTS_SERVER=str(library.make_url("/")))
        setup_programme_routes(self.app)
        self.server = TestServer(self.app)
        self.client = TestClient(self.server)
        await self.client.start_server()

    async def asyncTearDown(self):
        await self.client.close()
        self.env.stop()
        self._tmp.cleanup()

    async def test_default_programme_when_file_missing(self):
        async with self.client.get("/api/programme") as resp:
            self.assertEqual(resp.status, 200)
            payload = await resp.json()
        self.assertEqual(payload["code"], 0)
        self.assertEqual(payload["data"]["voice"], "")
        self.assertEqual(payload["data"]["default_voice"], "zh_meet_m01")
        self.assertFalse(self.path.exists())

    async def test_missing_voice_never_creates_or_replaces_settings(self):
        async with self.client.post("/api/programme", json={}) as resp:
            self.assertEqual(resp.status, 400)
            self.assertEqual((await resp.json())["message"], "voice is required")
        self.assertFalse(self.path.exists())

        # Older settings need not have updated_by. Even metadata must survive a bad POST.
        self.path.parent.mkdir(parents=True, exist_ok=True)
        original = b'{"version":1,"voice":"zh_spark_yanglan","updated_at":42}'
        self.path.write_bytes(original)
        with mock.patch("server.programme_routes._known_voices") as library:
            for body in ({"avatar": "tpl_other"}, {"actor": "director"},
                         *({"voice": value} for value in
                           (None, False, True, 0, 1, [], {}, " ", "\t\n", "\u3000"))):
                with self.subTest(body=body):
                    async with self.client.post("/api/programme", json=body) as resp:
                        self.assertEqual(resp.status, 400)
                        self.assertEqual((await resp.json())["code"], "invalid")
                    self.assertEqual(self.path.read_bytes(), original)
                    self.assertEqual(programme_state.programme_voice(), "zh_spark_yanglan")
            library.assert_not_awaited()

    async def test_legacy_empty_override_still_loads_and_can_be_updated(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text('{"version":1,"voice":"","updated_at":42}', encoding="utf-8")
        async with self.client.get("/api/programme") as resp:
            data = (await resp.json())["data"]
        self.assertEqual((data["voice"], data["default_voice"]), ("", "zh_meet_m01"))
        async with self.client.post("/api/programme", json={"voice": "  clone_1  "}) as resp:
            self.assertEqual(resp.status, 200)
        self.assertEqual(programme_state.programme_voice(), "clone_1")

    async def test_post_persists_voice_and_get_reads_it_back(self):
        async with self.client.post("/api/programme",
                                    json={"voice": "zh_meet_m01", "actor": "director"}) as resp:
            self.assertEqual(resp.status, 200)
            payload = await resp.json()
        self.assertEqual(payload["data"]["voice"], "zh_meet_m01")
        self.assertEqual(payload["data"]["updated_by"], "director")

        raw = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(raw["voice"], "zh_meet_m01")
        self.assertEqual(raw["version"], 1)

        async with self.client.get("/api/programme") as resp:
            payload = await resp.json()
        self.assertEqual(payload["data"]["voice"], "zh_meet_m01")

    async def test_version_increments_and_expected_version_guards_concurrency(self):
        """#250：version 每次写入 +1；expected_version 不一致回 409 且不覆盖。"""
        async with self.client.post("/api/programme", json={"voice": "zh_meet_m01"}) as resp:
            first = (await resp.json())["data"]
        self.assertEqual(first["version"], 1)
        async with self.client.post(
                "/api/programme",
                json={"voice": "zh_spark_yanglan", "expected_version": 1}) as resp:
            self.assertEqual(resp.status, 200)
            second = (await resp.json())["data"]
        self.assertEqual(second["version"], 2)

        # 另一个标签页仍拿着 version=1：后写者必须被拒，不能静默覆盖。
        async with self.client.post(
                "/api/programme", json={"voice": "clone_1", "expected_version": 1}) as resp:
            self.assertEqual(resp.status, 409)
            payload = await resp.json()
        self.assertEqual(payload["code"], "conflict")
        self.assertIn("已被其他人修改", payload["message"])
        self.assertEqual(payload["data"]["version"], 2)
        self.assertEqual(programme_state.load()["voice"], "zh_spark_yanglan")
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8"))["version"], 2)

    async def test_updated_at_is_milliseconds_and_legacy_seconds_are_normalised(self):
        async with self.client.post("/api/programme", json={"voice": "zh_meet_m01"}) as resp:
            data = (await resp.json())["data"]
        self.assertGreaterEqual(data["updated_at"], 10 ** 12)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text('{"version":3,"voice":"zh_meet_m01","updated_at":42}',
                             encoding="utf-8")
        self.assertEqual(programme_state.load()["updated_at"], 42000)

    async def test_invalid_expected_version_is_rejected(self):
        for bad in ("1", -1, True, 1.5):
            with self.subTest(expected_version=bad):
                async with self.client.post(
                        "/api/programme",
                        json={"voice": "zh_meet_m01", "expected_version": bad}) as resp:
                    self.assertEqual(resp.status, 400)
                    self.assertEqual((await resp.json())["code"], "invalid")
                self.assertFalse(self.path.exists())

    async def test_empty_voice_clears_override(self):
        async with self.client.post("/api/programme", json={"voice": "clone_1"}) as resp:
            self.assertEqual(resp.status, 200)
        async with self.client.post("/api/programme", json={"voice": "", "actor": "desk"}) as resp:
            self.assertEqual(resp.status, 200)
            payload = await resp.json()
        self.assertEqual(payload["data"]["voice"], "")
        saved = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertNotIn("voice", saved)
        self.assertEqual(saved["updated_by"], "desk")
        self.assertEqual(programme_state.load(), payload["data"])

    async def test_control_token_required_when_configured(self):
        with mock.patch.dict(os.environ, {"KUNYU_CONTROL_TOKEN": "secret"}, clear=False):
            async with self.client.post("/api/programme", json={}) as resp:
                self.assertEqual(resp.status, 401)
            async with self.client.post("/api/programme", json={"voice": "clone_1"}) as resp:
                self.assertEqual(resp.status, 401)
            async with self.client.post(
                    "/api/programme", json={"voice": "clone_1"},
                    headers={"X-Control-Token": "secret"}) as resp:
                self.assertEqual(resp.status, 200)
                payload = await resp.json()
            self.assertEqual(payload["data"]["voice"], "clone_1")

    async def test_unknown_voice_is_rejected_when_library_is_available(self):
        with mock.patch("server.programme_routes._known_voices",
                        new=mock.AsyncMock(return_value=["zh_meet_m01"])):
            async with self.client.post("/api/programme",
                                        json={"voice": "clone_1"}) as resp:
                self.assertEqual(resp.status, 400)
                payload = await resp.json()
            self.assertEqual(payload["code"], "unknown_voice")
            self.assertEqual(payload["data"], {"voices": ["zh_meet_m01"]})
            self.assertEqual(payload["message"], "所选音色已不可用，请重新选择。")
            async with self.client.post("/api/programme",
                                        json={"voice": "zh_meet_m01"}) as resp:
                self.assertEqual(resp.status, 200)
                payload = await resp.json()
            self.assertEqual(payload["data"]["voice"], "zh_meet_m01")

    async def test_post_without_actor_attributes_to_request_source(self):
        async with self.client.post("/api/programme",
                                    json={"voice": "zh_meet_m01"}) as resp:
            self.assertEqual(resp.status, 200)
            payload = await resp.json()
        self.assertEqual(payload["data"]["updated_by"], "ip:127.0.0.1")
        saved = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(saved["updated_by"], "ip:127.0.0.1")

    async def test_show_actor_header_is_used_when_body_omits_actor(self):
        async with self.client.post(
                "/api/programme", json={"voice": "zh_meet_m01"},
                headers={"X-Show-Actor": "desk-7"}) as resp:
            self.assertEqual(resp.status, 200)
            payload = await resp.json()
        self.assertEqual(payload["data"]["updated_by"], "desk-7")

    def test_save_rejects_blank_actor(self):
        with self.assertRaises(ValueError):
            programme_state.save("zh_meet_m01", "   ")
        self.assertFalse(self.path.exists())

    async def test_unavailable_library_preserves_settings_but_allows_explicit_clear(self):
        programme_state.save("zh_meet_m01", "fixture")
        original = self.path.read_bytes()
        with mock.patch("server.programme_routes._known_voices", return_value=None) as library:
            async with self.client.post("/api/programme", json={"voice": "clone_1"}) as resp:
                self.assertEqual(resp.status, 503)
                self.assertIn("音色库读取失败", (await resp.json())["message"])
            self.assertEqual(self.path.read_bytes(), original)
            async with self.client.post("/api/programme", json={"voice": ""}) as resp:
                self.assertEqual(resp.status, 200)
            self.assertNotIn("voice", json.loads(self.path.read_bytes()))
            library.assert_awaited_once()

    async def test_voice_library_outage_is_503_not_server_error(self):
        # #922: raising VoiceCatalogueUnavailable internally must still map to
        # the existing 503 voice_library_unavailable contract for programme writes.
        original = self.app["opt"].TTS_SERVER
        import socket
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            dead = sock.getsockname()[1]
        self.app["opt"].TTS_SERVER = f"http://127.0.0.1:{dead}"
        try:
            async with self.client.post("/api/programme", json={"voice": "zh_meet_m01"}) as resp:
                self.assertEqual(resp.status, 503)
                payload = await resp.json()
            self.assertEqual(payload["code"], "voice_library_unavailable")
            async with self.client.post("/api/programme", json={"voice": ""}) as resp:
                self.assertEqual(resp.status, 200)
        finally:
            self.app["opt"].TTS_SERVER = original

    async def test_unsafe_voice_rejected_locally_before_lookup_or_write(self):
        with mock.patch("server.programme_routes._known_voices", return_value=None) as library:
            for voice in (" ViVian ", "default", "None", "NULL", "auto", "x", "z" * 65):
                with self.subTest(voice=voice):
                    async with self.client.post("/api/programme", json={"voice": voice}) as resp:
                        self.assertEqual(resp.status, 400)
                        message = (await resp.json())["message"]
                        self.assertIn("重新选择音色", message)
                        self.assertNotIn(voice.strip(), message)
                    self.assertFalse(self.path.exists())
            library.assert_not_awaited()

    async def test_corrupt_file_falls_back_to_defaults(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text("{not json", encoding="utf-8")
        self.assertEqual(programme_state.load()["voice"], "")
        self.assertEqual(programme_state.programme_voice(), "")

    async def test_voice_name_length_is_bounded(self):
        async with self.client.post("/api/programme",
                                    json={"voice": "x" * 300}) as resp:
            self.assertEqual(resp.status, 400)
            payload = await resp.json()
        self.assertEqual(payload["code"], "invalid")


class TtsPreviewTest(unittest.IsolatedAsyncioTestCase):
    """议程彩排的 /api/tts/preview：音色必须来自节目设置，不能由页面另选。"""

    async def asyncSetUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = Path(self._tmp.name) / "show" / "programme.json"
        self.cache_dir = Path(self._tmp.name) / "cache"
        self.env = mock.patch.dict(
            os.environ, {"KUNYU_PROGRAMME_PATH": str(self.path),
                         "HOST_FIXED_CACHE_DIR": str(self.cache_dir),
                         "HOST_FIXED_CACHE_KINDS": "opening,advance,closing"},
            clear=False)
        self.env.start()
        self.calls, self.tts_down = [], False

        async def tts(request):
            if self.tts_down:
                return web.Response(status=503, text="unavailable")
            self.calls.append(await request.json())
            return web.Response(body=b"RIFF....WAVE", content_type="audio/wav")

        self.tts_app = web.Application()
        self.tts_app.router.add_get("/v1/audio/voices", registered_voices)
        self.tts_app.router.add_post("/v1/audio/speech", tts)
        self.tts_server = TestServer(self.tts_app)
        await self.tts_server.start_server()
        self.addAsyncCleanup(self.tts_server.close)

        self.app = web.Application()
        self.app["opt"] = SimpleNamespace(
            REF_FILE="zh_meet_m01",
            avatar_id="a36",
            tts="omnitts",
            TTS_SERVER=str(self.tts_server.make_url("/")),
        )
        from server.rehearsal_plan import setup_rehearsal_plan_routes
        self.plans = setup_rehearsal_plan_routes(
            self.app, lambda r: r.headers.get("X-Control-Token") == "fixture", root=Path(self._tmp.name) / "plans")
        setup_programme_routes(self.app)
        self.server = TestServer(self.app)
        self.client = TestClient(self.server)
        await self.client.start_server()

    async def asyncTearDown(self):
        await self.client.close()
        self.env.stop()
        self._tmp.cleanup()

    def _write_clip(self, *, kind, text, voice, avatar="a36"):
        from avatars.fixed_cache_store import ClipStore, SAMPLE_RATE
        from tests.test_fixed_cache import _make_mp4
        store = ClipStore(self.cache_dir)
        store.write(kind=kind, text=text, avatar_id=avatar, voice=voice,
                    audio16k=np.zeros(SAMPLE_RATE, dtype=np.float32),
                    mp4_bytes=_make_mp4(SAMPLE_RATE))

    async def _save_voice(self, voice):
        async with self.client.post("/api/programme", json={"voice": voice}) as resp:
            self.assertEqual(resp.status, 200)

    async def test_uses_saved_programme_voice(self):
        await self._save_voice("zh_spark_yanglan")
        async with self.client.post("/api/tts/preview",
                                    json={"text": "各位好，现在开始。"}) as resp:
            self.assertEqual(resp.status, 200)
            self.assertEqual(resp.content_type, "audio/wav")
            self.assertEqual(await resp.read(), b"RIFF....WAVE")
        self.assertEqual(self.calls,
                         [{"input": "各位好，现在开始。", "response_format": "wav",
                           "voice": "zh_spark_yanglan"}])

    async def test_falls_back_to_server_default_voice(self):
        async with self.client.post("/api/tts/preview", json={"text": "开场"}) as resp:
            self.assertEqual(resp.status, 200)
        self.assertEqual(self.calls[0]["voice"], "zh_meet_m01")

    async def test_only_explicit_reset_switches_preview_to_default(self):
        await self._save_voice("zh_spark_yanglan")
        for body, expected_status in (({}, 400), ({"voice": ""}, 200)):
            async with self.client.post("/api/programme", json=body) as resp:
                self.assertEqual(resp.status, expected_status)
            async with self.client.post("/api/tts/preview", json={"text": "开场"}) as resp:
                self.assertEqual(resp.status, 200)
        self.assertEqual([call["voice"] for call in self.calls], ["zh_spark_yanglan", "zh_meet_m01"])

    async def test_rehearsal_preview_is_bound_to_the_saved_version_and_never_sets_the_programme(self):
        plan = {"schema": "kunyu-kickoff-plan/1", "cues": [], "stage_presenter": "native",
                "stage_host": {"avatar_id": "tpl_t13", "voice": "zh_spark_yanglan"}}
        await self.plans.save(rundown_id="room", meeting_key="", actor="tester", version=0, plan=plan)
        ref = {"rundown_id": "room", "version": 1}
        headers = {"X-Control-Token": "fixture"}
        for key, auth, code in [(ref, {}, 403), ({**ref, "version": 2}, headers, 409),
                                ({**ref, "rundown_id": "other"}, headers, 409), (ref, headers, 200)]:
            async with self.client.post("/api/tts/preview", headers=auth,
                                        json={"text": "彩排", "rehearsal": key, "voice": "zh_meet_m01"}) as resp:
                self.assertEqual(resp.status, code)
        self.assertEqual([c["voice"] for c in self.calls], ["zh_spark_yanglan"])
        self.assertFalse(self.path.exists())
        await self.plans.save(rundown_id="room", meeting_key="now-live", actor="tester", version=1, plan=plan)
        async with self.client.post("/api/tts/preview", headers=headers,
                                    json={"text": "彩排", "rehearsal": {**ref, "version": 2}}) as resp:
            self.assertEqual(resp.status, 409)
        self.assertEqual(len(self.calls), 1)

    async def test_ignores_page_selected_voice(self):
        await self._save_voice("zh_spark_yanglan")
        async with self.client.post("/api/tts/preview",
                                    json={"text": "开场", "voice": "zh_fleurs_f02"}) as resp:
            self.assertEqual(resp.status, 200)
        self.assertEqual(self.calls[0]["voice"], "zh_spark_yanglan")

    async def test_rejects_empty_and_overlong_text(self):
        async with self.client.post("/api/tts/preview", json={"text": "   "}) as resp:
            self.assertEqual(resp.status, 400)
        async with self.client.post("/api/tts/preview",
                                    json={"text": "字" * 1201}) as resp:
            self.assertEqual(resp.status, 400)
        self.assertEqual(self.calls, [])

    async def test_tts_failure_is_reported(self):
        self.tts_down = True
        async with self.client.post("/api/tts/preview", json={"text": "开场"}) as resp:
            self.assertEqual(resp.status, 502)
            payload = await resp.json()
        self.assertEqual(payload["code"], "tts_error")

    async def test_fixed_cache_hit_returns_cached_audio_without_synthesis(self):
        self._write_clip(kind="opening", text="各位好，现在开始。", voice="zh_meet_m01")
        async with self.client.post("/api/tts/preview",
                                    json={"text": "各位好，现在开始。"}) as resp:
            self.assertEqual(resp.status, 200)
            self.assertEqual(resp.headers.get("X-Fixed-Cache"), "hit")
            self.assertEqual(resp.content_type, "audio/wav")
            body = await resp.read()
        self.assertEqual(self.calls, [])
        self.assertEqual(body[:4], b"RIFF")
        self.assertGreater(len(body), 0)

    async def test_fixed_cache_miss_synthesizes_and_says_so(self):
        async with self.client.post("/api/tts/preview",
                                    json={"text": "没有缓存的一句串词"}) as resp:
            self.assertEqual(resp.status, 200)
            self.assertEqual(resp.headers.get("X-Fixed-Cache"), "miss")
        self.assertEqual(len(self.calls), 1)

    async def test_fixed_cache_never_hits_on_text_voice_avatar_or_kind_mismatch(self):
        self._write_clip(kind="opening", text="原句", voice="zh_meet_m01")
        self._write_clip(kind="prompt", text="提示句", voice="zh_meet_m01")
        self._write_clip(kind="opening", text="换个形象", voice="zh_meet_m01",
                         avatar="a37")
        cases = [
            ("换一字", "zh_meet_m01", "a36"),   # text 不同
            ("原句", "zh_spark_yanglan", "a36"),  # voice 不同
            ("换个形象", "zh_meet_m01", "a36"),  # avatar 不同
            ("提示句", "zh_meet_m01", "a36"),  # kind 不在 HOST_FIXED_CACHE_KINDS
        ]
        for text, voice, _avatar in cases:
            if voice != "zh_meet_m01":
                await self._save_voice(voice)
            else:
                await self._save_voice("zh_meet_m01")
            async with self.client.post("/api/tts/preview",
                                        json={"text": text}) as resp:
                self.assertEqual(resp.status, 200)
                self.assertEqual(resp.headers.get("X-Fixed-Cache"), "miss")
        self.assertEqual(len(self.calls), len(cases))

    async def test_rehearsal_preview_hits_the_saved_avatar_and_voice(self):
        plan = {"schema": "kunyu-kickoff-plan/1", "cues": [],
                "stage_presenter": "native",
                "stage_host": {"avatar_id": "a37", "voice": "zh_spark_yanglan"}}
        await self.plans.save(rundown_id="room", meeting_key="", actor="tester",
                              version=0, plan=plan)
        self._write_clip(kind="opening", text="彩排串词",
                         voice="zh_spark_yanglan", avatar="a37")
        async with self.client.post(
                "/api/tts/preview",
                headers={"X-Control-Token": "fixture"},
                json={"text": "彩排串词",
                      "rehearsal": {"rundown_id": "room", "version": 1}}) as resp:
            self.assertEqual(resp.status, 200)
            self.assertEqual(resp.headers.get("X-Fixed-Cache"), "hit")
        self.assertEqual(self.calls, [])


class HostVoicesAvailabilityTest(unittest.IsolatedAsyncioTestCase):
    """#922：/api/host/voices 保持 200/code=0 兼容，同时明示音色库是否可用。"""

    async def asyncSetUp(self):
        self.payload = {"voices": ["zh_meet_m01"], "uploaded_voices": []}

        async def voices(request):
            return web.json_response(self.payload)

        tts_app = web.Application()
        tts_app.router.add_get("/v1/audio/voices", voices)
        self.library = TestServer(tts_app)
        await self.library.start_server()
        self.addAsyncCleanup(self.library.close)
        self.app = web.Application()
        self.app["opt"] = SimpleNamespace(
            REF_FILE="zh_meet_m01",
            TTS_SERVER=str(self.library.make_url("/")).rstrip("/"),
        )
        from server import host_routes
        self.app.router.add_get("/api/host/voices", host_routes.voices)
        self.client = TestClient(TestServer(self.app))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    async def test_healthy_catalogue_is_available(self):
        async with self.client.get("/api/host/voices") as resp:
            self.assertEqual(resp.status, 200)
            payload = await resp.json()
        self.assertEqual(payload["code"], 0)
        self.assertTrue(payload["data"]["available"])
        self.assertEqual(payload["data"]["reason"], "")
        self.assertEqual(payload["data"]["voices"], ["zh_meet_m01"])
        self.assertNotIn("message", payload)

    async def test_healthy_empty_catalogue_is_still_available(self):
        self.payload = {"voices": [], "uploaded_voices": []}
        async with self.client.get("/api/host/voices") as resp:
            payload = await resp.json()
        self.assertEqual(payload["code"], 0)
        self.assertTrue(payload["data"]["available"])
        self.assertEqual(payload["data"]["voices"], [])
        self.assertNotIn("message", payload)

    async def test_unreachable_tts_reports_unavailable_with_legacy_shape(self):
        import socket
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            dead = sock.getsockname()[1]
        self.app["opt"].TTS_SERVER = f"http://127.0.0.1:{dead}"
        async with self.client.get("/api/host/voices") as resp:
            self.assertEqual(resp.status, 200)
            payload = await resp.json()
        self.assertEqual(payload["code"], 0)
        self.assertEqual(payload["data"]["voices"], [])
        self.assertEqual(payload["data"]["uploaded_voices"], [])
        self.assertFalse(payload["data"]["available"])
        self.assertEqual(payload["data"]["reason"], "unreachable")
        self.assertIn("音色库不可用", payload["message"])

    async def test_invalid_catalogue_response_reports_unavailable(self):
        self.payload = None
        async with self.client.get("/api/host/voices") as resp:
            payload = await resp.json()
        self.assertEqual(payload["code"], 0)
        self.assertFalse(payload["data"]["available"])
        self.assertEqual(payload["data"]["reason"], "invalid_response")
        self.assertEqual(payload["message"], "音色库响应异常")


class AgendaVideoTest(unittest.IsolatedAsyncioTestCase):
    """议程彩排数字人画面：节目音色 TTS → 18830 /render → 带音轨 MP4。"""

    async def asyncSetUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = Path(self._tmp.name) / "show" / "programme.json"
        self.env = mock.patch.dict(
            os.environ, {"KUNYU_PROGRAMME_PATH": str(self.path)}, clear=False)
        self.env.start()
        self.tts_calls, self.render_calls = [], []
        self.tts_down = self.render_down = False

        async def tts(request):
            if self.tts_down:
                return web.Response(status=503, text="unavailable")
            self.tts_calls.append(await request.json())
            return web.Response(body=b"RIFF....WAV", content_type="audio/wav")

        async def render(request):
            if self.render_down:
                return web.Response(status=503, text="gpu busy")
            self.render_calls.append({
                "body": await request.read(),
                "content_type": request.headers.get("Content-Type"),
            })
            return web.Response(body=b"\x00\x00\x00\x18ftypmp42", content_type="video/mp4")

        self.tts_app = web.Application()
        self.tts_app.router.add_get("/v1/audio/voices", registered_voices)
        self.tts_app.router.add_post("/v1/audio/speech", tts)
        self.tts_server = TestServer(self.tts_app)
        await self.tts_server.start_server()
        self.addAsyncCleanup(self.tts_server.close)

        self.render_app = web.Application()
        self.render_app.router.add_post("/render", render)
        self.render_server = TestServer(self.render_app)
        await self.render_server.start_server()
        self.addAsyncCleanup(self.render_server.close)

        self.app = web.Application()
        self.app["opt"] = SimpleNamespace(
            REF_FILE="zh_meet_m01",
            TTS_SERVER=str(self.tts_server.make_url("/")),
            render_url=str(self.render_server.make_url("/")),
        )
        setup_programme_routes(self.app)
        self.server = TestServer(self.app)
        self.client = TestClient(self.server)
        await self.client.start_server()

    async def asyncTearDown(self):
        await self.client.close()
        self.env.stop()
        self._tmp.cleanup()

    async def _save_voice(self, voice):
        async with self.client.post("/api/programme", json={"voice": voice}) as resp:
            self.assertEqual(resp.status, 200)

    async def test_returns_mp4_with_programme_voice(self):
        await self._save_voice("zh_spark_yanglan")
        async with self.client.post("/api/agenda/video", json={"text": "各位好，现在开始。"}) as resp:
            self.assertEqual(resp.status, 200)
            self.assertEqual(resp.content_type, "video/mp4")
            self.assertEqual(await resp.read(), b"\x00\x00\x00\x18ftypmp42")
        self.assertEqual(self.tts_calls,
                         [{"input": "各位好，现在开始。", "response_format": "wav",
                           "voice": "zh_spark_yanglan"}])
        self.assertEqual(self.render_calls, [{
            "body": b"RIFF....WAV",
            "content_type": "application/octet-stream",
        }])

    async def test_preview_and_video_guard_the_effective_voice_before_synthesis(self):
        # 旧的坏覆盖不能悄悄换人；清除覆盖后也不能把空默认值交给引擎。
        for saved, default, reason in (("vivian", "zh_meet_m01", "占位音色"),
                                       ("", "  ", "音色为空"), ("", "auto", "占位音色")):
            programme_state.save(saved, "fixture")
            self.app["opt"].REF_FILE = default
            with mock.patch("server.programme_routes._known_voices", return_value=None) as library:
                for path in ("/api/tts/preview", "/api/agenda/video"):
                    with self.subTest(path=path, saved=saved, default=default):
                        async with self.client.post(path, json={"text": "开场", "voice": "clone_1"}) as resp:
                            self.assertEqual(resp.status, 400)
                            message = (await resp.json())["message"]
                            self.assertIn(reason, message)
                            self.assertNotRegex(message, "vivian|auto|8002|EngineDead|config.yaml|tts.ref_file")
                library.assert_not_awaited()
        self.assertEqual((self.tts_calls, self.render_calls), ([], []))

    async def test_preview_and_video_recheck_removed_voice_and_library_outage(self):
        await self._save_voice("zh_spark_yanglan")
        for voices, status in ((["zh_meet_m01"], 400), (None, 503)):
            with mock.patch("server.programme_routes._known_voices", return_value=voices):
                for path in ("/api/tts/preview", "/api/agenda/video"):
                    with self.subTest(path=path, voices=voices):
                        async with self.client.post(path, json={"text": "开场"}) as resp:
                            self.assertEqual(resp.status, status)
                            self.assertNotIn("data", await resp.json())
        self.assertEqual((self.tts_calls, self.render_calls), ([], []))

    async def test_live_meeting_refuses_without_touching_gpu(self):
        with mock.patch("server.programme_routes._meeting_is_live", return_value=True):
            async with self.client.post("/api/agenda/video", json={"text": "开场"}) as resp:
                self.assertEqual(resp.status, 409)
                payload = await resp.json()
        self.assertEqual(payload["code"], "meeting_live")
        self.assertEqual(self.tts_calls, [])
        self.assertEqual(self.render_calls, [])

    async def test_rejects_empty_and_overlong_text(self):
        async with self.client.post("/api/agenda/video", json={"text": "   "}) as resp:
            self.assertEqual(resp.status, 400)
        async with self.client.post("/api/agenda/video", json={"text": "字" * 601}) as resp:
            self.assertEqual(resp.status, 400)
        self.assertEqual(self.tts_calls, [])
        self.assertEqual(self.render_calls, [])

    async def test_tts_failure_is_reported(self):
        self.tts_down = True
        async with self.client.post("/api/agenda/video", json={"text": "开场"}) as resp:
            self.assertEqual(resp.status, 502)
            payload = await resp.json()
        self.assertEqual(payload["code"], "tts_error")
        self.assertEqual(self.render_calls, [])

    async def test_render_failure_is_reported(self):
        self.render_down = True
        async with self.client.post("/api/agenda/video", json={"text": "开场"}) as resp:
            self.assertEqual(resp.status, 502)
            payload = await resp.json()
        self.assertEqual(payload["code"], "render_error")

    async def test_missing_render_url_is_reported(self):
        self.app["opt"].render_url = ""
        async with self.client.post("/api/agenda/video", json={"text": "开场"}) as resp:
            self.assertEqual(resp.status, 503)
            payload = await resp.json()
        self.assertEqual(payload["code"], "unavailable")
        self.assertEqual(self.tts_calls, [])


if __name__ == "__main__":
    unittest.main()
