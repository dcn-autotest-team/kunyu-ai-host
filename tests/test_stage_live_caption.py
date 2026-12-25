"""Stage live-caption relay: index.html shows/hides captions -> ShowAgent sends
``caption_live`` on the primary stage socket. Read-only viewers never send it.
"""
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


def snapshot():
    return {
        "revision": 3,
        "program": {"scene": "avatar_live", "data": {}},
        "preview": {"scene": "avatar_live", "data": {}},
        "graphic": {"preview": None, "program": None},
        "captions": {"visible": True, "mode": "all", "current": None, "recent": []},
        "audio": {"muted": False},
        "display": {"presenter": "a924-glide-b", "bigscreen": False},
        "avatar": {"desired": "disconnected", "sessionid": None, "conn": "idle",
                   "video": {"presented": False}},
        "meeting": {"running": False, "state": "idle"},
        "stage": {"online": True, "page": "index.html", "stale": False,
                  "viewport": {"visible": True, "width": 1440, "height": 900}},
    }


@unittest.skipIf(async_playwright is None, "Playwright required for stage caption relay test")
class StageLiveCaptionRelay(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.state = snapshot()
        self.sockets = []
        self.sent = []
        self.errors = []
        pw = await async_playwright().start()
        self.addAsyncCleanup(pw.stop)
        opts = {"executable_path": os.environ["KUNYU_TEST_CHROMIUM"]} if os.getenv("KUNYU_TEST_CHROMIUM") else {}
        self.browser = await pw.chromium.launch(**opts)
        self.addAsyncCleanup(self.browser.close)
        self.context = await self.browser.new_context(viewport={"width": 1440, "height": 900})
        self.addAsyncCleanup(self.context.close)
        await self.context.add_init_script("""
          for (const key of ['getUserMedia', 'getDisplayMedia']) {
            if (navigator.mediaDevices) navigator.mediaDevices[key] = () => Promise.reject(new Error('blocked'));
          }
        """)
        self.page = await self.context.new_page()
        self.page.set_default_timeout(6000)
        self.page.on("pageerror", lambda error: self.errors.append(str(error)))
        await self.page.route("**/*", self.route)
        await self.page.route_web_socket("**/api/show/ws*", self.open_socket)

    async def route(self, route):
        url = urlsplit(route.request.url)
        if url.hostname != "127.0.0.1":
            return await route.abort()
        if url.path == "/api/show/state":
            return await route.fulfill(json={"code": 0, "data": self.state})
        if url.path == "/api/host/status":
            return await route.fulfill(json={"code": 0, "data": {
                "running": False, "brain": {"state": "idle", "agenda": [], "current": 0}}})
        if url.path == "/api/stage/covers":
            return await route.fulfill(json={"code": 0, "data": {
                "slides": [], "builtins": [], "meetings": [], "decks": []}})
        if url.path.startswith("/api/"):
            return await route.fulfill(json={"code": 0, "data": {}})
        path = (WEB / url.path.lstrip("/")).resolve()
        if WEB in path.parents and path.is_file():
            return await route.fulfill(
                body=path.read_bytes(),
                content_type=mimetypes.guess_type(path.name)[0] or "application/octet-stream")
        return await route.fulfill(status=404, body="missing")

    async def open_socket(self, ws):
        role = "viewer" if "role=viewer" in ws.url else "stage"
        self.sockets.append({"role": role, "url": ws.url})
        ws.on_message(lambda text: self._on_message(ws, role, text))
        ws.send(json.dumps({"type": "hello", "data": {"state": self.state, "viewer": role == "viewer"}}))

    def _on_message(self, ws, role, text):
        try:
            msg = json.loads(text)
        except Exception:
            return
        self.sent.append({"role": role, "msg": msg})

    async def wait_live(self, predicate, timeout=4000):
        for _ in range(max(1, timeout // 100)):
            if predicate([row for row in self.sent if row["msg"].get("type") == "caption_live"]):
                return [row for row in self.sent if row["msg"].get("type") == "caption_live"]
            await self.page.wait_for_timeout(100)
        self.fail("caption_live not observed: %r" % (self.sent,))

    async def test_stage_shows_and_clears_are_forwarded_to_state(self):
        await self.page.goto("http://127.0.0.1:18002/index.html?show_control=1&rundown_id=qa-live-caption")
        await self.page.wait_for_function(
            "window.ShowAgent && ShowAgent.status().accepted && ShowAgent.status().role === 'stage'")
        self.assertEqual([s["role"] for s in self.sockets], ["stage"])
        await self.page.evaluate("showSubtitleCue('舞台正在显示的字幕','鲲语',false)")
        live = await self.wait_live(lambda rows: any(
            row["msg"].get("data", {}).get("active") is True
            and row["msg"]["data"].get("text") == "舞台正在显示的字幕" for row in rows))
        first = [r for r in live if r["msg"].get("data", {}).get("active") is True][-1]
        self.assertEqual(first["msg"]["data"].get("speaker"), "鲲语")
        self.assertFalse(first["msg"]["data"].get("from_user"))
        await self.page.evaluate("clearSubtitles()")
        live = await self.wait_live(lambda rows: any(
            row["msg"].get("data", {}).get("active") is False for row in rows))
        self.assertTrue(any(r["msg"].get("data", {}).get("active") is False for r in live))
        await self.page.evaluate("showSubtitleCue('嘉宾现场发言','会场',true)")
        live = await self.wait_live(lambda rows: any(
            row["msg"].get("data", {}).get("text") == "嘉宾现场发言" for row in rows))
        guest = [r for r in live if r["msg"].get("data", {}).get("text") == "嘉宾现场发言"][-1]
        self.assertTrue(guest["msg"]["data"].get("from_user"))
        self.assertEqual(self.errors, [])

    async def test_readonly_viewer_never_reports_caption_live(self):
        await self.page.goto("http://127.0.0.1:18002/index.html?role=viewer")
        await self.page.wait_for_function(
            "window.ShowAgent && ShowAgent.status().accepted && ShowAgent.status().viewer === true")
        self.assertEqual([s["role"] for s in self.sockets], ["viewer"])
        await self.page.evaluate("showSubtitleCue('观众页本地字幕','鲲语',false)")
        await self.page.evaluate("clearSubtitles()")
        await self.page.wait_for_timeout(500)
        self.assertEqual([row for row in self.sent if row["msg"].get("type") == "caption_live"], [])
        self.assertEqual(self.errors, [])


if __name__ == "__main__":
    unittest.main()
