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

from test_index_webrtc_client import INIT_SCRIPT, WEB_DIR, _playwright_or_skip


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

    def start_stage(self, setup=""):
        page = self.browser.new_page()
        self.addCleanup(page.close)
        page.add_init_script(INIT_SCRIPT)
        if setup:
            page.add_init_script(setup)
        page.goto("http://127.0.0.1:%d/index.html" % self.server.server_port, wait_until="domcontentloaded")
        page.click("#btnStart")
        page.wait_for_function("window.__pcs.length && window.__pcs[0].remoteCalls === 1")
        page.evaluate(TRACKS)
        page.wait_for_function("""document.querySelector('#video').getVideoPlaybackQuality().totalVideoFrames > 2
                                  && !document.querySelector('#audio').paused""")
        return page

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
        page.evaluate("clearInterval(window.__drawing)")
        page.wait_for_function("window.__offerRequests.length >= 2", timeout=20000)


if __name__ == "__main__":
    unittest.main()

