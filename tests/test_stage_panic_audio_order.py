"""Deterministic delayed delivery through ShowState, StageBridge and the actual stage JS."""
import asyncio
import json
import mimetypes
import os
from pathlib import Path
import unittest
from urllib.parse import urlsplit

from server.show_routes import StageBridge
from server.show_state import ShowState
try:
    from playwright.async_api import async_playwright
except ImportError:
    async_playwright = None

WEB = Path(__file__).resolve().parents[1] / "web"


@unittest.skipIf(async_playwright is None, "Playwright required for stage race tests")
class PanicAudioOrdering(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.state = ShowState("", "")
        self.bridge = StageBridge(self.state)
        self.hold = None
        self.entered, self.release = asyncio.Event(), asyncio.Event()
        self.addCleanup(self.release.set)
        self.ws_ready = asyncio.Event()
        self.serial = 0
        self.wire_log = []
        pw = await async_playwright().start()
        self.addAsyncCleanup(pw.stop)
        opts = {"executable_path": os.environ["KUNYU_TEST_CHROMIUM"]} if os.getenv("KUNYU_TEST_CHROMIUM") else {}
        browser = await pw.chromium.launch(**opts)
        self.addAsyncCleanup(browser.close)
        self.page = await browser.new_page()
        self.page.set_default_timeout(4000)
        await self.page.route("**/*", self.route)
        await self.page.route_web_socket("**/api/show/ws*", self.open_socket)
        await self.page.goto("http://127.0.0.1:18001/index.html?show_control=1")
        await asyncio.wait_for(self.ws_ready.wait(), 3)
        await self.observe(0, False)
        self.lease = (await self.state.execute({"command_id": "lease", "action": "lease_acquire",
                                                 "actor": "fixture"}))["lease_id"]
        await self.cmd("audio_set", muted=True)
        await self.observe(1, True)

    async def route(self, r):
        u = urlsplit(r.request.url)
        if u.hostname != "127.0.0.1":
            return await r.abort()
        if u.path == "/api/show/state":
            return await r.fulfill(json={"code": 0, "data": self.state.snapshot()})
        path = (WEB / u.path.lstrip("/")).resolve()
        if WEB in path.parents and path.is_file():
            return await r.fulfill(body=path.read_bytes(),
                                   content_type=mimetypes.guess_type(path.name)[0] or "application/octet-stream")
        return await r.fulfill(json={"code": 0, "data": {}})

    async def open_socket(self, ws):
        test = self
        self.socket = ws
        class Wire:
            closed = False
            async def send_json(self, msg):
                if msg.get("type") == "command" and msg.get("revision") == 2 and test.hold == "command":
                    test.entered.set()
                    await test.release.wait()
                ws.send(json.dumps(msg))
                test.wire_log.append(msg)
                if msg.get("type") == "state" and msg["data"]["revision"] == 2 and test.hold == "state":
                    test.entered.set()
                    await test.release.wait()
        wire = Wire()
        self.bridge.stage_ws = wire
        def receive(text):
            m = json.loads(text)
            if m.get("type") == "ack":
                self.bridge.resolve_ack(m)
        ws.on_message(receive)
        await wire.send_json({"type": "hello", "data": {"state": self.state.snapshot()}})
        self.ws_ready.set()

    async def cmd(self, action, **args):
        self.serial += 1
        return await self.state.execute({"command_id": str(self.serial), "action": action,
                                         "actor": "fixture", "lease_id": self.lease,
                                         "expected_revision": self.state.snapshot()["revision"],
                                         "args": args}, deliver=self.bridge)

    async def observe(self, revision, muted):
        await self.page.wait_for_function("""([r,m]) => window.ShowAgent &&
            ShowAgent.status().applied_revision === r && ShowAgent.status().server_muted === m &&
            document.querySelector('#audio').muted === m""", arg=[revision, muted])

    async def race(self, at):
        self.hold = at
        old = asyncio.create_task(self.cmd("audio_set", muted=False))
        try:
            await asyncio.wait_for(self.entered.wait(), 2)
            await self.observe(2, False)
            # PANIC must reach the *actual stage* while the old operation is still blocked.
            panic = await asyncio.wait_for(self.cmd("panic"), 1)
            self.assertEqual(panic["revision"], 3)
            await self.observe(3, True)
        finally:
            self.release.set()
        return await old

    async def test_old_snapshot_cannot_relabel_unmute_as_the_panic_revision(self):
        old = await self.race("state")
        self.assertEqual(old["revision"], old["state"]["revision"])
        self.assertEqual(old["revision"], 2)
        revs = [m["revision"] for m in self.wire_log
                if m["type"] == "command" and m["action"] == "audio_set" and not m["args"]["muted"]]
        self.assertNotIn(3, revs)
        self.assertTrue(old["degraded"])
        self.assertFalse(old["ack"]["acked"])
        await self.observe(3, True)

    async def test_old_command_already_sent_cannot_unmute_after_panic(self):
        old = await self.race("command")
        self.assertEqual((old["degraded"], await self.page.evaluate("document.querySelector('#audio').muted")),
                         (True, True), "late unmute changed the actual stage audio element")
        self.assertTrue(old["ack"]["acked"])  # A rejection is still an ACK.
        self.assertTrue(old["ack"]["error"])
        self.assertEqual(old["revision"], 2)
        await self.observe(3, True)
        # A pre-fix server could mislabel the very same command as revision 3.
        legacy = await self.bridge.send_command("audio_set", {"muted": False}, 3)
        self.assertTrue(legacy["acked"])
        self.assertTrue(legacy["error"])
        await self.observe(3, True)
        await self.cmd("recover")
        await self.observe(4, False)
        self.assertFalse((await self.cmd("audio_set", muted=True))["degraded"])
        await self.observe(5, True)

    async def test_delayed_full_sync_cannot_overwrite_newer_panic(self):
        await self.cmd("audio_set", muted=False)
        await self.observe(2, False)
        earlier = self.state.snapshot()
        await self.hold_full_sync()
        await self.cmd("panic")
        await self.observe(3, True)
        await self.page.evaluate("s=>finishOldSync({code:0,data:s})", earlier)
        await self.page.wait_for_function("window.oldSyncDone")
        self.assertEqual(await self.page.evaluate("ShowAgent.status().applied_revision"), 3)
        await self.observe(3, True)

    async def hold_full_sync(self):
        # Trigger the real explicit sync path; hold its JSON response until
        # after the WebSocket PANIC has applied. No timing guesses/sleeps.
        await self.page.evaluate("""() => {
            const orig=window.fetch;
            window.fetch=(...args)=>{
                if(!String(args[0]).includes('/api/show/state')) return orig(...args);
                window.fetch=orig;
                return Promise.resolve({ok:true,json:()=>new Promise(resolve=>{
                    window.finishOldSync=body=>{
                        resolve(body); setTimeout(()=>{window.oldSyncDone=true},0);
                    };
                })});
            };
            ShowAgent.syncNow();
        }""")
        await self.page.wait_for_function("typeof window.finishOldSync === 'function'")

    async def test_unrelated_newer_revision_does_not_drop_valid_audio_ack(self):
        self.hold = "state"
        old = asyncio.create_task(self.cmd("audio_set", muted=False))
        try:
            await asyncio.wait_for(self.entered.wait(), 2)
            await self.cmd("captions_set", visible=False)
            await self.observe(3, False)
        finally:
            self.release.set()
        result = await old
        self.assertFalse(result["degraded"])
        self.assertEqual(result["revision"], 2)
        self.assertTrue(result["ack"]["acked"])

    async def test_new_connection_can_reset_sequence_without_accepting_old_http(self):
        await self.cmd("panic")
        await self.observe(2, True)
        earlier = self.state.snapshot()
        await self.hold_full_sync()
        previous_socket = self.socket
        self.ws_ready.clear()
        self.state = ShowState("", "")  # Deliberately fresh authority at revision zero.
        self.bridge = StageBridge(self.state)
        await previous_socket.close(code=1001, reason="fixture restart")
        await asyncio.wait_for(self.ws_ready.wait(), 5)
        await self.observe(0, False)
        await self.page.evaluate("s=>finishOldSync({code:0,data:s})", earlier)
        await self.page.wait_for_function("window.oldSyncDone")
        self.assertEqual(await self.page.evaluate("ShowAgent.status().applied_revision"), 0)
        await self.observe(0, False)
