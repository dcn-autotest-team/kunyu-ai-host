"""A2: host.html「通知观众等候」入口与纪要「复制客户链接」。

静态部分只读 web/host.html（不需要服务、不需要浏览器），保护三件事：
  1. 「通知观众等候」是「其他开场方式」中的次要按钮，走 POST /api/meeting/prepare、body 为 {}，
     不请求麦克风/不开局/不持媒体首帧门槛，不伪造 phase；
  2. 「开始听会」仍走 /api/meeting/start 与媒体门槛（语义不动）；
  3. 纪要抽屉的「复制客户链接」调用 GET /api/host/minutes/share?meeting_id=<选中纪要>。

浏览器部分用 aiohttp 假服务（静态 web + fake prepare/share 路由，本地动态端口）验证
点击→请求体→toast→剪贴板；不连生产 8010。

Run:
    venv/bin/python -m unittest tests.test_host_prepare_start -v
"""
from __future__ import annotations

import json
import re
import unittest
from pathlib import Path

from aiohttp import web
from aiohttp.test_utils import TestServer

try:  # 浏览器用例在无 Playwright 的环境（GitHub 静态门）跳过
    from playwright.async_api import async_playwright, expect
except Exception:  # pragma: no cover - optional dependency
    async_playwright = None

WEB = Path(__file__).resolve().parents[1] / "web"
HOST_HTML = WEB / "host.html"
SHOTS = Path(__file__).resolve().parents[1] / "test-artifacts" / "product" / "shots"


def html() -> str:
    return HOST_HTML.read_text(encoding="utf-8")


def slice_between(start: str, end: str) -> str:
    text = html()
    begin = text.index(start)
    stop = text.index(end, begin)
    return text[begin:stop]


class HostStaticContract(unittest.TestCase):
    def test_prepare_is_secondary_under_other_start_options(self):
        actions = slice_between('id="hostStartOptions"', '</details>')
        self.assertIn('id="btnPrepareStart"', actions)
        self.assertIn('onclick="prepareStart()"', actions)
        self.assertIn("其他开场方式", actions)
        self.assertIn("通知观众等候", actions)
        button = re.search(r'<button[^>]*id="btnPrepareStart"[^>]*>', actions).group(0)
        self.assertIn("kt-btn-secondary", button, "准备开始必须是次要样式，不能盖过开始听会")

    def test_prepare_start_posts_prepare_with_empty_body(self):
        fn = slice_between("async function prepareStart()", "async function startLoopback(")
        self.assertIn("'/api/meeting/prepare'", fn)
        self.assertRegex(fn, r"hostName\s*\?\s*\{host:\s*hostName\}\s*:\s*\{\}")
        self.assertIn("method: 'POST'", fn)
        self.assertIn("meetingHostName()", fn)
        self.assertNotIn("/api/meeting/start", fn, "准备开始不得开局")
        self.assertNotIn("startBrowserCapture", fn, "准备开始不得请求麦克风")
        self.assertNotIn("awaitingPicture", fn, "准备开始不得持媒体首帧门槛")
        self.assertNotIn("phase =", fn, "前端不得本地伪造 phase")
        self.assertIn("showToast('观众端已进入「即将开始」')", fn)
        self.assertIn("更新观众等候画面", fn)

    def test_start_loopback_still_uses_meeting_start(self):
        fn = slice_between("async function startLoopback(", "async function startPlaybackOnly(")
        self.assertIn("'/api/meeting/start'", fn)
        self.assertIn("awaitingPicture()", slice_between("function updateButtons()", "function trackLive("),
                      "开始听会仍应保留原有媒体首帧门槛")

    def test_prepare_and_start_payloads_carry_operator_host(self):
        self.assertIn("function meetingHostName()", html())
        self.assertIn("kunyu_show_actor_v1", html())
        prepare = slice_between("async function prepareStart()", "async function startLoopback(")
        self.assertIn("meetingHostName()", prepare)
        self.assertRegex(prepare, r"hostName\s*\?\s*\{host:\s*hostName\}\s*:\s*\{\}")
        start = slice_between("async function startLoopback(", "async function startPlaybackOnly(")
        self.assertIn("host: meetingHostName() || undefined", start,
                      "开始听会请求也必须带操作员显示名（无名称时省略）")

    def test_prepare_button_state_is_not_media_gated(self):
        block = slice_between("const btnPrepareStart = document.getElementById('btnPrepareStart')",
                              "if (!liveMeeting) spectatorTab = false;")
        self.assertNotIn("canStartMeeting", block)
        self.assertNotIn("awaitingPicture", block)
        self.assertNotIn("sessionid", block)
        self.assertIn("preparing", block)
        self.assertIn("statusUnavailable", block)

    def test_prepare_with_media_gate_absent(self):
        # 「开始听会」按钮 disabled 依赖 canStartMeeting（sessionid + 首帧）；
        # 「准备开始」只在会中/开局中隐藏，保证无画面也能先通知观众。
        buttons = slice_between("function updateButtons()", "function trackLive(")
        self.assertRegex(buttons, r"btnStart\.disabled = !canStartMeeting")
        self.assertRegex(buttons, r"btnPrepareStart\.disabled = !showPrepare \|\| preparing \|\| statusUnavailable")

    def test_minutes_share_link_button_and_endpoint(self):
        self.assertIn('id="minutesShareBtn"', html())
        self.assertIn('onclick="copyMinutesShareLink()"', html())
        self.assertIn("复制客户链接", html())
        fn = slice_between("async function copyMinutesShareLink()", "function openKbManage()")
        self.assertIn("'/api/host/minutes/share?meeting_id='", fn)
        self.assertIn("navigator.clipboard.writeText(share)", fn)
        self.assertIn("encodeURIComponent(meetingId)", fn)
        self.assertIn("未配置客户分享密钥", fn)

    def test_minutes_share_uses_selected_meeting_not_latest(self):
        fn = slice_between("async function copyMinutesShareLink()", "function openKbManage()")
        self.assertIn("item.file === minutesCurrentFile", fn)
        self.assertIn("item.meeting_id === meetingId", fn, "重名 ID 不得猜测分享目标")
        self.assertNotIn("last_minutes_path", fn)


class HostPrepareStartBrowser(unittest.IsolatedAsyncioTestCase):
    """假服务 + Chromium：点击请求体/响应/toast/剪贴板。"""

    @classmethod
    def setUpClass(cls):
        if async_playwright is None:
            raise unittest.SkipTest("Playwright is required for the host prepare/share checks")

    async def asyncSetUp(self):
        self.prepare_calls = []
        self.share_calls = []
        self.last_prepare = {}
        self.errors = []
        SHOTS.mkdir(parents=True, exist_ok=True)

        async def status(_request):
            return web.json_response({"code": 0, "data": {
                "running": False, "brain": None, "capture": "none",
                "sessionid": None, "last_minutes_path": "2026-12-11_1100.md",
            }})

        async def prepare(request):
            text = await request.text()
            self.prepare_calls.append(text)
            try:
                self.last_prepare = json.loads(text or "{}")
            except Exception:
                self.last_prepare = {}
            return web.json_response({"code": 0, "data": {"instance_id": "m-abc123", "phase": "starting"}})

        async def meeting_list(_request):
            return web.json_response({"code": 0, "data": {"meetings": [{
                "instance_id": "m-abc123", "state": "starting",
                "host": self.last_prepare.get("host"),
            }]}})

        async def minutes_list(_request):
            return web.json_response({"code": 0, "data": {
                "dir": "/tmp/minutes",
                "items": [{"meeting_id": "m-newest", "file": "2026-12-11_1100.md",
                           "time": "12-11 11:00", "latest": True},
                          {"meeting_id": "m-abc123", "file": "2026-12-11_1000.md",
                           "time": "12-11 10:00", "latest": False}],
            }})

        async def minutes(request):
            if request.query.get("file") != "2026-12-11_1000.md":
                return web.Response(text="# 最新一场\n\n不是要分享的会议。", content_type="text/markdown")
            body = (
                "# 会议纪要 2026-12-11 10:00\n\n"
                "## 议程\n1. 项目进展（1分钟，done）\n\n"
                "## 结论（decision）\n- 本场测试纪要。｜负责人：张伟｜截止：周三\n\n"
                "## 待办（action）\n- 未识别到\n\n"
                "## 对话记录\n- 10:00:06 本场测试纪要。\n"
            )
            return web.Response(text=body, content_type="text/markdown")

        async def share(request):
            self.share_calls.append(dict(request.query))
            return web.json_response({"ok": True,
                                      "data": {"share_url": "https://example.test/s/abc123"}})

        async def api_fallback(_request):
            return web.json_response({"code": 0, "data": {}})

        app = web.Application()
        app.router.add_get("/api/host/status", status)
        app.router.add_post("/api/meeting/prepare", prepare)
        app.router.add_get("/api/meeting/list", meeting_list)
        app.router.add_get("/api/host/minutes/list", minutes_list)
        app.router.add_get("/api/host/minutes/share", share)
        app.router.add_get("/api/host/minutes", minutes)
        app.router.add_route("*", "/api/{tail:.*}", api_fallback)
        app.router.add_static("/", path=str(WEB))
        self.server = TestServer(app, host="127.0.0.1")
        await self.server.start_server()
        self.addAsyncCleanup(self.server.close)
        self.base = f"http://127.0.0.1:{self.server.port}"

        self.pw = await async_playwright().start()
        self.addAsyncCleanup(self.pw.stop)
        self.browser = await self.pw.chromium.launch(headless=True)
        self.addAsyncCleanup(self.browser.close)
        self.page = await self.browser.new_page(viewport={"width": 1440, "height": 960})
        self.page.set_default_timeout(8000)
        self.page.on("pageerror", lambda error: self.errors.append(str(error)))
        await self.page.add_init_script("""(() => {
          window.__copied = [];
          Object.defineProperty(navigator, 'clipboard', {configurable: true, value: {
            writeText: async (text) => { window.__copied.push(String(text)); },
          }});
        })()""")

    async def asyncTearDown(self):
        self.assertEqual(self.errors, [])

    async def open_host(self, *, prepare=True):
        await self.page.goto(self.base + "/host.html", wait_until="domcontentloaded")
        await self.page.wait_for_function("booted && !statusUnavailable")
        if prepare:
            await self.page.locator("#hostStartOptions > summary").click()
            await expect(self.page.locator("#btnPrepareStart")).to_be_enabled()

    async def select_older_minutes(self):
        await self.open_host(prepare=False)
        await self.page.locator("#btnMinutes").click()
        await expect(self.page.locator("#minutesBody")).to_contain_text("最新一场")
        await self.page.locator('#minutesList [data-file="2026-12-11_1000.md"]').click()
        await expect(self.page.locator("#minutesBody")).to_contain_text("本场测试纪要")
        await self.page.locator(".kt-minutes-more > summary").click()
        await expect(self.page.locator("#minutesShareBtn")).to_be_enabled()

    async def test_prepare_click_posts_empty_body_and_toasts(self):
        await self.open_host()
        self.assertTrue(await self.page.locator("#btnPrepareStart").is_visible())
        # 没有画面/没有麦克风：开始听会仍禁用，准备开始可用。
        self.assertTrue(await self.page.locator("#btnStart").is_disabled())
        await self.page.click("#btnPrepareStart")
        await expect(self.page.locator("#btnPrepareStart")).to_have_attribute("data-state", "ready")
        self.assertEqual([json.loads(body or "{}") for body in self.prepare_calls], [{}])
        toast = self.page.locator("#ktToast")
        self.assertEqual(await toast.inner_text(), "观众端已进入「即将开始」")
        self.assertTrue(await toast.evaluate("el => el.classList.contains('is-open')"))
        await self.page.screenshot(path=str(SHOTS / "A2-after-prepare.png"), full_page=True)
        # 幂等刷新：再点一次仍然只发 prepare，不触发 start，也不伪造 phase。
        async with self.page.expect_response("**/api/meeting/prepare"):
            await self.page.click("#btnPrepareStart")
        self.assertEqual([json.loads(body) for body in self.prepare_calls], [{}, {}])
        self.assertTrue(await self.page.locator("#btnStart").is_disabled())

    async def test_prepare_sends_operator_host_and_list_shows_it(self):
        # 页面点击证据：host 页有编导名 → 点准备开始 → /api/meeting/list 可见 host。
        await self.page.add_init_script(
            "try { sessionStorage.setItem('kunyu_show_actor_v1', '张三'); } catch (e) {}")
        await self.open_host()
        await self.page.click("#btnPrepareStart")
        await expect(self.page.locator("#btnPrepareStart")).to_have_attribute("data-state", "ready")
        self.assertEqual(json.loads(self.prepare_calls[-1]), {"host": "张三"})
        listing = await self.page.evaluate(
            "() => fetch('/api/meeting/list').then(r => r.json())")
        self.assertEqual(listing["data"]["meetings"][0]["instance_id"], "m-abc123")
        self.assertEqual(listing["data"]["meetings"][0]["host"], "张三")
        await self.page.screenshot(path=str(SHOTS / "A2-host-field.png"), full_page=True)

    async def test_prepare_failure_shows_server_text_and_keeps_state(self):
        await self.open_host()
        await self.page.route("**/api/meeting/prepare", lambda route: route.fulfill(
            status=500, content_type="application/json",
            body=json.dumps({"code": "invalid", "message": "准备开始被服务端拒绝"})))
        await self.page.click("#btnPrepareStart")
        await self.page.wait_for_function(
            "() => document.getElementById('ktToast') &&"
            " document.getElementById('ktToast').textContent.includes('准备开始被服务端拒绝')")
        self.assertIn("准备开始被服务端拒绝", await self.page.locator("#startHint").inner_text())
        # 失败不清空原有状态：开始听会仍保持「未开局」的禁用态。
        self.assertTrue(await self.page.locator("#btnStart").is_disabled())
        await self.page.unroute("**/api/meeting/prepare")

    async def test_minutes_share_copies_selected_meeting_link(self):
        await self.select_older_minutes()
        await self.page.click("#minutesShareBtn")
        await expect(self.page.locator("#minutesShareHint")).to_contain_text("已复制客户链接")
        self.assertEqual(self.share_calls, [{"meeting_id": "m-abc123"}])
        self.assertEqual(await self.page.evaluate("window.__copied"), ["https://example.test/s/abc123"])
        await self.page.screenshot(path=str(SHOTS / "A2-after-share.png"), full_page=True)

    async def test_minutes_share_unconfigured_is_friendly(self):
        await self.select_older_minutes()
        await self.page.route("**/api/host/minutes/share?**", lambda route: route.fulfill(
            status=404, content_type="application/json",
            body=json.dumps({"ok": False, "message": "未配置客户分享密钥"})))
        await self.page.click("#minutesShareBtn")
        await expect(self.page.locator("#minutesShareHint")).to_contain_text("暂时无法生成客户链接")
        self.assertEqual(await self.page.evaluate("window.__copied"), [])
        await self.page.locator(".kt-minutes-more > summary").click()
        await expect(self.page.locator("#minutesShareBtn")).to_be_enabled()
        await self.page.unroute("**/api/host/minutes/share?**")


if __name__ == "__main__":
    unittest.main()
