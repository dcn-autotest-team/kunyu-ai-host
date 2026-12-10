"""Closing an actual show is privileged; the legacy host controls add no new powers."""
import asyncio
import os
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from server import host_routes, stage_audio


class LegacyHostBoundary(unittest.IsolatedAsyncioTestCase):
    async def test_no_meeting_legacy_stop_close_and_unauthorized_end_leave_reminder_alone(self):
        app = web.Application()
        app[host_routes._lifecycle_lock] = asyncio.Lock()
        lane = Mock(ending=0)
        app[stage_audio.LANE] = lane
        app.router.add_post("/stop", host_routes.stop)
        app.router.add_post("/close", host_routes.close_meeting)
        app.router.add_post("/end", host_routes.end_with_stage)
        runner = SimpleNamespace(brain=None, stop=lambda: {"sessionid": None})
        with patch.object(host_routes, "runner", runner), patch.dict(os.environ, {"KUNYU_CONTROL_TOKEN": "test-only"}):
            async with TestClient(TestServer(app)) as client:
                for route,status in (("/stop",200),("/close",400),("/end",401)):
                    reply = await client.post(route, json={})
                    self.assertEqual(reply.status, status, await reply.text())
                    lane.revoke.assert_not_called()
                    self.assertEqual(lane.ending, 0)
