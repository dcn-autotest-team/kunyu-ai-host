"""Server/routes/page/WS tests for the external ``capture='app'`` mode.

Everything here is local: fake brains/ASR, an ephemeral aiohttp server and
synthetic audio.  No real meeting service, renderer or sound card is used.
"""
import asyncio
import json
import os
import re
import sys
import threading
import time
import unittest
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from capture_app.capture_app import (CaptureConfig, CapturePipeline,
                                     ReconnectingPcmSocket, build_arg_parser,
                                     config_from_args, resolve_devices)
from capture_app import capture_app as capture_module
from host import runner as runner_mod
from host.audio_capture import ClientAudioSource, FRAME_SAMPLES
from host.runner import HostRunner
from server import host_routes

WEB_DIR = REPO_ROOT / "web"
HOST_HTML = WEB_DIR / "host.html"


def _pcm(samples=FRAME_SAMPLES, value=1000):
    return np.full(samples, value, dtype=np.int16).tobytes()


class FakeASR:
    connected = True
    error = None
    backend = "fake"
    def __init__(self, on_final=None, on_delta=None, on_error=None):
        self.on_final = on_final
    def start(self):
        self.connected = True
    def send_pcm(self, pcm):
        pass
    def finish(self):
        pass
    def close(self):
        pass


class FakeBrain:
    def __init__(self, sessionid, agenda=None, meeting_id=None, event=None,
                 start_at=0):
        self.sessionid = sessionid
        self.agenda = agenda or []
        self.meeting_id = meeting_id
        self.state = "discussing"
        self.floor_v2 = False
        self.floor = None
    def start(self):
        self.state = "discussing"
    def stop(self):
        self.state = "closed"
    def is_speaking(self):
        return False
    def on_final(self, text, *args, **kwargs):
        pass
    def on_delta(self, text, *args, **kwargs):
        pass
    def note_audio_activity(self):
        pass
    def release_speech_worker(self):
        pass
    def status(self):
        return {
            "sessionid": self.sessionid,
            "state": self.state,
            "agenda": self.agenda,
            "current": 0,
            "transcript": [],
            "host_log": [],
            "speaking": False,
            "partial": "",
        }


class RunnerAppCaptureTest(unittest.TestCase):
    def setUp(self):
        self.patches = [
            patch.object(runner_mod, "MeetingHost", FakeBrain),
            patch.object(runner_mod, "_asr_class", lambda: FakeASR),
        ]
        for patcher in self.patches:
            patcher.start()
            self.addCleanup(patcher.stop)
        self.runner = HostRunner()
        self.runner._session_exists = lambda sid: True

    def tearDown(self):
        # ClientAudioSource has no worker thread; drop references without the
        # 1-second ASR finish sleep used by production stop().
        self.runner.source = None
        self.runner.asr = None

    def test_app_capture_starts_client_source(self):
        status = self.runner.start("sid-1", [{"title": "t", "minutes": 1}],
                                   "mic", capture="app")
        self.assertEqual(status["capture"], "app")
        self.assertIsInstance(self.runner.source, ClientAudioSource)
        # 与 browser 同语义：WS 未接入时不算 running，但会话已建立。
        self.assertFalse(status["running"])
        self.assertEqual(status["source_frames"], 0)
        self.runner.source.feed_pcm(_pcm())
        live = self.runner.status()
        self.assertTrue(live["running"])
        self.assertEqual(live["source_frames"], 1)
        self.assertEqual(live["capture"], "app")

    def test_browser_capture_still_works(self):
        status = self.runner.start("sid-2", [{"title": "t", "minutes": 1}],
                                   "mic", capture="browser")
        self.assertEqual(status["capture"], "browser")
        self.assertIsInstance(self.runner.source, ClientAudioSource)
        self.assertFalse(status["running"])
        self.runner.source.feed_pcm(_pcm())
        self.assertTrue(self.runner.status()["running"])

    def test_invalid_capture_is_rejected(self):
        with self.assertRaises(ValueError):
            self.runner.start("sid-3", [{"title": "t", "minutes": 1}],
                              "mic", capture="external")

    def test_app_resume_while_live_keeps_single_session(self):
        status = self.runner.start("sid-4", [{"title": "t", "minutes": 1}],
                                   "mic", capture="app")
        self.runner.source.feed_pcm(_pcm())
        brain = self.runner.brain
        again = self.runner.start("sid-4", [{"title": "other", "minutes": 1}],
                                  "mic", capture="app")
        self.assertIs(self.runner.brain, brain)
        self.assertEqual(again["capture"], "app")
        self.assertTrue(again["running"])
        self.assertEqual(again["sessionid"], "sid-4")

    def test_app_status_disconnect_is_not_running(self):
        self.runner.start("sid-5", [{"title": "t", "minutes": 1}],
                          "mic", capture="app")
        self.runner.source.feed_pcm(_pcm())
        self.assertTrue(self.runner.status()["running"])
        self.runner.disconnect_pcm(self.runner.source)
        down = self.runner.status()
        self.assertFalse(down["running"])
        self.assertEqual(down["capture"], "app")
        self.assertEqual(down["source_rms"], 0.0)


class FakeRunner:
    def __init__(self, capture="app"):
        self.capture = capture
        self.brain = SimpleNamespace(state="discussing")
        self.pcms = []
        self.source = ClientAudioSource(self.pcms.append)
        self.source.start()
        self.status = lambda: {"running": self.source.connected,
                               "capture": self.capture}

    feed_pcm = HostRunner.feed_pcm
    disconnect_pcm = HostRunner.disconnect_pcm


class AudioWsAppTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.runner = FakeRunner()
        patcher = patch.object(host_routes, "runner", self.runner)
        patcher.start()
        self.addCleanup(patcher.stop)
        host_routes._audio_ws_owner["ws"] = None
        app = web.Application()
        app[host_routes._lifecycle_lock] = asyncio.Lock()
        app.router.add_get("/api/host/audio", host_routes.audio_ws)
        self.http = TestClient(TestServer(app))
        await self.http.start_server()
        self.addAsyncCleanup(self.http.close)

    async def test_app_requires_explicit_source_tag(self):
        ws = await self.http.ws_connect("/api/host/audio")
        msg = await ws.receive_json()
        self.assertEqual(msg.get("code"), -1)
        await ws.close()

    async def test_app_rejects_browser_source_tag(self):
        ws = await self.http.ws_connect("/api/host/audio?source=browser")
        msg = await ws.receive_json()
        self.assertEqual(msg.get("code"), -1)
        await ws.close()

    async def test_app_accepts_query_source_and_feeds_pcm(self):
        ws = await self.http.ws_connect("/api/host/audio?source=app")
        await ws.send_bytes(_pcm())
        await asyncio.sleep(0.05)
        self.assertEqual(len(self.runner.pcms), 1)
        self.assertTrue(self.runner.source.connected)
        await ws.close()
        await asyncio.sleep(0.05)
        self.assertFalse(self.runner.source.connected)

    async def test_app_accepts_source_header(self):
        ws = await self.http.ws_connect(
            "/api/host/audio", headers={"X-Capture-Source": "app"})
        await ws.send_bytes(_pcm())
        await asyncio.sleep(0.05)
        self.assertEqual(len(self.runner.pcms), 1)
        await ws.close()

    async def test_browser_default_behavior_unchanged(self):
        self.runner.capture = "browser"
        ws = await self.http.ws_connect("/api/host/audio")
        await ws.send_bytes(_pcm())
        await asyncio.sleep(0.05)
        self.assertEqual(len(self.runner.pcms), 1)
        await ws.close()

    async def test_browser_rejects_app_source_tag(self):
        self.runner.capture = "browser"
        ws = await self.http.ws_connect("/api/host/audio?source=app")
        msg = await ws.receive_json()
        self.assertEqual(msg.get("code"), -1)
        await ws.close()

    async def test_meeting_not_running_rejected(self):
        self.runner.brain = SimpleNamespace(state="closed")
        ws = await self.http.ws_connect("/api/host/audio?source=app")
        msg = await ws.receive_json()
        self.assertEqual(msg.get("code"), -1)
        await ws.close()

    async def test_unknown_capture_mode_rejected(self):
        self.runner.capture = "server"
        ws = await self.http.ws_connect("/api/host/audio?source=app")
        msg = await ws.receive_json()
        self.assertEqual(msg.get("code"), -1)
        await ws.close()

    async def test_takeover_and_disconnect_reset(self):
        ws1 = await self.http.ws_connect("/api/host/audio?source=app")
        await ws1.send_bytes(_pcm(samples=FRAME_SAMPLES // 2))
        await asyncio.sleep(0.05)
        self.assertEqual(len(self.runner.pcms), 0)
        ws2 = await self.http.ws_connect("/api/host/audio?source=app")
        msg = await ws1.receive()
        self.assertIn(msg.type, (web.WSMsgType.CLOSE, web.WSMsgType.CLOSED,
                                 web.WSMsgType.CLOSING))
        # 接管时丢弃旧半帧，新连接必须重新积累 100ms。
        await ws2.send_bytes(_pcm(samples=FRAME_SAMPLES // 2))
        await asyncio.sleep(0.05)
        self.assertEqual(len(self.runner.pcms), 0)
        await ws2.send_bytes(_pcm(samples=FRAME_SAMPLES // 2))
        await asyncio.sleep(0.05)
        self.assertEqual(len(self.runner.pcms), 1)
        self.assertTrue(self.runner.source.connected)
        await ws2.close()
        await asyncio.sleep(0.05)
        self.assertFalse(self.runner.source.connected)
        self.assertEqual(self.runner.source.last_rms, 0.0)

    async def test_old_socket_cannot_feed_new_source(self):
        ws = await self.http.ws_connect("/api/host/audio?source=app")
        old_source = self.runner.source
        new_frames = []
        self.runner.source = ClientAudioSource(new_frames.append)
        self.runner.source.start()
        self.runner.source.feed_pcm(_pcm())
        await ws.send_bytes(_pcm())
        await asyncio.sleep(0.05)
        self.assertEqual(len(new_frames), 1)
        self.assertEqual(old_source.frames, 0)
        await ws.close()


class _LocalWsState:
    def __init__(self):
        self.connects = 0
        self.frames_by_conn = {}
        self.first_close_after_frame = False


async def _local_ws_handler(request):
    state = request.app["state"]
    ws = web.WebSocketResponse()
    await ws.prepare(request)
    state.connects += 1
    conn = state.connects
    try:
        async for msg in ws:
            if msg.type != web.WSMsgType.BINARY:
                continue
            state.frames_by_conn.setdefault(conn, []).append(bytes(msg.data))
            if state.first_close_after_frame and conn == 1:
                await ws.close()
                break
    finally:
        pass
    return ws


class CaptureAppWsIntegrationTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.state = _LocalWsState()
        app = web.Application()
        app["state"] = self.state
        app.router.add_get("/api/host/audio", _local_ws_handler)
        self.http = TestClient(TestServer(app))
        await self.http.start_server()
        self.addAsyncCleanup(self.http.close)
        self.sockets = []

    async def asyncTearDown(self):
        for socket in self.sockets:
            socket.stop()
        await asyncio.sleep(0)

    def _socket(self, **kwargs):
        base = "http://127.0.0.1:%d" % self.http.server.port
        socket = ReconnectingPcmSocket(
            base, backoff_base=0.05, backoff_max=0.2, **kwargs)
        self.sockets.append(socket)
        socket.start()
        return socket

    async def _wait(self, predicate, timeout=4.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if predicate():
                return True
            await asyncio.sleep(0.02)
        return False

    async def test_100ms_frames_are_sent_over_local_ws(self):
        socket = self._socket()
        self.assertTrue(await self._wait(lambda: socket.connected))
        pipeline = CapturePipeline(48000, aec_enabled=False)
        rate = 48000
        tone = (0.2 * np.sin(2 * np.pi * 300 * np.arange(rate * 2) / rate)
                ).astype(np.float32)
        frames = []
        for i in range(0, rate * 2, 960):
            frames.extend(pipeline.feed(tone[i:i + 960], None))
        for pcm in frames:
            socket.send(pcm)
        self.assertGreaterEqual(len(frames), 19)
        self.assertTrue(await self._wait(
            lambda: sum(len(v) for v in self.state.frames_by_conn.values())
            >= len(frames)))
        received = self.state.frames_by_conn[1]
        self.assertEqual(len(received), len(frames))
        for pcm in received:
            self.assertEqual(len(pcm), FRAME_SAMPLES * 2)
        self.assertGreaterEqual(socket.sent_frames, len(frames))

    async def test_reconnects_after_server_drops_connection(self):
        self.state.first_close_after_frame = True
        socket = self._socket()
        self.assertTrue(await self._wait(lambda: socket.connected))
        pipeline = CapturePipeline(48000, aec_enabled=False)
        rate = 48000
        tone = (0.2 * np.sin(2 * np.pi * 300 * np.arange(rate * 2) / rate)
                ).astype(np.float32)
        frames = []
        for i in range(0, rate * 2, 960):
            frames.extend(pipeline.feed(tone[i:i + 960], None))
        for pcm in frames[:12]:
            socket.send(pcm)
            await asyncio.sleep(0.03)
        self.assertTrue(await self._wait(
            lambda: self.state.connects >= 2, timeout=5.0))
        self.assertTrue(await self._wait(
            lambda: bool(self.state.frames_by_conn.get(2)), timeout=5.0))
        self.assertGreaterEqual(socket.reconnects, 1)
        self.assertGreaterEqual(socket.connections, 2)


class DeviceHintTest(unittest.TestCase):
    def test_windows_without_soundcard_explains_install(self):
        with patch.object(capture_module.sys, "platform", "win32"), \
                patch.object(capture_module, "_soundcard_module", lambda: None):
            with self.assertRaisesRegex(RuntimeError, "pip install soundcard"):
                resolve_devices(CaptureConfig())

    def test_non_windows_loopback_error_is_actionable(self):
        with patch.object(capture_module.sys, "platform", "linux"):
            with self.assertRaisesRegex(
                    RuntimeError, "WASAPI loopback.*pip install soundcard"):
                capture_module._resolve_loopback(None, None)

    def test_env_configuration_is_honoured(self):
        with patch.dict(os.environ, {
            "KUNYU_CAPTURE_AEC": "0",
            "KUNYU_CAPTURE_VAD_GATE": "1",
            "KUNYU_CAPTURE_INSECURE": "1",
        }):
            cfg = config_from_args(build_arg_parser().parse_args([]))
        self.assertFalse(cfg.aec)
        self.assertTrue(cfg.vad_gate)
        self.assertTrue(cfg.insecure)

    def test_autostart_flag_is_parsed(self):
        parser = build_arg_parser()
        self.assertTrue(config_from_args(parser.parse_args(["--autostart"])).autostart)
        self.assertFalse(config_from_args(parser.parse_args([])).autostart)


class HostPageAppCaptureStaticTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = HOST_HTML.read_text(encoding="utf-8")
        cls.script = "\n".join(
            re.findall(r"<script[^>]*>(.*?)</script>", cls.html, re.S))

    def test_app_capture_is_opt_in(self):
        self.assertRegex(self.script, r"""APP_CAPTURE_MODE\s*=\s*[^;]*get\(["']capture["']\)[^;]*===\s*["']app["']""")
        # 两个开会入口共用采集选择；不要绑定中间变量名或它在对象中的位置。
        mode = re.search(r"""(\w+)\s*=\s*APP_CAPTURE_MODE\s*\?\s*["']app["']\s*:""", self.script)
        self.assertIsNotNone(mode, "仅显式选择外挂采集时才应使用 app")
        self.assertRegex(self.script, rf"\bcapture\s*:\s*{mode[1]}\b")

    def test_browser_capture_is_guarded_in_app_mode(self):
        start = self.script.index("async function startLoopback(")
        end = self.script.find("\n}\n", start)
        block = self.script[start:end]
        self.assertIn("if (!serverCapture && !APP_CAPTURE_MODE)", block)
        self.assertIn("startBrowserCapture", block)

    def test_event_pack_page_logic_still_present(self):
        # 新基线的 ?event_pack= 舞台/事件包逻辑必须和外挂采集共存。
        self.assertIn("EVENT_PACK_ID", self.script)
        self.assertIn("async function loadEventPack(", self.script)
        self.assertIn("eventPackAgenda()", self.script)
        self.assertIn("event: pack || undefined", self.script)
        self.assertIn("#stage.is-pack-stage", self.html)
        self.assertIn("APP_CAPTURE_MODE", self.script)

    def test_default_capture_expression_still_browser_or_server(self):
        self.assertIn("(serverCapture ? 'server' : 'browser')", self.script)
        self.assertIn("if (payload.capture === 'browser'", self.script)

    def test_oneclick_autostart_page_mode(self):
        self.assertIn("const AUTO_START_MODE", self.script)
        self.assertIn('get("autostart")', self.script)
        self.assertIn("maybeAutoStartMeeting", self.script)
        self.assertIn("startLoopback();", self.script)

    def test_start_demo_launches_autoplay_browser_and_autostart(self):
        demo = (REPO_ROOT / "capture_app" / "start-demo.cmd").read_text(encoding="utf-8")
        self.assertIn("host.html?capture=app&oneclick=1&autostart=1", demo)
        self.assertIn("--autoplay-policy=no-user-gesture-required", demo)
        self.assertIn("--autostart", demo)


PAGE_INIT = r"""
(() => {
  window.__events = [];
  window.__meeting = false;
  window.__appFrames = 0;
  window.__appConnected = false;
  window.__startBody = null;
  window.__wsCount = 0;
  window.__mediaCalls = 0;
  const event = name => window.__events.push(name);
  class FakeMedia {
    getUserMedia() { window.__mediaCalls++; event('mic'); return Promise.reject(new Error('must not be called')); }
    getDisplayMedia() { window.__mediaCalls++; event('display'); return Promise.reject(new Error('must not be called')); }
    enumerateDevices() { window.__mediaCalls++; event('enumerate'); return Promise.resolve([]); }
  }
  Object.defineProperty(navigator, 'mediaDevices', {configurable: true, value: new FakeMedia()});
  class Socket {
    static OPEN = 1;
    constructor(url) { window.__wsCount++; event('ws'); this.readyState = 1; }
    send() { event('ws-send'); }
    close() {}
  }
  window.WebSocket = Socket;
  class FakeAudioCtx {
    constructor() { this.state = 'running'; this.sampleRate = 16000; this.destination = {}; }
    createMediaStreamSource() { return {connect() {}, disconnect() {}}; }
    createScriptProcessor() { return {connect() {}, disconnect() {}, onaudioprocess: null}; }
    createGain() { return {gain: {value: 1}, connect() {}, disconnect() {}}; }
    close() { return Promise.resolve(); }
  }
  window.AudioContext = window.webkitAudioContext = FakeAudioCtx;
  class FakePC extends EventTarget {
    constructor() { super(); this.signalingState = 'stable'; this.connectionState = 'new'; }
    addTransceiver() {}
    createDataChannel() { return {addEventListener() {}, close() {}}; }
    createOffer() { return Promise.resolve({type: 'offer', sdp: 'v=0 fake'}); }
    setLocalDescription() { return Promise.resolve(); }
    setRemoteDescription() { return Promise.resolve(); }
    close() {}
  }
  window.RTCPeerConnection = FakePC;
  const response = (data, status = 200) => new Response(JSON.stringify(data),
    {status, headers: {'Content-Type': 'application/json'}});
  const status = () => ({
    sessionid: window.__meeting ? 'sid-1' : null,
    capture: 'app',
    running: window.__meeting && window.__appConnected,
    source_frames: window.__appFrames,
    source_rms: 0.02,
    mode: 'mic',
    asr_connected: true,
    brain: window.__meeting ? {state: 'discussing', agenda: [], current: 0,
      transcript: [], host_log: [], speaking: false, partial: ''} : null,
  });
  window.fetch = (url, opts = {}) => {
    const target = String(url);
    if (target === '/api/host/status') return Promise.resolve(response({code: 0, data: status()}));
    if (target === '/api/host/start') {
      window.__startBody = JSON.parse(opts.body || '{}');
      event('start');
      window.__meeting = true;
      return Promise.resolve(response({code: 0, data: status()}));
    }
    if (target === '/api/host/devices') {
      return Promise.resolve(response({code: 0, data: [], server_capture: false}));
    }
    return Promise.resolve(response({code: 0, data: {}}));
  };
})();
"""


class HostPageAppCapturePlaywrightTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            import playwright.sync_api  # noqa: F401
        except ImportError as exc:
            raise unittest.SkipTest("playwright not installed") from exc
        cls.server = ThreadingHTTPServer(
            ("127.0.0.1", 0),
            partial(SimpleHTTPRequestHandler, directory=str(WEB_DIR)))
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.url = ("http://127.0.0.1:%d/host.html?capture=app"
                   % cls.server.server_address[1])

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        from playwright.sync_api import sync_playwright
        self.playwright = sync_playwright().start()
        self.browser = self.playwright.chromium.launch(
            headless=True, args=['--no-sandbox'])
        self.page = self.browser.new_page()
        self.page.add_init_script(PAGE_INIT)
        self.errors = []
        self.dialogs = []
        self.page.on('pageerror', lambda e: self.errors.append(str(e)))
        self.page.on('dialog', lambda d: (self.dialogs.append(d.message), d.dismiss()))
        self.page.goto(self.url, wait_until='domcontentloaded')
        self.page.wait_for_timeout(100)
        self.page.evaluate("""() => {
          sessionid = 'sid-1';
          serverCapture = false;
          updateButtons();
        }""")

    def tearDown(self):
        self.browser.close()
        self.playwright.stop()
        self.assertEqual(self.errors, [])

    def test_app_mode_skips_browser_capture_and_shows_external_status(self):
        self.page.click('#btnStart')
        self.page.wait_for_function("window.__meeting && !starting", timeout=5000)
        self.page.wait_for_function(
            "document.getElementById('appCaptureStatus').textContent.includes('未连接')",
            timeout=5000)
        events = self.page.evaluate('window.__events')
        self.assertEqual(events.count('start'), 1)
        self.assertNotIn('display', events)
        self.assertNotIn('mic', events)
        self.assertNotIn('enumerate', events)
        self.assertEqual(self.page.evaluate('window.__wsCount'), 0)
        self.assertEqual(self.page.evaluate('window.__mediaCalls'), 0)
        self.assertIsNone(self.page.evaluate('browserCapture'))
        body = self.page.evaluate('window.__startBody')
        self.assertEqual(body.get('capture'), 'app')
        # 会议已开始但外挂采集器还没连上：不能出现「恢复听会」。
        btn = self.page.locator('#btnStart')
        self.assertEqual(btn.evaluate("el => el.style.display"), "none")
        self.assertNotIn('恢复听会', btn.evaluate("el => el.textContent"))
        self.assertIn('外挂采集：未连接', self.page.locator('#appCaptureStatus').inner_text())
        self.assertIn('外挂采集未连接', self.page.locator('#startHint').inner_text())
        summary = self.page.locator('#soundSummary')
        self.assertIn('等待外挂采集连接', summary.inner_text())

        # 外挂采集器连上后，页面只展示已收帧数/连接状态，按钮仍由外挂程序控制。
        self.page.evaluate("""() => {
          window.__appConnected = true;
          window.__appFrames = 5;
          refreshStatus();
        }""")
        self.page.wait_for_function(
            "document.getElementById('appCaptureStatus').textContent.includes('已连接') "
            "&& document.getElementById('appCaptureStatus').textContent.includes('5 帧')",
            timeout=5000)
        self.assertTrue(self.page.evaluate('inputRunning'))
        self.assertEqual(self.page.locator('#btnStart').evaluate("el => el.style.display"), "none")
        self.assertNotIn('恢复听会', self.page.locator('#btnStart').inner_text())
        # 其余会议按钮/流程保持可用。
        self.assertNotEqual(self.page.locator('#btnInterrupt').evaluate("el => el.style.display"), "none")
        self.assertNotEqual(self.page.locator('#btnStop').evaluate("el => el.style.display"), "none")
        self.assertIn('外挂采集已连接', self.page.locator('#startHint').inner_text())
        self.assertIn('本地采集', summary.inner_text())
        self.assertIn('声音正常', summary.inner_text())
        self.assertEqual(self.page.evaluate('window.__mediaCalls'), 0)
        self.assertEqual(self.page.evaluate('window.__wsCount'), 0)


if __name__ == "__main__":
    unittest.main()
