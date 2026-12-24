"""#919 live-meeting console refresh/back keeps the same-tab lease without a token.

A no-token deployment has no durable live private proof. A same-tab reload or
history return during a meeting must therefore reuse the local lease instead
of asking /api/show/director-return (401) and falling into a false read-only
"另一位编导正在控制" state. Another tab stays read-only; the same actor's lease
id is unchanged.
"""
import json
import os
import unittest
from unittest.mock import patch

from playwright.async_api import expect

from tests import test_console_rehearsal as fixture


class MeetingRefresh(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        env = patch.dict(os.environ, {"KUNYU_CONTROL_TOKEN": "", "EVENT_CONTROL_TOKEN": ""})
        env.start()
        self.addCleanup(env.stop)
        await fixture.RehearsalAgainstRealState.asyncSetUp(self)
        self.show_state._meeting["running"] = True
        self.director_returns = []
        self.command_actions = []
        self.page.on("request", self._record_request)

    def _record_request(self, request):
        if request.method != "POST":
            return
        if request.url.endswith("/api/show/director-return"):
            self.director_returns.append(request.url)
        if request.url.endswith("/api/show/command"):
            try:
                self.command_actions.append(request.post_data_json.get("action"))
            except Exception:  # noqa: BLE001
                self.command_actions.append(None)

    open_console = fixture.RehearsalAgainstRealState.open_console
    take_lease = fixture.RehearsalAgainstRealState.take_lease
    wait_text = fixture.RehearsalAgainstRealState.wait_text
    dismiss_takeover_prompt = fixture.RehearsalAgainstRealState.dismiss_takeover_prompt

    async def state(self):
        reply = await self.context.request.get(self.base + "/api/show/state")
        return (await reply.json())["data"]

    async def storage(self):
        return await self.page.evaluate("""() => ({
            actor: sessionStorage.getItem('kunyu_show_actor_v1') || '',
            lease: sessionStorage.getItem('kunyu_console_tab_control_v2') || '',
            hint: localStorage.getItem('kunyu_director_return_hint_v1:/console-next.html') || '',
        })""")

    async def test_meeting_reload_keeps_same_lease_and_writable_without_token(self):
        await self.open_console()
        await self.take_lease()
        before = (await self.state())["lease"]
        before_storage = await self.storage()
        self.assertTrue(before_storage["lease"])
        self.assertFalse(json.loads(before_storage["hint"]).get("live"))
        self.command_actions.clear()

        await self.page.reload()
        await self.wait_text("#rbLease", "已接管")
        after = (await self.state())["lease"]
        self.assertEqual(after["id"], before["id"])
        self.assertEqual(after["actor"], before["actor"])
        self.assertTrue(await self.page.evaluate("KunyuRehearsal.status().writable"))
        self.assertEqual(self.director_returns, [], "no-token live refresh must not call director-return")
        self.assertNotIn("lease_acquire", self.command_actions)
        self.assertFalse(await self.page.locator("#rbReadonly").is_visible())
        self.assertFalse(await self.page.locator("#rbAcquire").is_visible())
        after_storage = await self.storage()
        self.assertTrue(after_storage["lease"], "same-tab lease copy survives the meeting refresh")
        self.assertEqual(await self.page.locator("dialog[open]").count(), 0)
        self.assertEqual(self.errors, [])

    async def test_meeting_back_forward_keeps_same_lease_and_writable(self):
        await self.open_console()
        await self.take_lease()
        before = (await self.state())["lease"]
        console_url = self.page.url
        await self.page.route(
            "**/__issue919_away__",
            lambda route: route.fulfill(content_type="text/html", body="<html><body>away</body></html>"))
        await self.page.goto(self.base + "/__issue919_away__")
        await self.page.go_back()
        self.assertEqual(self.page.url, console_url)
        await self.wait_text("#rbLease", "已接管")
        after = (await self.state())["lease"]
        self.assertEqual(after["id"], before["id"])
        self.assertEqual(after["actor"], before["actor"])
        self.assertTrue(await self.page.evaluate("KunyuRehearsal.status().writable"))
        self.assertEqual(self.director_returns, [])
        self.assertFalse(await self.page.locator("#rbReadonly").is_visible())
        self.assertEqual(self.errors, [])

    async def test_another_tab_stays_read_only_until_explicit_takeover(self):
        await self.open_console()
        await self.take_lease()
        before = (await self.state())["lease"]
        url = self.page.url
        other = await self.context.new_page()
        self.addAsyncCleanup(other.close)
        other.set_default_timeout(8000)
        await other.goto(url)
        await expect(other.locator("#rbLease")).to_have_text("别人在控制")
        self.assertFalse(await other.evaluate("KunyuRehearsal.status().writable"))
        self.assertEqual((await self.state())["lease"]["id"], before["id"])
        # The original tab stays writable; the new tab's mere presence is not a takeover.
        await self.page.evaluate("KunyuRehearsal.refresh()")
        self.assertTrue(await self.page.evaluate("KunyuRehearsal.status().writable"))
        await other.locator("#rbAcquire").click()
        dialog = other.locator("dialog.ma-confirm[open] [data-a=yes]")
        if await dialog.count():
            await dialog.click()
        await expect(other.locator("#rbLease")).to_have_text("已接管")
        current = (await self.state())["lease"]
        self.assertNotEqual(current["id"], before["id"])
        await self.page.wait_for_timeout(2400)
        await expect(self.page.locator("#rbLease")).to_have_text("别人在控制")
        self.assertFalse(await self.page.evaluate("KunyuRehearsal.status().writable"))
        self.assertEqual(self.errors, [])


if __name__ == "__main__":
    unittest.main()
