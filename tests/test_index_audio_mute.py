"""index.html 原生控制条（静音/音量）桥接回归测试。

舞台页把节目声音放在独立的 #audio 元素上，而带 controls 的 <video> 自己
没有音轨。浏览器原生控制条只改 video.muted/volume，所以：
  - 点原生静音必须落到 #audio；
  - 节目静音/副屏静音/本页静音必须回写 video.muted，图标才显示真实状态。

用真实 Chromium + 合成音视频流验证，不依赖模型和 GPU。
"""
import threading
import unittest
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

WEB_DIR = Path(__file__).resolve().parent.parent / "web"


def _playwright_or_skip():
    try:
        import playwright.sync_api  # noqa: F401
    except Exception as exc:  # pragma: no cover
        raise unittest.SkipTest("playwright not installed") from exc


SETUP_AUDIO_VIDEO = r"""
async () => {
  const audioCtx = new AudioContext();
  await audioCtx.resume();
  const dest = audioCtx.createMediaStreamDestination();
  const osc = audioCtx.createOscillator();
  osc.frequency.value = 440;
  osc.connect(dest);
  osc.start();
  const audio = document.getElementById('audio');
  audio.srcObject = dest.stream;
  await audio.play();

  const canvas = document.createElement('canvas');
  canvas.width = 32;
  canvas.height = 32;
  const c2d = canvas.getContext('2d');
  let tick = 0;
  setInterval(() => {
    tick += 1;
    c2d.fillStyle = tick % 2 ? '#234' : '#432';
    c2d.fillRect(0, 0, 32, 32);
  }, 50);
  const video = document.getElementById('video');
  // 与真实链路一致：视频轨单独一路，video 自己没有音频轨。
  video.srcObject = canvas.captureStream(10);
  await video.play();
  await new Promise(r => setTimeout(r, 150));
  return {playing: !video.paused, muted: video.muted, audioMuted: audio.muted};
}
"""


class IndexAudioMuteTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _playwright_or_skip()
        cls.server = ThreadingHTTPServer(
            ("127.0.0.1", 0),
            partial(SimpleHTTPRequestHandler, directory=str(WEB_DIR)),
        )
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.url = "http://127.0.0.1:%d/index.html?show_control=0" % cls.server.server_address[1]

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def _new_page(self):
        from playwright.sync_api import sync_playwright

        self._pw = sync_playwright().start()
        self._browser = self._pw.chromium.launch(
            headless=True, args=["--autoplay-policy=no-user-gesture-required"]
        )
        page = self._browser.new_page()
        page.goto(self.url)
        page.wait_for_load_state("domcontentloaded")
        return page

    def tearDown(self):
        for name in ("_browser", "_pw"):
            obj = getattr(self, name, None)
            if obj:
                try:
                    obj.stop() if name == "_pw" else obj.close()
                except Exception:
                    pass

    def test_native_mute_and_volume_drive_real_audio(self):
        page = self._new_page()
        state = page.evaluate(SETUP_AUDIO_VIDEO)
        self.assertTrue(state["playing"], state)

        # 点原生“静音”：必须真的把 #audio 静音，并记住这是本页静音。
        page.evaluate("document.getElementById('video').muted = true;")
        page.wait_for_timeout(80)
        muted = page.evaluate("""() => ({
            audioMuted: document.getElementById('audio').muted,
            videoMuted: document.getElementById('video').muted,
            localMuted: !!(window.__kunyuViewerAudio && window.__kunyuViewerAudio.localMuted),
        })""")
        self.assertTrue(muted["audioMuted"], muted)
        self.assertTrue(muted["videoMuted"], muted)
        self.assertTrue(muted["localMuted"], muted)

        # 点原生“取消静音”：声音恢复。
        page.evaluate("document.getElementById('video').muted = false;")
        page.wait_for_timeout(80)
        unmuted = page.evaluate("""() => ({
            audioMuted: document.getElementById('audio').muted,
            localMuted: !!(window.__kunyuViewerAudio && window.__kunyuViewerAudio.localMuted),
        })""")
        self.assertFalse(unmuted["audioMuted"], unmuted)
        self.assertFalse(unmuted["localMuted"], unmuted)

        # 原生音量滑块也要同步到真正的音频元素。
        page.evaluate("document.getElementById('video').volume = 0.25;")
        page.wait_for_timeout(80)
        audio_volume = page.evaluate("document.getElementById('audio').volume")
        self.assertAlmostEqual(audio_volume, 0.25, places=3)

    def test_secondary_screen_can_choose_local_monitoring(self):
        page = self._new_page()
        page.evaluate(SETUP_AUDIO_VIDEO)
        # 待机只保留「开始连接」，播放控制条在连接后才出现
        page.evaluate("updateStatus(true); setVideoEmpty('')")
        page.evaluate("applyViewerState({audio_owner:false})")
        self.assertTrue(page.locator("#audio").evaluate("a => a.muted"))
        listen = page.get_by_role("button", name="开启声音", exact=True)
        self.assertTrue(listen.is_visible(), "a muted secondary screen needs a local listening action")
        page.evaluate("""() => {
          const a=document.querySelector('#audio'), play=a.play;
          a.pause();
          a.play=()=>{ a.play=play; return Promise.reject(new DOMException('blocked', 'NotAllowedError')); };
        }""")
        listen.click()
        page.locator("#offerError").wait_for(state="visible")
        self.assertTrue(listen.is_visible(), "a failed local unlock must remain retryable")
        listen.click()
        listen.wait_for(state="hidden", timeout=3500)  # after the real play() promise resolves
        self.assertTrue(page.locator("#audio").evaluate("a => !a.paused && !a.muted"))
        self.assertTrue(page.evaluate("viewerAudioOverride && !viewerAudioOwner"),
                        "local listening does not take ownership")

    def test_paused_picture_explains_silence_without_restarting(self):
        page = self._new_page()
        page.evaluate(SETUP_AUDIO_VIDEO)
        page.evaluate("document.querySelector('#video').pause()")
        page.wait_for_function("document.querySelector('#audioHint').textContent.includes('画面已暂停')")
        self.assertTrue(page.locator("#audio").evaluate("a => a.paused"))
        self.assertTrue(page.get_by_role("button", name="开启声音", exact=True).is_hidden())
        page.evaluate("document.querySelector('#video').play()")
        page.wait_for_function("!document.querySelector('#audio').paused")
        self.assertNotIn("画面已暂停", page.locator("#audioHint").text_content())

    def test_program_mute_writes_back_to_native_indicator(self):
        page = self._new_page()
        state = page.evaluate(SETUP_AUDIO_VIDEO)
        self.assertTrue(state["playing"], state)

        # 编导台静音：真实声音静音，且原生控制条图标显示“已静音”。
        page.evaluate(
            "window.ShowAgent = {status: () => ({server_muted: true})};"
            "window.applyViewerAudio();"
        )
        page.wait_for_timeout(80)
        program_muted = page.evaluate("""() => ({
            audioMuted: document.getElementById('audio').muted,
            videoMuted: document.getElementById('video').muted,
        })""")
        self.assertTrue(program_muted["audioMuted"], program_muted)
        self.assertTrue(program_muted["videoMuted"], program_muted)

        # 节目静音期间点原生“取消静音”不应真的出声，图标要回到静音。
        page.evaluate("document.getElementById('video').muted = false;")
        page.wait_for_timeout(80)
        still_muted = page.evaluate("""() => ({
            audioMuted: document.getElementById('audio').muted,
            videoMuted: document.getElementById('video').muted,
        })""")
        self.assertTrue(still_muted["audioMuted"], still_muted)
        self.assertTrue(still_muted["videoMuted"], still_muted)

        # 节目恢复后，本页不是被用户静音的，声音自动恢复。
        page.evaluate(
            "delete window.ShowAgent;"
            "document.getElementById('video').muted = false;"
            "window.applyViewerAudio();"
        )
        page.wait_for_timeout(80)
        restored = page.evaluate("document.getElementById('audio').muted")
        self.assertFalse(restored)


if __name__ == "__main__":
    unittest.main()
