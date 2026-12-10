"""Check real tab visibility and JPEG playout against an isolated Show Control server.

Stage and console run in two separate browser windows (like a projector screen and
the director laptop) so both stay visible: the console intentionally stops pasting
frames while the stage tab reports itself backgrounded, so a same-window tab would
make the PGM fall back instead of following the stream.  Backgrounded-stage
freeze/fallback is covered by tests/test_console_stage_pause_fallback.py.
"""
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from tests.test_index_webrtc_client import INIT_SCRIPT, _playwright_or_skip
from tests.tools.show_control_gate import IsolatedServer


# Feed deterministic frames independently of the stage compositor (rAF stops in a hidden tab).
START_TRACK = """async () => {
    const track = new MediaStreamTrackGenerator({kind: 'video'});
    const writer = track.writable.getWriter();
    const canvas = document.createElement('canvas');
    canvas.width = canvas.height = 64;
    const ctx = canvas.getContext('2d');
    window.paintSource = color => { ctx.fillStyle = color; };
    const push = async () => {
        ctx.fillRect(0, 0, 64, 64);
        const frame = new VideoFrame(canvas, {timestamp: Math.round(performance.now() * 1000)});
        try { await writer.write(frame); } finally { frame.close(); }
    };
    const pc = window.__pcs[0];
    pc.dispatchEvent(Object.assign(new Event('track'), {track, streams: [new MediaStream([track])]}));
    pc.connectionState = 'connected';
    pc.dispatchEvent(new Event('connectionstatechange'));
    paintSource('red');
    await push();
    setInterval(push, 100);
}"""

# Check decoded PGM pixels, not just an advancing timestamp or a new blob URL.
PGM_COLOR = """channel => {
    const img = document.getElementById('stageFrame');
    if (!img.complete || !img.naturalWidth || !img.checkVisibility({opacityProperty: true})) return false;
    const ctx = document.createElement('canvas').getContext('2d');
    ctx.drawImage(img, 0, 0, 1, 1);
    const rgb = ctx.getImageData(0, 0, 1, 1).data;
    return rgb[channel] > 200 && rgb[(channel+1)%3] < 40 && rgb[(channel+2)%3] < 40;
}"""


class ConsoleBackgroundPreviewTest(unittest.TestCase):
    def test_pgm_follows_hidden_stage_without_refocusing(self):
        _playwright_or_skip()
        from playwright.sync_api import TimeoutError as PlaywrightTimeout, sync_playwright

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        server = IsolatedServer(Path(tmp.name), "monitor", 18031, python=sys.executable)
        self.addCleanup(server.stop)
        ready = server.start()
        self.assertTrue(ready["ok"], ready)

        with sync_playwright() as pw:
            # Default Playwright launch emulates focus even in inactive tabs and disables timer throttling.
            profile = Path(tmp.name) / "chromium"
            args = ["--no-first-run", "--disable-background-networking", "--remote-debugging-port=0"]
            if not os.getenv("DISPLAY"):
                args.append("--headless=new")
            if hasattr(os, "geteuid") and os.geteuid() == 0:
                args.append("--no-sandbox")
            chrome = subprocess.Popen([pw.chromium.executable_path, *args, "--user-data-dir=" + str(profile),
                                       "about:blank"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            self.addCleanup(chrome.wait, timeout=5)
            self.addCleanup(chrome.terminate)
            port_file = profile / "DevToolsActivePort"
            for _ in range(100):
                if port_file.exists() or chrome.poll() is not None:
                    break
                time.sleep(0.05)
            self.assertTrue(port_file.exists(), "test Chromium did not start")
            port = port_file.read_text().splitlines()[0]
            browser = pw.chromium.connect_over_cdp("http://127.0.0.1:" + port, no_defaults=True)
            context = browser.contexts[0]
            stage = context.pages[0]
            stage.add_init_script(INIT_SCRIPT)
            stage.goto(server.base + "/index.html")
            stage.wait_for_function("window.ShowAgent?.status().applied_revision === 0")
            # Show Control 接管时舞台页不再显示「开始连接」，媒体仍由舞台脚本建立；
            # 这里直接调用同一起始动作，验证的是编导台在后台标签页里继续更新 PGM。
            stage.evaluate("start()")
            stage.wait_for_function("window.__pcs[0]?.remoteCalls === 1")
            stage.evaluate(START_TRACK)
            stage.wait_for_function("ShowAgent.status().video.frames >= 6")

            desk_ctx = browser.new_context()
            desk = desk_ctx.new_page()
            desk.goto(server.base + "/console-legacy.html")
            desk.bring_to_front()
            # 独立窗口里舞台页仍可见（真实投屏机与编导机是两台设备）。
            self.assertFalse(stage.evaluate("document.hidden"))
            desk.wait_for_function(PGM_COLOR, arg=0, timeout=5000)
            for color, channel in [("lime", 1), ("blue", 2)]:
                start = time.monotonic()
                stage.evaluate("color => paintSource(color)", color)
                try:
                    desk.wait_for_function(PGM_COLOR, arg=channel, timeout=5000)
                except PlaywrightTimeout:
                    self.fail(f"PGM did not show {color} within 5s while the stage ran in its own window")
                print(f"Stage window → visible PGM ({color}): {time.monotonic()-start:.3f}s")
                self.assertFalse(stage.evaluate("document.hidden"))
            self.assertEqual(stage.evaluate("window.__offerRequests.length"), 1)
            browser.close()
