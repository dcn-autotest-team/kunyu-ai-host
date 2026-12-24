"""#899 pre-meeting console refresh/close lease handback, real Chromium + ShowState.

A same-tab reload must keep the exact original lease; a real tab close must
release immediately so a new tab can acquire; another owner (even with the same
actor label) must never be displaced by the old tab's refresh.
"""
import asyncio
import json
import unittest
import uuid

from playwright.async_api import expect

from tests import test_console_rehearsal as fixture


class PreMeetingRefresh(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = fixture.RehearsalAgainstRealState.asyncSetUp
    open_console = fixture.RehearsalAgainstRealState.open_console
    take_lease = fixture.RehearsalAgainstRealState.take_lease
    wait_text = fixture.RehearsalAgainstRealState.wait_text
    dismiss_takeover_prompt = fixture.RehearsalAgainstRealState.dismiss_takeover_prompt

    async def state(self):
        reply = await self.context.request.get(self.base + "/api/show/state")
        return (await reply.json())["data"]

    async def wait_state(self, check, label, timeout=3.0):
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while not check(await self.state()):
            if loop.time() > deadline:
                self.fail("等待状态 %s 超时" % label)
            await asyncio.sleep(0.05)

    async def test_pre_meeting_reload_keeps_same_lease_without_new_acquire(self):
        await self.open_console()
        await self.take_lease()
        before = await self.state()
        actions = []
        self.page.on("request", lambda q: actions.append(q.post_data_json.get("action"))
                     if q.method == "POST" and q.url.endswith("/api/show/command") else None)
        await self.page.reload()
        await self.wait_text("#rbLease", "已接管")
        after = await self.state()
        self.assertEqual(after["lease"]["id"], before["lease"]["id"])
        self.assertEqual(after["lease"]["actor"], before["lease"]["actor"])
        self.assertNotIn("lease_acquire", actions)
        self.assertEqual(await self.page.locator("dialog[open]").count(), 0)
        self.assertEqual(self.errors, [])

    async def test_true_close_releases_immediately_and_new_tab_can_take_over(self):
        await self.open_console()
        await self.take_lease()
        old = (await self.state())["lease"]["id"]
        await self.page.close()
        await self.wait_state(lambda s: s["lease"] is None, "close releases lease", timeout=2.0)
        loop = asyncio.get_running_loop()
        started = loop.time()
        self.page = await self.context.new_page()
        self.page.set_default_timeout(8000)
        await self.open_console()
        await self.take_lease()
        self.assertLess(loop.time() - started, 2.5)
        current = (await self.state())["lease"]
        self.assertNotEqual(current["id"], old)
        self.assertEqual(self.errors, [])

    async def test_reload_after_another_takeover_stays_read_only(self):
        await self.open_console()
        await self.take_lease()
        before = (await self.state())["lease"]
        # Same actor label is deliberately not authority; only a new owner's
        # explicit takeover rotates the server-side handback proof.
        takeover = await self.context.request.post(self.base + "/api/show/command", data={
            "command_id": uuid.uuid4().hex, "actor": before["actor"],
            "action": "lease_takeover", "args": {"expected_lease_id": before["id"]},
            "lease_id": "",
        })
        self.assertEqual(takeover.status, 200, await takeover.text())
        other = (await self.state())["lease"]
        self.assertNotEqual(other["id"], before["id"])
        await self.page.reload()
        await self.wait_text("#rbLease", "别人在控制")
        self.assertFalse(await self.page.evaluate("KunyuRehearsal.status().writable"))
        after = await self.state()
        self.assertEqual(after["lease"]["id"], other["id"])
        self.assertEqual(after["lease"]["actor"], other["actor"])
        self.assertEqual(await self.page.locator("dialog[open]").count(), 0)
        self.assertEqual(self.errors, [])

    async def test_manual_release_is_not_auto_restored_on_reload(self):
        await self.open_console()
        await self.take_lease()
        await self.page.locator("#rbRelease").click()
        await self.wait_text("#rbLease", "未接管")
        await self.wait_state(lambda s: s["lease"] is None, "manual release")
        await self.page.reload()
        await self.wait_text("#rbLease", "未接管")
        self.assertIsNone((await self.state())["lease"])
        self.assertEqual(await self.page.locator("dialog[open]").count(), 0)
        self.assertEqual(self.errors, [])

    async def test_same_actor_duplicate_tab_can_explicitly_take_over(self):
        await self.open_console()
        await self.take_lease()
        old = (await self.state())["lease"]
        actor = await self.page.evaluate("sessionStorage.getItem('kunyu_show_actor_v1')")
        self.assertEqual(actor, old["actor"])
        # A duplicated tab inherits the same sessionStorage actor and competes
        # for the same per-actor Web Lock as the tab that already controls.
        other = await self.context.new_page()
        self.addAsyncCleanup(other.close)
        other.set_default_timeout(8000)
        await other.add_init_script(
            "sessionStorage.setItem('kunyu_show_actor_v1', %s)" % json.dumps(actor))
        await other.goto(self.base + "/console-next.html?rehearsal=1&remote=1&workspace=full")
        await expect(other.locator("#rbLease")).to_have_text("别人在控制")
        self.assertFalse(await other.evaluate("KunyuRehearsal.status().writable"))
        await other.locator("#rbAcquire").click()
        await other.locator("dialog.ma-confirm button[data-a=yes]").click()
        await expect(other.locator("#rbLease")).to_have_text("已接管")
        now = (await self.state())["lease"]
        self.assertNotEqual(now["id"], old["id"])
        self.assertNotEqual(now["actor"], old["actor"])
        self.assertTrue(await other.evaluate("KunyuRehearsal.status().writable"))
        await expect(self.page.locator("#rbLease")).to_have_text("别人在控制")
        self.assertFalse(await self.page.evaluate("KunyuRehearsal.status().writable"))
        self.assertEqual(self.errors, [])

if __name__ == "__main__":
    unittest.main()
