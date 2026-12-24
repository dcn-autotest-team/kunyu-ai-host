"""#903: real console-rehearsal client sends safety_after for every pending output action."""
import asyncio
import os
import unittest
from pathlib import Path
from urllib.parse import urlsplit

try:
    from playwright.async_api import async_playwright
except ImportError:  # pragma: no cover
    async_playwright = None

WEB = Path(__file__).resolve().parents[1] / "web"
ORIGIN = "http://issue903.test"
HTML = '<!doctype html><meta charset="utf-8"><script src="/assets/js/console-rehearsal.js"></script>'


def state(rev, lease=None):
    return {
        "revision": rev,
        "lease": lease,
        "program": {"scene": "avatar_live", "data": {}, "since": 0, "prev": []},
        "preview": {"scene": "holding", "data": {"title": "待播"}},
        "audio": {"muted": False},
        "captions": {"visible": True, "mode": "all"},
        "graphic": {"preview": None, "program": None},
        "avatar": {"desired": "connected", "conn": "connected", "sessionid": "sid"},
        "meeting": {"running": False},
        "display": {"presenter": "a924-glide-b"},
        "stage": {"online": True, "stale": False, "viewport": {"visible": True, "width": 1280, "height": 720},
                  "applied_revision": rev},
        "preflight": {"checks": [{"id": "lease", "ok": bool(lease)}]},
    }


@unittest.skipIf(async_playwright is None, "Playwright required for console safety race")
class ConsoleSafetyRace(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.pw = await async_playwright().start()
        self.addAsyncCleanup(self.pw.stop)
        options = {}
        chrome = os.getenv("KUNYU_TEST_CHROMIUM") or os.getenv("KUNYU_CHROMIUM")
        if chrome:
            options["executable_path"] = chrome
        self.browser = await self.pw.chromium.launch(headless=True, **options)
        self.addAsyncCleanup(self.browser.close)

    async def run_race(self, action, cut):
        page = await self.browser.new_page(viewport={"width": 1440, "height": 900})
        self.addAsyncCleanup(page.close)
        entered, safety_seen = asyncio.Event(), asyncio.Event()
        release = asyncio.Event()
        inflight_body, safety_body = {}, {}
        actor = {}
        lease = {}

        def response_state(rev):
            info = lease.get("value")
            return state(rev, info)

        async def route(request_route):
            u = urlsplit(request_route.request.url)
            if u.netloc != urlsplit(ORIGIN).netloc:
                return await request_route.abort()
            if u.path == "/rehearsal.html":
                return await request_route.fulfill(body=HTML, content_type="text/html; charset=utf-8")
            if u.path == "/assets/js/console-rehearsal.js":
                return await request_route.fulfill(
                    path=str(WEB / "assets/js/console-rehearsal.js"),
                    content_type="application/javascript; charset=utf-8")
            if u.path == "/api/show/state":
                return await request_route.fulfill(json={"code": 0, "data": response_state(5)})
            if u.path == "/api/show/command":
                body = request_route.request.post_data_json
                if body.get("action") == "lease_acquire":
                    actor["value"] = body.get("actor")
                    lease["value"] = {
                        "id": "lease-903", "actor": body.get("actor"), "control_run": "run-903",
                        "expires_at": 4102444800000,
                    }
                    return await request_route.fulfill(json={"code": 0, "data": {
                        "lease_id": "lease-903", "revision": 5, "state": response_state(5)}})
                if body.get("action") == action:
                    inflight_body.update(body)
                    entered.set()
                    await release.wait()
                    return await request_route.fulfill(json={"code": 0, "data": {
                        "revision": 6, "state": response_state(6), "degraded": False,
                        "ack": {"acked": True, "delivered": True}}})
                safety_body.update(body)
                safety_seen.set()
                rev = 7
                snap = response_state(rev)
                snap["stage"]["applied_revision"] = rev
                if cut == "panic":
                    snap["program"] = {"scene": "holding", "data": {"title": "直播暂停"}, "since": 0, "prev": []}
                    snap["audio"] = {"muted": True}
                    snap["captions"] = {"visible": False, "mode": "all"}
                else:
                    snap["program"] = {"scene": "blackout", "data": {}, "since": 0, "prev": []}
                return await request_route.fulfill(json={"code": 0, "data": {
                    "revision": rev, "state": snap, "degraded": False,
                    "ack": {"acked": True, "delivered": True}}})
            return await request_route.fulfill(status=404, json={"code": 404})

        await page.route("**/*", route)
        await page.goto(ORIGIN + "/rehearsal.html?rehearsal=1&remote=1")
        await page.evaluate("""async () => {
            KunyuRehearsal.start({});
            KunyuRehearsal.stop();
            await KunyuRehearsal.refresh();
            await KunyuRehearsal.acquire();
            if (!KunyuRehearsal.status().writable) throw new Error('not writable');
        }""")
        await page.evaluate("""action => {
            window.__inflightResult = KunyuRehearsal.command(action, {}, {guard: () => true})
                .then(v => ({ok: true, rev: v.revision}), e => ({ok: false, msg: String(e.message || e)}));
        }""", action)
        await asyncio.wait_for(entered.wait(), 3)
        expected_id = inflight_body["command_id"]
        await page.evaluate("""cut => {
            window.__cutResult = (cut === 'panic'
                ? KunyuRehearsal.command('panic', {}, {guard: () => true})
                : KunyuRehearsal.command('program_set', {scene: 'blackout'}, {guard: () => true}))
                .then(v => ({ok: true, rev: v.revision}), e => ({ok: false, msg: String(e.message || e)}));
        }""", cut)
        await asyncio.wait_for(safety_seen.wait(), 3)
        self.assertEqual(safety_body.get("expected_revision"), 5)
        self.assertEqual(safety_body.get("safety_after"),
                         {"command_id": expected_id, "revision": 6})
        await page.wait_for_function("KunyuRehearsal.state?.revision === 7")
        release.set()
        settled = await asyncio.wait_for(page.evaluate("() => window.__inflightResult"), 3)
        self.assertFalse(settled["ok"], settled)
        cut_result = await asyncio.wait_for(page.evaluate("() => window.__cutResult"), 3)
        self.assertTrue(cut_result["ok"], cut_result)
        snap = await page.evaluate("() => ({rev: KunyuRehearsal.state.revision, scene: KunyuRehearsal.state.program.scene, muted: KunyuRehearsal.state.audio.muted})")
        self.assertEqual(snap, {"rev": 7,
                                "scene": "holding" if cut == "panic" else "blackout",
                                "muted": cut == "panic"})

    async def test_all_pending_output_actions_send_safety_after_and_ignore_late_receipt(self):
        for action in ("take", "graphic_take", "graphic_clear", "avatar_start"):
            for cut in ("panic", "blackout"):
                with self.subTest(action=action, cut=cut):
                    await self.run_race(action, cut)


if __name__ == "__main__":
    unittest.main()
