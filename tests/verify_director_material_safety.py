"""Loopback Chromium, real /api/show/command, real index.html; no live meeting.
KUNYU_TEST_CHROMIUM=... python -m unittest tests.verify_director_material_safety
"""
import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from server import deck_routes
from tests import verify_director_take_receipt as fixture


class MaterialSafety(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await fixture.TakeReceipt.asyncSetUp(self)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        folder = Path(tmp.name) / ("a" * 32)
        folder.mkdir()
        (folder / "meta.json").write_text(json.dumps({"pages": 7}))
        decks = patch.object(deck_routes, "ROOT", folder.parent)
        decks.start()
        self.addCleanup(decks.stop)
        await self.p.locator('[data-tab="materials"]').first.click()
        box = self.p.locator(".text-card")
        self.text = box.locator("textarea")
        self.preview = box.get_by_role("button", name="送入资料预览")
        self.publish = box.get_by_role("button", name="资料上屏")
        self.off = box.get_by_role("button", name="撤下资料")
        decks = self.p.locator(".deck-card")
        self.deck_off = decks.get_by_role("button", name="撤下文稿")
        self.deck_take = decks.get_by_role("button", name="文稿上屏")
        await self.text.wait_for()

    async def staged(self, text="年度计划"):
        await self.text.fill(text)
        await self.preview.click()
        await fixture.wait_js(self.p, "KunyuRehearsal.state.graphic.preview?.text===" + json.dumps(text))
        await fixture.wait_js(self.p, "!document.querySelector('.text-card button').disabled")

    async def on_air(self):
        await self.staged()
        await self.publish.click()
        await fixture.wait_js(self.p, "KunyuRehearsal.state.graphic.program?.kind==='material'")
        await fixture.wait_js(self.stage, """['stageSidebar','bigscreenSidebar'].some(id=>{
            const e=document.getElementById(id);return e&&!e.hidden&&e.textContent.includes('年度计划')})""")
        await fixture.wait_js(self.p, "!document.querySelector('.text-card button:last-child').disabled")

    async def test_text_buttons_cannot_publish_or_withdraw_a_deck(self):
        self.assertTrue(await self.publish.is_disabled())
        self.assertTrue(await self.off.is_disabled())
        self.assertTrue(await self.deck_off.is_disabled())
        await self.publish.evaluate("b=>b.onclick()")
        await self.off.evaluate("b=>b.onclick()")
        self.assertEqual(self.actions, [])
        self.assertIsNone(self.state.snapshot()["graphic"]["program"])

    async def test_edited_text_needs_a_new_preview_even_after_undo(self):
        await self.staged()
        await self.text.fill("改稿")
        self.assertTrue(await self.publish.is_disabled())
        self.assertTrue(await self.take.is_disabled())
        await self.text.fill("年度计划")
        await self.publish.evaluate("b=>b.onclick()")
        await self.take.evaluate("b=>b.onclick()")
        self.assertEqual(self.actions, ["graphic_preview"])
        await self.staged("改稿")
        await self.take.click()
        await fixture.wait_js(self.p, "KunyuRehearsal.state.graphic.program?.text==='改稿'")
        self.assertEqual(self.actions, ["graphic_preview", "graphic_preview", "take", "graphic_take"])

    async def test_same_text_and_id_but_new_version_needs_review(self):
        await self.staged()
        await self.p.evaluate("""() => {
            const d=KunyuRehearsal.state.graphic.preview;
            return KunyuRehearsal.command('graphic_preview',{...d,since:d.since+1});
        }""")
        self.assertTrue(await self.publish.is_disabled())
        await self.publish.evaluate("b=>b.onclick()")
        self.assertNotIn("graphic_take", self.actions)

    async def test_no_double_take_and_keep_private_text_when_clearing(self):
        await self.on_air()
        self.assertTrue(await self.publish.is_disabled())
        await self.publish.evaluate("b=>b.onclick()")
        await self.staged("只给编导看")
        await self.off.click()
        await fixture.wait_js(self.p, "!KunyuRehearsal.state.graphic.program")
        g = self.state.snapshot()["graphic"]
        self.assertEqual(g["preview"]["text"], "只给编导看")
        self.assertEqual(self.actions, ["graphic_preview", "graphic_take", "graphic_preview", "graphic_clear"])
        self.assertFalse(await self.publish.is_disabled())
        self.assertEqual(self.errors, [])

    async def test_clear_only_live_deck_keep_text_draft(self):
        await self.deck_take.click()
        await fixture.wait_js(self.stage, "document.querySelector('#stageDeckPage').naturalWidth>0")
        await self.staged()
        self.assertTrue(await self.off.is_disabled())
        await self.off.evaluate("b=>b.onclick()")
        self.assertTrue(await self.slide.is_visible())
        await self.deck_off.click()
        await fixture.wait_js(self.stage, "document.querySelector('#stageDeckPage').hidden")
        self.assertEqual(self.state.snapshot()["graphic"]["preview"]["text"], "年度计划")
        await self.publish.click()
        await fixture.wait_js(self.p, "KunyuRehearsal.state.graphic.program?.kind==='material'")
        self.assertEqual(self.actions, ["graphic_take", "graphic_preview", "graphic_clear", "graphic_take"])

    async def test_clear_only_live_text_keep_deck_preview(self):
        await self.on_air()
        await self.p.evaluate("""KunyuRehearsal.command('graphic_preview',
            {kind:'deck',id:'a'.repeat(32),layout:'full',text:'只给编导看',page:4})""")
        self.assertTrue(await self.deck_off.is_disabled())
        await self.deck_off.evaluate("b=>b.onclick()")
        self.assertEqual(self.state.snapshot()["graphic"]["program"]["kind"], "material")
        await self.off.click()
        await fixture.wait_js(self.p, "!KunyuRehearsal.state.graphic.program")
        self.assertEqual(self.state.snapshot()["graphic"]["preview"]["page"], 4)

    async def test_queued_take_cannot_use_a_new_revision(self):
        await self.staged()
        self.failure = "queue"
        await self.p.evaluate("""() => { window.edit = KunyuRehearsal.command('preview_set',
            {scene:'lower_third',data:{name:'替换稿'}}) }""")
        await asyncio.wait_for(self.hold.wait(), 2)
        try:
            await self.publish.click()
        finally:
            self.release.set()
        await self.p.evaluate("window.edit")
        # A second command is a deterministic barrier behind the queued TAKE.
        await self.p.evaluate("KunyuRehearsal.command('lease_renew',{ttl_sec:45})")
        self.assertEqual(self.actions, ["graphic_preview", "preview_set", "lease_renew"])
        self.assertIsNone(self.state.snapshot()["graphic"]["program"])

    async def test_in_flight_clear_conflicts_at_server_not_replayed(self):
        await self.on_air()
        responses = []

        async def replace(route):
            data = route.request.post_data_json
            if data["action"] == "graphic_clear":
                for action, args in [("graphic_preview", {"text":"后来上屏"}), ("graphic_take", {})]:
                    await self.state.execute({**data, "action":action, "args":args,
                        "command_id":"race-"+action, "expected_revision":self.state.snapshot()["revision"]},
                        deliver=self.bridge)
            await route.continue_()

        await self.p.route("**/api/show/command", replace)
        self.p.on("response", lambda r: responses.append(r.status) if r.url.endswith("/api/show/command") else None)
        await self.off.click()
        await fixture.wait_js(self.p, "KunyuRehearsal.state.graphic.program?.text==='后来上屏'")
        self.assertEqual(responses, [409])
        self.assertEqual(self.state.snapshot()["graphic"]["program"]["text"], "后来上屏")
        self.assertEqual(self.actions.count("graphic_clear"), 1)

    async def lookup(self, *, hold_scope=False):
        async def material_route(route):
            data = {"scope": "live:12:morning", "status": "active"}
            if route.request.method == "POST":
                data.update(status="found", text="周三验收", citation={"title": "项目计划"})
            elif hold_scope:
                self.hold.set()
                await self.release.wait()
            await route.fulfill(json={"code": 0, "data": data})

        await self.p.route("**/api/show/materials", material_route)
        await self.p.locator('.kb-search input').fill("何时验收")
        await self.p.locator('.kb-search').get_by_role("button", name="检索", exact=True).click()
        await self.p.get_by_role("button", name="用这段资料").click()

    async def test_edit_while_rechecking_scope_never_overwrites_or_previews(self):
        await self.lookup(hold_scope=True)
        try:
            await asyncio.wait_for(self.hold.wait(), 3)
            await self.text.fill("刚刚人工纠正的文字")
        finally:
            self.release.set()
        await self.p.get_by_text("文字或播控已变化", exact=False).wait_for()
        self.assertEqual(await self.text.input_value(), "刚刚人工纠正的文字")
        self.assertEqual(self.actions, [])

    async def test_scope_reply_from_previous_meeting_cannot_stage(self):
        before = await self.text.input_value()
        revision = self.state.snapshot()["revision"]
        await self.lookup(hold_scope=True)
        try:
            await asyncio.wait_for(self.hold.wait(), 3)
            self.state.update_meeting({"instance_id": "next", "running": True, "started_at": 99})
        finally:
            self.release.set()
        await self.p.get_by_role("button", name="用这段资料").wait_for(state="hidden")
        self.assertEqual(self.state.snapshot()["revision"], revision)
        self.assertEqual(await self.text.input_value(), before)
        self.assertEqual(self.actions, [])

    async def test_network_delayed_material_post_rejected_without_audit_text(self):
        await self.text.fill("人工保留稿")
        before = self.state.snapshot()

        async def switch_meeting(route):
            if route.request.post_data_json["action"] == "graphic_preview":
                self.state.update_meeting({"instance_id": "next", "running": True, "started_at": 99})
            await route.continue_()

        await self.p.route("**/api/show/command", switch_meeting)
        async with self.p.expect_response("**/api/show/command") as response:
            await self.lookup()
        self.assertEqual((await response.value).status, 409)
        await self.p.get_by_text("会议已变化，请重新检索本场资料", exact=False).first.wait_for()
        self.assertEqual(await self.text.input_value(), "人工保留稿")
        after = self.state.snapshot()
        self.assertEqual(after["revision"], before["revision"])
        self.assertEqual(after["graphic"], before["graphic"])
        self.assertEqual(self.actions, ["graphic_preview"])
        self.assertNotIn("周三验收", str(self.state.audit_items()))

    async def test_knowledge_preview_retains_citations_and_obeys_loss_of_control(self):
        await self.lookup()
        await fixture.wait_js(self.p, "document.querySelector('.text-card small').textContent.includes('已在资料预览')")
        self.assertFalse(await self.publish.is_disabled())
        self.assertEqual(self.state.snapshot()["graphic"]["preview"]["citations"][0]["title"], "项目计划")
        await self.p.evaluate("KunyuRehearsal.forgetControl()")
        self.assertTrue(await self.publish.is_disabled())
        await self.publish.evaluate("b=>b.onclick()")
        self.assertEqual(self.actions, ["graphic_preview"])

    async def test_deck_editor_changed_page_does_not_ship_previous_page(self):
        deck = {"id":"a"*32, "title":"主讲资料", "pages":7, "cueId":"general"}
        await self.p.evaluate("d=>sessionStorage.setItem('kunyu.presentation-library.v1',JSON.stringify([d]))", deck)
        await self.p.reload()
        await fixture.wait_js(self.p, "window.KunyuRehearsal?.status().connected")
        await self.p.evaluate("KunyuRehearsal.stop();KunyuRehearsal.acquire()")
        await self.p.locator('[data-tab="materials"]').first.click()
        await self.p.locator(".deck-file").first.click()
        await self.p.locator("#apply").click()
        await fixture.wait_js(self.p, "KunyuRehearsal.state.graphic.preview?.page===1")
        self.assertFalse(await self.deck_take.is_disabled())
        await self.p.locator('[aria-label="草稿下一页"]').first.click()
        self.assertTrue(await self.deck_take.is_disabled())
        self.assertTrue(await self.take.is_disabled())
        await self.deck_take.evaluate("b=>b.onclick()")
        self.assertNotIn("graphic_take", self.actions)
        await self.p.locator("#apply").click()
        await self.deck_take.click()
        await fixture.wait_js(self.stage, "document.querySelector('#stageDeckPage').src.endsWith('/2.jpg')")
        self.assertEqual(self.state.snapshot()["graphic"]["program"]["page"], 2)
        self.assertEqual(self.errors, [])

    async def test_double_click_and_lost_take_ack_require_no_second_send(self):
        await self.staged()
        self.failure = "after"
        await self.publish.evaluate("b=>Promise.all([b.onclick(),b.onclick()])")
        self.assertEqual(self.actions, ["graphic_preview", "graphic_take"])
        self.assertIn("未确认", await self.p.inner_text("#message"))
        self.assertTrue(await self.publish.is_disabled())
        self.assertFalse(await self.off.is_disabled())
        self.assertEqual(self.state.snapshot()["graphic"]["program"]["text"], "年度计划")

    async def test_safe_scene_prevents_under_cover_take(self):
        await self.staged()
        await self.p.evaluate("KunyuRehearsal.command('preview_set',{scene:'holding',data:{title:'待机'}})")
        await self.p.evaluate("KunyuRehearsal.command('take',{})")
        self.assertTrue(await self.publish.is_disabled())
        await self.publish.evaluate("b=>b.onclick()")
        await self.take.evaluate("b=>b.onclick()")
        self.assertNotIn("graphic_take", self.actions)
        self.assertIsNone(self.state.snapshot()["graphic"]["program"])

    async def test_paging_locks_withdrawal_until_receipt_not_the_next_page(self):
        await self.deck_take.click()
        await fixture.wait_js(self.p, "KunyuRehearsal.state.graphic.program?.page===3")
        held, release = asyncio.Event(), asyncio.Event()

        async def pause(route):
            if route.request.post_data_json["action"] == "graphic_page":
                held.set()
                await release.wait()
            await route.continue_()

        await self.p.route("**/api/show/command", pause)
        card = self.p.locator(".deck-card")
        try:
            await card.get_by_role("button", name="下一页").click()
            await asyncio.wait_for(held.wait(), 2)
            self.assertTrue(await self.deck_off.is_disabled())
            self.assertTrue(await card.get_by_role("button", name="回切上份").is_disabled())
            self.assertFalse(await card.get_by_role("button", name="下一页").is_disabled())
            await self.deck_off.evaluate("b=>b.onclick()")
        finally:
            release.set()
        await fixture.wait_js(self.p, "KunyuRehearsal.state.graphic.program?.page===4")
        await self.deck_off.click()
        await fixture.wait_js(self.p, "!KunyuRehearsal.state.graphic.program")
        self.assertEqual(self.actions, ["graphic_take", "graphic_page", "graphic_clear"])
