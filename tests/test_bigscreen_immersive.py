"""大屏展示端沉浸式布局回归（2026-12-24）。

覆盖用户验收的五点：
1. 大屏固定深色微光底、视频 100% 铺满视口（不再白底包黑框/上下黑边）；
2. 字幕条收窄为飞书式贴底半透明卡片（随内容收窄、小字号、无胶囊），底栏主标题显示「小泰」；
3. 退出按钮默认隐形、鼠标移动淡入；底栏只留主标题 + 一行副标题；徽标轻量化；
4. 茶歇等过渡环节联动编导台同一份 /api/host/status 计时显示倒计时；
5. 日期/时间空格与等宽数字。

隔离实例：本地 aiohttp 静态 web + 可变 mock API，不连 8010。
"""
import asyncio
import os
import re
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


def _show_state():
    return {
        "revision": 3, "mode": "live",
        "program": {"scene": "avatar_live", "data": {}, "since": 1, "prev": []},
        "meeting": {
            "running": True, "state": "discussing", "phase": None,
            "item_title": "茶歇", "remaining_sec": 580,
            "instance_id": "meet_demo_0001", "event_id": "evt_demo",
            "program_session_id": None, "started_at": 1, "starts_at": None,
            "ended_at": None, "title": "年度启动会", "share_url": None,
        },
        "stage": {"online": True, "connected": True, "stale": False, "page": "index.html",
                  "frame": {"available": False, "ts": None, "age_sec": None,
                            "width": 0, "height": 0}},
        "avatar": {"desired": "connected", "sessionid": "sid_demo", "conn": "connected",
                   "speaking": True, "recording": False, "stalled": False,
                   "video": {"width": 1280, "height": 720, "frames": 30, "presented": True,
                             "dropped": 0, "last_frame_age_ms": 0}},
        "lease": None,
        "graphic": {"preview": None, "program": None},
        "preview": {},
        "captions": {"visible": True, "mode": "all", "recent": []},
        "audio": {}, "display": {"presenter": "a924-glide-b"},
    }


def _host_status(current=4, remaining=582, kind="break", title="茶歇"):
    agenda = [
        {"id": "01", "title": "正式开场", "minutes": 5, "type": "fixed"},
        {"id": "02", "title": "领导致辞", "minutes": 20, "type": "human"},
        {"id": "03", "title": "年度战略发布", "minutes": 30, "type": "human"},
        {"id": "04", "title": "业务重点分享", "minutes": 25, "type": "human"},
        {"id": "05", "title": title, "minutes": 10, "type": kind},
        {"id": "06", "title": "重点项目与行动部署", "minutes": 25, "type": "human"},
    ]
    return {"code": 0, "data": {"running": True, "brain": {
        "state": "discussing", "current": current,
        "item_remaining_sec": remaining, "standby": False, "agenda": agenda,
    }}}


@unittest.skipIf(async_playwright is None, "Playwright is required for bigscreen checks")
class BigscreenImmersiveTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from aiohttp import web

        SHOTS.mkdir(parents=True, exist_ok=True)
        self.state = _show_state()
        self.host = _host_status()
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
        self.context = await self.browser.new_context(viewport={"width": 1440, "height": 900})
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
        from aiohttp import web
        return web.json_response({"code": 0, "data": self.state})

    async def _host_status(self, request):
        from aiohttp import web
        return web.json_response(self.host)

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

    async def _open_bigscreen(self):
        page = self.page
        await page.goto(self.base + "/index.html?show_control=1&rundown_id=mtg-demo",
                        wait_until="domcontentloaded")
        await expect(page.locator(".bigscreen-live")).to_have_text("直播中")
        await page.evaluate("document.documentElement.dataset.theme = 'light'")
        await page.evaluate("void enterBigScreen()")
        await page.wait_for_function("!document.getElementById('bigscreen').hidden")
        await page.wait_for_timeout(1200)

    async def test_immersive_dark_fullbleed_caption_badge_and_countdown(self):
        page = self.page
        await self._open_bigscreen()
        await page.evaluate("""() => {
            displaySubtitle({status: 'start', text: '现在进入十分钟茶歇，稍后我们继续。',
                             speaker: '小泰', _remote_speech_id: 41});
            displaySubtitle({status: 'end', text: '现在进入十分钟茶歇，稍后我们继续。',
                             speaker: '小泰', _remote_speech_id: 41});
        }""")
        await expect(page.locator("#bigscreenCaption")).to_have_class(re.compile(r"\bshow\b"))
        await expect(page.locator("#bigscreenBreak")).to_be_visible()
        await expect(page.locator("#bigscreenBreakLabel")).to_have_text("茶歇倒计时")
        await expect(page.locator("#bigscreenBreakClock")).to_have_text(re.compile(r"^\d{2}:\d{2}$"))
        await page.screenshot(path=str(SHOTS / "bigscreen-immersive-20261224.png"))

        info = await page.evaluate("""() => {
            const q = id => document.getElementById(id);
            const cap = q('bigscreenCaption'), video = q('bigscreenVideo');
            const big = q('bigscreen'), empty = q('bigscreenEmpty');
            const badge = document.querySelector('.bigscreen-live');
            const dot = badge.querySelector('.bigscreen-dot');
            const cs = getComputedStyle(cap), vs = getComputedStyle(video);
            const cr = cap.getBoundingClientRect(), vr = video.getBoundingClientRect();
            const breakEl = q('bigscreenBreak');
            const br = breakEl.getBoundingClientRect(), bcs = getComputedStyle(breakEl);
            const speaker = cap.querySelector('.bc-speaker');
            return {
                theme: document.documentElement.dataset.theme,
                bigBg: getComputedStyle(big).backgroundColor,
                emptyBg: getComputedStyle(empty).backgroundColor,
                videoFit: vs.objectFit,
                videoFull: vr.width === innerWidth && vr.height === innerHeight,
                capDisplay: cs.display,
                capWidth: cr.width,
                capFont: parseFloat(cs.fontSize),
                capBorderLeft: parseFloat(cs.borderLeftWidth),
                capBackdrop: cs.backdropFilter || cs.webkitBackdropFilter,
                speakerText: speaker ? speaker.textContent : '',
                speakerRadius: speaker ? getComputedStyle(speaker).borderRadius : '',
                speakerBg: speaker ? getComputedStyle(speaker).backgroundColor : '',
                title: big.querySelector('.bigscreen-title')?.textContent || '',
                badgeState: badge.dataset.state,
                badgeBg: getComputedStyle(badge).backgroundColor,
                dotAnim: getComputedStyle(dot).animationName,
                dotBg: getComputedStyle(dot).backgroundColor,
                date: q('bigscreenDate').textContent,
                hasEnglishEyebrow: big.textContent.includes('KUNYU · AI HOST'),
                breakText: breakEl.innerText,
                breakTop: br.top,
                breakBottom: br.bottom,
                breakCenterX: (br.left + br.right) / 2,
                breakRow: bcs.flexDirection,
                viewH: innerHeight,
                viewW: innerWidth,
            };
        }""")
        self.assertEqual(info["theme"], "light")
        # 1. 浅色页面主题下大屏仍是深色微光底 + 视频满视口。
        self.assertEqual(info["bigBg"], "rgb(8, 8, 10)")
        self.assertEqual(info["emptyBg"], "rgb(5, 5, 6)")
        self.assertEqual(info["videoFit"], "cover")
        self.assertTrue(info["videoFull"])
        # 2. 字幕条随内容收窄、字号收敛到飞书式会议字幕，说话人改轻前缀（无胶囊）。
        self.assertEqual(info["capDisplay"], "grid")
        self.assertGreater(info["capWidth"], 200)
        self.assertLess(info["capWidth"], 1440 * 0.5)
        self.assertLessEqual(info["capFont"], 24)
        self.assertGreaterEqual(info["capFont"], 12)
        self.assertEqual(info["capBorderLeft"], 1)
        self.assertIn("blur(12px)", info["capBackdrop"])
        self.assertEqual(info["speakerText"], "小泰")
        self.assertEqual(info["speakerRadius"], "0px")
        self.assertEqual(info["speakerBg"], "rgba(0, 0, 0, 0)")
        self.assertEqual(info["title"], "小泰")
        # 3/4/5. 徽标轻量呼吸点、底栏精简、日期空格、茶歇倒计时。
        self.assertEqual(info["badgeState"], "live")
        self.assertEqual(info["dotAnim"], "bigscreen-live-pulse")
        self.assertEqual(info["dotBg"], "rgb(215, 0, 27)")
        self.assertNotEqual(info["badgeBg"], "rgba(0, 0, 0, 0)")
        self.assertRegex(info["date"], r"^\d{2}/\d{2} 周[一二三四五六日]$")
        self.assertTrue(info["hasEnglishEyebrow"] is False)
        self.assertIn("茶歇倒计时", info["breakText"])
        # 6. 倒计时贴顶部居中横排，不再压在主持人胸口/字幕区。
        self.assertEqual(info["breakRow"], "row")
        self.assertLess(info["breakTop"], info["viewH"] * 0.2)
        self.assertLess(info["breakBottom"], info["viewH"] * 0.3)
        self.assertAlmostEqual(info["breakCenterX"], info["viewW"] / 2, delta=2)
        light = await page.evaluate("""() => {
            localStorage.setItem('kunyu_caption_theme_v1', 'light');
            applyCaptionSettings();
            const cap = document.getElementById('bigscreenCaption');
            return {
                bg: getComputedStyle(cap).backgroundColor,
                color: getComputedStyle(cap).color,
                speaker: getComputedStyle(cap.querySelector('.bc-speaker')).color,
            };
        }""")
        self.assertEqual(light["bg"], "rgba(255, 255, 255, 0.94)")
        self.assertEqual(light["color"], "rgb(31, 35, 41)")
        self.assertEqual(light["speaker"], "rgb(100, 106, 115)")

    async def test_exit_fades_when_idle_and_returns_on_pointer_move(self):
        page = self.page
        await self._open_bigscreen()
        exit_btn = page.locator(".bigscreen-meta .bigscreen-exit")
        # enterBigScreen 短暂显示一次，随后自动淡出。
        await page.wait_for_function(
            "!document.getElementById('bigscreen').classList.contains('ui-active')",
            timeout=5000)
        await expect(exit_btn).to_have_css("opacity", "0")
        await page.mouse.move(640, 420)
        await expect(page.locator("#bigscreen")).to_have_class(re.compile(r"\bui-active\b"))
        await expect(exit_btn).to_have_css("opacity", "1")
        self.assertEqual(self.errors, [])

    async def test_countdown_hides_when_current_item_is_not_break(self):
        page = self.page
        await self._open_bigscreen()
        await expect(page.locator("#bigscreenBreak")).to_be_visible()
        self.host = _host_status(current=0, remaining=300, kind="fixed", title="正式开场")
        await expect(page.locator("#bigscreenBreak")).to_be_hidden(timeout=6000)
        self.assertEqual(self.errors, [])


if __name__ == "__main__":
    unittest.main()
