"""The same-origin media receiver is a capability of the incumbent stage only."""
import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from aiohttp import web

from server.show_routes import SHOW_STAGE
from server.stage_media import GATE, StageMediaGate, media_ticket


class MediaAccess(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.owner = object()
        self.bridge = SimpleNamespace(stage_ws=self.owner, online=lambda: True, media_key="primary")
        self.origin = "https://stage.example.test"
        self.gate = StageMediaGate()
        self.req = SimpleNamespace(
            app={SHOW_STAGE: self.bridge, GATE: self.gate, "rtc_manager": object()},
            headers={"X-Kunyu-Stage": "primary", "X-Control-Token": "control",
                     "Sec-Fetch-Site": "same-origin", "Origin": self.origin},
            scheme="https", host="127.0.0.1:8010",
            content_type="application/json", content_length=42,
            json=AsyncMock(return_value={"viewer_id": "stage-1", "resume": "current"}),
        )
        token = patch("server.show_routes._env_token", return_value="control")
        token.start()
        self.addCleanup(token.stop)

    async def test_ticket_is_single_use_and_bound_to_control_socket_and_origin(self):
        response = await media_ticket(self.req)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        ticket = json.loads(response.body)["ticket"]
        self.assertIsNone(self.gate.consume(ticket, object(), self.origin))
        self.assertIsNone(self.gate.consume(ticket, self.owner, "https://other.example.test"))
        self.assertEqual(self.gate.consume(ticket, self.owner, self.origin), ("stage-1", "current"))
        self.assertIsNone(self.gate.consume(ticket, self.owner, self.origin))

    def test_expired_ticket_and_replaced_ticket_do_not_attach(self):
        with patch("server.stage_media.time.monotonic", return_value=100):
            old = self.gate.issue(self.owner, self.origin, "stage-1", "")
            new = self.gate.issue(self.owner, self.origin, "stage-1", "")
            self.assertIsNone(self.gate.consume(old, self.owner, self.origin))
        with patch("server.stage_media.time.monotonic", return_value=113):
            self.assertIsNone(self.gate.consume(new, self.owner, self.origin))

    async def test_ticket_requires_control_credential_same_origin_and_primary(self):
        for field, value in (("X-Control-Token", ""), ("Sec-Fetch-Site", "cross-site"),
                             ("X-Kunyu-Stage", "standby")):
            with self.subTest(field=field), patch.dict(self.req.headers, {field: value}):
                with self.assertRaises(web.HTTPForbidden):
                    await media_ticket(self.req)
        self.assertIsNone(self.gate.ticket)

    async def test_losing_primary_while_reading_request_cannot_mint_ticket(self):
        async def handover():
            self.bridge.stage_ws = object()
            self.bridge.media_key = "new-primary"
            return {"viewer_id": "stage-1"}
        self.req.json = handover
        with self.assertRaises(web.HTTPForbidden):
            await media_ticket(self.req)
        self.assertIsNone(self.gate.ticket)

    async def test_disabled_transport_does_not_issue_ticket(self):
        with patch.dict("os.environ", {"KUNYU_STAGE_HTTPS_MEDIA": "0"}):
            with self.assertRaises(web.HTTPServiceUnavailable):
                await media_ticket(self.req)
