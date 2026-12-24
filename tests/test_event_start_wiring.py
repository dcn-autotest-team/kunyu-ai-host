"""Route-level wiring: /api/host/start must pass event/start_at through."""
import asyncio
import json
import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from aiohttp import web

from server import host_routes


class FakeRequest:
    def __init__(self, payload):
        self._payload = payload
        self.app = web.Application()
        self.app[host_routes._lifecycle_lock] = asyncio.Lock()

    async def json(self):
        return self._payload


class StartWiringTest(unittest.IsolatedAsyncioTestCase):
    async def test_start_passes_event_and_start_at(self):
        captured = {}

        def fake_start(*args, **kwargs):
            captured["args"] = args
            captured["kwargs"] = kwargs
            return {"sessionid": "sid", "running": True}

        payload = {
            "sessionid": "sid",
            "agenda": [{"title": "A", "minutes": 1}],
            "mode": "loopback",
            "capture": "none",
            "event": {"title": "大会", "opening": "开场"},
            "start_at": 1,
        }
        with patch.object(host_routes.runner, "start", side_effect=fake_start):
            resp = await host_routes.start(FakeRequest(payload))
        self.assertEqual(resp.status, 200)
        self.assertEqual(captured["kwargs"]["event"], payload["event"])
        self.assertEqual(captured["kwargs"]["start_at"], 1)

    async def test_asr_unavailable_is_classified_not_generic_500(self):
        from host.asr_errors import ASR_UNAVAILABLE_MESSAGE, ASRUnavailableError
        detail = "local ASR unreachable: [Errno 111] Connection refused"
        with patch.dict(os.environ, {"HOST_TTS_PRECHECK": "0"}), \
                patch.object(host_routes.runner, "start",
                             side_effect=ASRUnavailableError(detail)):
            resp = await host_routes.start(FakeRequest({"sessionid": "sid"}))
        self.assertEqual(resp.status, 502)
        body = json.loads(resp.text)
        self.assertEqual(body["code"], "asr_unavailable")
        self.assertEqual(body["error"], "asr_unavailable")
        self.assertEqual(body["message"], ASR_UNAVAILABLE_MESSAGE)
        self.assertEqual(body["detail"], detail)

    async def test_other_start_failure_stays_generic_internal(self):
        with patch.dict(os.environ, {"HOST_TTS_PRECHECK": "0"}), \
                patch.object(host_routes.runner, "start",
                             side_effect=RuntimeError("soundcard unavailable")):
            resp = await host_routes.start(FakeRequest({"sessionid": "sid"}))
        self.assertEqual(resp.status, 500)
        body = json.loads(resp.text)
        self.assertEqual(body["code"], "internal")
        self.assertIn("soundcard", body["message"])

    async def test_tts_precheck_unavailable_keeps_tts_unavailable_code(self):
        req = FakeRequest({"sessionid": "sid"})
        req.app["opt"] = SimpleNamespace(TTS_SERVER="http://tts.invalid")
        with patch.dict(os.environ, {"HOST_TTS_PRECHECK": "1"}), \
                patch("server.host_routes.probe_tts",
                      return_value={"ok": False, "soft": False, "error": "音色非法"}), \
                patch("server.programme_state.programme_voice", return_value="zh_meet_m01"):
            resp = await host_routes.start(req)
        self.assertEqual(resp.status, 503)
        body = json.loads(resp.text)
        self.assertEqual(body["code"], "tts_unavailable")
        self.assertEqual(body["message"], "音色非法")

    async def test_invalid_event_type_is_rejected(self):
        payload = {"sessionid": "sid", "event": "not-an-object"}
        resp = await host_routes.start(FakeRequest(payload))
        self.assertEqual(resp.status, 400)
        body = resp.text or ""
        self.assertIn("event must be an object", body)

    async def test_invalid_start_at_is_rejected(self):
        payload = {"sessionid": "sid", "start_at": "abc"}
        resp = await host_routes.start(FakeRequest(payload))
        self.assertEqual(resp.status, 400)
        body = resp.text or ""
        self.assertIn("start_at must be an integer", body)


if __name__ == "__main__":
    unittest.main()
