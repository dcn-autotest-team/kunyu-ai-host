"""D5/R33: host.html「结束并出纪要」页内非阻塞磨砂确认弹层。

原生 `confirm()` 会阻塞主线程，而浏览器收音的 `onaudioprocess` 也跑在同一
主线程，弹框停留可能漏 ASR 帧。D5 把它换成页内 `.kt-drawer-mask` + 磨砂
`.kt-confirm-dialog`：取消不发请求、不改按钮；确认仍走
`/api/host/stop` → `/api/meeting/close` → 自动展开本场纪要。

静态部分只读 web/host.html（无服务、无浏览器），保护：
  1. `stopHost()` 只打开弹层，不再调用原生 confirm，且弹层出现前不发停止请求；
  2. 取消（按钮/关闭/Esc/点遮罩）不发请求、不进 stopping、不改按钮，只给轻提示；
  3. 文案仍给出时长（服务端 started_at）、「停止收音并生成纪要」、「结束后本场不可恢复」；
  4. 确认后的成功路径没变：仍是一次 `/api/host/stop` → `/api/meeting/close` → 展开本场纪要。

浏览器部分用 aiohttp 假服务（静态 web + fake status/stop/close/minutes，端口 18231）：
点击真实 `#btnStop` 打开弹层，不连生产 8010、不做接管/上屏。音频帧用例在页面里
注入真实 AudioContext + ScriptProcessor 回调，打开弹层等待 ≥2s，断言计数持续增长；
确认后走 `stopBrowserCapture()`，断言音频上下文关闭、计数停止。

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



def html() -> str:
    return HOST_HTML.read_text(encoding="utf-8")


def slice_between(start: str, end: str) -> str:
    text = html()
    begin = text.index(start)
    stop = text.index(end, begin)
    return text[begin:stop]


def stop_entry() -> str:
    return slice_between("async function stopHost()", "\nasync function performStopHost()")


def open_fn() -> str:
    return slice_between("function openStopConfirm()", "\nfunction closeStopConfirm()")


def cancel_fn() -> str:
    return slice_between("function cancelStopConfirm()", "\nfunction trapStopConfirmFocus(")


def confirm_fn() -> str:
    return slice_between("function confirmStopHost()", "\nasync function stopHost()")


def perform_fn() -> str:
    return slice_between("async function performStopHost()", "\nasync function interrupt()")


class HostStopConfirmStatic(unittest.TestCase):
    def test_entry_button_still_opens_the_dialog(self):
        self.assertIn('onclick="stopHost()" id="btnStop"', html())
        self.assertIn("结束并出纪要", html())
        fn = stop_entry()
        self.assertIn("openStopConfirm()", fn)
        # 原生 confirm 已移除：它阻塞主线程，弹框期间会漏收音帧。
        self.assertNotIn("confirm(stopConfirmText())", html())
        self.assertNotIn("window.confirm", html())

    def test_dialog_is_a_page_overlay_with_a11y_semantics(self):
        block = slice_between('<div class="kt-drawer-mask kt-confirm-mask"',
                              '\n<script src="/assets/js/caption-text.js')
        self.assertIn('id="stopConfirmMask"', block)
        self.assertIn('role="dialog"', block)
        self.assertIn('aria-modal="true"', block)
        self.assertIn('aria-labelledby="stopConfirmTitle"', block)
        self.assertIn('aria-describedby="stopConfirmBody"', block)
        self.assertIn('id="stopConfirmTitle"', block)
        self.assertIn('id="stopConfirmBody"', block)
        self.assertIn('id="stopConfirmOk"', block)
        self.assertIn('id="stopConfirmCancel"', block)
        self.assertIn('id="stopConfirmClose"', block)
        self.assertIn("取消", block)
        self.assertIn("结束并出纪要", block)

    def test_dialog_uses_frosted_glass_not_a_blocking_system_modal(self):
        css = slice_between(".kt-confirm-mask {", ".kt-minutes-drawer {")
        self.assertIn("backdrop-filter: blur(16px)", css)
        self.assertIn("border-radius: 26px", css)
        self.assertIn("rgba(255, 255, 255, .68)", css)
        self.assertIn('html[data-theme="dark"] .kt-confirm-dialog', html())
        self.assertIn("rgba(20, 21, 26, .68)", html())

    def test_open_is_non_blocking_and_focuses_cancel(self):
        fn = open_fn()
        self.assertNotIn("fetch(", fn, "打开弹层不得发请求")
        self.assertNotIn("alert(", fn)
        self.assertIn("classList.add('is-open')", fn)
        self.assertIn("stopConfirmReturnFocus", fn)
        self.assertIn("requestAnimationFrame", fn, "焦点在下一帧落位，不阻塞点击链")
        self.assertIn("cancel.focus(", fn)
        self.assertNotIn("ok.focus(", fn)
        self.assertIn("stopConfirmText()", fn)

    def test_cancel_sends_nothing_and_touches_no_button_state(self):
        fn = cancel_fn()
        self.assertIn("closeStopConfirm()", fn)
        self.assertIn("classList.remove('is-open')",
                      slice_between("function closeStopConfirm()", "\nfunction restoreStopConfirmFocus()"))
        self.assertIn("restoreStopConfirmFocus()", fn)
        self.assertIn("showToast(", fn, "取消要有轻提示，不能静默")
        self.assertIn("已取消结束", fn)
        self.assertNotIn("fetch(", fn, "取消时不得发任何请求")
        self.assertNotIn("btn.disabled", fn, "取消时不得改按钮状态")
        self.assertNotIn("stopping =", fn)
        self.assertNotIn("performStopHost(", fn)

    def test_confirm_delegates_to_the_existing_stop_path(self):
        fn = confirm_fn()
        self.assertIn("classList.contains('is-open')", fn, "只能从已打开的弹层确认")
        self.assertIn("closeStopConfirm()", fn)
        self.assertIn("performStopHost()", fn)
        self.assertNotIn("fetch(", fn)

    def test_escape_and_close_are_cancel(self):
        esc = slice_between("document.addEventListener('keydown', e => {", "\n// ── WebRTC")
        self.assertIn("stopConfirmMask", esc)
        self.assertIn("cancelStopConfirm()", esc)
        self.assertIn("e.preventDefault()", esc)
        # 关闭按钮 / 点遮罩也走同一个取消函数。
        self.assertIn('id="stopConfirmClose"', html())
        self.assertIn("cancelStopConfirm()", html())
        self.assertIn("if(event.target===this){cancelStopConfirm();}", html())

    def test_confirm_text_covers_duration_and_consequences(self):
        text = slice_between("function stopConfirmText()", "\n// 原生 confirm")
        self.assertIn("lastBrain", text, "时长取服务端 started_at（与状态行同一口径）")
        self.assertIn("started_at", text)
        self.assertIn("会议已进行约", text)
        self.assertIn("停止收音并生成纪要", text)
        self.assertIn("结束后本场不可恢复", text)
        self.assertIn("要结束本场会议吗", text)
        self.assertIn("会议已进行不足 1 分钟", text)
        self.assertNotIn("prompt(", text)

    def test_success_path_after_confirm_is_unchanged(self):
        fn = perform_fn()
        self.assertEqual(fn.count("fetch('/api/host/stop'"), 1, "确认后仍只发一次停止请求")
        self.assertIn("'/api/meeting/close'", fn)
        self.assertIn("meetingInstance", fn)
        self.assertIn("openMinutesDrawer()", fn)
        self.assertIn("lastBrain.state === 'closed'", fn)
        self.assertIn("lastBrain.minutes_path", fn)
        self.assertIn("stopBrowserCapture()", fn)
        self.assertNotIn("confirm(", fn, "确认只问一次，成功路径里不能再弹第二次")


class HostStopConfirmBrowser(unittest.IsolatedAsyncioTestCase):
    """假服务 + Chromium：弹层取消/确认两条路径、焦点、音频帧不冻结。"""

    @classmethod
    def setUpClass(cls):
        if async_playwright is None:
            raise unittest.SkipTest("Playwright is required for the host stop-confirm checks")

    async def asyncSetUp(self):
        started_at = int(time.time()) - 1830  # 相对每条用例起算，整套运行超过 30 秒仍准确
        self.stop_calls = []
        self.close_calls = []
        self.stopped = False
        self.reject_stop = False
        self.no_started_at = False
        self.errors = []
        SHOTS.mkdir(parents=True, exist_ok=True)

        async def status(_request):
            if self.stopped:
                brain = {"state": "closed", "agenda": [], "current": 0,
                         "transcript": [], "host_log": [], "minutes_path": MINUTES_PATH,
                         "meeting_id": "m-d5"}
            else:
                brain = {"state": "discussing", "agenda": [], "current": 0,
                         "transcript": [], "host_log": [], "minutes_path": None,
                         "meeting_id": "m-d5"}
            payload = {"running": not self.stopped, "brain": brain, "capture": "browser",
                       "sessionid": "test", "last_minutes_path": None}
            if not self.no_started_at:
                # 时长与状态行同一口径：服务端 started_at（秒）。
                brain["started_at"] = started_at
                payload["started_at"] = started_at
            return web.json_response({"code": 0, "data": payload})

        async def stop(request):
            self.stop_calls.append(await request.text())
            if self.reject_stop:
                return web.json_response({"code": "conflict"}, status=409)
            self.stopped = True
            return web.json_response({"code": 0, "data": {"stopped": True}})

        async def meeting_close(request):
            self.close_calls.append(await request.text())
            return web.json_response({"code": 0, "data": {"state": "closed"}})

        async def minutes_list(_request):
            return web.json_response({"code": 0, "data": {
                "dir": "/tmp/minutes",
                "items": [{"meeting_id": "m-d5", "file": MINUTES_FILE,
                           "time": "12-11 10:00", "latest": True}],
            }})

        async def minutes(_request):
            return web.Response(text=MINUTES_MD, content_type="text/markdown")

        async def meeting_state(_request):
            # 刷新回来接回同一场会：instance 仍是 live，meetingInstance 不会被清掉。
            return web.json_response({"code": 0, "data": {"meeting": {
                "instance_id": "m-d5", "state": "closing" if self.stopped else "live",
                "program_session_id": "stage-d5",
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
        self.browser = await self.pw.chromium.launch(
            headless=True, args=["--autoplay-policy=no-user-gesture-required"])
        self.addAsyncCleanup(self.browser.close)

    async def open_host(self):
        """打开 host.html 并注入：页面真实全局态（brain 由假服务下发）+ 请求/confirm 探针。"""
        self.page = await self.browser.new_page(viewport={"width": 1440, "height": 960})
        self.addAsyncCleanup(self.page.close)
        self.page.set_default_timeout(8000)
        self.page.on("pageerror", lambda error: self.errors.append(str(error)))
        await self.page.add_init_script("""(() => {
          window.__stopCalls = [];
          window.__confirmCalls = 0;
          window.confirm = () => { window.__confirmCalls += 1; return false; };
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
        # 会议实例：让成功路径里的 /api/meeting/close 也被走到。直接写页面全局，
        # 不走 sessionStorage 恢复流程（后者会在设了 liveMeeting 后把本页标成观众页）。
        await self.page.evaluate("() => { meetingInstance = 'm-d5'; }")
        # 首次轮询会把已在进行中的会判成「本页未接管」（观众页只留「接管」）；
        # 这里走 takeoverMeeting() 同样的收尾状态（spectatorTab=false），等价操作页。
        await self.page.evaluate("() => { spectatorTab = false; updateButtons(); }")
        await self.page.wait_for_function(
            "() => document.getElementById('btnStop').style.display !== 'none'")

    async def open_dialog(self):
        await self.page.click("#btnStop")
        await self.page.wait_for_function(
            "() => document.getElementById('stopConfirmMask').classList.contains('is-open')")
        # 焦点在 rAF 后落到主动作按钮。
        await self.page.wait_for_function(
            "() => document.activeElement && document.activeElement.id === 'stopConfirmCancel'")

    async def dialog_text(self) -> str:
        return (await self.page.locator("#stopConfirmMask").inner_text()).strip()

    async def inject_audio_probe(self):
        """真实 WebAudio 回调计数：原生 confirm 阻塞主线程时该计数会停。"""
        await self.page.evaluate("""async () => {
          const ctx = new AudioContext();
          const osc = ctx.createOscillator();
          const node = ctx.createScriptProcessor(4096, 1, 1);
          const mute = ctx.createGain();
          mute.gain.value = 0;
          window.__audioFrames = 0;
          node.onaudioprocess = () => { window.__audioFrames += 1; };
          osc.connect(node); node.connect(mute); mute.connect(ctx.destination);
          osc.start();
          await ctx.resume();
          window.__audioCtx = ctx;
          // 与 host 的 browserCapture 同形：确认后 stopBrowserCapture() 会关掉它。
          browserCapture = { ctx, node, src: osc, mute };
        }""")
        await self.page.wait_for_function("() => window.__audioFrames > 0")

    async def test_cancel_sends_nothing_and_keeps_button(self):
        await self.open_host()
        self.assertTrue(await self.page.locator("#btnStop").is_visible(),
                        "会议进行中应有「结束并出纪要」")
        await self.open_dialog()
        # 弹层打开期间按钮状态没动、没有停止请求、没有原生 confirm。
        self.assertEqual(await self.page.evaluate("window.__confirmCalls"), 0)
        self.assertTrue(await self.page.locator("#btnStop").is_enabled())
        self.assertIn("结束并出纪要", await self.page.locator("#btnStop").inner_text())
        self.assertEqual(await self.page.evaluate("window.__stopCalls.length"), 0)
        await self.screenshot("D5-confirm-open.png")
        await self.page.click("#stopConfirmCancel")
        await self.page.wait_for_function(
            "() => !document.getElementById('stopConfirmMask').classList.contains('is-open')")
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
        await self.screenshot("D5-after-cancel.png")
        self.assertEqual(await self.page.evaluate("window.__confirmCalls"), 0,
                         "确认弹层不得调用原生 confirm")

    async def test_escape_and_close_button_are_cancel(self):
        await self.open_host()
        await self.open_dialog()
        await self.page.keyboard.press("Escape")
        await self.page.wait_for_function(
            "() => !document.getElementById('stopConfirmMask').classList.contains('is-open')")
        await asyncio.sleep(0.2)
        self.assertEqual(await self.page.evaluate("window.__stopCalls.length"), 0)
        self.assertFalse(await self.page.evaluate("() => stopping"))
        self.assertIn("已取消结束", await self.page.locator("#ktToast").inner_text())
        # 关闭按钮同理。
        await self.open_dialog()
        await self.page.click("#stopConfirmClose")
        await self.page.wait_for_function(
            "() => !document.getElementById('stopConfirmMask').classList.contains('is-open')")
        await asyncio.sleep(0.2)
        self.assertEqual(await self.page.evaluate("window.__stopCalls.length"), 0)
        self.assertEqual(self.stop_calls, [])
        self.assertTrue(await self.page.locator("#btnStop").is_enabled())

    async def test_confirm_without_started_at_omits_duration_only(self):
        """服务端没给 started_at 时：仍确认，只是不编造时长。"""
        self.no_started_at = True
        await self.open_host()
        await self.open_dialog()
        text = await self.dialog_text()
        self.assertNotIn("会议已进行", text, "没有 started_at 就不能编时长")
        self.assertNotIn("NaN", text)
        for needle in ("要结束本场会议吗", "结束", "收音", "纪要", "不可恢复"):
            self.assertIn(needle, text, text)
        await self.page.click("#stopConfirmCancel")
        await self.page.wait_for_function(
            "() => !document.getElementById('stopConfirmMask').classList.contains('is-open')")
        self.assertEqual(self.stop_calls, [])

    async def test_confirm_text_names_duration_radio_and_minutes(self):
        await self.open_host()
        await self.open_dialog()
        text = await self.dialog_text()
        for needle in ("要结束本场会议吗", "结束", "收音", "纪要", "不可恢复",
                       "会议已进行约 30 分钟", "结束后本场不可恢复"):
            self.assertIn(needle, text, f"确认文案缺少「{needle}」：{text!r}")
        (SHOTS / "D5-confirm-text.txt").write_text(text + "\n", encoding="utf-8")
        await self.screenshot("D5-confirm-text.png")
        # §6 深/浅两套烟熏玻璃都留一张证据。
        await self.page.evaluate("() => document.documentElement.setAttribute('data-theme', 'light')")
        await asyncio.sleep(0.3)  # 等按钮颜色过渡结束，避免截到半透明中间态
        await self.screenshot("D5-confirm-light.png")
        print("\n[D5] 弹层文案:\n" + text + "\n")

    async def test_confirm_stops_once_then_closes_and_opens_minutes(self):
        await self.open_host()
        await self.open_dialog()
        await self.page.click("#stopConfirmOk")
        await self.page.wait_for_function(
            "() => window.__stopCalls && window.__stopCalls.length >= 1")
        await self.page.wait_for_selector("#minutesList .kt-minutes-item")
        await self.page.wait_for_function(
            "() => document.getElementById('minutesBody').textContent.includes('本场测试纪要')")
        # 确认后原路径不变：一次 stop → 一次 meeting/close → 自动展开本场纪要。
        self.assertEqual(await self.page.evaluate("window.__stopCalls.length"), 1)
        self.assertEqual(len(self.stop_calls), 1)
        self.assertEqual(json.loads(self.stop_calls[0]), {"instance_id": "m-d5"})
        self.assertEqual(len(self.close_calls), 1)
        self.assertEqual(json.loads(self.close_calls[0] or "{}"), {"instance_id": "m-d5"})
        self.assertEqual(self.errors, [])
        self.assertEqual(await self.page.evaluate("window.__confirmCalls"), 0)
        self.assertFalse(await self.page.evaluate("() => !!browserCapture"))
        await self.screenshot("D5-after-confirm.png", full_page=False)

    async def test_late_confirmation_target_is_pinned_and_rejection_does_not_close_successor(self):
        self.reject_stop = True
        await self.open_host()
        await self.open_dialog()
        async with self.page.expect_response(lambda r: r.url.endswith("/api/host/stop")) as pending:
            await self.page.click("#stopConfirmOk")
        self.assertEqual((await pending.value).status, 409)
        await self.page.wait_for_function("() => !stopping")
        self.assertEqual([json.loads(body) for body in self.stop_calls], [{"instance_id": "m-d5"}])
        self.assertEqual(self.close_calls, [])
        self.assertFalse(self.stopped)
        self.assertEqual(await self.page.evaluate("meetingInstance"), "m-d5")
        self.assertEqual(self.errors, [])

    async def test_confirm_without_instance_preserves_legacy_bodyless_stop(self):
        await self.open_host()
        await self.page.evaluate("() => { meetingInstance = ''; }")
        await self.open_dialog()
        await self.page.click("#stopConfirmOk")
        await self.page.wait_for_selector("#minutesList .kt-minutes-item")
        self.assertEqual(self.stop_calls, [""])
        self.assertEqual(self.close_calls, [])
        self.assertEqual(self.errors, [])

    async def test_audio_frames_keep_flowing_while_dialog_open(self):
        """弹层打开 ≥2s 音频帧计数持续增长；取消后继续；确认后按收尾逻辑停止。"""
        await self.open_host()
        await self.inject_audio_probe()
        await self.open_dialog()
        start = await self.page.evaluate("window.__audioFrames")
        await asyncio.sleep(2.2)
        opened = await self.page.evaluate("window.__audioFrames")
        self.assertGreater(opened - start, 8,
                           "弹层打开期间音频帧冻结：DOM 弹层不能阻塞主线程")
        await self.page.click("#stopConfirmCancel")
        await self.page.wait_for_function(
            "() => !document.getElementById('stopConfirmMask').classList.contains('is-open')")
        await asyncio.sleep(1.0)
        after_cancel = await self.page.evaluate("window.__audioFrames")
        self.assertGreater(after_cancel, opened, "取消后收音应继续，不能中断")
        # 再次打开并确认：收尾逻辑照常调用 stopBrowserCapture()。
        await self.open_dialog()
        before_confirm = await self.page.evaluate("window.__audioFrames")
        await self.page.click("#stopConfirmOk")
        await self.page.wait_for_function(
            "() => window.__stopCalls && window.__stopCalls.length >= 1")
        await asyncio.sleep(0.3)  # 让已在飞的最后一帧落地
        frozen = await self.page.evaluate("window.__audioFrames")
        await asyncio.sleep(0.8)
        after_confirm = await self.page.evaluate("window.__audioFrames")
        capture = await self.page.evaluate("() => !!browserCapture")
        ctx_state = await self.page.evaluate("() => window.__audioCtx.state")
        self.assertFalse(capture, "确认结束后 browserCapture 必须释放")
        self.assertEqual(ctx_state, "closed", "确认结束后音频上下文必须关闭")
        self.assertEqual(after_confirm, frozen, "确认结束后不应再有持续音频帧")
        log = (
            f"dialog_open_frames={opened - start} over 2.2s\n"
            f"after_cancel_frames={after_cancel - opened} over 1.0s\n"
            f"after_confirm_settle_frames={frozen - before_confirm} before capture stop\n"
            f"after_confirm_frames={after_confirm - frozen} over 0.8s (expect 0)\n"
            f"browserCapture={capture} audioCtx.state={ctx_state}\n"
        )
        (SHOTS / "D5-audio-frames.txt").write_text(log, encoding="utf-8")
        print("\n[D5] 音频帧计数:\n" + log)

    async def screenshot(self, name: str, full_page: bool = False):
        await self.page.screenshot(path=str(SHOTS / name), full_page=full_page)


if __name__ == "__main__":
    unittest.main()
