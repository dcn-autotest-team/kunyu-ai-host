"""Stage playback regressions. Run with python -m unittest discover -s tests -p test_stage_playback_sync.py.

Real Chromium page and media elements; only server signalling/track delivery and
optional browser capabilities are simulated. These are not measurements of
speech/viseme alignment or of the physical projector/sound system.
"""
import os
import threading
import unittest
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

from tests.test_index_webrtc_client import INIT_SCRIPT, WEB_DIR, _playwright_or_skip

# 2026-12-11：`.bigscreen-exit` 与 #bigscreenAudio / #confirmNativeBigscreen 共用，
# 退出大屏的按钮在 .bigscreen-meta 里。
BIGSCREEN_EXIT = ".bigscreen-meta .bigscreen-exit"

# 舞台媒体意外中断后的重连走 RTC 续接通道（POST /api/rtc/stage-resume），
# 静态文件服务器只会回 501，页面会把它当成致命错误直接断开。这里把续接
# 请求接到同一条假 /offer 通道，并回一个属于被续接会话的 answer，让用例
# 验的是“冻结会触发重连”而不是测试服务器能不能处理 POST。
RESUME_INIT_SCRIPT = r"""
(() => {
  const inner = window.fetch;
  window.fetch = (url, opts) => {
    const target = String(url);
    if (target.indexOf('/api/rtc/stage-resume') >= 0) {
      let sid = '';
      try { sid = JSON.parse((opts && opts.body) || '{}').resume || ''; } catch (e) { /* keep '' */ }
      window.__offerRequests.push({ seq: window.__offerRequests.length, at: Date.now(), resume: sid });
      return Promise.resolve(new Response(JSON.stringify({
        type: 'answer', sdp: 'v=0 fake answer', sessionid: sid || 'sid-0'
      }), { status: 200, headers: { 'Content-Type': 'application/json' } }));
    }
    return inner(url, opts);
  };
})();
"""


# Deliver a continuously changing real canvas track + an oscillator-driven
# audio track through the production ontrack handlers, without a renderer/GPU.
TRACKS = r"""
() => {
  const pc = window.__pcs[0];
  const c = document.createElement('canvas');
  c.width = c.height = 48;
  const ctx = c.getContext('2d');
  let frame = 0;
  window.__paint = () => {
    ctx.fillStyle = (++frame % 2) ? 'white' : 'black';
    ctx.fillRect(0, 0, c.width, c.height);
  };
  window.__paint();
  window.__drawing = setInterval(window.__paint, 33);
  const vs = c.captureStream(30);
  const ac = window.__ac = new AudioContext();
  const tone = ac.createOscillator();
  const out = ac.createMediaStreamDestination();
  tone.connect(out); tone.start();
  const send = (track, stream) => {
    const e = new Event('track');
    Object.assign(e, {track, streams: [stream]});
    pc.dispatchEvent(e);
  };
  window.__replaceAudio = () => {
    const target = ac.createMediaStreamDestination();
    tone.connect(target); send(target.stream.getAudioTracks()[0], target.stream);
  };
  send(vs.getVideoTracks()[0], vs);
  send(out.stream.getAudioTracks()[0], out.stream);
  pc.connectionState = 'connected';
  pc.dispatchEvent(new Event('connectionstatechange'));
}
"""


class StagePlaybackSyncTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _playwright_or_skip()
        from playwright.sync_api import sync_playwright
        cls.server = ThreadingHTTPServer(
            ("127.0.0.1", 0), partial(SimpleHTTPRequestHandler, directory=str(WEB_DIR)))
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.addClassCleanup(cls.server.server_close)
        cls.addClassCleanup(cls.server.shutdown)
        cls.pw = sync_playwright().start()
        cls.addClassCleanup(cls.pw.stop)
        opts = {}
        if os.environ.get("KUNYU_CHROMIUM_PATH"):
            opts["executable_path"] = os.environ["KUNYU_CHROMIUM_PATH"]
        cls.browser = cls.pw.chromium.launch(**opts)
        cls.addClassCleanup(cls.browser.close)

    def start_stage(self, setup="", query=""):
        page = self.browser.new_page()
        self.addCleanup(page.close)
        page.add_init_script(INIT_SCRIPT)
        page.add_init_script(RESUME_INIT_SCRIPT)
        if setup:
            page.add_init_script(setup)
        page.goto("http://127.0.0.1:%d/index.html" % self.server.server_port + query, wait_until="domcontentloaded")
        # Show Control 接管时舞台页收起了「开始连接」按钮，媒体仍由同一 start() 建立。
        if page.locator("#btnStart").is_visible():
            page.click("#btnStart")
        else:
            page.evaluate("start()")
        page.wait_for_function("window.__pcs.length && window.__pcs[0].remoteCalls === 1")
        page.evaluate(TRACKS)
        page.wait_for_function("""document.querySelector('#video').getVideoPlaybackQuality().totalVideoFrames > 2
                                  && !document.querySelector('#audio').paused""")
        return page

    def test_fullscreen_take_reaches_audience_not_just_control_state(self):
        page = self.start_stage(query="?show_control=1")
        page.wait_for_function("!!window.ShowAgent")
        state = {"revision": 1, "program": {"scene": "avatar_live"}}
        page.route("**/api/show/state", lambda route: route.fulfill(json={"data": {"state": state}}))
        page.evaluate("ShowAgent.syncNow()")
        page.wait_for_function("ShowAgent.status().applied_revision === 1")
        page.evaluate("void enterBigScreen()")
        page.wait_for_function("!!document.fullscreenElement && !document.getElementById('bigscreen').hidden")
        for i, (scene, layer) in enumerate([("blackout", "showBlackout"), ("qa_card", "showQaCard"),
                                           ("emergency_line", "guestStandby"), ("lower_third", "showLowerThird")], 2):
            state.update(revision=i, program={"scene": scene, "data": {"text": "test", "name": "demo"}})
            page.evaluate("ShowAgent.syncNow()")
            page.wait_for_function("rev => ShowAgent.status().applied_revision === rev", arg=i)
            # A DOM flag alone gives a false green: fullscreen contains only
            # the top-layer subtree. Verify the actual painted surface.
            drawn = page.evaluate("""id => {
                const el = document.getElementById(id), r = el.getBoundingClientRect();
                return !el.hidden && el.contains(document.elementFromPoint(r.x+r.width/2, r.y+r.height/2));
            }""", layer)
            self.assertTrue(drawn, scene + " not visible on the fullscreen output")
        state.update(revision=6, program={"scene": "avatar_live"})
        page.evaluate("ShowAgent.syncNow()")
        page.wait_for_function("ShowAgent.status().applied_revision === 6")
        page.locator(BIGSCREEN_EXIT).click()
        page.wait_for_function("!document.fullscreenElement && document.getElementById('bigscreen').hidden")
        self.assertEqual(len(page.evaluate("window.__offerRequests")), 1)

    def test_transient_transport_recovery_restores_sid_without_new_offer(self):
        page = self.start_stage()
        old_sid = page.evaluate("sessionid")
        self.assertTrue(old_sid)
        for state in ("disconnected", "connected"):
            page.evaluate("""state => {
                const p = window.__pcs[0]; p.connectionState = state;
                p.dispatchEvent(new Event('connectionstatechange'));
            }""", state)
        self.assertEqual(page.evaluate("sessionid"), old_sid)
        self.assertEqual(len(page.evaluate("window.__offerRequests")), 1)

    def test_replacement_track_preserves_stage_volume(self):
        page = self.start_stage()
        page.evaluate("document.getElementById('video').volume = 0.2")
        page.wait_for_function("document.getElementById('audio').volume === 0.2")
        page.evaluate("window.__replaceAudio()")
        self.assertAlmostEqual(page.evaluate("document.getElementById('audio').volume"), 0.2)

    def test_replacement_track_respects_paused_picture(self):
        page = self.start_stage()
        page.evaluate("document.getElementById('video').pause()")
        page.wait_for_function("document.getElementById('audio').paused")
        page.evaluate("window.__replaceAudio()")
        page.wait_for_timeout(250)
        self.assertTrue(page.evaluate("document.getElementById('audio').paused"))
        page.evaluate("document.getElementById('video').play()")
        page.wait_for_function("!document.getElementById('audio').paused", timeout=3000)

    def test_both_director_bridges_see_presented_frame_age(self):
        for mode, name in [(1, "ShowAgent"), (0, "StageControl")]:
            with self.subTest(bridge=name):
                page = self.start_stage(query="?show_control=" + str(mode))
                page.wait_for_function("name => !!window[name]", arg=name)
                page.wait_for_function("""name => {
                    const video=window[name].status().video;
                    return video.last_frame_age_ms !== null && video.last_frame_age_ms < 2500 && !video.stalled;
                }""", arg=name, timeout=4500)
                page.close()

    def test_native_pause_resume_affects_presenter_voice(self):
        page = self.start_stage()
        page.evaluate("document.querySelector('#video').pause()")
        page.wait_for_function("document.querySelector('#audio').paused", timeout=2000)
        page.evaluate("document.querySelector('#video').play()")
        page.wait_for_function("!document.querySelector('#audio').paused", timeout=2000)

    def test_healthy_legacy_video_does_not_reconnect(self):
        page = self.start_stage(
            "Object.defineProperty(HTMLVideoElement.prototype, 'requestVideoFrameCallback',"
            " { value: undefined, configurable:true });")
        page.wait_for_timeout(15000)
        self.assertEqual(len(page.evaluate("window.__offerRequests")), 1)
        self.assertGreater(page.evaluate("document.querySelector('#video').getVideoPlaybackQuality().totalVideoFrames"), 30)

    def test_projector_remains_connected_when_preview_frame_callbacks_stop(self):
        page = self.start_stage(r"""
          const original = HTMLVideoElement.prototype.requestVideoFrameCallback;
          HTMLVideoElement.prototype.requestVideoFrameCallback = function(cb) {
            return original.call(this, (now, metadata) => {
              // Model a compositor which doesn't present the obscured preview.
              if (this.id === 'video' && !document.querySelector('#bigscreen').hidden) return;
              cb(now, metadata);
            });
          };
        """)
        page.evaluate("enterBigScreen()")
        page.wait_for_function("document.querySelector('#bigscreenVideo').getVideoPlaybackQuality().totalVideoFrames > 2")
        page.wait_for_timeout(15000)
        self.assertEqual(len(page.evaluate("window.__offerRequests")), 1)
        self.assertGreater(page.evaluate("document.querySelector('#bigscreenVideo').getVideoPlaybackQuality().totalVideoFrames"), 30)

    def test_real_visible_freeze_still_reconnects(self):
        page = self.start_stage()
        # 冻结看门狗只判“播出中冻结”：先等真实解码帧被观测到再停画（服务端已把
        # 首帧未出画交给 first-frame 票据，不再由 stall 路径接手重拨）。
        page.wait_for_function(
            "() => typeof stageFrameWatch === 'object' && stageFrameWatch !== null"
            " && stageFrameWatch.observed === true", timeout=8000)
        page.evaluate("clearInterval(window.__drawing)")
        page.wait_for_function("window.__offerRequests.length >= 2", timeout=20000)


if __name__ == "__main__":
    unittest.main()

