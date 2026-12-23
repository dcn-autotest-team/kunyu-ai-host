"""Manual real-clock Chromium lease soak for a live meeting (not collected by unittest discover).

Run: python -m tests.verify_console_lease_meeting
Keeps a live meeting and a slow next-step speech prewarm in flight for >70 real seconds;
asserts the director lease stays writable with the same id until the next cue advances.
"""
import asyncio
import time
import unittest

from playwright.async_api import expect

from tests.test_console_edge_robustness import ConsoleEdgeRobustness


class VerifyLease70s(ConsoleEdgeRobustness):
    async def test_meeting_lease_survives_70s_with_next_prep_in_flight(self):
        self.backend.honor_ttl = True
        ctx, page, errors = await self.open_live()
        meeting_started = time.monotonic()
        original = self.backend.lease_view()
        self.assertIsNotNone(original)
        self.assertEqual([c for c in self.backend.commands if c.get('action') == 'lease_acquire'][-1]['args'].get('ttl_sec'), 30)
        await self.wait_until(lambda: any(
            c.get('action') == 'lease_renew' and (c.get('args') or {}).get('ttl_sec') == 300
            for c in self.backend.commands), timeout=4)
        self.assertTrue(await page.evaluate('KunyuRehearsal.status().writable'))

        started, release = asyncio.Event(), asyncio.Event()

        async def slow_line(route):
            started.set()
            await release.wait()
            await route.fulfill(json={'code': 0, 'data': {'status': 'built'}})

        await page.route('**/api/show/fixed-cache/line', slow_line)
        await self.open_next_dialog(page)
        await page.locator('#guideNextInput').fill('70秒慢播报改词验证。')
        await page.locator('#guideNextConfirm').click()
        await asyncio.wait_for(started.wait(), 8)

        samples = []
        while time.monotonic() - meeting_started < 72:
            await asyncio.sleep(5)
            status = await page.evaluate(
                "({w:KunyuRehearsal.status().writable, id:KunyuRehearsal.state?.lease?.id||''})")
            samples.append((round(time.monotonic() - meeting_started, 1), status['w']))
            self.assertTrue(status['w'], status)
            self.assertEqual(status['id'], original['id'])
        release.set()
        await expect(page.locator('#guideTitle')).to_have_text('季度回顾', timeout=12000)
        self.assertEqual(self.backend.plans['demo-session']['plan']['cues'][1]['content'], '70秒慢播报改词验证。')
        self.assertTrue(await page.evaluate('KunyuRehearsal.status().writable'))
        self.assertEqual(self.backend.lease_view()['id'], original['id'])
        self.assertEqual(errors, [])
        print('PASS', {
            'samples': len(samples),
            'acquires': [c.get('args', {}).get('ttl_sec') for c in self.backend.commands if c.get('action') == 'lease_acquire'],
            'renewals': [c.get('args', {}).get('ttl_sec') for c in self.backend.commands if c.get('action') == 'lease_renew'],
        })
        await ctx.close()


if __name__ == '__main__':
    suite = unittest.TestSuite([VerifyLease70s('test_meeting_lease_survives_70s_with_next_prep_in_flight')])
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    raise SystemExit(0 if result.wasSuccessful() else 1)
