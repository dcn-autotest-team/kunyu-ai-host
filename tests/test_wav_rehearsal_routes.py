"""HTTP guard and fallback checks for the isolated optional WAV upload."""
from pathlib import Path
import os
import unittest
from unittest import mock

from aiohttp import FormData, web
from aiohttp.test_utils import TestClient, TestServer

from server.auth_middleware import control_auth_middleware
from server import wav_rehearsal_routes as routes


TOKEN = "test-only-offline-rehearsal-token"
PATH = "/api/host/feed?mode=offline-speakers"


class WavRehearsalRouteTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        app = web.Application(middlewares=[control_auth_middleware])
        routes.setup(app)
        app.router.add_get("/api/host/feed", routes.availability)
        app.router.add_post("/api/host/feed", self.handle)
        self.client = TestClient(TestServer(app))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)
        self.app = app
        self.live = mock.Mock(return_value=False)
        self.legacy = mock.Mock()
        self.headers = {
            "X-Control-Token": TOKEN,
            "Sec-Fetch-Site": "same-origin",
            routes.CONSENT_HEADER: routes.CONSENT_VALUE,
        }
        env = mock.patch.dict(os.environ, {"KUNYU_CONTROL_TOKEN": TOKEN, "EVENT_CONTROL_TOKEN": ""})
        env.start()
        self.addCleanup(env.stop)
        self.fixture = Path(__file__).resolve()
        self.models = routes.WavModels(self.fixture, self.fixture, self.fixture)

    async def handle(self, request):
        if request.query.get("mode") == routes.MODE:
            return await routes.upload(request, meeting_live=self.live)
        self.legacy()
        return web.json_response({"code": 0, "mode": "legacy"})

    @staticmethod
    def wave_upload(content=b"TEST_ONLY_SYNTHETIC_BYTES"):
        form = FormData()
        form.add_field("file", content, filename="fixture.wav", content_type="audio/wav")
        return form

    async def test_normal_route_unaffected_and_optional_defaults_off(self):
        with mock.patch.dict(os.environ, {"KUNYU_WAV_TRIAL_ENABLE": ""}):
            response = await self.client.get(PATH, headers=self.headers)
            data = await response.json()
            self.assertEqual(response.status, 200)
            self.assertFalse(data["data"]["available"])
            self.assertEqual(response.headers["Cache-Control"], "no-store")
            with mock.patch.object(routes, "_read_wav") as read:
                response = await self.client.post(PATH, headers=self.headers,
                                                  data=self.wave_upload())
                self.assertEqual(response.status, 503)
                self.assertEqual((await response.json())["code"], "local_unavailable")
                read.assert_not_called()
            response = await self.client.post("/api/host/feed", headers=self.headers,
                                              data=self.wave_upload())
            self.assertEqual((await response.json())["mode"], "legacy")
        self.legacy.assert_called_once()

    async def test_anon_cross_origin_and_missing_consent_do_not_read(self):
        cross = dict(self.headers, **{"Sec-Fetch-Site": "cross-site"})
        legacy_browser = dict(self.headers, **{"Origin": "null", "Sec-Fetch-Site": "same-origin"})
        no_consent = {k: v for k, v in self.headers.items() if k != routes.CONSENT_HEADER}
        with mock.patch.object(routes, "_read_wav") as read:
            for headers, status in (({}, 401), (cross, 403), (legacy_browser, 403),
                                    (no_consent, 400)):
                response = await self.client.post(PATH, headers=headers, data=self.wave_upload())
                self.assertEqual(response.status, status)
            read.assert_not_called()
        self.legacy.assert_not_called()

    async def test_does_not_open_upload_without_configured_control_auth(self):
        with mock.patch.dict(os.environ, {"KUNYU_CONTROL_TOKEN": ""}), \
                mock.patch.object(routes, "_configured_models", return_value=self.models), \
                mock.patch.object(routes, "_read_wav") as read:
            response = await self.client.get(PATH, headers=self.headers)
            self.assertEqual(response.status, 403)
            response = await self.client.post(PATH, headers=self.headers,
                                              data=self.wave_upload())
            self.assertEqual(response.status, 403)
            read.assert_not_called()

    async def test_valid_private_upload_keeps_ephemeral_stream_only(self):
        from host.minutes.wav_rehearsal import TrialMinutes, TimedTurn
        seen = []
        async def run(source, models, *, disconnected, meeting_live):
            seen.append(source)
            self.assertFalse(disconnected())
            self.assertEqual(models, self.models)
            self.assertEqual(source.read(), b"TEST_ONLY_SYNTHETIC_BYTES")
            trial = TrialMinutes("example", "grouped", (TimedTurn(1, 0, 16000, "测试", "发言人 A"),))
            return {"status": trial.status, "markdown": trial.markdown(), "total": 1, "labeled": 1}

        with mock.patch.object(routes, "_configured_models", return_value=self.models), \
                mock.patch.object(routes, "_run_worker", side_effect=run):
            response = await self.client.get(PATH, headers=self.headers)
            self.assertTrue((await response.json())["data"]["available"])
            response = await self.client.post(PATH, headers=self.headers,
                                              data=self.wave_upload())
            self.assertEqual(response.status, 200)
            result = (await response.json())["data"]
            self.assertEqual(result["status"], "grouped")
            self.assertIn("发言人 A", result["markdown"])
            self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertTrue(seen[0].closed)
        self.legacy.assert_not_called()

    async def test_live_and_busy_short_circuit_and_live_rechecked_after_upload(self):
        with mock.patch.object(routes, "_configured_models", return_value=self.models), \
                mock.patch.object(routes, "_run_worker") as run:
            self.live.return_value = True
            response = await self.client.post(PATH, headers=self.headers,
                                              data=self.wave_upload())
            self.assertEqual((await response.json())["code"], "meeting_live")
            self.live.return_value = False
            async with self.app[routes.LOCK]:
                response = await self.client.post(PATH, headers=self.headers,
                                                  data=self.wave_upload())
                self.assertEqual((await response.json())["code"], "busy")
            self.live.side_effect = (False, True)
            response = await self.client.post(PATH, headers=self.headers,
                                              data=self.wave_upload())
            self.assertEqual(response.status, 409)
            self.assertEqual((await response.json())["code"], "meeting_live")
            run.assert_not_called()

    async def test_upload_bound_checked_without_fallback(self):
        with mock.patch.object(routes, "_configured_models", return_value=self.models), \
                mock.patch.object(routes, "MAX_BYTES", 32), \
                mock.patch.object(routes, "_run_worker") as run:
            response = await self.client.post(PATH, headers=self.headers,
                                              data=self.wave_upload(b"x" * 33))
            self.assertEqual(response.status, 413)
            self.assertEqual((await response.json())["code"], "too_large")
            run.assert_not_called()
        self.legacy.assert_not_called()
