"""New console: when the stage tab reports itself hidden, the PGM window must
drop the (black) live frame and fall back to the static stage image instead of
rendering black.  Also proves the pause state arrives through the 2s `status`
report, not only through `hello` (the real stage sends status when the tab is
backgrounded)."""
import asyncio
import base64
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

try:
    from playwright.async_api import async_playwright
except ImportError:  # pragma: no cover
    async_playwright = None

from tests.tools.show_control_gate import IsolatedServer

# 64×64 JPEG：真实帧端点才会接受（<64 的占位图会被编导台忽略）。
FRAME_B64 = (
    "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDABQODxIPDRQSEBIXFRQYHjIhHhwcHj0sLiQySUBMS0dARkVQWnNiUFVtVkVG"
    "ZIhlbXd7gYKBTmCNl4x9lnN+gXz/2wBDARUXFx4aHjshITt8U0ZTfHx8fHx8fHx8fHx8fHx8fHx8fHx8fHx8fHx8fHx8"
    "fHx8fHx8fHx8fHx8fHx8fHx8fHx8fHz/wAARCABAAEADASIAAhEBAxEB/8QAHwAAAQUBAQEBAQEAAAAAAAAAAAECAwQF"
    "BgcICQoL/8QAtRAAAgEDAwIEAwUFBAQAAAF9AQIDAAQRBRIhMUEGE1FhByJxFDKBkaEII0KxwRVS0fAkM2JyggkKFhcY"
    "GRolJicoKSo0NTY3ODk6Q0RFRkdISUpTVFVWV1hZWmNkZWZnaGlqc3R1dnd4eXqDhIWGh4iJipKTlJWWl5iZmqKjpKWm"
    "p6ipqrKztLW2t7i5usLDxMXGx8jJytLT1NXW19jZ2uHi4+Tl5ufo6erx8vP09fb3+Pn6/8QAHwEAAwEBAQEBAQEBAQAA"
    "AAAAAAECAwQFBgcICQoL/8QAtREAAgECBAQDBAcFBAQAAQJ3AAECAxEEBSExBhJBUQdhcRMiMoEIFEKRobHBCSMzUvAV"
    "YnLRChYkNOEl8RcYGRomJygpKjU2Nzg5OkNERUZHSElKU1RVVldYWVpjZGVmZ2hpanN0dXZ3eHl6goOEhYaHiImKkpOUlZ"
    "aXmJmaoqOkpaanqKmqsrO0tba3uLm6wsPExcbHyMnK0tPU1dbX2Nna4uPk5ebn6Onq8vP09fb3+Pn6/9oADAMBAAIRAxE"
    "APwDMooorkPoAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiig"
    "D/9k="
)


LIVE_VISIBLE = """() => {
  const img = document.querySelector('#program .prog-live');
  return !!img && !img.hidden && img.checkVisibility({opacityProperty: true});
}"""

PAUSED_VIEW = """() => ({
  live: (() => {
    const img = document.querySelector('#program .prog-live');
    return !!img && !img.hidden && img.checkVisibility({opacityProperty: true});
  })(),
  chip: !document.querySelector('#stageHidden').hidden,
})"""

PAUSED_READY = """() => {
  const img = document.querySelector('#program .prog-live');
  const live = !!img && !img.hidden && img.checkVisibility({opacityProperty: true});
  return !live && !document.querySelector('#stageHidden').hidden;
}"""


class ShowAgentVisibilityReport(unittest.TestCase):
    def test_hidden_and_visible_both_report_status(self):
        # 舞台页切到后台时也要立刻 statusNow：编导台靠它决定是否收起黑帧。
        script = (ROOT / "web/assets/js/show-agent.js").read_text(encoding="utf-8")
        self.assertNotIn("if (document.visibilityState === 'visible') statusNow();", script)
        self.assertIn("切到后台/被遮挡也要立刻上报", script)


@unittest.skipIf(async_playwright is None, "Playwright required")
class StagePauseFallback(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from aiohttp import ClientSession
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.server = IsolatedServer(Path(self._tmp.name), "pause-fallback", 18051,
                                     python=sys.executable)
        ready = self.server.start()
        self.assertTrue(ready["ok"], ready)
        self.addCleanup(self.server.stop)
        self.http = ClientSession()
        self.addAsyncCleanup(self.http.close)

    async def _stage(self, visible, kind="hello"):
        await self.ws.send_json({"type": kind, "data": {
            "page": "index.html", "conn": "connected",
            "viewport": {"width": 1920, "height": 1080, "dpr": 1, "visible": visible},
        }})

    async def _wait_true(self, page, expression, timeout=8.0):
        # 页面 CSP 不含 'unsafe-eval'，wait_for_function 的字符串谓词会被拒；
        # evaluate 走 Playwright 的函数调用，不受影响。
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while loop.time() < deadline:
            if await page.evaluate(expression):
                return
            await asyncio.sleep(0.1)
        self.fail("condition not met: " + expression[:100])

    async def test_hidden_status_falls_back_and_visible_status_recovers(self):
        self.ws = await self.http.ws_connect(
            self.server.base + "/api/show/ws?role=stage&page=index&owner=pause-fallback",
            headers={"X-Kunyu-Stage": "1"})
        await self.ws.receive_json(timeout=3)          # server hello
        await self._stage(True)
        await self.ws.send_json({"type": "frame", "data": {
            "jpeg": FRAME_B64, "w": 64, "h": 64, "ts": int(time.time() * 1000), "seq": 1,
        }})
        self.addAsyncCleanup(self._close_ws)

        async with async_playwright() as pw:
            browser = await pw.chromium.launch(headless=True)
            try:
                page = await browser.new_page(viewport={"width": 1600, "height": 1000})
                errors = []
                page.on("pageerror", lambda e: errors.append(str(e)))
                # #program 是完整编导台的播出窗。默认简洁模式另由 test_console_live_mirror 覆盖。
                await page.goto(self.server.base + "/console-next.html?rehearsal=1&remote=1&workspace=full")
                await self._wait_true(
                    page, "!!(window.KunyuRehearsal && window.KunyuRehearsal.state)", 10)
                # 正常：真实帧贴到播出窗。
                await self._wait_true(page, LIVE_VISIBLE)

                # 舞台页切后台：只发 status（与真实 show-agent 一致）。
                await self._stage(False, kind="status")
                await self._wait_true(
                    page, "window.KunyuRehearsal.state.stage.viewport.visible === false")
                await self._wait_true(page, PAUSED_READY)
                view = await page.evaluate(PAUSED_VIEW)
                self.assertFalse(view["live"], "暂停时必须收起黑帧")
                self.assertTrue(view["chip"], "暂停时要在播出条上常驻提示")
                chip_text = await page.evaluate(
                    "() => document.querySelector('#stageHidden').textContent")
                self.assertIn("舞台页在后台", chip_text)

                # 切回前台：status 把画面接回来，不用等下一次 hello/重连。
                await self._stage(True, kind="status")
                await self._wait_true(page, LIVE_VISIBLE)
                # 同一条常驻提示还会承载“数字人未连接/等待首页出画”，
                # 但“舞台在后台”的暂停文案必须消失。
                chip_text = await page.evaluate(
                    "() => document.querySelector('#stageHidden').textContent")
                self.assertNotIn("后台", chip_text)
                self.assertEqual(errors, [])
            finally:
                await browser.close()

    async def _close_ws(self):
        if getattr(self, "ws", None) is not None and not self.ws.closed:
            await self.ws.close()
