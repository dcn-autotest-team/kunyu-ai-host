"""D2: host.html「结束并出纪要」二次确认（不可恢复动作先问一次）。

静态部分只读 web/host.html（无服务、无浏览器），保护三件事：
  1. `stopHost()` 里 `confirm(...)` 出现在 `fetch('/api/host/stop'...)` **之前**，
     取消分支在 `stopping`/`btn.disabled` 之前返回——取消不发请求、不改按钮；
  2. 确认文案同时给出时长（服务端 started_at）、「停止收音并生成纪要」、「结束后本场不可恢复」；
  3. 确认后的成功路径没变：仍是一次 `/api/host/stop` → `/api/meeting/close` → 展开本场纪要。

浏览器部分用 aiohttp 假服务（静态 web + fake status/stop/close/minutes，端口 18231）：
override `window.confirm` 返回 false/true 并录制文案，包一层 `window.fetch` 统计
`/api/host/stop` 调用次数；不连生产 8010、不做接管/上屏。

Run:
    venv/bin/python -m unittest tests.test_host_stop_confirm -v
"""
from __future__ import annotations

import asyncio
import json
import time
import unittest
from pathlib import Path

from aiohttp import web
from aiohttp.test_utils import TestServer

try:  # 浏览器用例在无 Playwright 的环境（GitHub 静态门）跳过
    from playwright.async_api import async_playwright
except Exception:  # pragma: no cover - optional dependency
    async_playwright = None

WEB = Path(__file__).resolve().parents[1] / "web"
HOST_HTML = WEB / "host.html"
PORT = 18231
SHOTS = Path(__file__).resolve().parents[1] / "test-artifacts" / "pm" / "shots"
MINUTES_FILE = "2026-12-11_1000.md"
MINUTES_PATH = "/tmp/minutes/" + MINUTES_FILE
MINUTES_MD = (
    "# 会议纪要 2026-12-11 10:00\n\n"
    "## 议程\n1. 项目进展（1分钟，done）\n\n"
    "## 结论（decision）\n- 本场测试纪要。\n"
)

WOKEN = int(time.time()) - 1830  # 已进行 30 分 30 秒 → 文案应是「约 30 分钟」


def html() -> str:
    return HOST_HTML.read_text(encoding="utf-8")


def slice_between(start: str, end: str) -> str:
    text = html()
    begin = text.index(start)
    stop = text.index(end, begin)
    return text[begin:stop]


def stop_fn() -> str:
    return slice_between("async function stopHost()", "\nasync function interrupt()")


class HostStopConfirmStatic(unittest.TestCase):
    def test_entry_button_still_calls_stop_host(self):
        self.assertIn('onclick="stopHost()" id="btnStop"', html())
        self.assertIn("结束并出纪要", html())

    def test_confirm_precedes_stop_request(self):
        fn = stop_fn()
        confirm_at = fn.index("confirm(stopConfirmText())")
        stop_at = fn.index("fetch('/api/host/stop'")
        self.assertLess(confirm_at, stop_at,
                        "confirm 必须先于 /api/host/stop，否则确认形同虚设")
        # 取消分支必须在进入收尾态之前返回：stopping/disabled 只在 confirm 之后发生。
        self.assertLess(confirm_at, fn.index("stopping = true"))
        self.assertLess(confirm_at, fn.index("btn.disabled = true"))

    def test_confirm_declines_without_request_or_button_change(self):
        fn = stop_fn()
        cancel = slice_between("if (!confirm(stopConfirmText())) {", "    const btn = document.getElementById('btnStop');")
        self.assertIn("return;", cancel)
        self.assertNotIn("fetch(", cancel, "取消时不得发任何请求")
        self.assertNotIn("btn.disabled", cancel, "取消时不得改按钮状态")
        self.assertNotIn("stopping =", cancel)
        self.assertIn("showToast(", cancel, "取消要有轻提示，不能静默")

    def test_confirm_text_covers_duration_and_consequences(self):
        text = slice_between("function stopConfirmText()", "\nasync function stopHost()")
        self.assertIn("lastBrain", text, "时长取服务端 started_at（与状态行同一口径）")
        self.assertIn("started_at", text)
        self.assertIn("会议已进行约", text)
        self.assertIn("停止收音并生成纪要", text)
        self.assertIn("结束后本场不可恢复", text)
        self.assertIn("要结束本场会议吗", text)
        self.assertNotIn("prompt(", text)

    def test_success_path_after_confirm_is_unchanged(self):
        fn = stop_fn()
        self.assertEqual(fn.count("fetch('/api/host/stop'"), 1, "确认后仍只发一次停止请求")
        self.assertIn("'/api/meeting/close'", fn)
        self.assertIn("meetingInstance", fn)
        self.assertIn("openMinutesDrawer()", fn)
        self.assertIn("lastBrain.state === 'closed'", fn)
        self.assertIn("lastBrain.minutes_path", fn)
        self.assertIn("stopBrowserCapture()", fn)
        self.assertNotIn("confirm(", fn.split("fetch('/api/host/stop'")[1],
                         "确认只问一次，成功路径里不能再弹第二次")


class HostStopConfirmBrowser(unittest.IsolatedAsyncioTestCase):
    """假服务 + Chromium：取消/确认两条路径的实际请求次数与按钮状态。"""

    @classmethod
    def setUpClass(cls):
        if async_playwright is None:
            raise unittest.SkipTest("Playwright is required for the host stop-confirm checks")

    async def asyncSetUp(self):
        self.stop_calls = []
        self.close_calls = []
        self.stopped = False
        self.no_started_at = False
        self.errors = []
        SHOTS.mkdir(parents=True, exist_ok=True)

        async def status(_request):
            if self.stopped:
                brain = {"state": "closed", "agenda": [], "current": 0,
                         "transcript": [], "host_log": [], "minutes_path": MINUTES_PATH,
                         "meeting_id": "m-d2"}
            else:
                brain = {"state": "discussing", "agenda": [], "current": 0,
                         "transcript": [], "host_log": [], "minutes_path": None,
                         "meeting_id": "m-d2"}
            payload = {"running": not self.stopped, "brain": brain, "capture": "browser",
                       "sessionid": "test", "last_minutes_path": None}
            if not self.no_started_at:
                # 时长与状态行同一口径：服务端 started_at（秒）。
                brain["started_at"] = WOKEN
                payload["started_at"] = WOKEN
            return web.json_response({"code": 0, "data": payload})

        async def stop(_request):
            self.stop_calls.append(time.time())
            self.stopped = True
            return web.json_response({"code": 0, "data": {"stopped": True}})

        async def meeting_close(request):
            self.close_calls.append(await request.text())
            return web.json_response({"code": 0, "data": {"state": "closed"}})

        async def minutes_list(_request):
            return web.json_response({"code": 0, "data": {
                "dir": "/tmp/minutes",
                "items": [{"meeting_id": "m-d2", "file": MINUTES_FILE,
                           "time": "12-11 10:00", "latest": True}],
            }})

        async def minutes(_request):
            return web.Response(text=MINUTES_MD, content_type="text/markdown")

        async def meeting_state(_request):
            # 刷新回来接回同一场会：instance 仍是 live，meetingInstance 不会被清掉。
            return web.json_response({"code": 0, "data": {"meeting": {
                "instance_id": "m-d2", "state": "closing" if self.stopped else "live",
                "program_session_id": "stage-d2",
            }}})

        async def api_fallback(_request):
            return web.json_response({"code": 0, "data": {}})

        app = web.Application()
        app.router.add_get("/api/host/status", status)
        app.router.add_post("/api/host/stop", stop)
        app.router.add_post("/api/meeting/close", meeting_close)
        app.router.add_get("/api/host/minutes/list", minutes_list)
        app.router.add_get("/api/host/minutes", minutes)
        app.router.add_get("/api/meeting/state", meeting_state)
        app.router.add_route("*", "/api/{tail:.*}", api_fallback)
        app.router.add_static("/", path=str(WEB))
        self.server = TestServer(app, host="127.0.0.1", port=PORT)
        await self.server.start_server()
        self.addAsyncCleanup(self.server.close)
        self.base = f"http://127.0.0.1:{PORT}"

        self.pw = await async_playwright().start()
        self.addAsyncCleanup(self.pw.stop)
        self.browser = await self.pw.chromium.launch(headless=True)
        self.addAsyncCleanup(self.browser.close)

    async def open_host(self):
        """打开 host.html 并注入：页面真实全局态（brain 由假服务下发）+ confirm/fetch 探针。"""
        self.page = await self.browser.new_page(viewport={"width": 1440, "height": 960})
        self.addAsyncCleanup(self.page.close)
        self.page.set_default_timeout(8000)
        self.page.on("pageerror", lambda error: self.errors.append(str(error)))
        # 会议实例：让成功路径里的 /api/meeting/close 也被走到。
        await self.page.add_init_script(
            "try { sessionStorage.setItem('kunyu_meeting_instance_v1', 'm-d2'); } catch (e) {}")
        await self.page.add_init_script("""(() => {
          window.__stopCalls = [];
          const orig = window.fetch;
          window.fetch = (input, init) => {
            const url = String((input && input.url) ? input.url : input);
            if (url.indexOf('/api/host/stop') !== -1) window.__stopCalls.push(url);
            return orig(input, init);
          };
        })()""")
        await self.page.goto(self.base + "/host.html", wait_until="domcontentloaded")
        await self.page.wait_for_function(
            "() => { const b = document.getElementById('btnStop');"
            " return b && !b.disabled && b.textContent.includes('结束并出纪要'); }")
        # 首次轮询会把已在进行中的会判成「本页未接管」（观众页只留「接管」）；
        # 这里走 takeoverMeeting() 同样的收尾状态（spectatorTab=false），等价操作页。
        await self.page.evaluate("() => { spectatorTab = false; updateButtons(); }")
        await self.page.wait_for_function(
            "() => document.getElementById('btnStop').style.display !== 'none'")

    async def set_confirm(self, answer: bool):
        await self.page.evaluate("""(answer) => {
          window.__confirmTexts = [];
          window.confirm = (msg) => { window.__confirmTexts.push(String(msg)); return answer; };
        }""", answer)

    async def test_cancel_sends_nothing_and_keeps_button(self):
        await self.open_host()
        self.assertTrue(await self.page.locator("#btnStop").is_visible(),
                        "会议进行中应有「结束并出纪要」")
        await self.set_confirm(False)
        await self.page.click("#btnStop")
        await self.page.wait_for_function(
            "() => window.__confirmTexts && window.__confirmTexts.length === 1")
        # 取消：0 次停止请求、0 次关闭会议、按钮仍可用且文案回原样。
        await asyncio.sleep(0.3)
        self.assertEqual(await self.page.evaluate("window.__stopCalls.length"), 0)
        self.assertEqual(self.stop_calls, [])
        self.assertEqual(self.close_calls, [])
        self.assertEqual(self.errors, [])
        self.assertTrue(await self.page.locator("#btnStop").is_enabled())
        self.assertIn("结束并出纪要", await self.page.locator("#btnStop").inner_text())
        self.assertIn("已取消结束", await self.page.locator("#ktToast").inner_text())
        # 页面内部收尾态也没被点亮（不然后续采集/轮询会走进“正在收尾”分支）。
        self.assertFalse(await self.page.evaluate("() => stopping"))
        await self.screenshot("D2-after-cancel.png")

    async def test_confirm_without_started_at_omits_duration_only(self):
        """服务端没给 started_at 时：仍确认，只是不编造时长。"""
        self.no_started_at = True
        await self.open_host()
        await self.set_confirm(False)
        await self.page.click("#btnStop")
        await self.page.wait_for_function(
            "() => window.__confirmTexts && window.__confirmTexts.length === 1")
        text = await self.page.evaluate("window.__confirmTexts[0]")
        self.assertNotIn("会议已进行", text, "没有 started_at 就不能编时长")
        self.assertNotIn("NaN", text)
        for needle in ("结束", "收音", "纪要", "不可恢复"):
            self.assertIn(needle, text, text)

    async def test_confirm_text_names_duration_radio_and_minutes(self):
        await self.open_host()
        await self.set_confirm(False)
        await self.page.click("#btnStop")
        await self.page.wait_for_function(
            "() => window.__confirmTexts && window.__confirmTexts.length === 1")
        text = await self.page.evaluate("window.__confirmTexts[0]")
        for needle in ("结束", "收音", "纪要", "不可恢复", "会议已进行约 30 分钟"):
            self.assertIn(needle, text, f"确认文案缺少「{needle}」：{text!r}")
        # 原生 confirm 无法截图（系统级弹框），把文案落到证据文件里留档。
        (SHOTS / "D2-confirm-text.txt").write_text(text + "\n", encoding="utf-8")
        await self.screenshot("D2-confirm-text.png")
        print("\n[D2] confirm 文案:\n" + text + "\n")

    async def test_confirm_stops_once_then_closes_and_opens_minutes(self):
        await self.open_host()
        await self.set_confirm(True)
        await self.page.click("#btnStop")
        await self.page.wait_for_function(
            "() => window.__stopCalls && window.__stopCalls.length >= 1")
        await self.page.wait_for_selector("#minutesList .kt-minutes-item")
        await self.page.wait_for_function(
            "() => document.getElementById('minutesBody').textContent.includes('本场测试纪要')")
        # 确认后原路径不变：一次 stop → 一次 meeting/close → 自动展开本场纪要。
        self.assertEqual(await self.page.evaluate("window.__stopCalls.length"), 1)
        self.assertEqual(len(self.stop_calls), 1)
        self.assertEqual(len(self.close_calls), 1)
        self.assertEqual(json.loads(self.close_calls[0] or "{}"), {"instance_id": "m-d2"})
        self.assertEqual(self.errors, [])
        await self.screenshot("D2-after-confirm.png")

    async def screenshot(self, name: str):
        await self.page.screenshot(path=str(SHOTS / name), full_page=True)


if __name__ == "__main__":
    unittest.main()
