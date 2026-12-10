"""The authoritative show snapshot names an optional programme/cue pair, not just a scene."""
import tempfile
import unittest
from pathlib import Path

from server.show_state import ShowCommandError, ShowState


class DirectorRundownBindingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = str(Path(tmp.name) / "show.json")
        self.seq = 0
        self.reload()
        self.lease = (await self.cmd("lease_acquire"))["lease_id"]

    def reload(self):
        self.show = ShowState(state_path=self.path, audit_path="", clock=lambda: 1000)
        self.lease = None

    async def cmd(self, action, args=None):
        self.seq += 1
        return await self.show.execute({
            "action": action, "command_id": "cue-test-%d" % self.seq,
            "actor": "director", "lease_id": self.lease,
            "expected_revision": self.show.snapshot()["revision"], "args": args or {},
        })

    async def test_two_programmes_with_same_cue_and_avatar_are_distinct_after_reload_and_rollback(self):
        first = {"rundown_id": "rundown-1", "cue_id": "cue_01"}
        second = {"rundown_id": "rundown-2", "cue_id": "cue_01"}
        for pair in (first, second):
            await self.cmd("preview_set", {"scene": "avatar_live", "data": pair})
            snap = self.show.snapshot()
            self.assertEqual(snap["preview"]["data"], pair)
            self.assertNotEqual(snap["program"]["data"], pair)
            await self.cmd("take")
        self.reload()
        snap = self.show.snapshot()
        self.assertEqual(snap["program"]["data"], second)
        self.assertEqual(snap["preview"]["data"], second)
        self.assertEqual(snap["program"]["prev"][-1]["data"], first)
        with self.assertRaises(ShowCommandError):
            await self.cmd("rollback")
        self.lease = (await self.cmd("lease_acquire"))["lease_id"]
        await self.cmd("rollback")
        self.assertEqual(self.show.snapshot()["program"]["data"], first)

    async def test_title_card_preserves_operator_text_and_bounded_keys_only(self):
        pair = {"rundown_id": "A" * 64, "cue_id": "0" * 48}
        data = {"name": " 开幕 ", "title": "嘉宾发言", "note": "kunyu:title-card", "unused": 4, **pair}
        expected = {"name": "开幕", "title": "嘉宾发言", "note": "kunyu:title-card", **pair}
        await self.cmd("preview_set", {"scene": "lower_third", "data": data})
        await self.cmd("take")
        self.reload()
        self.assertEqual(self.show.snapshot()["program"]["data"], expected)

    async def test_deck_preview_take_page_reload_and_back_keep_the_visible_cue(self):
        pairs = [{"rundown_id": "r12", "cue_id": cue} for cue in ("opening", "review")]
        for char, pair in zip("ab", pairs):
            deck = {"id": char * 32, "kind": "deck", "layout": "full", "text": "PPT",
                    "page": 1, "pages": 3, **pair}
            old = self.show.snapshot()["graphic"]["program"]
            await self.cmd("graphic_preview", {"graphic": deck})
            snap = self.show.snapshot()["graphic"]
            self.assertEqual(snap["program"], old)
            self.assertEqual({key: snap["preview"].get(key) for key in pair}, pair)
            await self.cmd("graphic_take")
        await self.cmd("graphic_page", {"target": "program", "page": 2})
        self.reload()
        snap = self.show.snapshot()["graphic"]
        self.assertEqual(snap["program"]["page"], 2)
        for key, index in (("program", 1), ("preview", 1), ("previous_deck", 0)):
            self.assertEqual({k: snap[key].get(k) for k in pairs[index]}, pairs[index])
        self.lease = (await self.cmd("lease_acquire"))["lease_id"]
        await self.cmd("deck_back")
        self.assertEqual(self.show.snapshot()["graphic"]["program"], snap["previous_deck"])

    async def test_invalid_or_unpaired_keys_are_ignored_without_altering_legacy_payloads(self):
        bad = [
            {}, {"rundown_id": "r1"}, {"cue_id": "01"},
            {"rundown_id": "r" * 65, "cue_id": "01"}, {"rundown_id": "ok", "cue_id": "c" * 49},
            {"rundown_id": "bad/id", "cue_id": "01"}, {"rundown_id": "r1", "cue_id": "-bad"},
            {"rundown_id": "r1", "cue_id": "c\n"}, {"rundown_id": [], "cue_id": "one"},
            {"rundown_id": "r1", "cue_id": 1}, {"rundown_id": "会议", "cue_id": "cue"},
        ]
        base = {"id": "a" * 32, "kind": "deck", "layout": "full", "text": "PPT", "since": 2200}
        await self.cmd("graphic_preview", base)
        legacy = self.show.snapshot()["graphic"]["preview"]
        for extra in bad:
            with self.subTest(extra=extra):
                await self.cmd("preview_set", {"scene": "lower_third", "data": {"name": "嘉宾", **extra}})
                self.assertEqual(self.show.snapshot()["preview"]["data"], {"name": "嘉宾"})
                await self.cmd("graphic_preview", {**base, **extra})
                self.assertEqual(self.show.snapshot()["graphic"]["preview"], legacy)

    async def test_non_rundown_graphics_and_safety_scenes_do_not_keep_binding(self):
        pair = {"rundown_id": "r1", "cue_id": "c1"}
        for scene in ("holding", "blackout", "emergency_line", "qa_card"):
            await self.cmd("preview_set", {"scene": scene, "data": pair})
            self.assertEqual(self.show.snapshot()["preview"]["data"], {})
        for kind, layout in (("material", "full"), ("deck", "side")):
            await self.cmd("graphic_preview", {"kind": kind, "layout": layout, "text": "材料", **pair})
            self.assertTrue(pair.keys().isdisjoint(self.show.snapshot()["graphic"]["preview"]))

    async def test_new_scene_supersedes_staged_deck_without_touching_live_deck(self):
        pair = {"rundown_id": "r1", "cue_id": "intro"}
        deck = {"id": "a" * 32, "kind": "deck", "layout": "full", "text": "上份资料"}
        await self.cmd("graphic_preview", deck)
        await self.cmd("graphic_take")
        await self.cmd("graphic_preview", {**deck, "id": "b" * 32, "text": "未播资料"})
        await self.cmd("preview_set", {"scene": "avatar_live", "data": pair})
        snap = self.show.snapshot()
        self.assertIsNone(snap["graphic"]["preview"])
        self.assertEqual(snap["graphic"]["program"]["id"], "a" * 32)
        self.assertNotEqual(snap["program"]["data"], pair)
        await self.cmd("take", {"replace_deck": True})
        snap = self.show.snapshot()
        self.assertIsNone(snap["graphic"]["program"])
        self.assertEqual(snap["program"]["data"], pair)

    async def test_end_meeting_unbinds_live_avatar_but_preserves_staged_next_cue(self):
        first, next_ = ({"rundown_id": "r1", "cue_id": c} for c in ("opening", "guest"))
        await self.cmd("preview_set", {"scene": "avatar_live", "data": first})
        await self.cmd("take")
        await self.cmd("preview_set", {"scene": "avatar_live", "data": next_})
        self.assertEqual(self.show.snapshot()["program"]["data"], first)
        self.assertTrue(self.show.reset_after_meeting())
        self.reload()
        snap = self.show.snapshot()
        self.assertEqual((snap["program"]["scene"], snap["program"]["data"]), ("avatar_live", {}))
        self.assertEqual(snap["preview"]["data"], next_)
        self.assertFalse(self.show.reset_after_meeting())
