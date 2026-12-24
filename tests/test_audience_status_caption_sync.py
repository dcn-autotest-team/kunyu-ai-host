"""观众大屏「状态胶囊 + 字幕」一致性回归。

事实源 `/api/show/state` 的 meeting.{running,state,phase} + avatar.speaking；
播报字幕来自 DataChannel。两条真实路径：
  (b) 会议 running/播报中，右上是「直播中」，不能停在静态「待机」；
  (a) 会议 closed/idle 或切待机，旧字幕与旧发言人立即清掉，不等 3.5s 停留。
隔离实例：aiohttp 静态 web + 可变 `/api/show/state`，不连 8010。
"""
import os
import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

WEB = REPO_ROOT / "web"
SHOTS = REPO_ROOT / "test-artifacts" / "product" / "shots"

try:
    from playwright.async_api import async_playwright, expect
except Exception:  # pragma: no cover
    async_playwright = None
    expect = None

BADGE = ".bigscreen-live"
SPEECH = "小泰 值得我们深入学习与探讨。下面，有请主讲人为我们带来精彩分享。"


def _state(*, phase=None, name=None, running=False, started_at=None, ended_at=None,
           title=None, speaking=False, presented=True, conn="connected",
           stage_online=True):
    meeting = {
        "running": running, "state": name, "phase": phase,
        "item_title": None, "remaining_sec": None,
        "instance_id": "meet_sync_0001" if (running or name) else None,
        "event_id": "evt_sync", "program_session_id": None,
        "started_at": started_at, "starts_at": None, "ended_at": ended_at,
        "title": title, "share_url": None,
    }
    return {
        "revision": 1, "mode": "live",
        "program": {"scene": "avatar_live", "data": {}, "since": 1, "prev": []},
        "meeting": meeting,
        "stage": {"online": stage_online, "connected": stage_online, "stale": False,
                  "page": "index.html" if stage_online else None,
                  "frame": {"available": False, "ts": None, "age_sec": None,
                            "width": 0, "height": 0}},
        "avatar": {"desired": "connected", "sessionid": "sid_sync", "conn": conn,
                   "speaking": speaking, "recording": False, "stalled": False,
                   "video": {"width": 1280, "height": 720,
                             "frames": 30 if presented else 0,
                             "presented": presented, "dropped": 0,
                             "last_frame_age_ms": 0}},
        "lease": None,
        "graphic": {"preview": None, "program": None},
        "preview": {},
        "captions": {"visible": False, "mode": "all", "recent": []},
        "audio": {}, "display": {},
    }


@unittest.skipIf(async_playwright is None, "Playwright is required for status/caption checks")
class AudienceStatusCaptionSyncTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from aiohttp import web

        SHOTS.mkdir(parents=True, exist_ok=True)
        self.state = _state()
        self.requests = 0
        self.app = web.Application()
        self.app.router.add_get("/api/show/state", self._show_state)
        self.app.router.add_get("/api/host/status", self._host_status)
        self.app.router.add_get("/api/meeting/list", self._meeting_list)
        self.app.router.add_get("/{path:.*}", self._static)
        self.runner = web.AppRunner(self.app)
        await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", 0)
        await site.start()
        self.base = "http://127.0.0.1:%d" % site._server.sockets[0].getsockname()[1]

        self.pw = await async_playwright().start()
        options = {}
        if os.getenv("KUNYU_TEST_CHROMIUM"):
            options["executable_path"] = os.environ["KUNYU_TEST_CHROMIUM"]
        self.browser = await self.pw.chromium.launch(headless=True, **options)
        self.context = await self.browser.new_context(
            viewport={"width": 1440, "height": 900})
        self.page = await self.context.new_page()
        self.page.set_default_timeout(9000)
        await self.page.route("**/api/show/state*", self._route_state)
        self.errors = []
        self.page.on("pageerror", lambda err: self.errors.append(str(err)))

    async def asyncTearDown(self):
        await self.context.close()
        await self.browser.close()
        await self.pw.stop()
        await self.runner.cleanup()

    async def _show_state(self, request):
        from aiohttp import web
        self.requests += 1
        return web.json_response({"code": 0, "data": self.state})

    async def _route_state(self, route):
        self.requests += 1
        await route.fulfill(json={"code": 0, "data": self.state})

    async def _host_status(self, request):
        from aiohttp import web
        return web.json_response({"code": 0, "data": {"running": False}})

    async def _meeting_list(self, request):
        from aiohttp import web
        return web.json_response({"code": 0, "data": {"meetings": []}})

    async def _static(self, request):
        from aiohttp import web
        rel = request.match_info["path"]
        target = (WEB / rel).resolve()
        if not str(target).startswith(str(WEB.resolve())) or not target.is_file():
            return web.Response(status=404)
        return web.FileResponse(target)

    async def open(self, width=1440, height=900):
        await self.page.set_viewport_size({"width": width, "height": height})
        await self.page.goto(self.base + "/index.html?show_control=1")
        await self.page.wait_for_load_state("domcontentloaded")
        await self.page.evaluate(
            "() => { const s = document.getElementById('bigscreen'); if (s) s.hidden = false; }")

    async def show_speech(self):
        # 真播报路径：start → end 定稿，随后进入 3.5s 停留期。
        await self.page.evaluate("""(text) => {
            displaySubtitle({status: 'start', text, speaker: '小泰', _remote_speech_id: 41});
            displaySubtitle({status: 'end', text, speaker: '小泰', _remote_speech_id: 41});
        }""", SPEECH)
        await expect(self.page.locator("#bigscreenCaption")).to_contain_text("值得我们深入学习与探讨")
        await expect(self.page.locator("#bigscreenCaption")).to_contain_text("小泰")

    async def wait_caption_cleared(self):
        cap = self.page.locator("#bigscreenCaption")
        await expect(cap).not_to_have_class("bigscreen-caption show", timeout=2500)
        self.assertEqual((await self.page.locator("#videoCaption").inner_text()).strip(), "")
        self.assertEqual(await self.page.locator("#vcLine").inner_text(), "")
        self.assertEqual(await cap.inner_text(), "")

    async def test_live_speaking_shows_live_and_closed_clears_caption_immediately(self):
        self.state = _state(name="discussing", running=True, started_at=1,
                            speaking=True, presented=True)
        await self.open()
        await expect(self.page.locator(BADGE)).to_have_text("直播中")
        await self.show_speech()
        await self.page.screenshot(path=str(SHOTS / "status-caption-live-1440.png"))

        # 会议结束：徽标转「会议已结束」，旧字幕/发言人立即清掉（不等 3.5s 停留）。
        self.state = _state(name="closed", running=False, started_at=1, ended_at=2,
                            speaking=False, presented=False, conn="disconnected")
        await expect(self.page.locator(BADGE)).to_have_text("会议已结束")
        await self.wait_caption_cleared()
        self.assertFalse(await self.page.evaluate(
            "() => document.body.classList.contains('show-caption-user')"))
        await self.page.screenshot(path=str(SHOTS / "status-caption-closed-1440.png"))
        self.assertEqual(self.errors, [])

    async def test_idle_and_standby_never_stay_live_and_clear_caption(self):
        self.state = _state(name="discussing", running=True, started_at=1, speaking=True)
        await self.open(width=390, height=844)
        await expect(self.page.locator(BADGE)).to_have_text("直播中")
        await self.show_speech()

        # idle（meeting 回落为未运行但 speaking 仍为真）：不能显示待机。
        self.state = _state(name=None, running=False, speaking=True, presented=True)
        await expect(self.page.locator(BADGE)).to_have_text("直播中")
        await expect(self.page.locator("#bigscreenCaption")).to_contain_text("小泰")

        # 真正待机：徽标回「待机」，旧字幕/发言人立即清掉。
        self.state = _state(name=None, running=False, speaking=False, presented=False)
        await expect(self.page.locator(BADGE)).to_have_text("待机")
        await self.wait_caption_cleared()
        await self.page.screenshot(path=str(SHOTS / "status-caption-standby-390.png"))
        self.assertEqual(self.errors, [])

    async def test_restore_audience_standby_clears_caption_and_speaker(self):
        self.state = _state(name="discussing", running=True, started_at=1, speaking=True)
        await self.open(width=390, height=844)
        await self.show_speech()
        await self.page.evaluate("() => restoreAudienceStandby()")
        await self.wait_caption_cleared()
        self.assertFalse(await self.page.evaluate("() => document.body.classList.contains('show-caption-user')"))
        self.assertEqual(self.errors, [])


if __name__ == "__main__":
    unittest.main()
