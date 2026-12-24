"""#923 大屏/舞台页语音异常标识：TTS 失败/全静音时不再只显示「直播中」。"""
import os
import sys
import unittest
from pathlib import Path

from aiohttp import web

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

WEB = REPO_ROOT / "web"

try:
    from playwright.async_api import async_playwright, expect
except Exception:  # pragma: no cover
    async_playwright = None
    expect = None


def _state(*, render=None, speech=None, meeting_running=True):
    state = {
        "revision": 1,
        "mode": "live",
        "program": {"scene": "avatar_live", "data": {}, "since": 1, "prev": []},
        "meeting": {
            "running": meeting_running,
            "state": "discussing" if meeting_running else "idle",
            "phase": None,
            "instance_id": "meet_speech_0001" if meeting_running else None,
            "started_at": 1700000000000 if meeting_running else None,
        },
        "stage": {"online": True, "connected": True, "stale": False,
                  "page": "index.html", "viewport": {"visible": True, "width": 1920, "height": 1080},
                  "frame": {"available": False}},
        "lease": None,
        "graphic": {"program": None},
        "preview": {},
        "captions": {"visible": False, "mode": "all", "recent": []},
        "audio": {"muted": False},
        "avatar": {"desired": "connected", "conn": "connected", "sessionid": "sid-speech",
                   "speaking": False, "stalled": False,
                   "video": {"width": 1280, "height": 720, "frames": 120, "presented": True,
                             "last_frame_age_ms": 80}},
        "display": {"presenter": "a924-glide-b"},
    }
    if render is not None:
        state["render"] = render
    if speech is not None:
        state["speech"] = speech
    return state


HEALTHY_RENDER = {"ok": True, "degraded": False, "audio_only": False,
                  "error": None, "probe_healthy": True}
HEALTHY_SPEECH = {"ok": True, "degraded": False, "error": None, "silent": False}


@unittest.skipIf(async_playwright is None, "Playwright is required for speech degrade checks")
class IndexSpeechDegradeTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.state = _state(
            render=HEALTHY_RENDER,
            speech={"ok": False, "degraded": True, "silent": False,
                    "error": "开场音色不可用，本句未播。请检查音色后再播。"})
        self.app = web.Application()
        self.app.router.add_get("/api/show/state", self._show_state)
        self.app.router.add_get("/api/meeting/list", self._empty_list)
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

    async def _empty_list(self, request):
        return web.json_response({"code": 0, "data": {"meetings": []}})

    async def _host_status(self, request):
        return web.json_response({"code": 0, "data": {
            "running": True, "tts_error": None, "tts_degraded": False,
            "render_audio_only": False, "render_error": None, "render_degraded": False}})

    async def _static(self, request):
        rel = request.match_info["path"]
        target = (WEB / rel).resolve()
        if not str(target).startswith(str(WEB.resolve())) or not target.is_file():
            return web.Response(status=404)
        return web.FileResponse(target)

    async def open(self):
        await self.page.goto(self.base + "/index.html?show_control=1")
        await self.page.wait_for_load_state("domcontentloaded")

    async def test_tts_failure_shows_speech_chip_and_voice_error_badge(self):
        await self.open()
        chip = self.page.locator("#speechDegradeChip")
        await expect(chip).to_be_visible()
        await expect(chip).to_have_text("语音合成失败 · 当前无声")
        await expect(self.page.locator(".bigscreen-live")).to_have_text("直播中 · 语音异常")
        big_chip = self.page.locator("#bigscreenSpeechDegrade")
        self.assertIsNone(await big_chip.get_attribute("hidden"))
        await self.page.evaluate("""() => {
          document.getElementById('bigscreen').hidden = false;
          document.body.classList.add('bigscreen-on');
        }""")
        await expect(big_chip).to_be_visible()
        await expect(big_chip).to_have_text("语音合成失败 · 当前无声")
        # 语音失败不是渲染降级：不能出现「仅语音」或渲染芯片。
        await expect(self.page.locator("#renderDegradeChip")).to_be_hidden()
        await expect(self.page.locator(".bigscreen-live")).not_to_contain_text("仅语音")

        # 语音恢复：异常标识撤下，徽标回到正常「直播中」。
        self.state = _state(render=HEALTHY_RENDER, speech=HEALTHY_SPEECH)
        await expect(chip).to_be_hidden()
        await expect(big_chip).to_be_hidden()
        await expect(self.page.locator(".bigscreen-live")).to_have_text("直播中")
        self.assertEqual(self.errors, [])

    async def test_silent_copy_without_render_chip(self):
        # 全静音：文案指出静音；渲染正常，仍不显示「仅语音」。
        self.state = _state(
            render=HEALTHY_RENDER,
            speech={"ok": False, "degraded": True, "silent": True,
                    "error": "语音只输出了静音"})
        await self.open()
        await expect(self.page.locator("#speechDegradeChip")).to_have_text("语音只输出静音 · 当前无声")
        await expect(self.page.locator(".bigscreen-live")).to_have_text("直播中 · 语音异常")
        await expect(self.page.locator("#bigscreenSpeechDegrade")).to_have_text("语音只输出静音 · 当前无声")
        await expect(self.page.locator("#renderDegradeChip")).to_be_hidden()
        await expect(self.page.locator(".bigscreen-live")).not_to_contain_text("仅语音")
        self.assertEqual(self.errors, [])

    async def test_render_degraded_only_keeps_speech_hidden(self):
        # 只渲染降级时保持 #924 行为，不出现语音芯片。
        self.state = _state(
            render={"ok": False, "degraded": True, "audio_only": True,
                    "error": "render failed: Connection refused", "probe_healthy": False},
            speech=HEALTHY_SPEECH)
        await self.open()
        await expect(self.page.locator("#speechDegradeChip")).to_be_hidden()
        await expect(self.page.locator("#bigscreenSpeechDegrade")).to_be_hidden()
        await expect(self.page.locator("#renderDegradeChip")).to_be_visible()
        await expect(self.page.locator(".bigscreen-live")).to_have_text("直播中 · 仅语音")
        self.assertEqual(self.errors, [])

    async def test_both_degradations_show_both_chips(self):
        self.state = _state(
            render={"ok": False, "degraded": True, "audio_only": True,
                    "error": "render failed: Connection refused", "probe_healthy": False},
            speech={"ok": False, "degraded": True, "silent": False,
                    "error": "开场音色不可用，本句未播。请检查音色后再播。"})
        await self.open()
        await expect(self.page.locator("#speechDegradeChip")).to_be_visible()
        await expect(self.page.locator("#renderDegradeChip")).to_be_visible()
        await expect(self.page.locator(".bigscreen-live")).to_have_text("直播中 · 画面与语音异常")
        self.assertEqual(self.errors, [])

    async def test_other_error_fields_never_trigger_speech_chip(self):
        # 旧服务端没有 speech 字段（只有 tts_error 等）时保持兼容，不误报。
        self.state = _state(render=HEALTHY_RENDER)
        self.state["tts_error"] = "主语音与兜底全部失败"
        await self.open()
        await expect(self.page.locator("#speechDegradeChip")).to_be_hidden()
        await expect(self.page.locator("#renderDegradeChip")).to_be_hidden()
        await expect(self.page.locator(".bigscreen-live")).to_have_text("直播中")
        self.assertEqual(self.errors, [])


if __name__ == "__main__":
    unittest.main()
