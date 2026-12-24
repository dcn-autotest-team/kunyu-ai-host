"""首页「和 AI 对话」入口的会议门禁（本地静态服务 + Playwright，不连生产 8010）。

事实源 /api/host/status.running：会议进行中入口隐藏，隐藏后程序化 click 也
不得打开弹窗、不得请求麦克风；会议结束后入口恢复；观众/投放态仍隐藏（回归）。
"""
import asyncio
import os
import re
import unittest
from pathlib import Path

from aiohttp import web
from aiohttp.test_utils import TestServer

try:
    from playwright.async_api import async_playwright
except ImportError:  # pragma: no cover
    async_playwright = None

ROOT = Path(__file__).resolve().parents[1]
SHOTS = ROOT / "test-artifacts" / "pm" / "shots"


def _markup() -> str:
    """取真实首页的入口/弹窗/CSS/JS，再补会议阶段浮层（轮询的页面标记）。"""
    html = (ROOT / "web/index.html").read_text(encoding="utf-8")
    entry = re.search(r'<button id="homeVoiceStart".*?</button>', html, re.S)[0]
    dialog = re.search(r'<dialog id="homeVoiceChat".*?</dialog>', html, re.S)[0]
    css = re.search(r'<link rel="stylesheet" href="assets/css/home-voice-chat\.css(?:\?[^"]*)?">', html)[0]
    js = re.search(r'<script src="assets/js/home-voice-chat\.js(?:\?[^"]*)?" defer></script>', html)[0]
    return f"""<!doctype html><html><head>{css}</head><body>
<script>
try {{
  var sp = new URLSearchParams(location.search);
  var standalone = sp.get('show_control') === '0';
  if (standalone) document.body.classList.add('standalone-stage');
  var aud = sp.has('rundown_id') || sp.has('viewer') || sp.get('role') || sp.has('director_screen') || sp.has('session');
  if (sp.has('show_control') || aud) {{
    document.body.classList.add('stage-page');
    if (aud && !standalone) document.body.classList.add('audience-page');
  }}
}} catch (_) {{}}
</script>
<nav>{entry}</nav>{dialog}
<div id="meetingPhaseOverlay" class="meeting-phase-overlay" hidden aria-live="polite">
  <div class="meeting-phase-card"></div>
</div>
<div id="guestStandby" hidden></div>
<div id="showBlackout" hidden></div>{js}</body></html>"""


class HomeVoiceMeetingMarker(unittest.TestCase):
    def test_real_index_keeps_meeting_page_marker(self):
        """轮询只在带会议浮层的页面启用；标记被删/改名会让门禁静默失效。"""
        html = (ROOT / "web/index.html").read_text(encoding="utf-8")
        self.assertIn('id="meetingPhaseOverlay"', html)
        self.assertIn('src="assets/js/home-voice-chat.js', html)


@unittest.skipIf(async_playwright is None, "Playwright is required for the meeting gate")
class HomeVoiceMeetingGate(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.running = False
        self.status_hits = 0
        self.status_http = 200
        self.release_status = asyncio.Event()
        self.release_status.set()
        self.release_access = asyncio.Event()
        self.release_access.set()
        self.paths = []
        self.asr_sockets = []
        self.html = _markup()

        async def index(request):
            return web.Response(text=self.html, content_type="text/html")

        async def host_status(request):
            self.status_hits += 1
            running = self.running
            await self.release_status.wait()
            return web.json_response({"code": 0, "data": {"running": running}},
                                     status=self.status_http)

        async def access(request):
            await self.release_access.wait()
            return web.json_response({"available": True})

        async def asr_socket(request):
            ws = web.WebSocketResponse()
            await ws.prepare(request)
            self.asr_sockets.append(ws)
            async for _msg in ws:
                pass
            return ws

        app = web.Application()
        for prefix in ("/kunyu", ""):
            app.router.add_get(prefix + "/index.html", index)
            app.router.add_get(prefix + "/api/host/status", host_status)
            app.router.add_get(prefix + "/api/home-chat/access", access)
            app.router.add_get(prefix + "/api/asr", asr_socket)
            app.router.add_static(prefix + "/assets", ROOT / "web/assets")
        self.server = TestServer(app)
        await self.server.start_server()

        self.pw = await async_playwright().start()
        self.browser = await self.pw.chromium.launch(
            executable_path=os.getenv("CHROMIUM_EXECUTABLE"),
            args=["--no-sandbox"],
        )
        self.page = await self.browser.new_page(viewport={"width": 1440, "height": 900})
        await self.page.add_init_script("""window.captureCalls=0;
          const md = navigator.mediaDevices;
          if (md && md.getUserMedia) md.getUserMedia = async () => {
            window.captureCalls++;
            throw new DOMException('unexpected microphone request', 'NotAllowedError');
          };
        """)
        self.page.on("request", lambda r: self.paths.append(r.url))
        self.entry = self.page.locator("#homeVoiceStart")
        self.dialog = self.page.locator("#homeVoiceChat")
        self.status = self.page.get_by_role("status")
        SHOTS.mkdir(parents=True, exist_ok=True)

    async def asyncTearDown(self):
        self.release_status.set()
        self.release_access.set()
        await self.browser.close()
        await self.pw.stop()
        await self.server.close()

    async def go(self, query=""):
        await self.page.goto(str(self.server.make_url("/kunyu/index.html" + query)))

    async def wait_visible(self, timeout=6000):
        await self.page.wait_for_function(
            "document.getElementById('homeVoiceStart').hidden === false", timeout=timeout)

    async def wait_hidden(self, timeout=6000):
        await self.page.wait_for_function(
            "document.getElementById('homeVoiceStart').hidden === true", timeout=timeout)

    async def wait_status_hits(self, minimum=1, timeout=3000):
        deadline = asyncio.get_running_loop().time() + timeout / 1000
        while self.status_hits < minimum:
            if asyncio.get_running_loop().time() > deadline:
                self.fail(f"status_hits={self.status_hits} < {minimum}")
            await asyncio.sleep(0.05)

    async def test_idle_home_shows_entry_and_polls_status(self):
        await self.go()
        await self.wait_visible()
        await self.wait_status_hits()
        self.assertFalse(await self.entry.is_hidden())
        await self.page.screenshot(
            path=SHOTS / "R32-idle-entry-visible-1440.png", full_page=False)

    async def test_running_meeting_hides_entry_and_blocks_dialog_and_mic(self):
        await self.go()
        await self.wait_visible()
        self.running = True
        await self.wait_hidden()
        self.assertTrue(await self.entry.is_hidden())
        await self.page.screenshot(
            path=SHOTS / "R32-meeting-entry-hidden-1440.png", full_page=False)

        # 隐藏态即使被程序化 click（脚本/快捷键/无障碍工具）也不得开弹窗或碰麦克风。
        # 页面加载时的可用性探测已经发生过；点击后不得再新增任何 access 请求。
        access_before = sum("api/home-chat/access" in url for url in self.paths)
        await self.page.evaluate("document.getElementById('homeVoiceStart').click()")
        await self.page.wait_for_timeout(300)
        self.assertFalse(await self.dialog.is_visible())
        self.assertEqual(sum("api/home-chat/access" in url for url in self.paths), access_before)
        self.assertFalse(any("api/asr" in url for url in self.paths))
        self.assertEqual(await self.page.evaluate("window.captureCalls"), 0)

    async def test_entry_returns_after_meeting_ends(self):
        await self.go()
        await self.wait_visible()
        self.running = True
        await self.wait_hidden()
        self.running = False
        await self.wait_visible(timeout=8000)
        self.assertFalse(await self.entry.is_hidden())
        await self.page.screenshot(
            path=SHOTS / "R32-meeting-ended-entry-restored-1440.png", full_page=False)

    async def test_display_and_program_output_stay_hidden(self):
        for query in ("?role=display", "?program_output=1"):
            with self.subTest(query=query):
                await self.go(query)
                await self.page.wait_for_timeout(300)
                self.assertTrue(await self.entry.is_hidden(), query)
                self.assertEqual(self.status_hits, 0, "观众/投放页不应轮询 host 状态")
        # 大屏模式（body.bigscreen-on）仍按既有规则隐藏。
        await self.go()
        await self.wait_visible()
        await self.page.evaluate("document.body.classList.add('bigscreen-on')")
        await self.wait_hidden()
        self.assertTrue(await self.entry.is_hidden())

    async def test_active_status_in_flight_never_opens_mic(self):
        self.running = True
        self.release_status.clear()
        await self.go()
        await self.wait_status_hits()
        await self.entry.click()
        await self.wait_status_hits(2)
        self.assertEqual(await self.page.evaluate('captureCalls'), 0)
        self.release_status.set()
        await self.wait_hidden()
        self.assertFalse(await self.dialog.is_visible())
        self.assertEqual(await self.page.evaluate('captureCalls'), 0)

    async def test_unknown_status_retry_requires_explicit_idle(self):
        self.status_http = 503
        await self.go()
        await self.entry.click()
        retry = self.dialog.locator('[data-retry]')
        await retry.wait_for()
        self.assertEqual(await self.page.evaluate('captureCalls'), 0)
        self.status_http = 200
        self.running = None  # malformed: not a confirmed idle meeting
        await retry.click()
        await self.wait_status_hits(3)
        await retry.wait_for()
        self.assertEqual(await self.page.evaluate('captureCalls'), 0)
        self.running = False
        await retry.click()
        # This fixture deliberately refuses any microphone request.
        await self.page.wait_for_function('captureCalls === 1', timeout=2000)
        self.assertFalse(any('/api/asr' in url for url in self.paths))

    async def test_meeting_started_during_access_check_blocks_mic(self):
        self.release_access.clear()
        await self.go()
        await self.wait_status_hits()
        async with self.page.expect_request('**/api/home-chat/access'):
            await self.entry.click()
        self.running = True
        self.release_access.set()
        await self.wait_hidden(timeout=2000)
        self.assertEqual(await self.page.evaluate('captureCalls'), 0)

    async def test_close_during_status_check_fences_late_idle(self):
        self.release_status.clear()
        await self.go()
        await self.entry.click()
        await self.wait_status_hits(2)
        await self.dialog.locator('[data-stop]').click()
        self.release_status.set()
        await self.page.wait_for_timeout(250)
        self.assertFalse(await self.dialog.is_visible())
        self.assertEqual(await self.page.evaluate('captureCalls'), 0)

    async def test_meeting_starts_while_permission_is_pending(self):
        await self.go()
        await self.page.evaluate("""() => {
          navigator.mediaDevices.getUserMedia = () => new Promise(resolve => {
            window.grant = () => {
              const ctx = new AudioContext({sampleRate:16000});
              window.testMic = ctx.createMediaStreamDestination().stream;
              resolve(testMic);
            };
          });
        }""")
        sockets = []
        self.page.on('websocket', lambda ws: sockets.append(ws.url))
        await self.entry.click()
        await self.page.wait_for_function('!!window.grant', timeout=2000)
        self.running = True
        await self.page.evaluate('grant()')
        await self.wait_hidden(timeout=2000)
        self.assertTrue(await self.page.evaluate("testMic.getTracks().every(t=>t.readyState==='ended')"))
        self.assertEqual(sockets, [])


    def _install_fake_voice_audio(self):
        return self.page.add_init_script("""(() => {
          const NativeAC = window.AudioContext;
          window.__NativeAC = NativeAC;
          window.__voiceCtxs = [];
          window.AudioContext = class {
            constructor() {
              this.state = 'running'; this.currentTime = 0; this.destination = {};
              window.__voiceCtxs.push(this);
            }
            resume() { this.state = 'running'; return Promise.resolve(); }
            close() { this.state = 'closed'; return Promise.resolve(); }
            createMediaStreamSource() { return {connect() { return this; }, disconnect() {}}; }
            createGain() { return {gain:{value:0}, connect(dest) { return dest; }, disconnect() {}}; }
            get audioWorklet() { return {addModule() { return Promise.resolve(); }}; }
          };
          window.AudioWorkletNode = class {
            constructor() { this.port = {onmessage:null, postMessage() {}, close() {}}; }
            connect(dest) { return dest; }
            disconnect() {}
          };
        })();""")

    async def _open_active_session(self):
        await self.page.evaluate("""() => {
          window.__tracks = [];
          window.__micCtxs = [];
          navigator.mediaDevices.getUserMedia = async () => {
            const ctx = new window.__NativeAC();
            window.__micCtxs.push(ctx);
            const dest = ctx.createMediaStreamDestination();
            const osc = ctx.createOscillator();
            osc.frequency.value = 440;
            osc.connect(dest); osc.start();
            window.__micOsc = osc;
            window.__tracks = dest.stream.getTracks();
            return dest.stream;
          };
        }""")
        await self.entry.click()
        await self.status.filter(has_text="正在听").wait_for(timeout=6000)
        self.assertTrue(await self.page.evaluate(
            "window.__tracks.length > 0 && window.__tracks.every(t => t.readyState === 'live')"))
        self.assertTrue(await self.page.evaluate(
            "window.__voiceCtxs.length === 1 && window.__voiceCtxs[0].state === 'running'"))

    async def _assert_private_chat_closed(self):
        await self.page.wait_for_function(
            "window.__tracks.length > 0 && window.__tracks.every(t => t.readyState === 'ended')",
            timeout=2500)
        self.assertFalse(await self.dialog.is_visible())
        self.assertTrue(await self.page.evaluate(
            "window.__voiceCtxs.length > 0 && window.__voiceCtxs.every(c => c.state === 'closed')"),
            "私聊 AudioContext 必须关闭")
        self.assertFalse(await self.entry.is_visible())

    async def test_stage_control_page_hides_private_entry_and_granted_does_not_reopen(self):
        await self.go("?show_control=1")
        await self.page.wait_for_timeout(250)
        self.assertTrue(await self.entry.is_hidden())
        self.assertEqual(self.status_hits, 0)
        self.assertEqual(sum("api/home-chat/access" in url for url in self.paths), 0)
        await self.page.evaluate("dispatchEvent(new Event('kunyu-stage-media-granted'))")
        await self.page.wait_for_timeout(150)
        self.assertTrue(await self.entry.is_hidden())
        await self.page.evaluate("document.getElementById('homeVoiceStart').click()")
        await self.page.wait_for_timeout(200)
        self.assertFalse(await self.dialog.is_visible())
        self.assertEqual(await self.page.evaluate("window.captureCalls"), 0)

    async def test_stage_scenes_standby_and_blackout_close_active_session(self):
        await self._install_fake_voice_audio()
        cases = [
            ("blackout overlay", "document.getElementById('showBlackout').hidden = false"),
            ("holding standby", "document.body.classList.add('guest-standby-on')"),
            ("emergency line", "document.body.classList.add('show-scene-emergency')"),
            ("non-live show scene", "document.body.dataset.showScene = 'blackout'"),
            ("qa card scene", "document.body.dataset.showScene = 'qa_card'"),
        ]
        for name, mutate in cases:
            with self.subTest(case=name):
                await self.go()
                await self._open_active_session()
                await self.page.evaluate(mutate)
                await self._assert_private_chat_closed()

    async def test_mute_and_meeting_state_close_active_session_immediately(self):
        await self._install_fake_voice_audio()
        cases = [
            ("program mute", """() => {
              window.__kunyuViewerAudio = {owner:true, override:false,
                localMuted:false, silent:true};
              dispatchEvent(new Event('kunyu-output-silent-changed'));
            }"""),
            ("local page mute", """() => {
              window.__kunyuViewerAudio = {owner:true, override:false,
                localMuted:true, silent:true};
              dispatchEvent(new Event('kunyu-local-output-changed'));
            }"""),
            ("server mute status", """() => {
              window.ShowAgent = {status: () => ({server_muted:true})};
              dispatchEvent(new Event('kunyu-output-silent-changed'));
            }"""),
            ("meeting running", """() => {
              dispatchEvent(new CustomEvent('kunyu-show-meeting-state',
                {detail:{running:true, state:'discussing'}}));
            }"""),
        ]
        for name, mutate in cases:
            with self.subTest(case=name):
                await self.go()
                await self._open_active_session()
                await self.page.evaluate(mutate)
                await self._assert_private_chat_closed()


if __name__ == "__main__":
    unittest.main()
