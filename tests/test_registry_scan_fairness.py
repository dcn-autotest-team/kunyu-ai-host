import asyncio, threading, unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
from aiohttp import web
from server.meeting_registry import MeetingRegistry
from server import meeting_routes as routes

class RegistryFairness(unittest.IsolatedAsyncioTestCase):
    async def test_tick_scan_is_off_event_loop(self):
        main=threading.get_ident();seen=[]
        class R:
            def active(self): seen.append(threading.get_ident());return None
        s=routes.MeetingAutoStarter(web.Application(),R())
        self.assertEqual(await s.tick(),{"action":"idle"})
        self.assertNotEqual(seen,[main])
    async def test_list_scan_is_off_event_loop(self):
        main=threading.get_ident();seen=[]
        class R:
            def list(self,n):seen.append(threading.get_ident());return []
        req=SimpleNamespace(app={routes.REGISTRY_KEY:R()})
        with patch.object(routes,"_authorized",return_value=True):self.assertEqual((await routes.list_meetings(req)).status,200)
        self.assertNotEqual(seen,[main])
    async def test_cancelling_tick_scan_does_not_claim_or_publish(self):
        entered=threading.Event();release=threading.Event();seen=[]
        class R:
            def active(self): entered.set();release.wait(1.5);return {"instance_id":"fixture-123","state":"starting","starts_at":1}
            def claim_start(self,*a,**k):seen.append("claim")
        s=routes.MeetingAutoStarter(web.Application(),R());task=asyncio.create_task(s.tick())
        try:
            self.assertTrue(await asyncio.to_thread(entered.wait,1))
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):await task
        finally:release.set()
        self.assertEqual(seen,[])
    def test_reads_see_replacement_and_keep_stable_order(self):
        with TemporaryDirectory() as tmp:
            r=MeetingRegistry(tmp,clock=lambda:1234)
            for i in range(9):r.create(instance_id=f"fixture-{i:04d}")
            self.assertEqual([x["instance_id"] for x in r.list(2)],["fixture-0008","fixture-0007"])
            self.assertEqual(r.active()["instance_id"],"fixture-0008")
            r.close("fixture-0008"); self.assertEqual(r.active()["instance_id"],"fixture-0007")
            self.assertEqual(r.list(1)[0]["state"],"closed");self.assertEqual(r.list(0),[])
