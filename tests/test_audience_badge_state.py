"""R6：大屏右上角 `.bigscreen-live` 四态徽标（待机 / 连接中 / 直播中 / 断连）。

同一枚 `.bigscreen-live` + 原 `.bigscreen-dot` 只换文案与 aria-label，不新增
颜色/组件/DOM 布局。事实源是 `/api/show/state`：
  meeting.{running,state,phase,started_at} + stage.online + avatar.{conn,stalled,video}。

隔离实例：aiohttp 静态 web + 可变 `/api/show/state`，固定端口 18224（被占用时
退回临时端口）；不连 8010、不启停 host、不读写生产 state。四项判据都有断言：
文案、data-state、aria-label，以及 class 仍为单个 `bigscreen-live`、子元素仍是
唯一 `.bigscreen-dot`（CSS 圆点颜色不变）。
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
except Exception:  # pragma: no cover - 未装 Playwright 时只跳过浏览器类
    async_playwright = None
    expect = None

BADGE = ".bigscreen-live"
DOT = ".bigscreen-dot"
LABELS = {"standby": "待机", "connecting": "连接中", "live": "直播中",
          "offline": "断连", "closed": "会议已结束"}


def _frame(age_sec=None):
    if age_sec is None:
        return {"available": False, "ts": None, "age_sec": None, "width": 0, "height": 0}
    return {"available": True, "ts": 1, "age_sec": age_sec, "width": 1280, "height": 720}


def _state(*, phase=None, name=None, running=False, started_at=None,
           title=None, share_url=None, stage_online=False, frame=None,
           conn="idle", desired="disconnected", presented=False, stalled=False,
           scene="avatar_live"):
    """模拟 ShowState.snapshot() 的观众相关子集（字段名与 server 一致）。"""
    meeting = {
        "running": running, "state": name, "phase": phase,
        "item_title": None, "remaining_sec": None,
        "instance_id": "meet_r6_0001" if (running or name) else None,
        "event_id": "evt_r6", "program_session_id": None,
        "started_at": started_at, "starts_at": None, "ended_at": None,
        "title": title, "share_url": share_url,
    }
    return {
        "revision": 1, "mode": "live",
        "program": {"scene": scene, "data": {}, "since": 1, "prev": []},
        "meeting": meeting,
        "stage": {"online": stage_online, "connected": stage_online, "stale": False,
                  "page": "index.html" if stage_online else None,
                  "frame": frame if frame is not None else _frame()},
        "avatar": {"desired": desired, "sessionid": None, "conn": conn,
                   "speaking": False, "recording": False, "stalled": stalled,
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


@unittest.skipIf(async_playwright is None, "Playwright is required for badge checks")
class AudienceBadgeStateBrowserTest(unittest.IsolatedAsyncioTestCase):
    """隔离实例：静态 web + 可变 show state，不连 8010。"""

    async def asyncSetUp(self):
        from aiohttp import web

        SHOTS.mkdir(parents=True, exist_ok=True)
        self.state = _state()
        self.app = web.Application()
        self.app.router.add_get("/api/show/state", self._show_state)
        self.app.router.add_get("/api/host/status", self._host_status)
        self.app.router.add_get("/api/meeting/list", self._meeting_list)
        self.app.router.add_get("/{path:.*}", self._static)
        self.runner = web.AppRunner(self.app)
        await self.runner.setup()
        self.port_label = "18224"
        try:
            site = web.TCPSite(self.runner, "127.0.0.1", 18224)
            await site.start()
        except OSError:
            self.port_label = "ephemeral"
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
        # 任务要求用 page.route mock 四组 `/api/show/state` payload；静态资源仍由本地 aiohttp 供。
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
        return web.json_response({"code": 0, "data": self.state})

    async def _route_state(self, route):
        # page.route 优先命中：每次请求都读当前 self.state，轮询即可看到四态切换。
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

    async def open(self):
        # 固定 legacy 桥，避免隔离环境的 ShowAgent WS 噪声；徽标自己轮询 show state。
        await self.page.goto(self.base + "/index.html?show_control=0")
        await self.page.wait_for_load_state("domcontentloaded")

    async def wait_badge(self, key):
        label = LABELS[key]
        badge = self.page.locator(BADGE)
        await expect(badge).to_have_attribute("data-state", key)
        await expect(badge).to_have_text(label)
        await expect(badge).to_have_attribute("aria-label", "大屏状态：" + label)
        self.assertEqual(await badge.get_attribute("class"), "bigscreen-live",
                         "徽标 class 不得改（不加新样式类）")
        self.assertEqual(await badge.locator("xpath=./*").count(), 1,
                         "徽标只保留一个子元素（原 .bigscreen-dot）")
        self.assertEqual(await badge.locator(DOT).count(), 1, "圆点元素不得丢")
        self.assertNotEqual(label, "AI 主持中")

    async def shot(self, name):
        """大屏层默认 hidden；为目视截图临时展开，只读不改 CSS。"""
        await self.page.evaluate(
            "() => { const s = document.getElementById('bigscreen'); if (s) s.hidden = false; }")
        await self.page.wait_for_timeout(200)
        await self.page.screenshot(path=str(SHOTS / name))

    async def test_standby_badge_keeps_dot_and_visual_shape(self):
        self.state = _state()
        await self.open()
        await self.wait_badge("standby")
        dot = self.page.locator(DOT)
        self.assertEqual(await dot.evaluate(
            "el => getComputedStyle(el).backgroundColor"), "rgb(215, 0, 27)",
            "圆点仍是品牌红 #D7001B（未改视觉）")
        self.assertEqual(await self.page.locator(BADGE).evaluate(
            "el => getComputedStyle(el).fontSize"), "12px",
            "徽标字号延续原 12px")
        await self.shot("R6-badge-standby.png")
        self.assertEqual(self.errors, [])

    async def test_starting_then_running_not_presented_is_connecting(self):
        self.state = _state(phase="starting", name="starting", running=False,
                            title="2026 年度启动会")
        await self.open()
        await expect(self.page.locator("#meetingPhaseOverlay")).to_be_visible()
        await self.wait_badge("connecting")

        # 已 running、舞台在线但画面未 presented：仍是连接中，不提前说直播中。
        self.state = _state(name="discussing", running=True, started_at=1,
                            stage_online=True, conn="connecting", desired="connected",
                            presented=False)
        await expect(self.page.locator("#meetingPhaseOverlay")).to_be_hidden()
        await self.wait_badge("connecting")

        # 舞台在线 + avatar 已 presented：直播中。
        self.state = _state(name="discussing", running=True, started_at=1,
                            stage_online=True, conn="connected", desired="connected",
                            presented=True)
        await self.wait_badge("live")
        await self.shot("R6-badge-live.png")
        self.assertEqual(self.errors, [])

    async def test_offline_beats_connecting_only_on_real_disconnect(self):
        self.state = _state(name="discussing", running=True, started_at=1,
                            stage_online=True, conn="connecting", desired="connected",
                            presented=False)
        await self.open()
        await self.wait_badge("connecting")
        await self.shot("R6-badge-connecting.png")

        # 舞台 WS 不在线：断连（不是连接中）。
        self.state = _state(name="discussing", running=True, started_at=1,
                            stage_online=False, conn="connected", desired="connected",
                            presented=True, frame=_frame(age_sec=90))
        await self.wait_badge("offline")

        # 舞台在线但 avatar 明确 error：断连。
        self.state = _state(name="discussing", running=True, started_at=1,
                            stage_online=True, conn="error", desired="connected",
                            presented=False)
        await self.wait_badge("offline")
        await self.shot("R6-badge-offline.png")

        # 恢复连接：回到连接中，四态不混用。
        self.state = _state(name="discussing", running=True, started_at=1,
                            stage_online=True, conn="connecting", desired="connected",
                            presented=False)
        await self.wait_badge("connecting")
        self.assertEqual(self.errors, [])

    async def test_closed_keeps_ended_badge_and_idle_never_restores_stale_copy(self):
        self.state = _state(name="closed", running=False, started_at=1, title="周会")
        await self.open()
        await self.wait_badge("closed")
        await expect(self.page.locator("#meetingPhaseOverlay")).to_be_visible()

        # reset_after_meeting 后的 idle：结束卡冻结，徽标仍是「会议已结束」。
        self.state = _state(name=None, running=False, started_at=1)
        await self.wait_badge("closed")

        # 刷新后无冻结卡：回待机，不闪回旧静态「AI 主持中」。
        self.state = _state(name=None, running=False, started_at=1)
        await self.page.goto(self.base + "/index.html?show_control=0")
        await self.page.wait_for_load_state("domcontentloaded")
        await self.wait_badge("standby")
        body = await self.page.locator(BADGE).text_content()
        self.assertNotIn("AI 主持中", body)
        self.assertEqual(self.errors, [])


if __name__ == "__main__":
    unittest.main()
