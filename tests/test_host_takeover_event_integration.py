"""Test the actual event-control HTTP boundary with a real MeetingHost.

Only the media transport is replaced. No outside I/O and no claim about PA.
"""
import asyncio
import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from event_host import routes
from host.brain import MeetingHost


class TestHostTakeoverEventIntegration(unittest.IsolatedAsyncioTestCase):
    async def test_real_control_holds_rebound_host_until_explicit_resume(self):
        with patch.dict(os.environ, {"HOST_MINUTES_DISABLED": "1", "KB_ENABLED": "0",
                                     "HOST_FLOOR_V2": "0", "EVENT_CONTROL_TOKEN": ""}):
            host = MeetingHost("initial")
            host.state = "discussing"
            host.snapshot_state_soon = lambda: None
            host._wait_speaking_done = lambda _sid: None
            posts = []
            host._post = lambda action, payload: posts.append((action, dict(payload)))
            runner = SimpleNamespace(brain=host, running=True, mode="loopback", status=host.status)
            app = web.Application()
            routes.setup_event_routes(app)
            try:
                with patch.object(routes, "_current_runner", return_value=runner):
                    async with TestClient(TestServer(app)) as client:
                        async def command(action, **params):
                            response = await client.post("/api/event/control",
                                                         json={"action": action, **params})
                            self.assertEqual(response.status, 200)
                            answer = await response.json()
                            self.assertEqual(answer.get("code"), 0, answer)
                            return answer["data"]["live"]

                        self.assertTrue((await command("standby"))["standby"])
                        host.set_sessionid("reconnected")
                        host.speak("自动词不应发声")
                        await command("speak_script", text="编导明确发出的新手动句")
                        await asyncio.wait_for(asyncio.to_thread(host._say_queue.join), 3)
                        self.assertFalse((await command("resume_standby"))["standby"])
                        host.speak("授权恢复后的新词")
                        await asyncio.wait_for(asyncio.to_thread(host._say_queue.join), 3)
                self.assertEqual([(payload["sessionid"], payload["text"])
                                  for action, payload in posts if action == "/human"],
                                 [("reconnected", "编导明确发出的新手动句"),
                                  ("reconnected", "授权恢复后的新词")])
            finally:
                host.release_speech_worker()
                await asyncio.to_thread(host._worker.join, 3)
                self.assertFalse(host._worker.is_alive())
