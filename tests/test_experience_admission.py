"""Concurrent /offer admission must not build two avatars at once."""
import asyncio
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from server import rtc_manager as rtc_module
from server.rtc_manager import RTCManager


class ConcurrentAdmissionTest(unittest.IsolatedAsyncioTestCase):
    async def test_two_negotiations_are_serialized(self):
        manager = RTCManager(SimpleNamespace())
        active = 0
        peak = 0
        built = []

        async def slow_create(params, sessionid=None):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            await asyncio.sleep(0.05)
            sid = sessionid or f"experience-{len(built)}"
            built.append(sid)
            active -= 1
            return sid

        async def fake_answer(*args, **kwargs):
            return object()

        with patch.object(rtc_module.session_manager, "create_session", slow_create), \
             patch.object(rtc_module.session_manager, "get_session", lambda sid: object()), \
             patch.object(manager, "_meeting_active_session", lambda: None), \
             patch.object(manager, "_create_pc_and_answer", fake_answer):
            await asyncio.gather(
                manager._negotiate({}, object()),
                manager._negotiate({}, object()),
            )

        self.assertEqual(peak, 1, "两个并发 offer 同时构建了 avatar")
        self.assertEqual(len(built), 2)


if __name__ == "__main__":
    unittest.main()
