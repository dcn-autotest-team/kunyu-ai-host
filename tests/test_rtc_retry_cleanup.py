"""RTC teardown against the pinned ICE scheduler, in memory (no network or wall timers)."""
import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from aioice import Candidate, stun
from aioice.ice import StunProtocol
from aiortc import RTCIceGatherer, RTCIceParameters, RTCIceTransport

from server.rtc_manager import RTCManager
from server.session_manager import session_manager


class MemoryUDP:
    def __init__(self, protocol):
        self.protocol = protocol
        self.sent = 0
        self.late = 0
        self.closed = False

    def sendto(self, data, addr):
        self.sent += 1
        self.late += int(self.closed)

    def close(self):
        self.closed = True
        self.protocol.connection_lost(None)


class Peer:
    """Shared audio/video ICE (BUNDLE), or only the data channel."""
    def __init__(self, data_only=False):
        self.ice = RTCIceTransport(RTCIceGatherer(iceServers=[]))
        self.conn = self.ice._connection
        self.proto = StunProtocol(self.conn)
        self.udp = MemoryUDP(self.proto)
        self.proto.connection_made(self.udp)
        self.proto.local_candidate = Candidate("a", 1, "udp", 100, "192.0.2.1", 5000, "host")
        self.conn._protocols.append(self.proto)
        self.conn._local_candidates_end = True  # no gather, sockets or DNS
        self.sctp = SimpleNamespace(transport=SimpleNamespace(transport=self.ice))
        self.media = [] if data_only else [SimpleNamespace(receiver=self.sctp)] * 2
        if not data_only:
            self.sctp = None
        self.connectionState = "connecting"
        self.closes = 0
        self.remaining_at_close = None

    def on(self, event):
        return lambda fn: setattr(self, event, fn)

    def getTransceivers(self):
        return self.media

    async def close(self):
        self.closes += 1
        self.remaining_at_close = len(self.proto.transactions)
        await self.ice.stop()
        self.connectionState = "closed"


class RetryCleanup(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.rtc = RTCManager(SimpleNamespace(stun=""))
        self.sid = "test"
        self.loop = asyncio.get_running_loop()
        self.timers = []
        # A handle runs only when the test steps this fake clock.
        def later(delay, callback, *args, context=None):
            handle = asyncio.TimerHandle(delay, callback, args, self.loop, context=context)
            self.timers.append(handle)
            return handle
        for mock in (patch.object(self.loop, "call_later", later),
                     patch.object(session_manager, "sessions", {}),
                     patch.object(self.rtc, "_meeting_active_session", return_value=None)):
            mock.start()
            self.addCleanup(mock.stop)
        self.addAsyncCleanup(self.rtc.shutdown)

    async def start(self, viewer="a", *, data_only=False, pairs=1):
        pc = Peer(data_only=data_only)
        self.rtc._track_peer(self.sid, pc, viewer_id=viewer)
        for i in range(pairs):
            await pc.conn.add_remote_candidate(Candidate("b", 1, "udp", 100, "192.0.2.2", 6000 + i, "host"))
        pc.started = asyncio.create_task(pc.ice.start(RTCIceParameters("test", "fixture-secret")))
        await self.settle()
        self.assertEqual(pc.udp.sent, 1)
        self.assertEqual(len(pc.proto.transactions), 1)
        return pc

    async def settle(self):
        for _ in range(12):
            await asyncio.sleep(0)

    async def step(self, delay):
        for timer in tuple(self.timers):
            if not timer.cancelled() and timer.when() == delay:
                self.timers.remove(timer)
                timer._run()
        await self.settle()

    async def assert_stopped(self, pc, pending_at_close=0):
        await self.step(0.02)  # aioice's periodic check loop
        await self.step(stun.RETRY_RTO)
        self.assertEqual(pc.udp.late, 0)
        self.assertTrue(pc.udp.closed)
        self.assertEqual(pc.remaining_at_close, pending_at_close)
        self.assertEqual(pc.proto.transactions, {})
        self.assertTrue(pc.started.done())
        await pc.started
        self.assertEqual(pc.closes, 1)
        self.assertNotIn(pc, self.rtc._pending_connections)

    async def test_expired_offer_stops_checks_and_queued_pairs(self):
        old = await self.start(pairs=3)
        await self.step(self.rtc.unconnected_timeout)
        await self.assert_stopped(old)
        self.assertFalse(self.rtc.pcs)

    async def test_concurrent_session_close_also_covers_data_only(self):
        pc = await self.start(data_only=True)
        await asyncio.gather(self.rtc.close_session(self.sid), self.rtc.close_session(self.sid))
        await self.rtc._detach_peer(self.sid, pc)
        await self.assert_stopped(pc)

    async def test_refresh_preserves_other_viewer_and_new_connection(self):
        old = await self.start()
        other = await self.start("b")
        await self.rtc._replace_browser_peers(self.sid, viewer_id="a")
        new = await self.start()
        await self.assert_stopped(old)
        for pc in (new, other):
            self.assertEqual(pc.udp.sent, 2)
            self.assertFalse(pc.udp.closed)
            self.assertFalse(self.rtc._pending_connections[pc].cancelled())
        self.assertEqual(self.rtc.pcs_by_session[self.sid], {new, other})

    async def test_late_connected_event_cannot_restore_detached_peer(self):
        old = await self.start()
        await self.rtc._detach_peer(self.sid, old)
        new = await self.start()
        old.connectionState = "connected"
        await old.connectionstatechange()
        self.assertNotIn(old, self.rtc._peer_connected)
        self.assertIn(new, self.rtc._pending_connections)
        await self.assert_stopped(old)

    async def test_all_outstanding_checks_unwind_before_close(self):
        old = await self.start(pairs=19)
        for _ in range(18):
            await self.step(0.02)
        self.assertEqual(len(old.proto.transactions), 19)
        await self.step(self.rtc.unconnected_timeout)
        await self.assert_stopped(old)

    async def test_refresh_cannot_remove_reconnected_group_while_awaiting_close(self):
        old = await self.start()
        last = await self.start("b")
        entered, proceed = asyncio.Event(), asyncio.Event()
        close = old.close

        async def delayed():
            entered.set()
            await proceed.wait()
            await close()

        old.close = delayed
        refresh = asyncio.create_task(self.rtc._replace_browser_peers(self.sid, viewer_id="a"))
        try:
            await self.settle()
            self.assertTrue(entered.is_set())
            await self.rtc._detach_peer(self.sid, last)
            self.rtc._cancel_release(self.sid)
            new = await self.start()
        finally:
            proceed.set()
            await refresh
        self.assertEqual(self.rtc.pcs_by_session.get(self.sid), {new})
        await self.assert_stopped(old)
        self.assertEqual(new.udp.sent, 2)

    async def test_check_triggered_during_close_is_drained(self):
        old = await self.start(pairs=2)
        close = old.close

        async def trigger_then_close():
            # Incoming connectivity check while the transport is still open.
            old.conn.check_start_task(old.conn._check_list[1])
            await asyncio.sleep(0)
            await close()

        old.close = trigger_then_close
        await self.rtc._detach_peer(self.sid, old)
        await self.assert_stopped(old, pending_at_close=1)
        self.assertFalse(old.proto.transactions)

    async def test_connected_peer_survives_watchdog_until_normal_close(self):
        pc = await self.start()
        await pc.ice.addRemoteCandidate(None)
        pc.connectionState = "connected"
        await pc.connectionstatechange()
        self.assertNotIn(pc, self.rtc._pending_connections)
        await self.step(self.rtc.unconnected_timeout)
        self.assertEqual(pc.closes, 0)
        self.assertTrue(self.rtc._peer_connected[pc])
        await self.rtc.close_session(self.sid)
        await self.assert_stopped(pc)
