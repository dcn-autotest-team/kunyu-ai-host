"""舞台页全幅画面回归（2026-12-25）。

用户反馈：从编导台「直播大屏」打开的舞台页
`index.html?show_control=1&rundown_id=...` 仍是带边框的监看卡片，浅色主题下
上下露出黑边/白底控制条，还浮着「会议纪要」按钮。要求：
- 画面（待机封面/视频）铺满整个视口，无卡片边框、无黑边/白条；
- 浅色主题下页面仍固定深色底，不露白；
- 不在舞台页/大屏覆盖层放会议纪要入口（纪要从编导台或首页菜单进入）；
- 独立舞台页 `show_control=0` 保留原监看布局与控件。
"""
import os
import unittest
from pathlib import Path

from aiohttp import web

try:
    from playwright.async_api import async_playwright, expect
except ImportError:  # pragma: no cover
    async_playwright = None
    expect = None

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"
STAGE_URL = "/index.html?show_control=1&rundown_id=mtg-fullbleed-demo"


def _show_state(live=False):
    return {
        "revision": 2,
        "mode": "live",
        "program": {"scene": "avatar_live", "data": {}, "since": 1, "prev": []},
        "meeting": {
            "running": bool(live), "state": "discussing" if live else "idle", "phase": None,
            "item_title": None, "remaining_sec": None,
            "instance_id": "meet_demo" if live else None, "event_id": None,
            "program_session_id": None, "started_at": None, "starts_at": None,
            "ended_at": None, "title": None, "share_url": None,
        },
        "stage": {"online": True, "connected": True, "stale": False,
                  "page": "index.html", "frame": {"available": False}},
        "lease": None,
        "graphic": {"preview": None, "program": None},
        "preview": {},
        "captions": {"visible": False, "mode": "all", "recent": []},
        "audio": {},
        "avatar": ({"desired": "connected", "sessionid": "sid_demo", "conn": "connected",
                    "speaking": False, "recording": False} if live else
                   {"desired": "disconnected", "sessionid": None, "conn": "idle",
                    "speaking": False, "recording": False}),
        "display": {},
    }


class StageFullbleedStatic(unittest.TestCase):
    def test_fullbleed_css_and_no_minutes_entry(self):
        html = (WEB / "index.html").read_text(encoding="utf-8")
        # 舞台页全幅规则
        self.assertIn("body.stage-page:not(.standalone-stage) .stage-card", html)
        self.assertIn("body.stage-page:not(.standalone-stage) .kt-video-frame", html)
        self.assertIn("body.stage-page:not(.standalone-stage) #video", html)
        self.assertIn("object-fit: cover", html)
        # 会议纪要入口从舞台页与大屏覆盖层移除
        self.assertNotIn('id="stageMinutesLink"', html)
        self.assertNotIn('id="bigscreenMinutes"', html)
        self.assertNotIn("stage-minutes-link", html)
        self.assertNotIn("bigscreen-minutes", html)
        # 仍未退回整条页头
        self.assertIn("body.stage-page .site-header", html)
        # 会议进行中的全幅大屏补品牌/时间信息条（只在 is-live 时显示，不压待机封面）
        self.assertIn('id="stageChrome"', html)
        self.assertIn("body.stage-page:not(.standalone-stage) .kt-video-frame.is-live .stage-chrome", html)
        self.assertIn('id="stageChromeDate"', html)
        self.assertIn('id="stageChromeClock"', html)
        self.assertIn("退出大屏 · Esc", html)
        self.assertIn("function exitStageFullscreen()", html)
        self.assertIn("body.stage-page:not(.standalone-stage) .video-caption", html)


@unittest.skipIf(async_playwright is None, "Playwright is required for stage layout checks")
class StageFullbleedBrowser(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.live = False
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
        self.context = await self.browser.new_context(viewport={"width": 1440, "height": 900},
                                                       reduced_motion="reduce")
        self.page = await self.context.new_page()
        self.page.set_default_timeout(9000)
        self.errors = []
        self.page.on("pageerror", lambda err: self.errors.append(str(err)))

    async def asyncTearDown(self):
        await self.context.close()
        await self.browser.close()
        await self.pw.stop()
        await self.runner.cleanup()

    async def _show_state(self, request):
        return web.json_response({"code": 0, "data": _show_state(self.live)})

    async def _host_status(self, request):
        return web.json_response({"code": 0, "data": {
            "running": bool(self.live), "brain": {"state": "idle", "agenda": [], "current": 0}}})

    async def _meeting_list(self, request):
        return web.json_response({"code": 0, "data": {"meetings": []}})

    async def _static(self, request):
        rel = request.match_info["path"]
        target = (WEB / rel).resolve()
        if not str(target).startswith(str(WEB.resolve())) or not target.is_file():
            return web.Response(status=404)
        return web.FileResponse(target)

    async def test_stage_page_fills_viewport_in_light_theme_without_minutes(self):
        for width, height in ((1440, 900), (390, 844)):
            with self.subTest(width=width):
                await self.page.set_viewport_size({"width": width, "height": height})
                await self.page.goto(self.base + STAGE_URL, wait_until="domcontentloaded")
                await self.page.evaluate("document.documentElement.dataset.theme = 'light'")
                # 待机态铺满整屏待机封面
                await expect(self.page.locator("#videoEmpty")).to_be_visible()
                info = await self.page.evaluate("""() => {
                    const r = s => {
                        const e = document.querySelector(s);
                        if (!e) return null;
                        const b = e.getBoundingClientRect(), c = getComputedStyle(e);
                        return {x: b.x, y: b.y, w: b.width, h: b.height,
                                display: c.display, bg: c.backgroundColor, radius: c.borderRadius};
                    };
                    return {
                        theme: document.documentElement.dataset.theme,
                        body: r('body'), card: r('.stage-card'), frame: r('#videoFrame'),
                        empty: r('#videoEmpty'), video: r('#video'),
                        controls: r('.stage-card > .stage-controls'),
                        actions: r('.kt-video-frame > .player-actions'),
                        header: r('.site-header'),
                        chrome: getComputedStyle(document.getElementById('stageChrome')).display,
                        minutes: !!document.getElementById('stageMinutesLink'),
                        bigMinutes: !!document.getElementById('bigscreenMinutes'),
                        scrollX: document.documentElement.scrollWidth - innerWidth,
                        scrollY: document.documentElement.scrollHeight - innerHeight,
                    };
                }""")
                self.assertEqual(info["theme"], "light")
                # 画面/卡片/待机封面都从 (0,0) 铺满整个视口
                for key in ("card", "frame", "empty"):
                    box = info[key]
                    self.assertIsNotNone(box, key)
                    self.assertEqual((box["x"], box["y"], box["w"], box["h"]),
                                     (0, 0, width, height), (key, box))
                self.assertEqual(info["card"]["radius"], "0px")
                self.assertEqual(info["card"]["bg"], "rgb(5, 5, 6)")
                self.assertEqual(info["body"]["bg"], "rgb(5, 5, 6)")
                self.assertEqual(info["frame"]["bg"], "rgb(5, 5, 6)")
                # 旧监看卡片控制条/播放器工具条/会议室入口都不出现
                self.assertEqual(info["controls"]["display"], "none")
                self.assertEqual(info["actions"]["display"], "none")
                self.assertEqual(info["header"]["display"], "none")
                self.assertEqual(info["chrome"], "none")  # 待机封面不再叠一层品牌标
                self.assertFalse(info["minutes"])
                self.assertFalse(info["bigMinutes"])
                self.assertEqual(info["scrollX"], 0)
                self.assertEqual(info["scrollY"], 0)
        self.assertEqual(self.errors, [])

    async def test_live_video_fullbleed_and_no_controls(self):
        self.live = True
        await self.page.goto(self.base + STAGE_URL, wait_until="domcontentloaded")
        await expect(self.page.locator("#videoEmpty")).to_be_hidden()
        info = await self.page.evaluate("""() => {
            const frame = document.getElementById('videoFrame').getBoundingClientRect();
            const cs = getComputedStyle(document.getElementById('video'));
            const card = getComputedStyle(document.querySelector('.stage-card'));
            return {
                frame: [frame.x, frame.y, frame.width, frame.height],
                fit: cs.objectFit,
                pointer: cs.pointerEvents,
                radius: card.borderRadius,
                controls: getComputedStyle(document.querySelector('.stage-card > .stage-controls')).display,
            };
        }""")
        self.assertEqual(info["frame"], [0, 0, 1440, 900])
        self.assertEqual(info["fit"], "cover")
        self.assertEqual(info["pointer"], "none")
        self.assertEqual(info["radius"], "0px")
        self.assertEqual(info["controls"], "none")
        self.assertEqual(self.errors, [])

    async def test_live_fullscreen_adds_brand_clock_and_exit_chrome(self):
        self.live = True
        for width, height in ((1440, 900), (390, 844)):
            with self.subTest(width=width):
                await self.page.set_viewport_size({"width": width, "height": height})
                await self.page.goto(self.base + STAGE_URL, wait_until="domcontentloaded")
                await expect(self.page.locator("#videoEmpty")).to_be_hidden()
                # 无真实媒体流时手动画上首帧态，确认全屏直播态的品牌/时间信息条。
                info = await self.page.evaluate("""() => {
                    const frame = document.getElementById('videoFrame');
                    frame.classList.remove('is-error', 'is-opening');
                    frame.classList.add('is-live');
                    const r = s => {
                        const e = document.querySelector(s);
                        if (!e) return null;
                        const b = e.getBoundingClientRect();
                        return {x: b.x, y: b.y, w: b.width, h: b.height,
                                bottom: b.bottom, right: b.right,
                                display: getComputedStyle(e).display};
                    };
                    return {
                        chrome: getComputedStyle(document.getElementById('stageChrome')).display,
                        brand: r('.stage-chrome-brand img'),
                        bar: r('.stage-chrome-bar'),
                        exit: r('.stage-chrome-exit'),
                        title: document.querySelector('.stage-chrome-bar .bigscreen-title').textContent.trim(),
                        eyebrow: document.querySelector('.stage-chrome-bar .bigscreen-eyebrow').textContent.trim(),
                        date: document.getElementById('stageChromeDate').textContent.trim(),
                        clock: document.getElementById('stageChromeClock').textContent.trim(),
                        exitText: document.querySelector('.stage-chrome-exit').textContent.trim(),
                        captionBottom: parseFloat(getComputedStyle(document.querySelector('.video-caption')).bottom),
                        scrollX: document.documentElement.scrollWidth - innerWidth,
                        scrollY: document.documentElement.scrollHeight - innerHeight,
                    };
                }""")
                self.assertEqual(info["chrome"], "block")
                self.assertEqual(info["title"], "小泰")
                self.assertIn("神州鲲泰 · 智算神州 鲲泰领航", info["eyebrow"])
                self.assertRegex(info["date"], r"^\d{2}/\d{2} 周.$")
                self.assertRegex(info["clock"], r"^\d{2}:\d{2}$")
                self.assertEqual(info["exitText"], "退出大屏 · Esc")
                # 左上品牌胶囊与底部信息条都在视口内，不产生滚动
                self.assertGreaterEqual(info["brand"]["x"], 0)
                self.assertGreaterEqual(info["brand"]["y"], 0)
                self.assertLessEqual(info["brand"]["right"], width)
                self.assertEqual(round(info["bar"]["w"]), width)
                self.assertEqual(round(info["bar"]["bottom"]), height)
                self.assertGreaterEqual(info["captionBottom"], 88)
                self.assertLess(info["captionBottom"], info["bar"]["h"])
                self.assertLessEqual(info["exit"]["right"], width)
                self.assertLessEqual(info["exit"]["bottom"], height)
                if width < 640:
                    self.assertGreaterEqual(info["exit"]["h"], 44)
                self.assertEqual(info["scrollX"], 0)
                self.assertEqual(info["scrollY"], 0)
        self.assertEqual(self.errors, [])

    async def test_standalone_stage_keeps_original_monitor_layout(self):
        await self.page.goto(self.base + "/index.html?show_control=0", wait_until="domcontentloaded")
        await expect(self.page.locator("#btnStart")).to_be_visible()
        info = await self.page.evaluate("""() => {
            const f = document.getElementById('videoFrame').getBoundingClientRect();
            const c = getComputedStyle(document.querySelector('.stage-card'));
            return {frame: [f.width, f.height], position: c.position,
                    bodyClass: document.body.className};
        }""")
        self.assertIn("standalone-stage", info["bodyClass"])
        self.assertNotIn("stage-operator-page", info["bodyClass"])
        self.assertNotEqual(info["position"], "fixed")
        self.assertLess(info["frame"][0], 1440)
        self.assertLess(info["frame"][1], 900)
        self.assertEqual(self.errors, [])


if __name__ == "__main__":
    unittest.main()
