"""Regression tests for issue #887.

- POST /api/show/command deck preview: idempotent duplicates must not touch the
  deck meta, deck errors must be contract-shaped (``code: invalid``), invalid
  meta must never 500, and lease/revision checks must run before any disk read.
- StageBridge write failures on push_state/send_command must fully detach the
  broken stage socket (control plane and transport must not diverge).
"""
import asyncio
import json
import shutil
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from server.show_routes import StageBridge, setup_show_routes
from server.show_state import ShowState


DECK_ID = "a" * 32
OTHER_DECK_ID = "b" * 32


class DeckCommandPostTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmpdir = Path(self._tmp.name)
        self.decks = self.tmpdir / "decks"
        self.decks.mkdir()
        self._root_patch = patch("server.deck_routes.ROOT", self.decks)
        self._root_patch.start()
        self.addCleanup(self._root_patch.stop)
        self.app = web.Application()
        self.state = setup_show_routes(
            self.app,
            state_path=str(self.tmpdir / "state.json"),
            audit_path=str(self.tmpdir / "audit.jsonl"),
        )
        self.client = TestClient(TestServer(self.app))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    def _write_deck(self, deck_id, meta, *, encoding="utf-8"):
        folder = self.decks / deck_id
        folder.mkdir(exist_ok=True)
        text = meta if isinstance(meta, str) else json.dumps(meta)
        (folder / "meta.json").write_text(text, encoding=encoding)

    async def _post(self, action, args, *, lease=None, revision=None, cid=None):
        payload = {
            "command_id": cid or ("t-" + threading.get_native_id().__str__() + "-" + str(id(args))),
            "action": action,
            "actor": "director",
            "args": args,
        }
        if lease is not None:
            payload["lease_id"] = lease
        if revision is not None:
            payload["expected_revision"] = revision
        resp = await self.client.post("/api/show/command", json=payload)
        return resp, await resp.json()

    async def _lease(self):
        resp, body = await self._post("lease_acquire", {"ttl_sec": 30})
        self.assertEqual(resp.status, 200, body)
        return body["data"]["lease_id"]

    def _deck_args(self, deck_id, page=1):
        return {
            "id": deck_id, "kind": "deck", "layout": "full", "source": "slides",
            "title": "测试文稿", "text": "测试文稿", "page": page,
        }

    async def test_missing_or_invalid_meta_returns_invalid_code_not_500(self):
        lease = await self._lease()
        # missing deck: error body must carry the contract code.
        resp, body = await self._post(
            "graphic_preview", self._deck_args(OTHER_DECK_ID), lease=lease, revision=0)
        self.assertEqual(resp.status, 400)
        self.assertEqual(body.get("code"), "invalid")

        # corrupt JSON must not bubble as an unhandled 500.
        self._write_deck(DECK_ID, "{not-json")
        resp, body = await self._post(
            "graphic_preview", self._deck_args(DECK_ID), lease=lease, revision=0)
        self.assertEqual(resp.status, 400)
        self.assertEqual(body.get("code"), "invalid")

        # meta must be an object with a positive integer page count.
        self._write_deck(DECK_ID, [])
        resp, body = await self._post(
            "graphic_preview", self._deck_args(DECK_ID), lease=lease, revision=0)
        self.assertEqual(resp.status, 400)
        self.assertEqual(body.get("code"), "invalid")

        self._write_deck(DECK_ID, {"pages": 0})
        resp, body = await self._post(
            "graphic_preview", self._deck_args(DECK_ID), lease=lease, revision=0)
        self.assertEqual(resp.status, 400)
        self.assertEqual(body.get("code"), "invalid")

    async def test_duplicate_command_id_returns_cached_result_after_deck_deleted(self):
        self._write_deck(DECK_ID, {"pages": 4, "title": "四页"})
        lease = await self._lease()
        cid = "deck-preview-duplicate"
        resp, body = await self._post(
            "graphic_preview", self._deck_args(DECK_ID), lease=lease, revision=0, cid=cid)
        self.assertEqual(resp.status, 200, body)
        self.assertEqual(body["data"]["state"]["graphic"]["preview"]["pages"], 4)

        shutil.rmtree(self.decks / DECK_ID)
        # Replaying the original command id/revision must hit the idempotency
        # cache, not fail on the now-missing deck file.
        resp, body = await self._post(
            "graphic_preview", self._deck_args(DECK_ID), lease=lease, revision=0, cid=cid)
        self.assertEqual(resp.status, 200, body)
        self.assertTrue(body["data"]["duplicate"])
        self.assertEqual(body["data"]["state"]["graphic"]["preview"]["pages"], 4)

        # A fresh command with the next revision still reports the missing deck.
        resp, body = await self._post(
            "graphic_preview", self._deck_args(DECK_ID), lease=lease, revision=1,
            cid="deck-preview-fresh")
        self.assertEqual(resp.status, 400)
        self.assertEqual(body.get("code"), "invalid")

    async def test_lease_and_revision_checked_before_deck_disk_read(self):
        # No lease: a valid control token must not be able to probe deck ids.
        resp, body = await self._post(
            "graphic_preview", self._deck_args(DECK_ID), revision=0)
        self.assertEqual(resp.status, 403, body)
        self.assertEqual(body.get("code"), "lease_required")

        lease = await self._lease()
        # Stale revision must win over deck existence as well.
        resp, body = await self._post(
            "graphic_preview", self._deck_args(DECK_ID), lease=lease, revision=99)
        self.assertEqual(resp.status, 409, body)
        self.assertEqual(body.get("code"), "conflict")

    async def test_meta_read_happens_off_the_event_loop_thread(self):
        self._write_deck(DECK_ID, {"pages": 5, "title": "五页"})
        lease = await self._lease()
        main_thread = threading.get_ident()
        readers = []
        original = Path.read_text

        def recording_read_text(path, *args, **kwargs):
            if path.name == "meta.json":
                readers.append(threading.get_ident())
            return original(path, *args, **kwargs)

        with patch.object(Path, "read_text", recording_read_text):
            resp, body = await self._post(
                "graphic_preview", self._deck_args(DECK_ID), lease=lease, revision=0)
        self.assertEqual(resp.status, 200, body)
        self.assertEqual(body["data"]["state"]["graphic"]["preview"]["pages"], 5)
        self.assertTrue(readers, "meta.json was never read")
        self.assertNotIn(main_thread, readers, "meta.json read blocked the event loop")


class FailingStageWS:
    def __init__(self):
        self.closed = False
        self.close_calls = []
        self.sent = []

    async def send_json(self, payload):
        self.sent.append(payload)
        raise ConnectionResetError("stage gone")

    async def close(self, *, code=1000, message=b""):
        self.closed = True
        self.close_calls.append((code, message))


class CountingViewer:
    def __init__(self):
        self.closed = False
        self.received = []

    async def send_json(self, payload):
        self.received.append(payload)


class StageBridgeWriteFailureTest(unittest.IsolatedAsyncioTestCase):
    def _bridge(self):
        state = ShowState(state_path="", audit_path="")
        bridge = StageBridge(state)
        ws = FailingStageWS()
        bridge.stage_ws = ws
        bridge.stage_owner = "pg-a"
        bridge.media_key = "media-key"
        bridge.stage_audio.rotate(online=True)
        state.set_stage_online(True, page="index.html")
        return state, bridge, ws

    async def test_push_state_write_failure_detaches_and_broadcasts_once(self):
        state, bridge, ws = self._bridge()
        viewer = CountingViewer()
        bridge.viewers.add(viewer)
        # detach schedules a promote task when viewers exist; keep test loop clean.
        with patch.object(bridge, "_schedule_promote", lambda: None):
            delivered = await bridge.push_state()

        self.assertFalse(delivered)
        self.assertIsNone(bridge.stage_ws)
        self.assertFalse(bridge.online())
        self.assertIsNone(bridge.stage_owner)
        self.assertEqual(bridge.media_key, "")
        self.assertEqual(bridge.stage_audio.key, "")
        self.assertFalse(state.snapshot()["stage"]["online"])
        self.assertTrue(ws.closed)
        self.assertEqual(len(ws.close_calls), 1)
        states = [m for m in viewer.received if m.get("type") == "state"]
        self.assertEqual(len(states), 1)

    async def test_send_command_write_failure_detaches_and_fails_pending(self):
        state, bridge, ws = self._bridge()
        loop = asyncio.get_running_loop()
        other = loop.create_future()
        bridge.pending["cmd-other"] = {"future": other, "start": 0.0}

        result = await bridge.send_command("avatar_start", {}, 1)

        self.assertFalse(result["delivered"])
        self.assertFalse(result["acked"])
        self.assertFalse(result["stage_online"])
        self.assertIsNotNone(result["error"])
        self.assertIsNone(bridge.stage_ws)
        self.assertFalse(bridge.online())
        self.assertIsNone(bridge.stage_owner)
        self.assertEqual(bridge.media_key, "")
        self.assertEqual(bridge.stage_audio.key, "")
        self.assertFalse(state.snapshot()["stage"]["online"])
        self.assertTrue(ws.closed)
        self.assertEqual(len(ws.close_calls), 1)
        self.assertEqual(bridge.pending, {})
        self.assertTrue(other.done())
        self.assertFalse(other.result()["stage_online"])


if __name__ == "__main__":
    unittest.main()
