"""Director-monitor mode for index.html viewer iframe.

The monitor stays a read-only viewer (no stage slot, no fullscreen takeover),
follows the stage's actual bigscreen layout, projects recent captions and
signals readiness to the parent console via same-origin postMessage.
"""
import asyncio
import json
import mimetypes
import os
import unittest
from pathlib import Path
from urllib.parse import urlsplit

try:
    from playwright.async_api import async_playwright
except ImportError:  # pragma: no cover
    async_playwright = None

WEB = Path(__file__).resolve().parents[1] / "web"
PARENT = """<!doctype html><meta charset='utf-8'><body>
<script>
window.__msgs=[];
addEventListener('message',e=>{
  if(e.origin===location.origin&&e.data&&e.data.source==='kunyu-monitor')window.__msgs.push(e.data);
});
const f=document.createElement('iframe');
f.id='monitor';f.src='./index.html?role=viewer&director_monitor=1';
document.body.append(f);
</script>"""


def snapshot(revision, *, bigscreen=True, stage_bigscreen=None, caption=''):
    state = {
        "revision": revision,
        "program": {"scene": "lower_third", "data": {"name": "监视器名牌", "title": ""}},
        "preview": {"scene": "avatar_live", "data": {}},
        "graphic": {"preview": None, "program": None},
        "captions": {"visible": True, "mode": "all", "recent": []},
        "audio": {"muted": False},
        "display": {"bigscreen": bigscreen},
        "avatar": {"desired": "disconnected", "sessionid": None},
        "meeting": {"running": True, "state": "discussing"},
        "stage": {"online": True, "page": "index.html", "stale": False,
                  "viewport": {"visible": True, "width": 1920, "height": 1080}},
    }
    if stage_bigscreen is not None:
        state["stage"]["bigscreen"] = stage_bigscreen
    if caption:
        state["captions"]["recent"] = [{"t": 1700000000000, "speaker": "host", "text": caption}]
    return state


@unittest.skipIf(async_playwright is None, "Playwright required for monitor mode test")
class StageMonitorMode(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.state = snapshot(7, bigscreen=False, stage_bigscreen=True, caption="字幕投影测试")
        self.sockets = []
        self.ws_ready = asyncio.Event()
        self.errors = []
        pw = await async_playwright().start()
        self.addAsyncCleanup(pw.stop)
        opts = {"executable_path": os.environ["KUNYU_TEST_CHROMIUM"]} if os.getenv("KUNYU_TEST_CHROMIUM") else {}
        self.browser = await pw.chromium.launch(**opts)
        self.addAsyncCleanup(self.browser.close)
        self.context = await self.browser.new_context()
        self.addAsyncCleanup(self.context.close)
        await self.context.add_init_script("""
          window.__fsCalls = 0;
          const _fs = Element.prototype.requestFullscreen;
          Element.prototype.requestFullscreen = function () {
            window.__fsCalls++;
            return _rf ? _rf.apply(this, arguments) : Promise.resolve();
          };
        """.replace("_rf", "window.__origFullscreen || (window.__origFullscreen = null)"))
        self.page = await self.context.new_page()
        self.page.set_default_timeout(5000)
        self.page.on("pageerror", lambda error: self.errors.append(str(error)))
        await self.page.route("**/*", self.route)
        await self.page.route_web_socket("**/api/show/ws*", self.open_socket)

    async def route(self, route):
        url = urlsplit(route.request.url)
        if url.hostname != "127.0.0.1":
            return await route.abort()
        if url.path == "/parent.html":
            return await route.fulfill(status=200, content_type="text/html; charset=utf-8", body=PARENT)
        if url.path == "/api/show/state":
            return await route.fulfill(json={"code": 0, "data": self.state})
        if url.path == "/api/host/status":
            return await route.fulfill(json={"code": 0, "data": {
                "running": False, "brain": {"state": "idle", "agenda": [], "current": 0}}})
        path = (WEB / url.path.lstrip("/")).resolve()
        if WEB in path.parents and path.is_file():
            return await route.fulfill(
                body=path.read_bytes(),
                content_type=mimetypes.guess_type(path.name)[0] or "application/octet-stream")
        return await route.fulfill(json={"code": 0, "data": {}})

    async def open_socket(self, ws):
        role = "viewer" if "role=viewer" in ws.url else "stage"
        self.sockets.append({"role": role, "ws": ws})
        ws.on_message(lambda text: None)
        hello = {"state": self.state, "viewer": role == "viewer"}
        ws.send(json.dumps({"type": "hello", "data": hello}))
        if role == "viewer":
            self.ws_ready.set()

    async def monitor_frame(self):
        for _ in range(100):
            for frame in self.page.frames:
                if frame is self.page.main_frame:
                    continue
                try:
                    if await frame.evaluate("!!window.ShowAgent"):
                        return frame
                except Exception:
                    pass
            await asyncio.sleep(0.05)
        self.fail("monitor iframe did not load")

    async def test_monitor_follows_stage_bigscreen_and_projects_caption(self):
        await self.page.goto("http://127.0.0.1:18002/parent.html")
        await asyncio.wait_for(self.ws_ready.wait(), 3)
        frame = await self.monitor_frame()
        await frame.wait_for_function("ShowAgent.status().viewer && ShowAgent.status().applied_revision === 7")
        # Only the viewer socket is attempted; the monitor never grabs the stage slot.
        self.assertEqual([s["role"] for s in self.sockets], ["viewer"])
        # Readiness reaches the parent via same-origin postMessage.
        await self.page.wait_for_function("window.__msgs.some(m => m.type === 'ready')")
        # stage.bigscreen=True overrides display.bigscreen=False, without fullscreen.
        await frame.wait_for_function("document.body.classList.contains('bigscreen-on') && !document.getElementById('bigscreen').hidden")
        self.assertEqual(await frame.evaluate("window.__fsCalls"), 0)
        await frame.wait_for_function(
            "document.getElementById('bigscreenCaption').classList.contains('show')"
            " && document.getElementById('bigscreenCaption').textContent.includes('字幕投影测试')")
        # Stage leaves bigscreen locally: monitor follows even though display.bigscreen stays false.
        updated = snapshot(8, bigscreen=False, stage_bigscreen=False)
        self.state = updated
        self.sockets[-1]["ws"].send(json.dumps({"type": "state", "data": updated}))
        await frame.wait_for_function(
            "ShowAgent.status().applied_revision === 8 && !document.body.classList.contains('bigscreen-on')")
        self.assertTrue(await frame.evaluate("document.getElementById('bigscreen').hidden"))
        self.assertEqual(self.errors, [])

    async def test_monitor_audio_defaults_muted_and_parent_can_toggle(self):
        await self.page.goto("http://127.0.0.1:18002/parent.html")
        await asyncio.wait_for(self.ws_ready.wait(), 3)
        frame = await self.monitor_frame()
        await frame.wait_for_function("ShowAgent.status().viewer && ShowAgent.status().applied_revision === 7")
        await frame.wait_for_function("document.body.classList.contains('bigscreen-on')")
        self.assertTrue(await frame.evaluate("document.getElementById('audio').muted"))
        self.assertEqual(await frame.evaluate("document.getElementById('bigscreenAudio').hidden"), True)
        await frame.evaluate("enableAudio(true)")
        self.assertTrue(await frame.evaluate("document.getElementById('audio').muted"))
        await self.page.evaluate("""() => {
            document.getElementById('monitor').contentWindow.postMessage(
                {source: 'kunyu-director', type: 'monitor-audio', on: true}, location.origin);
        }""")
        await frame.wait_for_function("document.getElementById('audio').muted === false")
        await self.page.evaluate("""() => {
            document.getElementById('monitor').contentWindow.postMessage(
                {source: 'kunyu-director', type: 'monitor-audio', on: false}, location.origin);
        }""")
        await frame.wait_for_function("document.getElementById('audio').muted === true")
        self.assertEqual(self.errors, [])

    async def test_plain_viewer_does_not_enter_bigscreen_or_project_caption(self):
        state = snapshot(7, bigscreen=True, stage_bigscreen=True, caption="普通观众不应投影")
        self.state = state
        await self.page.goto("http://127.0.0.1:18002/index.html?role=viewer")
        await asyncio.wait_for(self.ws_ready.wait(), 3)
        await self.page.wait_for_function("ShowAgent.status().viewer && ShowAgent.status().applied_revision === 7")
        self.assertFalse(await self.page.evaluate("document.body.classList.contains('bigscreen-on')"))
        self.assertTrue(await self.page.evaluate("document.getElementById('bigscreen').hidden"))
        self.assertFalse(await self.page.evaluate(
            "document.getElementById('bigscreenCaption').classList.contains('show')"))
        self.assertEqual(self.errors, [])


if __name__ == "__main__":
    unittest.main()
