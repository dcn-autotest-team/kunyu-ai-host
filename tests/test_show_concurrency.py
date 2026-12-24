"""#886 concurrency regressions: StageBridge attach/WS identity + ShowState locks."""
import asyncio
import base64
import json
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from server import deck_routes
from server.show_routes import SHOW_STAGE, StageBridge, setup_show_routes
from server.show_state import ShowState

STAGE_WS_HEADERS = {"X-Kunyu-Stage": "1"}


class _FakeWS:
    def __init__(self, block=False):
        self.closed = False
        self.block = block
        self.close_calls = []
        self.started = asyncio.Event()
        self.release = asyncio.Event()

    async def close(self, code=1000, message=b""):
        self.close_calls.append((code, message))
        if self.block:
            self.started.set()
            await self.release.wait()
        self.closed = True


class StageAttachConcurrencyTest(unittest.IsolatedAsyncioTestCase):
    async def test_concurrent_same_owner_attach_serializes_and_snapshots_keys(self):
        state = ShowState(state_path="", audit_path="")
        bridge = StageBridge(state)
        old = _FakeWS(block=True)
        self.assertTrue(await bridge.attach(old, owner="same", page="index"))
        first = _FakeWS()
        second = _FakeWS()
        task1 = asyncio.create_task(bridge.attach(first, owner="same", page="index"))
        await asyncio.wait_for(old.started.wait(), 2)
        task2 = asyncio.create_task(bridge.attach(second, owner="same", page="index"))
        await asyncio.sleep(0.05)
        # Only one attach may run while the incumbent close is in flight.
        self.assertEqual(len(old.close_calls), 1)
        old.release.set()
        result1, result2 = await asyncio.wait_for(asyncio.gather(task1, task2), 2)
        self.assertTrue(result1)
        self.assertTrue(result2)
        self.assertEqual(len(old.close_calls), 1)
        self.assertTrue(first.closed)
        self.assertFalse(second.closed)
        self.assertIs(bridge.stage_ws, second)
        self.assertNotEqual(result1.media_key, result2.media_key)
        self.assertNotEqual(result1.stage_audio_key, result2.stage_audio_key)
        self.assertNotEqual(result1.media_key, bridge.media_key)
        self.assertNotEqual(result1.stage_audio_key, bridge.stage_audio.key)
        self.assertEqual(bridge.media_key, result2.media_key)
        self.assertEqual(bridge.stage_audio.key, result2.stage_audio_key)

    async def test_concurrent_first_attach_with_media_viewer_has_one_primary(self):
        state = ShowState(state_path="", audit_path="")
        bridge = StageBridge(state)
        peer = _FakeWS(block=True)
        bridge.media_viewer = peer
        first = _FakeWS()
        second = _FakeWS()
        task1 = asyncio.create_task(bridge.attach(first, owner="a", page="index"))
        await asyncio.wait_for(peer.started.wait(), 2)
        task2 = asyncio.create_task(bridge.attach(second, owner="b", page="index"))
        await asyncio.sleep(0.05)
        peer.release.set()
        result1, result2 = await asyncio.wait_for(asyncio.gather(task1, task2), 2)
        self.assertTrue(result1)
        self.assertFalse(result2)
        self.assertEqual(len(peer.close_calls), 1)
        self.assertIs(bridge.stage_ws, first)
        self.assertFalse(second.closed)


class OldStageSocketTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmpdir = Path(self._tmp.name)
        self.app = web.Application()
        self.state = setup_show_routes(
            self.app,
            state_path=str(self.tmpdir / "state.json"),
            audit_path=str(self.tmpdir / "audit.jsonl"),
        )
        self.bridge: StageBridge = self.app[SHOW_STAGE]
        self.server = TestServer(self.app)
        self.client = TestClient(self.server)
        await self.client.start_server()
        self._websockets = []

    async def asyncTearDown(self):
        for ws in self._websockets:
            try:
                if not ws.closed:
                    await ws.close()
            except Exception:  # noqa: BLE001
                pass
        await self.client.close()
        self._tmp.cleanup()

    async def _wait(self, predicate, timeout=2.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return
            await asyncio.sleep(0.01)
        self.fail("timed out waiting for state")

    async def _connect_stage(self):
        ws = await self.client.ws_connect(
            "/api/show/ws?role=stage&page=index&owner=pg-a", headers=STAGE_WS_HEADERS)
        self._websockets.append(ws)
        hello = await ws.receive_json(timeout=2)
        self.assertEqual(hello["type"], "hello")
        await ws.send_json({"type": "hello", "data": {
            "page": "index.html", "sessionid": "sid-live", "conn": "connected",
            "viewport": {"width": 1920, "height": 1080},
        }})
        await self._wait(lambda: self.state.snapshot()["stage"]["page"] == "index.html"
                         and self.state.snapshot()["avatar"]["sessionid"] == "sid-live")
        return ws

    def _replace_primary(self):
        real_stage_ws = self.bridge.stage_ws
        self.bridge.stage_ws = SimpleNamespace(closed=False)
        return real_stage_ws

    async def test_replaced_stage_socket_hello_is_ignored(self):
        ws = await self._connect_stage()
        before = self.state.snapshot()
        real_stage_ws = self._replace_primary()
        try:
            await ws.send_json({"type": "hello", "data": {
                "page": "spoof.html", "sessionid": "spoof-sid",
                "conn": "connected", "viewport": {"width": 11, "height": 22},
            }})
            await asyncio.sleep(0.05)
            after = self.state.snapshot()
            self.assertEqual(after["stage"]["page"], before["stage"]["page"])
            self.assertEqual(after["avatar"]["sessionid"], before["avatar"]["sessionid"])
            self.assertEqual(after["stage"]["viewport"], before["stage"]["viewport"])
        finally:
            self.bridge.stage_ws = real_stage_ws

    async def test_replaced_stage_socket_cannot_inject_caption_or_frame(self):
        ws = await self._connect_stage()
        real_stage_ws = self._replace_primary()
        try:
            await ws.send_json({"type": "caption", "data": {
                "text": "spoofed caption", "speaker": "guest", "t": 1234,
            }})
            jpeg = base64.b64encode(b"\xff\xd8\xff\xd9").decode()
            await ws.send_json({"type": "frame", "data": {"jpeg": jpeg, "w": 2, "h": 2}})
            await asyncio.sleep(0.05)
            snap = self.state.snapshot()
            self.assertNotIn("spoofed caption",
                             [item.get("text") for item in snap["captions"]["recent"]])
            self.assertIsNone(self.state.frame()[0])
        finally:
            self.bridge.stage_ws = real_stage_ws
        # The restored primary socket still works (identity check, not blanket drop).
        await ws.send_json({"type": "caption", "data": {
            "text": "live caption", "speaker": "host", "t": 456,
        }})
        await self._wait(lambda: any(
            item.get("text") == "live caption"
            for item in self.state.snapshot()["captions"]["recent"]))

    async def test_replaced_stage_socket_audio_is_not_broadcast(self):
        ws = await self._connect_stage()
        monitor = await self.client.ws_connect(
            "/api/show/monitor", headers=STAGE_WS_HEADERS)
        self._websockets.append(monitor)
        real_stage_ws = self._replace_primary()
        try:
            await ws.send_json({"type": "audio", "data": {"pcm": "AA=="}})
            with self.assertRaises(asyncio.TimeoutError):
                await monitor.receive_json(timeout=0.2)
        finally:
            self.bridge.stage_ws = real_stage_ws


class _DeepcopyGate:
    def __init__(self):
        self.entered = threading.Event()
        self.release = threading.Event()

    def __deepcopy__(self, memo):
        self.entered.set()
        self.release.wait(2)
        return "gate"


class ShowStateLockTest(unittest.TestCase):
    @staticmethod
    def _mutations():
        jpeg = base64.b64encode(b"\xff\xd8\xff\xd9").decode()
        return [
            ("set_stage_online", lambda s: s.set_stage_online(True)),
            ("update_stage_hello", lambda s: s.update_stage_hello({
                "page": "index.html", "sessionid": "sid", "conn": "connected",
                "viewport": {"width": 1, "height": 1}})),
            ("update_stage_status", lambda s: s.update_stage_status({
                "sessionid": "sid", "conn": "connected", "video": {"presented": False}})),
            ("update_meeting", lambda s: s.update_meeting({"running": True})),
            ("add_caption", lambda s: s.add_caption({"text": "c", "speaker": "s", "t": 1})),
            ("set_frame", lambda s: s.set_frame({"jpeg": jpeg, "w": 2, "h": 2})),
            ("set_monitor_active", lambda s: s.set_monitor_active(True)),
        ]

    def test_public_mutators_wait_for_snapshot_lock(self):
        for name, mutate in self._mutations():
            with self.subTest(mutator=name):
                state = ShowState(state_path="", audit_path="")
                gate = _DeepcopyGate()
                state._graphic["preview"] = gate
                snapshot_thread = threading.Thread(target=state.snapshot, daemon=True)
                snapshot_thread.start()
                self.assertTrue(gate.entered.wait(2), "snapshot did not hold lock in deepcopy")
                writer_started = threading.Event()
                writer_done = threading.Event()

                def writer():
                    writer_started.set()
                    mutate(state)
                    writer_done.set()

                thread = threading.Thread(target=writer, daemon=True)
                thread.start()
                try:
                    self.assertTrue(writer_started.wait(2))
                    self.assertFalse(
                        writer_done.wait(0.15),
                        f"{name} mutated ShowState without waiting for _lock")
                finally:
                    gate.release.set()
                    thread.join(2)
                    snapshot_thread.join(2)
                self.assertTrue(writer_done.wait(1), f"{name} did not finish after lock release")


class ShowStateCommandLockTest(unittest.IsolatedAsyncioTestCase):
    async def test_command_mutations_wait_for_show_state_lock(self):
        state = ShowState(state_path="", audit_path="")
        holder_started = threading.Event()
        holder_release = threading.Event()
        sampled = []

        def holder():
            with state._lock:
                holder_started.set()
                holder_release.wait(2)

        def sample_then_release():
            # The event loop task blocks on state._lock; on the old code it
            # already mutated _lease before blocking later at snapshot().
            time.sleep(0.1)
            sampled.append(state._lease)
            holder_release.set()

        holder_thread = threading.Thread(target=holder, daemon=True)
        holder_thread.start()
        self.assertTrue(holder_started.wait(2))
        sampler = threading.Thread(target=sample_then_release, daemon=True)
        sampler.start()
        task = asyncio.create_task(state.execute({
            "actor": "d", "action": "lease_acquire", "command_id": "cmd-lock"}))
        result = await asyncio.wait_for(task, 2)
        holder_thread.join(2)
        sampler.join(2)
        self.assertEqual(sampled, [None])
        self.assertTrue(result["lease_id"].startswith("lease-"))

    @staticmethod
    def _probe_lock(state):
        result = []

        def probe():
            acquired = state._lock.acquire(timeout=0.3)
            result.append(acquired)
            if acquired:
                state._lock.release()

        thread = threading.Thread(target=probe, daemon=True)
        thread.start()
        thread.join(2)
        return result

    async def test_command_does_not_hold_lock_across_effect_await(self):
        state = ShowState(state_path="", audit_path="")
        lease = (await state.execute({
            "actor": "d", "action": "lease_acquire", "command_id": "cmd-lease"}))["lease_id"]
        revision = state.snapshot()["revision"]
        observed = []

        async def executor(action, args):
            observed.extend(self._probe_lock(state))
            return {"ok": True}

        await state.execute({
            "actor": "d", "action": "say_text", "command_id": "cmd-say",
            "lease_id": lease, "expected_revision": revision,
            "args": {"text": "hello"},
        }, executor=executor)
        self.assertEqual(observed, [True])

    async def test_command_does_not_hold_lock_across_delivery_await(self):
        state = ShowState(state_path="", audit_path="")
        lease = (await state.execute({
            "actor": "d", "action": "lease_acquire", "command_id": "cmd-lease"}))["lease_id"]
        revision = state.snapshot()["revision"]
        await state.execute({
            "actor": "d", "action": "preview_set", "command_id": "cmd-preview",
            "lease_id": lease, "expected_revision": revision,
            "args": {"scene": "qa_card", "data": {"question": "q"}},
        })
        revision = state.snapshot()["revision"]
        observed = []

        class Deliver:
            def online(self):
                return True

            async def push_state(self, snapshot):
                observed.extend(ShowStateCommandLockTest._probe_lock(state))
                return True

        await state.execute({
            "actor": "d", "action": "take", "command_id": "cmd-take",
            "lease_id": lease, "expected_revision": revision, "args": {},
        }, deliver=Deliver())
        self.assertEqual(observed, [True])


class DeckReferenceThreadTest(unittest.IsolatedAsyncioTestCase):
    async def test_live_check_on_event_loop_and_disk_check_in_worker(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            deck = "a" * 32
            folder = root / deck
            folder.mkdir()
            (folder / "1.jpg").write_bytes(b"jpeg")
            (folder / "meta.json").write_text(json.dumps({
                "id": deck, "title": "稿", "pages": 1,
                "created_at": "2026-12-10T00:00:00Z",
            }))
            loop_thread = threading.get_ident()
            live_threads = []
            disk_threads = []

            def live(deck_id):
                live_threads.append(threading.get_ident())
                return ["已上屏"]

            def disk(deck_id):
                disk_threads.append(threading.get_ident())
                return ["本场节目单"]

            app = web.Application()
            deck_routes.setup_deck_routes(
                app, lambda req: True, root,
                deck_in_use=disk, deck_live_in_use=live)
            client = TestClient(TestServer(app))
            await client.start_server()
            self.addAsyncCleanup(client.close)
            resp = await client.delete("/api/show/decks/" + deck)
            body = await resp.json()
            self.assertEqual(resp.status, 409)
            self.assertEqual(body["reasons"], ["已上屏", "本场节目单"])
            self.assertEqual(live_threads, [loop_thread])
            self.assertEqual(len(disk_threads), 1)
            self.assertNotEqual(disk_threads[0], loop_thread)


if __name__ == "__main__":
    unittest.main()
