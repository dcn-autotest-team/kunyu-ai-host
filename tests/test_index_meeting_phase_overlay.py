"""观众屏 index.html 会议阶段覆盖层（开始态 / 结束卡）回归。

隔离 aiohttp 静态服务 + 可变的 /api/show/state 夹具；不连 8010、不起停 host。
覆盖：starting 倒计时、live 撤层、closed 结束卡与纪要链接、下一场清场、
holding/emergency_line 安全画面优先、reset_after_meeting 后结束卡仍保留。
"""
import asyncio
import json
import os
import sys
import unittest
from pathlib import Path

from aiohttp import web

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


def _state(**meeting):
    base = {
        "running": False, "state": None, "phase": None,
        "item_title": None, "remaining_sec": None,
        "instance_id": None, "event_id": None, "program_session_id": None,
        "started_at": None, "starts_at": None, "ended_at": None,
        "title": None, "share_url": None,
    }
    base.update(meeting)
    return {
        "revision": 1,
        "mode": "live",
        "program": {"scene": "avatar_live", "data": {}, "since": 1, "prev": []},
        "meeting": base,
        "stage": {"online": True, "connected": True, "stale": False},
        "lease": None,
        "graphic": {"program": None},
        "preview": {},
        "captions": {"visible": False, "mode": "all", "recent": []},
        "audio": {}, "avatar": {}, "display": {},
    }


@unittest.skipIf(async_playwright is None, "Playwright is required for index phase checks")
class IndexMeetingPhaseOverlayTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        SHOTS.mkdir(parents=True, exist_ok=True)
        self.state = _state()
        self.app = web.Application()
        self.app.router.add_get("/api/show/state", self._show_state)
        self.app.router.add_get("/api/meeting/list", self._meeting_list)
        self.app.router.add_get("/api/host/status", self._host_status)
        self.app.router.add_get("/{path:.*}", self._static)
        self.runner = web.AppRunner(self.app)
        await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", 0)
        await site.start()
        self.base = f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}"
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
        return web.json_response({"code": 0, "data": self.state})

    async def _meeting_list(self, request):
        return web.json_response({"code": 0, "data": {"meetings": []}})

    async def _host_status(self, request):
        return web.json_response({"code": 0, "data": {"running": False}})

    async def _static(self, request):
        rel = request.match_info["path"]
        target = (WEB / rel).resolve()
        if not str(target).startswith(str(WEB.resolve())) or not target.is_file():
            return web.Response(status=404)
        return web.FileResponse(target)

    async def open(self):
        # 受控/观众舞台（非独立模式）才启用阶段层；Show Control 自己轮询 show state。
        await self.page.goto(self.base + "/index.html?show_control=1")
        await self.page.wait_for_load_state("domcontentloaded")

    async def _wait_overlay(self, visible=True):
        if visible:
            await expect(self.page.locator("#meetingPhaseOverlay")).to_be_visible()
        else:
            await expect(self.page.locator("#meetingPhaseOverlay")).to_be_hidden()

    async def test_starting_then_live_then_closed(self):
        import time
        now = int(time.time() * 1000)
        self.state = _state(state="starting", phase="starting", title="2026 年度启动会",
                            instance_id="meet_phase_0001", starts_at=now + 75_000)
        await self.open()
        await self._wait_overlay(True)
        await expect(self.page.locator("#meetingPhaseKicker")).to_have_text("会议即将开始")
        await expect(self.page.locator("#meetingPhaseTitle")).to_have_text("2026 年度启动会")
        await expect(self.page.locator("#meetingPhaseCount")).to_contain_text("距开始")
        # 会前提示属于覆盖层，右上角徽标显示实际媒体状态。
        await expect(self.page.locator(".bigscreen-live")).to_have_text("连接中")
        await self.page.screenshot(path=str(SHOTS / "A3-starting.png"))

        # live：撤掉开始层，恢复大屏徽标
        self.state = _state(state="discussing", running=True, phase=None,
                            title="2026 年度启动会", instance_id="meet_phase_0001",
                            started_at=now)
        await self._wait_overlay(False)
        # 会议 running 并不代表舞台已经收到首帧。
        await expect(self.page.locator(".bigscreen-live")).to_have_text("连接中")
        self.state["avatar"] = {"conn": "connected", "video": {"presented": True}}
        await expect(self.page.locator(".bigscreen-live")).to_have_text("直播中")

        # closed：结束卡 + 纪要页链接；不得再显示“画面准备中，马上开始”
        share = "https://meeting.example/after-meeting.html?t=v1.demo.token"
        self.state = _state(state="closed", phase=None, title="2026 年度启动会",
                            instance_id="meet_phase_0001", started_at=now,
                            ended_at=now + 3_600_000, share_url=share)
        await self._wait_overlay(True)
        await expect(self.page.locator("#meetingPhaseKicker")).to_have_text("会议已结束")
        await expect(self.page.locator("#meetingPhaseTitle")).to_have_text("2026 年度启动会")
        await expect(self.page.locator("#meetingPhaseShare")).to_be_visible()
        await expect(self.page.locator("#meetingPhaseLink")).to_have_attribute("href", share)
        await expect(self.page.locator(".bigscreen-live")).to_contain_text("会议已结束")
        self.assertEqual(await self.page.locator("#videoEmptyText").is_visible(), False)
        await self.page.screenshot(path=str(SHOTS / "A3-closed.png"))

        # 下一场开始：结束卡清场，开始层回来
        self.state = _state(state="starting", phase="starting", title="下一场会议",
                            instance_id="meet_phase_0002", starts_at=None)
        await self._wait_overlay(True)
        await expect(self.page.locator("#meetingPhaseKicker")).to_have_text("会议即将开始")
        await expect(self.page.locator("#meetingPhaseTitle")).to_have_text("下一场会议")
        await expect(self.page.locator("#meetingPhaseShare")).to_be_hidden()
        self.assertEqual(self.errors, [])

    async def test_safety_scene_wins_over_starting(self):
        self.state = _state(state="starting", phase="starting", title="安全优先",
                            instance_id="meet_phase_0003")
        self.state["program"] = {"scene": "holding", "data": {}, "since": 1, "prev": []}
        await self.open()
        await self._wait_overlay(False)
        # 安全场景解除后恢复开始层（轮询会重新应用）。
        self.state["program"] = {"scene": "avatar_live", "data": {}, "since": 2, "prev": []}
        await self._wait_overlay(True)
        await expect(self.page.locator("#meetingPhaseTitle")).to_have_text("安全优先")

    async def test_closed_uuid_title_and_modal_focus_trap(self):
        import time
        now = int(time.time() * 1000)
        uuid = "ce00931b-6a70-4861-8e02-75387f69a8bc"
        self.state = _state(state="closed", phase=None, title=uuid,
                            instance_id="meet_phase_uuid", started_at=now,
                            ended_at=now + 60_000, share_url=None)
        await self.open()
        await self._wait_overlay(True)
        await expect(self.page.locator("#meetingPhaseTitle")).to_have_text("会议已结束")
        await expect(self.page.locator("#meetingPhaseKicker")).to_have_text("会议已结束")
        await expect(self.page.locator("#meetingPhaseHint")).to_be_visible()
        await expect(self.page.locator("#meetingPhaseShare")).to_be_hidden()
        self.assertNotIn("点击下方链接", await self.page.locator("#meetingPhaseText").inner_text())
        await expect(self.page.locator("#meetingPhaseDismiss")).to_be_visible()
        inert = await self.page.evaluate("""() => {
            const allowed = new Set(['meetingPhaseOverlay', 'meetingPhaseBgmAudio',
                                     'homeVoiceChat', 'startMeetingDialog']);
            return [...document.body.children]
                .filter(n => !allowed.has(n.id) && n.tagName !== 'SCRIPT')
                .every(n => n.inert === true);
        }""")
        self.assertTrue(inert, "遮罩展示时背景必须 inert")
        inside = []
        for _ in range(12):
            await self.page.keyboard.press("Tab")
            inside.append(await self.page.evaluate(
                "() => !!document.activeElement.closest('#meetingPhaseOverlay')"))
        self.assertTrue(all(inside), inside)
        await self.page.screenshot(path=str(SHOTS / "A3-closed-uuid-inert.png"))
        await self.page.keyboard.press("Escape")
        await self._wait_overlay(False)
        self.assertEqual(await self.page.evaluate("""() => ({
            header: document.querySelector('.site-header').inert,
            main: document.querySelector('main.page').inert,
            bigscreen: document.getElementById('bigscreen').inert,
        })"""), {"header": False, "main": False, "bigscreen": False})
        # 同一场散场卡被关掉后，轮询不再弹回；刷新仍尊重本页的关闭状态。
        await self.page.wait_for_timeout(2200)
        await self._wait_overlay(False)
        await self.open()
        await self.page.wait_for_timeout(1800)
        await self._wait_overlay(False)
        # 新一场会议（新实例）照常显示结束卡。
        self.state = _state(state="closed", phase=None, title="新产品发布会",
                            instance_id="meet_phase_next", started_at=now + 1000,
                            ended_at=now + 2000)
        await expect(self.page.locator("#meetingPhaseOverlay")).to_be_visible()
        await expect(self.page.locator("#meetingPhaseTitle")).to_have_text("新产品发布会")
        self.assertEqual(self.errors, [])


    async def test_new_session_big_screen_ignores_previous_closed_card(self):
        import time
        now = int(time.time() * 1000)
        def b36(value):
            digits = '0123456789abcdefghijklmnopqrstuvwxyz'
            out = ''
            while value:
                value, rem = divmod(value, 36)
                out = digits[rem] + out
            return out or '0'
        new_session = 'mtg-' + b36(now) + '-new1'
        old_session = 'mtg-' + b36(now - 120_000) + '-old1'
        self.state = _state(state="closed", running=False, title="上一场会议",
                            instance_id="meet_prev_0001",
                            started_at=now - 60_000, ended_at=now - 5_000)
        for width, height in ((1440, 900), (390, 844)):
            with self.subTest(width=width):
                ctx = await self.browser.new_context(viewport={"width": width, "height": height})
                try:
                    page = await ctx.new_page()
                    errors = []
                    page.on("pageerror", lambda err: errors.append(str(err)))
                    # 新会议的大屏带自己的 rundown/session；上一场的结束卡不属于本场。
                    await page.goto(self.base + "/index.html?show_control=1&rundown_id=" + new_session,
                                    wait_until="domcontentloaded")
                    await expect(page.locator("#meetingPhaseOverlay")).to_be_hidden()
                    await page.wait_for_timeout(1700)
                    await expect(page.locator("#meetingPhaseOverlay")).to_be_hidden()
                    self.assertEqual(await page.evaluate("""() => ({
                        hidden: document.getElementById('meetingPhaseOverlay').hidden,
                        open: document.body.classList.contains('meeting-phase-open'),
                        closed: document.body.classList.contains('meeting-phase-closed'),
                    })"""), {"hidden": True, "open": False, "closed": False})
                    # 同一场会议自己的大屏仍显示结束卡（不是一刀切隐藏散场层）。
                    await page.goto(self.base + "/index.html?show_control=1&rundown_id=" + old_session,
                                    wait_until="domcontentloaded")
                    await expect(page.locator("#meetingPhaseOverlay")).to_be_visible()
                    await expect(page.locator("#meetingPhaseTitle")).to_have_text("上一场会议")
                    self.assertEqual(errors, [])
                finally:
                    await ctx.close()

    async def test_idle_stage_shows_standby_cover_instead_of_black(self):
        import time
        now = int(time.time() * 1000)
        def b36(value):
            digits = '0123456789abcdefghijklmnopqrstuvwxyz'
            out = ''
            while value:
                value, rem = divmod(value, 36)
                out = digits[rem] + out
            return out or '0'
        new_session = 'mtg-' + b36(now) + '-idle1'
        old_session = 'mtg-' + b36(now - 120_000) + '-idle0'
        self.state = _state(state="closed", running=False, title="上一场会议",
                            instance_id="meet_prev_idle", started_at=now - 60_000,
                            ended_at=now - 5_000)
        await self.page.goto(self.base + "/index.html?show_control=1&rundown_id=" + new_session,
                             wait_until="domcontentloaded")
        await expect(self.page.locator("#meetingPhaseOverlay")).to_be_hidden()
        # 新场次未开会：确认是空闲待机，铺待机封面，不再露出纯黑画面。
        await expect(self.page.locator("#videoEmpty")).to_be_visible()
        await expect(self.page.locator(".bigscreen-live")).to_have_text("待机")
        self.assertTrue(await self.page.evaluate(
            "() => document.body.classList.contains('stage-idle-standby')"))
        # 会议进入 live：撤掉待机封面，交给真实画面。
        self.state = _state(state="discussing", running=True, title="新一场会议",
                            instance_id="meet_idle_live", started_at=now)
        await expect(self.page.locator("#videoEmpty")).to_be_hidden()
        self.assertFalse(await self.page.evaluate(
            "() => document.body.classList.contains('stage-idle-standby')"))
        # 上一场自己的大屏仍显示结束卡；关闭结束卡（返回待机）后回到待机封面。
        self.state = _state(state="closed", running=False, title="上一场会议",
                            instance_id="meet_prev_idle2", started_at=now - 60_000,
                            ended_at=now - 5_000)
        await self.page.goto(self.base + "/index.html?show_control=1&rundown_id=" + old_session,
                             wait_until="domcontentloaded")
        await expect(self.page.locator("#meetingPhaseOverlay")).to_be_visible()
        await expect(self.page.locator("#videoEmpty")).to_be_hidden()
        await self.page.locator("#meetingPhaseDismiss").click()
        await expect(self.page.locator("#meetingPhaseOverlay")).to_be_hidden()
        await expect(self.page.locator("#videoEmpty")).to_be_visible()
        self.assertTrue(await self.page.evaluate(
            "() => document.body.classList.contains('stage-idle-standby')"))

    async def test_home_new_meeting_retires_previous_closed_card(self):
        import time
        now = int(time.time() * 1000)
        self.state = _state(state="closed", running=False, title="上一场会议",
                            instance_id="meet_prev_retire", started_at=now - 60_000,
                            ended_at=None)
        for width, height in ((1440, 900), (390, 844)):
            with self.subTest(width=width):
                ctx = await self.browser.new_context(viewport={"width": width, "height": height})
                try:
                    page = await ctx.new_page()
                    errors = []
                    page.on("pageerror", lambda err: errors.append(str(err)))
                    await page.goto(self.base + "/index.html", wait_until="domcontentloaded")
                    await page.wait_for_function("() => typeof window.closeActiveMeetingForNew === 'function'")
                    self.assertTrue(await page.evaluate("() => closeActiveMeetingForNew()"))
                    self.assertEqual(await page.evaluate(
                        "() => localStorage.getItem('kunyu.session.phase-retired.v1')"),
                        "closed:meet_prev_retire")
                    # 新打开的大屏（无 rundown 参数）也不再重放上一场结束卡。
                    await page.goto(self.base + "/index.html?show_control=1", wait_until="domcontentloaded")
                    await expect(page.locator("#meetingPhaseOverlay")).to_be_hidden()
                    await page.wait_for_timeout(1700)
                    await expect(page.locator("#meetingPhaseOverlay")).to_be_hidden()
                    self.assertEqual(errors, [])
                finally:
                    await ctx.close()

    async def test_closed_share_link_rejects_unsafe_protocols_and_clears_stale_href(self):
        import time
        now = int(time.time() * 1000)
        share = "https://meeting.example/after-meeting.html?t=v1.demo.token"
        self.state = _state(state="closed", phase=None, title="安全链接 1",
                            instance_id="meet_phase_share_1", started_at=now,
                            ended_at=now + 60_000, share_url=share)
        await self.open()
        await self._wait_overlay(True)
        await expect(self.page.locator("#meetingPhaseTitle")).to_have_text("安全链接 1")
        await expect(self.page.locator("#meetingPhaseShare")).to_be_visible()
        await expect(self.page.locator("#meetingPhaseLink")).to_have_attribute("href", share)

        # 非法协议：隐藏链接块、清掉旧 href，复制按钮不得带回旧链接。
        for index, bad in enumerate((
                "javascript:alert(1)",
                "data:text/html,<script>alert(1)</script>",
                "//evil.example/after-meeting.html",
                "/\\evil.example/after-meeting.html",
        ), start=2):
            with self.subTest(bad=bad):
                title = f"安全链接 {index}"
                self.state = _state(state="closed", phase=None, title=title,
                                    instance_id=f"meet_phase_share_{index}", started_at=now,
                                    ended_at=now + 60_000, share_url=bad)
                await expect(self.page.locator("#meetingPhaseTitle")).to_have_text(title)
                await expect(self.page.locator("#meetingPhaseShare")).to_be_hidden()
                await expect(self.page.locator("#meetingPhaseHint")).to_be_visible()
                self.assertIsNone(await self.page.locator("#meetingPhaseLink").get_attribute("href"))
                self.assertNotIn("点击下方链接", await self.page.locator("#meetingPhaseText").inner_text())

        # 合法根相对路径仍可用；下一场开始时隐藏 shareEl 也要清掉 href。
        rel = "/after-meeting.html?t=v1.rel.token"
        self.state = _state(state="closed", phase=None, title="安全链接 6",
                            instance_id="meet_phase_share_rel", started_at=now,
                            ended_at=now + 60_000, share_url=rel)
        await expect(self.page.locator("#meetingPhaseTitle")).to_have_text("安全链接 6")
        await expect(self.page.locator("#meetingPhaseShare")).to_be_visible()
        await expect(self.page.locator("#meetingPhaseLink")).to_have_attribute("href", rel)
        await self.page.keyboard.press("Escape")
        await self._wait_overlay(False)
        self.assertIsNone(await self.page.locator("#meetingPhaseLink").get_attribute("href"))
        self.state = _state(state="starting", phase="starting", title="下一场安全链接",
                            instance_id="meet_phase_share_next", starts_at=None)
        await expect(self.page.locator("#meetingPhaseTitle")).to_have_text("下一场安全链接")
        await expect(self.page.locator("#meetingPhaseShare")).to_be_hidden()
        self.assertIsNone(await self.page.locator("#meetingPhaseLink").get_attribute("href"))
        self.assertEqual(self.errors, [])


class IndexMeetingPhaseStaticTest(unittest.TestCase):
    def test_overlay_markup_and_safety_guard_exist(self):
        text = (WEB / "index.html").read_text(encoding="utf-8")
        for marker in (
                'id="meetingPhaseOverlay"', 'role="dialog"', 'aria-modal="true"',
                'id="meetingPhaseTitle"', 'id="meetingPhaseDismiss"',
                'id="meetingPhaseCount"', 'id="meetingPhaseLink"',
                'id="meetingPhaseCopy"', 'meeting-phase-starting',
                'meeting-phase-closed', "safeScene(state)"):
            self.assertIn(marker, text, marker)
        # 结束卡与开始层不能复用 guestStandby/emergency_line 的安全覆盖层。
        self.assertIn("#guestStandby:not([hidden])", text)
        self.assertIn("phase === 'starting'", text)
        self.assertIn("name === 'closed'", text)

    def test_flow_chip_maps_starting(self):
        flow = (WEB / "assets" / "js" / "meeting-flow.js").read_text(encoding="utf-8")
        self.assertIn("meetingPhase", flow)
        self.assertIn("=== 'starting'", flow)
        self.assertIn("即将开始", flow)


if __name__ == "__main__":
    unittest.main()
