"""Route-level wiring: /api/host/start must pass event/start_at through."""
import asyncio
import unittest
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
