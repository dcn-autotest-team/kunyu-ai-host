"""Program output acknowledgement: real stage DOM, decoder and Show Control websocket."""
import asyncio
import unittest
import uuid
from unittest.mock import patch

from aiohttp import ClientSession
from tests import test_console_rehearsal as rehearsal


@unittest.skipIf(rehearsal.async_playwright is None, "Playwright is required")
class PrimaryOutputReceipt(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = rehearsal.RehearsalAgainstRealState.asyncSetUp

    async def open_stage(self):
        self.http = ClientSession()
        self.addAsyncCleanup(self.http.close)
        async def only_local(route):
            if not route.request.url.startswith(self.base + "/"):
                return await route.abort()
            await route.continue_()
        await self.context.route("**/*", only_local)
        await self.page.goto(self.base + "/index.html?show_control=1", wait_until="domcontentloaded")
        for _ in range(90):
            async with self.http.get(self.base + "/api/show/state") as response:
                if (await response.json())["data"]["stage"]["online"]:
                    break
            await asyncio.sleep(.05)
        else:
            self.fail("index.html did not connect")
        self.lease = ""
        self.revision = 0
        self.lease = (await self.command("lease_acquire", {}))["lease_id"]

    async def command(self, action, args):
        async with self.http.post(self.base + "/api/show/command", json={
            "command_id": uuid.uuid4().hex, "actor": "operator", "lease_id": self.lease,
            "expected_revision": self.revision,"action":action,"args":args}) as response:
            body = await response.json()
            self.assertEqual(response.status, 200, body)
            self.revision = body["data"]["revision"]
            return body["data"]

    async def deck(self):
        await self.command("graphic_preview", {"id":self.deck_id, "kind":"deck","source":"slides",
            "layout":"full","title":"年会","text":"年会","compose_deck_preview":True,"pages":2,"page":1})
        return await self.command("graphic_take", {})

    async def test_lower_third_without_live_picture_is_not_acknowledged(self):
        await self.open_stage()
        with patch("server.show_routes.ACK_TIMEOUT_SEC", .75):
            result = await self.command("program_set", {
                "scene": "lower_third", "data": {"name": "开场"}, "confirm": True})
        self.assertTrue(result["ack"]["delivered"])
        self.assertFalse(result["ack"]["acked"])
        self.assertTrue(result["degraded"])

    async def test_title_card_and_decoded_deck_acknowledged(self):
        await self.open_stage()
        title = await self.command("program_set", {
            "scene": "lower_third", "data": {"name": "开场", "note": "kunyu:title-card"}, "confirm": True})
        self.assertTrue(title["ack"]["acked"])
        await self.page.locator("#showLowerName").wait_for(state="visible")
        deck = await self.deck()
        self.assertFalse(deck["degraded"], deck["ack"])
        await self.page.wait_for_function("stageDeckPage.complete && stageDeckPage.naturalWidth > 0")
        requested, release = asyncio.Event(), asyncio.Event()
        async def delay_next(route):
            requested.set()
            await release.wait()
            await route.fulfill(content_type="image/jpeg", body=rehearsal.TINY_JPEG)
        await self.context.route("**/api/show/decks/*/2.jpg", delay_next)
        turn = asyncio.create_task(self.command("graphic_page", {"page":2, "target":"program"}))
        await asyncio.wait_for(requested.wait(), 2)
        await asyncio.sleep(.08)
        premature = turn.done()
        release.set()
        page = await turn
        self.assertFalse(premature, "do not acknowledge page 2 while its image is in flight")
        self.assertTrue(page["ack"]["acked"])
        self.assertTrue(await self.page.evaluate("stageDeckPage.complete && stageDeckPage.currentSrc.endsWith('/2.jpg')"))

    async def test_broken_slide_not_confirmed_even_with_online_index(self):
        await self.open_stage()
        await self.context.route("**/api/show/decks/*/1.jpg", lambda route: route.fulfill(status=200, content_type="image/jpeg",body=b""))
        with patch("server.show_routes.ACK_TIMEOUT_SEC", .75):
            result = await self.deck()
        await self.page.wait_for_function("!stageDeckPage.hidden && stageDeckPage.complete && !stageDeckPage.naturalWidth")
        self.assertEqual(result["state"]["graphic"]["program"]["id"],self.deck_id)
        self.assertTrue(result["ack"]["delivered"])
        self.assertFalse(result["ack"]["acked"], "a WS write cannot confirm a broken slide")
        self.assertTrue(result["degraded"])

    async def test_replaced_output_does_not_confirm_older_pending_revision(self):
        await self.open_stage()
        gate = asyncio.Event()
        started = asyncio.Event()
        async def slow(route):
            started.set()
            await gate.wait()
            await route.fulfill(content_type="image/jpeg",body=rehearsal.TINY_JPEG)
        await self.context.route("**/api/show/decks/*/1.jpg", slow)
        with patch("server.show_routes.ACK_TIMEOUT_SEC", 1.0):
            task = asyncio.create_task(self.deck())
            await asyncio.wait_for(started.wait(), 2)
            # The state is committed even while the page is still decoding.
            async with self.http.get(self.base + "/api/show/state") as response:
                self.revision = (await response.json())["data"]["revision"]
            successor = await self.command("program_set", {"scene":"holding","data":{"title":"休息"}})
            gate.set()
            first = await task
        self.assertFalse(first["ack"]["acked"])
        self.assertTrue(successor["ack"]["acked"])
        self.assertEqual(await self.page.locator("#guestStandbyTitle").inner_text(), "休息")

    async def test_viewer_only_receives_program_without_confirming_primary(self):
        await self.open_stage()
        await self.page.close()
        viewer = await self.http.ws_connect(self.base + "/api/show/ws?role=viewer",
                                            headers={"X-Kunyu-Stage": "1"})
        self.addAsyncCleanup(viewer.close)
        await viewer.receive_json(timeout=2)
        result = await self.command("program_set", {"scene":"holding", "data":{"title":"休息"}})
        self.assertTrue(result["degraded"])
        self.assertFalse(result["ack"]["acked"])
        msg = await viewer.receive_json(timeout=2)
        self.assertEqual(msg["data"]["program"]["data"]["title"], "休息")
        self.assertNotIn("confirm_output", msg)


    async def test_late_receipt_for_superseded_revision_does_not_claim_success(self):
        # A normal stage can send a previously valid receipt late after a newer take.
        self.http = ClientSession()
        self.addAsyncCleanup(self.http.close)
        stage = await self.http.ws_connect(
            self.base + "/api/show/ws?role=stage&page=index",
            headers={"X-Kunyu-Stage": "1"})
        self.addAsyncCleanup(stage.close)
        await stage.receive_json(timeout=2)
        self.lease, self.revision = "", 0
        self.lease = (await self.command("lease_acquire", {}))["lease_id"]
        async def wanted(scene):
            while True:
                message = await stage.receive_json(timeout=2)
                if message["type"] == "state" and message["data"]["program"]["scene"] == scene:
                    return message["data"]["revision"]
        with patch("server.show_routes.ACK_TIMEOUT_SEC", 1):
            old = asyncio.create_task(self.command("program_set", {"scene":"holding","data":{"title":"休息"}}))
            first = await wanted("holding")
            self.revision = first
            new = asyncio.create_task(self.command("program_set", {"scene":"blackout","data":{}}))
            second = await wanted("blackout")
            await stage.send_json({"type":"output_applied","revision":first})
            await stage.send_json({"type":"output_applied","revision":second})
            first_reply, second_reply = await asyncio.gather(old, new)
        self.assertFalse(first_reply["ack"]["acked"])
        self.assertTrue(second_reply["ack"]["acked"])

