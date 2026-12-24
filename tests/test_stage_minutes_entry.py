"""#928 舞台页（编导台「直播大屏」打开）的会议纪要入口。

从编导台打开的舞台页（index.html?show_control=1&rundown_id=...）是沉浸式
stage-page：页头/菜单仍隐藏，但主线第 ④→⑤ 步需要一个可见可点的「会议纪要」
入口（新标签打开纪要页）。这里用本机 aiohttp 假服务 + Chromium 覆盖：
- 1440×1000 / 390×844 下入口可见、44px 命中、位于视口内、不压舞台画面；
- 点击后新标签打开真实 minutes.html 并读到最新纪要；
- 页头仍隐藏（没有把沉浸式布局退回整条页头）；
- 首页、独立舞台、观众副屏、console 镜像不出现该入口；
- 大屏全屏覆盖层内的入口与投屏态隐藏。
"""
import os
import re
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
STAGE_URL = "/index.html?show_control=1&rundown_id=mtg-issue928-demo"
MINUTES_FILE = "20261224-1400-demo.md"
MINUTES_TITLE = "年度启动会"
MINUTES_BODY = "# 会议纪要 2026-12-24 14:00\n\n## 结论\n- 本场纪要入口回归。\n"


def _show_state():
    return {
        "revision": 2,
        "mode": "live",
        "program": {"scene": "avatar_live", "data": {}, "since": 1, "prev": []},
        "meeting": {
            "running": False, "state": "idle", "phase": None,
            "item_title": None, "remaining_sec": None,
            "instance_id": None, "event_id": None, "program_session_id": None,
            "started_at": None, "starts_at": None, "ended_at": None,
            "title": None, "share_url": None,
        },
        "stage": {"online": True, "connected": True, "stale": False,
                  "page": "index.html", "frame": {"available": False}},
        "lease": None,
        "graphic": {"preview": None, "program": None},
        "preview": {},
        "captions": {"visible": False, "mode": "all", "recent": []},
        "audio": {},
        "avatar": {"desired": "disconnected", "sessionid": None, "conn": "idle",
                   "speaking": False, "recording": False},
        "display": {},
    }


def _minutes_item():
    return {
        "meeting_id": "meet_demo",
        "title": MINUTES_TITLE,
        "status": "done",
        "file": MINUTES_FILE,
        "mtime": 1766556000,
        "time": "12-24 14:00",
        "date": "2026-12-24",
        "clock": "14:00",
        "size": len(MINUTES_BODY.encode("utf-8")),
        "duration_s": 300,
        "agenda": [],
        "latest": True,
    }


class StageMinutesEntryStatic(unittest.TestCase):
    def test_stage_and_bigscreen_markup_and_scope(self):
        html = (WEB / "index.html").read_text(encoding="utf-8")
        # 入口必须在 DOM 里，中文文案、新标签、相对路径（反代前缀可用）。
        self.assertIn('id="stageMinutesLink"', html)
        self.assertIn('id="bigscreenMinutes"', html)
        self.assertRegex(
            html, r'id="stageMinutesLink"[^>]*href="\./minutes\.html"[^>]*target="_blank"')
        self.assertRegex(
            html, r'id="bigscreenMinutes"[^>]*href="\./minutes\.html"[^>]*target="_blank"')
        self.assertIn("会议纪要", html)
        # 仍是 stage-page 隐藏页头，不把整条页头放回来。
        self.assertIn("body.stage-page .site-header", html)
        self.assertIn("display: none !important;", html)
        # 入口仅在独立舞台页显示；投屏态隐藏。
        self.assertIn("body.stage-operator-page .stage-minutes-link", html)
        self.assertIn("body.directed-projection .stage-minutes-link", html)
        self.assertIn("body.directed-projection #bigscreen :is(.ss-close,.ss-scroll-hint,.bigscreen-exit,.bigscreen-minutes)", html)
        self.assertIn("stage-operator-page", html)
        # console 镜像/观众副屏/独立舞台页不得拿到该 class。
        for token in ("standalone-stage", "stageRole", "viewerOnly", "director_screen", "director_monitor"):
            self.assertIn(token, html)


@unittest.skipIf(async_playwright is None, "Playwright is required for stage minutes entry checks")
class StageMinutesEntryBrowser(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.app = web.Application()
        self.app.router.add_get("/api/show/state", self._show_state)
        self.app.router.add_get("/api/host/status", self._host_status)
        self.app.router.add_get("/api/meeting/list", self._meeting_list)
        self.app.router.add_get("/api/host/minutes/list", self._minutes_list)
        self.app.router.add_get("/api/host/minutes", self._minutes_doc)
        self.app.router.add_get("/api/host/minutes/actions", self._minutes_actions)
        self.app.router.add_get("/api/host/speaker-labels", self._speaker_labels)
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
        self.context = await self.browser.new_context(viewport={"width": 1440, "height": 1000})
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
        return web.json_response({"code": 0, "data": _show_state()})

    async def _host_status(self, request):
        return web.json_response({"code": 0, "data": {
            "running": False, "brain": {"state": "idle", "agenda": [], "current": 0}}})

    async def _meeting_list(self, request):
        return web.json_response({"code": 0, "data": {"meetings": []}})

    async def _minutes_list(self, request):
        return web.json_response({"code": 0, "data": {
            "dir": "/tmp", "items": [_minutes_item()]}}, headers={"Cache-Control": "no-store"})

    async def _minutes_doc(self, request):
        return web.Response(
            text=MINUTES_BODY, content_type="text/markdown",
            headers={"X-Minutes-File": MINUTES_FILE, "X-Minutes-Meeting-Id": "meet_demo",
                     "Cache-Control": "no-store"})

    async def _minutes_actions(self, request):
        return web.json_response({"code": 0, "data": {"actions": []}})

    async def _speaker_labels(self, request):
        return web.json_response({"code": 0, "data": []})

    async def _static(self, request):
        rel = request.match_info["path"]
        target = (WEB / rel).resolve()
        if not str(target).startswith(str(WEB.resolve())) or not target.is_file():
            return web.Response(status=404)
        return web.FileResponse(target)

    async def _open_stage(self):
        await self.page.goto(self.base + STAGE_URL, wait_until="domcontentloaded")
        await expect(self.page.locator("#stageMinutesLink")).to_be_visible()

    async def _expect_minutes_popup(self, link):
        async with self.context.expect_page(timeout=8000) as info:
            await link.click()
        popup = await info.value
        await popup.wait_for_load_state("domcontentloaded")
        await expect(popup.locator("#paperBody")).to_contain_text("本场纪要入口回归")
        self.assertIn("minutes.html", popup.url)
        self.assertIn("会议纪要", await popup.title())
        await popup.close()

    async def test_console_stage_shows_entry_opens_minutes_and_keeps_header_hidden(self):
        for width, height in ((1440, 1000), (390, 844)):
            with self.subTest(width=width):
                await self.page.set_viewport_size({"width": width, "height": height})
                await self._open_stage()
                link = self.page.locator("#stageMinutesLink")
                await expect(link).to_be_visible()
                await expect(link).to_have_attribute("href", re.compile(r"minutes\.html$"))
                await expect(link).to_have_attribute("target", "_blank")
                # 仍是沉浸式舞台：页头菜单不回来。
                await expect(self.page.locator("#manageTrigger")).to_be_hidden()
                box = await link.bounding_box()
                self.assertGreaterEqual(box["height"], 44, box)
                self.assertGreaterEqual(box["width"], 44, box)
                self.assertGreaterEqual(box["x"], 0, box)
                self.assertGreaterEqual(box["y"], 0, box)
                self.assertLessEqual(box["x"] + box["width"], width + 0.5, box)
                self.assertLessEqual(box["y"] + box["height"], height + 0.5, box)
                # 右上角不压 16:9 舞台画面，也不产生横向溢出。
                frame = await self.page.locator("#videoFrame").bounding_box()
                self.assertLessEqual(box["y"] + box["height"], frame["y"] + 0.5, (box, frame))
                self.assertEqual(await self.page.evaluate(
                    "document.documentElement.scrollWidth - document.documentElement.clientWidth"), 0)
                self.assertTrue(await link.evaluate("""el => {
                    const r = el.getBoundingClientRect();
                    return el.contains(document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2));
                }"""))
                await self._expect_minutes_popup(link)
        self.assertEqual(self.errors, [])

    async def test_entry_hidden_in_home_standalone_viewer_and_monitor_mirror(self):
        for query in (
            "/index.html",                       # 普通首页：用页头菜单
            "/index.html?show_control=0",         # 独立舞台页（回滚入口）
            "/index.html?viewer=1",               # 只读观众副屏
            "/index.html?role=viewer",            # 只读观众
            "/index.html?role=display",           # 观众屏
            "/index.html?director_screen=1",      # 编导台内嵌本机画面
            "/index.html?role=viewer&director_monitor=1",  # console 直播镜像
        ):
            with self.subTest(query=query):
                await self.page.goto(self.base + query, wait_until="domcontentloaded")
                await expect(self.page.locator("#stageMinutesLink")).to_be_hidden()
                await expect(self.page.locator("#bigscreenMinutes")).to_be_hidden()
        # 普通首页页头菜单照常工作。
        await self.page.goto(self.base + "/index.html", wait_until="domcontentloaded")
        await expect(self.page.locator("#manageTrigger")).to_be_visible()
        await self.page.locator("#manageTrigger").click()
        await expect(self.page.locator("#manageDropdown a[data-kon=minutes]")).to_be_visible()
        self.assertEqual(self.errors, [])

    async def test_bigscreen_overlay_entry_and_directed_projection_hidden(self):
        await self.page.set_viewport_size({"width": 1440, "height": 1000})
        await self._open_stage()
        await self.page.evaluate("void enterBigScreen()")
        await expect(self.page.locator("#bigscreenMinutes")).to_be_visible()
        link = self.page.locator("#bigscreenMinutes")
        box = await link.bounding_box()
        exit_box = await self.page.locator(".bigscreen-meta .bigscreen-exit").bounding_box()
        self.assertGreaterEqual(box["height"], 44, box)
        self.assertLessEqual(box["x"] + box["width"], 1440.5, box)
        self.assertLessEqual(box["y"] + box["height"], 1000.5, box)
        overlap = (box["x"] < exit_box["x"] + exit_box["width"]
                   and exit_box["x"] < box["x"] + box["width"]
                   and box["y"] < exit_box["y"] + exit_box["height"]
                   and exit_box["y"] < box["y"] + box["height"])
        self.assertFalse(overlap, (box, exit_box))
        await self._expect_minutes_popup(link)
        # 投屏态（directed-projection）不把操作入口投到观众画面。
        await self.page.evaluate("document.body.classList.add('directed-projection')")
        await expect(self.page.locator("#stageMinutesLink")).to_be_hidden()
        await expect(self.page.locator("#bigscreenMinutes")).to_be_hidden()
        self.assertEqual(self.errors, [])


if __name__ == "__main__":
    unittest.main()
