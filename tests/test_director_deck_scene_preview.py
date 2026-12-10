"""A single pending program: explicit director choice wins only if incompatible."""
import unittest
from server.show_state import ShowCommandError, ShowState


class DirectorDeckPreview(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.show = ShowState(state_path="", audit_path="")
        self.n = 0
        self.lease = "isolated-director"
        self.lease = (await self.cmd("lease_acquire"))["lease_id"]

    async def cmd(self, action, args=None):
        self.n += 1
        return await self.show.execute({"command_id":f"test-{self.n}", "actor":"test-director",
            "lease_id":self.lease, "expected_revision":self.show.snapshot()["revision"],
            "action":action, "args":args or {}})

    def deck(self, num, compose=True):
        return {"id":str(num)*32, "text":"测试文稿", "kind":"deck", "page":1, "pages":2,
                "compose_deck_preview":compose}

    async def test_rollback_cover_then_deck_does_not_retake_cover(self):
        await self.cmd("preview_set", {"scene":"holding", "data":{"title":"候场"}})
        await self.cmd("take")
        await self.cmd("rollback")
        before=self.show.snapshot()
        self.assertEqual((before["program"]["scene"],before["preview"]["scene"]),("avatar_live","holding"))
        await self.cmd("graphic_preview", self.deck(1))
        after=self.show.snapshot()
        self.assertEqual(before["program"], after["program"])
        self.assertEqual(after["preview"], {"scene":"avatar_live","data":{}})
        self.assertIsNone(after["graphic"]["program"])
        await self.cmd("graphic_take")
        self.assertEqual(self.show.snapshot()["graphic"]["program"]["id"], "1"*32)

    async def test_explicit_standby_trumps_pending_deck_not_program(self):
        await self.cmd("graphic_preview", self.deck(1))
        await self.cmd("graphic_take")
        await self.cmd("graphic_preview", self.deck(2))
        live=self.show.snapshot()["graphic"]["program"]
        await self.cmd("preview_set", {"scene":"holding","data":{"title":"候场"},"compose_deck_preview":True})
        after=self.show.snapshot()
        self.assertIsNone(after["graphic"]["preview"])
        self.assertEqual(after["graphic"]["program"],live)
        self.assertEqual(after["program"]["scene"],"avatar_live")
        await self.cmd("take")
        self.assertEqual(self.show.snapshot()["program"]["scene"],"holding")

    async def test_compatible_title_and_deck_both_retained(self):
        await self.cmd("preview_set", {"scene":"lower_third","data":{"name":"嘉宾"}})
        await self.cmd("graphic_preview", self.deck(2))
        self.assertEqual(self.show.snapshot()["preview"]["data"]["name"], "嘉宾")
        await self.cmd("take")
        await self.cmd("graphic_take")
        state=self.show.snapshot()
        self.assertEqual(state["program"]["scene"],"lower_third")
        self.assertEqual(state["graphic"]["program"]["id"],"2"*32)

    async def test_panic_is_not_automatically_recovered(self):
        await self.cmd("panic")
        before=self.show.snapshot()
        await self.cmd("graphic_preview", self.deck(2))
        with self.assertRaises(ShowCommandError) as err:
            await self.cmd("graphic_take")
        self.assertEqual(err.exception.code,"unsafe_scene")
        after=self.show.snapshot()
        self.assertEqual(after["program"],before["program"])
        self.assertEqual(after["audio"],before["audio"])
        self.assertIsNone(after["graphic"]["program"])

    async def test_other_clients_and_non_deck_material_remain_independent(self):
        await self.cmd("preview_set", {"scene":"blackout"})
        await self.cmd("graphic_preview", self.deck(2,compose=False))
        self.assertEqual(self.show.snapshot()["preview"]["scene"],"blackout")
        await self.cmd("graphic_preview", {"kind":"material","text":"资料","compose_deck_preview":True})
        await self.cmd("preview_set", {"scene":"holding","compose_deck_preview":True})
        after=self.show.snapshot()
        self.assertEqual(after["preview"]["scene"],"holding")
        self.assertEqual(after["graphic"]["preview"]["text"],"资料")
