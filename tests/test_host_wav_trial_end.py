"""#940：WAV 试跑播完后的收尾入口与刷新恢复（真实 host.html + 假路由/假画面）。

复现路径：`/api/host/status` 为 `mode="wav", wav_completed=true, running=false,
brain.state="discussing"`（试跑播完但服务端尚未收尾）时，页面必须：
  - 如实显示「试跑录音已播完 · 可结束并出纪要」，不谎报「本场会议已结束」；
  - 保留可点的「结束并出纪要」，不能把开始/结束/接管按钮全部藏掉；
  - 刷新后同样可直接结束，且结束请求走现有 `/api/host/stop` 收尾；
  - 正常会议 / 试跑播放中的「打断/结束」入口不受影响。

Run:
    venv/bin/python -m unittest tests.test_host_wav_trial_end -v
"""
from __future__ import annotations

import mimetypes
import os
import unittest
from pathlib import Path
from urllib.parse import urlsplit

try:
    from playwright.sync_api import expect, sync_playwright
except ImportError:  # pragma: no cover - optional dependency
    sync_playwright = None

WEB = Path(__file__).resolve().parents[1] / "web"
URL = "http://127.0.0.1:18002/host.html"
SID = "synthetic-wav-sid"

STAGE = r"""(() => {
  class FakeDataChannel {
    addEventListener() {}
    close() {}
  }
  class FakePC extends EventTarget {
    constructor() {
      super();
      this.signalingState = 'stable';
      this.iceGatheringState = 'complete';
      this.connectionState = 'new';
      this.localDescription = null;
      this.remoteDescription = null;
    }
    addTransceiver() {}
    async createOffer() {
      return { type: 'offer', sdp: 'v=0\r\no=fake 1 1 IN IP4 127.0.0.1\r\ns=-\r\nt=0 0\r\n' };
    }
    async setLocalDescription(desc) {
      this.signalingState = 'have-local-offer';
      this.localDescription = desc;
    }
    async setRemoteDescription(desc) {
      this.signalingState = 'stable';
      this.remoteDescription = desc;
      const canvas = document.createElement('canvas');
      canvas.width = 48; canvas.height = 32;
      const ctx = canvas.getContext('2d');
      const stream = canvas.captureStream(15);
      setInterval(() => {
        ctx.fillStyle = 'rgb(' + (Date.now() % 240) + ',120,0)';
        ctx.fillRect(0, 0, 48, 32);
      }, 65);
      const evt = new Event('track');
      evt.track = stream.getVideoTracks()[0];
      evt.streams = [stream];
      this.dispatchEvent(evt);
    }
    createDataChannel() { return new FakeDataChannel(); }
    close() { this.signalingState = 'closed'; this.connectionState = 'closed'; }
  }
  window.RTCPeerConnection = FakePC;
})()"""


@unittest.skipIf(sync_playwright is None, "Playwright required for browser checks")
class HostWavTrialEndTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        options = {"executable_path": os.environ["KUNYU_TEST_CHROMIUM"]} if os.getenv("KUNYU_TEST_CHROMIUM") else {}
        cls.browser = pw.chromium.launch(**options)
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.phase = "wav_end"
        self.stops = []
        self.offers = []
        self.page_errors = []
        self.context = self.browser.new_context(
            viewport={"width": 1440, "height": 1000}, locale="zh-CN", service_workers="block",
        )
        self.addCleanup(self.context.close)
        self.context.route("**/*", self.route)
        self.context.add_init_script(STAGE)
        self.page = self.context.new_page()
        self.addCleanup(self.page.close)
        self.page.set_default_timeout(5000)
        self.page.on("pageerror", lambda e: self.page_errors.append(str(e)))

    def status(self):
        agenda = [{"title": "开场与议程说明", "minutes": 2}]
        base = {
            "running": False, "mode": None, "capture": "server", "sessionid": SID,
            "meeting_id": "synthetic", "wav_completed": False, "source_frames": 0,
            "last_minutes_path": None, "brain": None,
        }
        if self.phase == "idle":
            return base
        if self.phase == "closed":
            return {**base, "last_minutes_path": "/tmp/synthetic-minutes.md",
                    "brain": {"state": "closed", "sessionid": SID, "meeting_id": "synthetic",
                              "agenda": agenda, "current": 0, "transcript": [], "host_log": [],
                              "speaking": False, "minutes_path": "/tmp/synthetic-minutes.md"}}
        if self.phase == "normal":
            return {**base, "running": True, "mode": "loopback",
                    "brain": {"state": "discussing", "sessionid": SID, "meeting_id": "synthetic",
                              "agenda": agenda, "current": 0, "transcript": [], "host_log": [],
                              "speaking": False, "minutes_path": ""}}
        if self.phase == "wav_playing":
            return {**base, "running": True, "mode": "wav", "source_frames": 40,
                    "brain": {"state": "discussing", "sessionid": SID, "meeting_id": "synthetic",
                              "agenda": agenda, "current": 0, "transcript": [], "host_log": [],
                              "speaking": False, "minutes_path": ""}}
        return {**base, "mode": "wav", "wav_completed": True, "source_frames": 120,
                "brain": {"state": "discussing", "sessionid": SID, "meeting_id": "synthetic",
                          "agenda": agenda, "current": 0, "transcript": [], "host_log": [],
                          "speaking": False, "minutes_path": ""}}

    def route(self, route):
        req = route.request
        url = urlsplit(req.url)
        if url.hostname != "127.0.0.1":
            return route.abort()
        if url.path == "/offer":
            self.offers.append(req.post_data_json)
            return route.fulfill(json={"code": 0, "type": "answer", "sdp": "v=0 fake answer",
                                       "sessionid": SID, "audio_owner": True})
        if url.path == "/api/host/status":
            return route.fulfill(json={"code": 0, "data": self.status()})
        if url.path == "/api/host/stop":
            self.stops.append(req.post_data)
            self.phase = "closed"
            return route.fulfill(json={"code": 0, "data": {
                "meeting_id": "synthetic", "sessionid": SID, "running": False}})
        if url.path == "/api/host/minutes":
            return route.fulfill(body="# 会议纪要\n\n- 合成纪要\n", content_type="text/markdown")
        if url.path.startswith("/api/"):
            return route.fulfill(json={"code": 0, "data": {}})
        target = (WEB / url.path.lstrip("/")).resolve()
        if WEB in target.parents and target.is_file():
            mime = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
            return route.fulfill(body=target.read_bytes(), content_type=mime)
        return route.fulfill(status=404, body="")

    def ui(self):
        return self.page.evaluate("""() => {
          const t = id => (document.getElementById(id)?.textContent || '').trim();
          const vis = id => { const e = document.getElementById(id); return !!e && !e.hidden && getComputedStyle(e).display !== 'none' && getComputedStyle(e).visibility !== 'hidden'; };
          return {
            run: t('runStatus'), ai: t('aiStateText'), asr: t('asrText'), sound: t('soundSummary'),
            hint: t('startHint'), badge: t('sessionBadgeText'),
            liveMeeting, wavEnded,
            btnStart: {vis: vis('btnStart'), disabled: !!document.getElementById('btnStart')?.disabled, text: t('btnStart')},
            btnStop: {vis: vis('btnStop'), disabled: !!document.getElementById('btnStop')?.disabled, text: t('btnStop')},
            btnInterrupt: {vis: vis('btnInterrupt')},
            btnTakeover: {vis: vis('btnTakeover')},
            btnMinutes: {vis: vis('btnMinutes')},
            btnConnect: {vis: vis('btnConnect')},
            confirmOpen: document.getElementById('stopConfirmMask')?.classList.contains('is-open') || false,
          };
        }""")

    def open_page(self):
        self.page.goto(URL, wait_until="domcontentloaded")
        self.page.wait_for_function("booted && !statusUnavailable")

    def open_connected(self):
        self.phase = "idle"
        self.open_page()
        self.page.locator("#btnConnect").click()
        expect(self.page.locator("#sessionBadgeText")).to_have_text("画面已连接")
        self.page.wait_for_function("!connecting")

    def stop_and_close(self):
        self.page.locator("#btnStop").click()
        expect(self.page.locator("#stopConfirmMask")).to_have_class("kt-drawer-mask kt-confirm-mask is-open")
        self.page.locator("#stopConfirmOk").click()
        self.page.wait_for_function("document.getElementById('runStatus').textContent.trim() === '本场会议已结束'")

    def test_wav_end_after_refresh_keeps_finish_entry_and_stop_generates_minutes(self):
        self.phase = "wav_end"
        self.open_page()
        expect(self.page.locator("#btnStop")).to_be_visible()
        expect(self.page.locator("#btnStop")).to_be_enabled()
        self.assertIn("结束并出纪要", self.page.locator("#btnStop").inner_text())
        expect(self.page.locator("#runStatus")).to_have_text("试跑录音已播完 · 可结束并出纪要")
        expect(self.page.locator("#startHint")).to_contain_text("试跑录音已播完")
        expect(self.page.locator("#soundSummary")).to_contain_text("试跑录音已播完")
        expect(self.page.locator("#aiStateText")).to_have_text("试跑播完")
        expect(self.page.locator("#btnStart")).to_be_hidden()
        expect(self.page.locator("#btnInterrupt")).to_be_hidden()
        expect(self.page.locator("#btnTakeover")).to_be_hidden()
        st = self.ui()
        self.assertTrue(st["liveMeeting"])
        self.assertTrue(st["wavEnded"])
        self.assertEqual(self.offers, [], "试跑播完后刷新不应自动抢画面/接管")
        self.stop_and_close()
        self.assertEqual(len(self.stops), 1)
        expect(self.page.locator("#btnStop")).to_be_hidden()
        expect(self.page.locator("#btnStart")).to_be_hidden()  # 未连接画面；先连画面再开下一场
        expect(self.page.locator("#btnConnect")).to_be_visible()
        expect(self.page.locator("#btnMinutes")).to_be_visible()
        self.assertEqual(self.page_errors, [])

    def test_manual_connect_during_wav_end_keeps_finish_and_allows_next_meeting(self):
        self.phase = "wav_end"
        self.open_page()
        expect(self.page.locator("#btnStop")).to_be_visible()
        self.page.locator("#btnConnect").click()
        expect(self.page.locator("#sessionBadgeText")).to_have_text("画面已连接")
        self.page.wait_for_function("!connecting")
        expect(self.page.locator("#btnStop")).to_be_visible()
        expect(self.page.locator("#btnStop")).to_be_enabled()
        expect(self.page.locator("#btnTakeover")).to_be_hidden()
        self.stop_and_close()
        expect(self.page.locator("#btnStop")).to_be_hidden()
        expect(self.page.locator("#btnStart")).to_be_visible()
        expect(self.page.locator("#btnStart")).to_be_enabled()
        self.assertIn("开始听会", self.page.locator("#btnStart").inner_text())
        self.assertEqual(self.page_errors, [])

    def test_wav_playing_mid_stop_still_available(self):
        self.open_connected()
        self.phase = "wav_playing"
        self.page.evaluate("refreshStatus()")
        expect(self.page.locator("#btnStop")).to_be_visible()
        expect(self.page.locator("#btnInterrupt")).to_be_visible()
        expect(self.page.locator("#btnStart")).to_be_hidden()
        self.assertFalse(self.ui()["wavEnded"])
        self.stop_and_close()
        self.assertEqual(len(self.stops), 1)
        expect(self.page.locator("#btnStop")).to_be_hidden()

    def test_normal_meeting_stop_path_unchanged(self):
        self.open_connected()
        self.phase = "normal"
        self.page.evaluate("refreshStatus()")
        expect(self.page.locator("#runStatus")).to_have_text("AI 正在主持")
        expect(self.page.locator("#btnStop")).to_be_visible()
        expect(self.page.locator("#btnInterrupt")).to_be_visible()
        expect(self.page.locator("#btnStart")).to_be_hidden()
        self.stop_and_close()
        self.assertEqual(len(self.stops), 1)
        expect(self.page.locator("#btnStop")).to_be_hidden()
        expect(self.page.locator("#btnInterrupt")).to_be_hidden()
        expect(self.page.locator("#btnStart")).to_be_visible()
        expect(self.page.locator("#btnStart")).to_be_enabled()
        self.assertEqual(self.page_errors, [])


if __name__ == "__main__":
    unittest.main()
