"""Issue #908 regressions for big-screen playback and sidebar parsing.

Covers:
  * stage-sidebar safeUrl backslash bypass, ordered-list numbering across pages,
    nested list rendering and quote-wrapped table pagination weight;
  * index.html frame fallback timers/active state cleanup, operator playback
    watch after reconnect, frame fallback first-frame grace/delay warning,
    standalone meeting overlay, audio track binding, switchStageMedia low-band
    audio overlap, display first-frame watcher cleanup and graphic layout class.

No production service is used: Node loads the real stage-sidebar.js, and the
browser tests serve web/ from an ephemeral localhost port with fake RTC/fetch.
"""
import json
import os
import shutil
import subprocess
import threading
import unittest
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WEB_DIR = ROOT / "web"
SIDEBAR_MODULE = WEB_DIR / "assets" / "js" / "stage-sidebar.js"


def _playwright_or_skip():
    try:
        import playwright.sync_api  # noqa: F401
    except Exception as exc:  # pragma: no cover
        raise unittest.SkipTest("playwright not installed") from exc


NODE_CODE = r"""
const S = require(process.env.SIDEBAR_MODULE);
const ORDERED = '1. 第一\n2. 第二\n3. 第三\n4. 第四\n5. 第五';
const NESTED = '1. 甲\n   - 甲一\n   - 甲二\n2. 乙\n   - 乙一\n   - 乙二';
const QUOTED = '> | 项目 | 状态 |\n> | --- | --- |\n> | A | 1 |\n> | B | 2 |\n> | C | 3 |\n> | D | 4 |\n\n后记';
function shape(pages) {
  return pages.map(function (page) {
    return page.map(function (block) {
      const out = {type: block.type};
      if (block.type === 'list') {
        out.start = block.start;
        out.items = (block.items || []).map(function (item) {
          return {
            text: item.text, level: item.level, ordered: item.ordered,
            start: item.start, ordinal: item.ordinal,
          };
        });
      } else if (block.type === 'table') {
        out.rows = (block.rows || []).length;
      } else if (block.type === 'quote') {
        out.nested = (block.blocks || []).map(function (child) {
          return {type: child.type, rows: (child.rows || []).length,
                  items: (child.items || []).length};
        });
      } else if (block.type === 'p') {
        out.text = block.text;
      }
      return out;
    });
  });
}
console.log(JSON.stringify({
  safeUrl: {
    relative: S.safeUrl('/docs/a'),
    protocolRelative: S.safeUrl('//evil.example'),
    backslash: S.safeUrl('/\\evil.com'),
    backslashNested: S.safeUrl('/\\evil.com/path'),
    backslashOnly: S.safeUrl('\\evil.example'),
  },
  orderedPages: shape(S.paginateBlocks(S.parseBlocks(ORDERED),
    {maxRows: 2, maxBlocks: 4, maxListItems: 2})),
  nestedPages: shape(S.paginateBlocks(S.parseBlocks(NESTED),
    {maxRows: 2, maxBlocks: 4, maxListItems: 2})),
  quotedPages: shape(S.paginateBlocks(S.parseBlocks(QUOTED),
    {maxRows: 3, maxBlocks: 4, maxListItems: 3})),
}));
"""


@unittest.skipUnless(shutil.which("node"), "node not installed")
class SidebarIssue908Test(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        env = dict(os.environ, SIDEBAR_MODULE=str(SIDEBAR_MODULE))
        proc = subprocess.run(
            ["node", "-e", NODE_CODE], env=env, capture_output=True, text=True,
            timeout=30,
        )
        if proc.returncode != 0:
            raise AssertionError(proc.stderr)
        cls.data = json.loads(proc.stdout)

    def test_safe_url_rejects_backslash_protocol_relative(self):
        safe = self.data["safeUrl"]
        self.assertEqual(safe["relative"], "/docs/a")
        self.assertEqual(safe["protocolRelative"], "")
        self.assertEqual(safe["backslash"], "")
        self.assertEqual(safe["backslashNested"], "")
        self.assertEqual(safe["backslashOnly"], "")

    def test_ordered_list_keeps_numbering_across_pages(self):
        pages = self.data["orderedPages"]
        self.assertEqual(len(pages), 3)
        self.assertEqual([p[0]["start"] for p in pages], [1, 3, 5])
        self.assertEqual(
            [[i["text"] for i in p[0]["items"]] for p in pages],
            [["第一", "第二"], ["第三", "第四"], ["第五"]],
        )

    def test_nested_list_page_metadata_keeps_levels_and_number(self):
        pages = self.data["nestedPages"]
        self.assertEqual(len(pages), 3)
        page1 = pages[1][0]
        self.assertEqual([i["text"] for i in page1["items"]], ["甲二", "乙"])
        self.assertEqual([i["level"] for i in page1["items"]], [1, 0])
        self.assertEqual(page1["start"], 2)

    def test_quote_table_page_weight_uses_nested_rows(self):
        pages = self.data["quotedPages"]
        # maxRows=3: the quote wrapping the 3-row table page fills a page;
        # the remaining 1-row quote page can share the next page with 后记.
        self.assertEqual(len(pages), 2)
        self.assertEqual(pages[0], [{
            "type": "quote",
            "nested": [{"type": "table", "rows": 3, "items": 0}],
        }])
        self.assertEqual([block["type"] for block in pages[1]], ["quote", "p"])


INIT_SCRIPT = r"""
(() => {
  const RealResponse = window.Response;
  const realFetch = window.fetch.bind(window);
  window.__pcs = [];
  window.__dcs = [];
  window.__testShowState = window.__testShowState || null;

  const json = (payload, headers) => new RealResponse(JSON.stringify(payload), {
    status: 200,
    headers: Object.assign({ 'Content-Type': 'application/json' }, headers || {}),
  });

  class FakeDataChannel extends EventTarget {
    constructor() {
      super();
      this.label = 'chat';
      window.__dcs.push(this);
    }
    close() {}
    emit(payload) {
      this.dispatchEvent(new MessageEvent('message', {
        data: JSON.stringify(payload),
      }));
    }
  }

  class FakePC extends EventTarget {
    constructor(config) {
      super();
      this.config = config;
      this.signalingState = 'stable';
      this.iceGatheringState = 'complete';
      this.connectionState = 'new';
      this.localDescription = null;
      window.__pcs.push(this);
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
    }
    createDataChannel() { return new FakeDataChannel(); }
    async getStats() { return new Map(); }
    close() {
      this.signalingState = 'closed';
      this.connectionState = 'closed';
    }
    setConnectionState(state) {
      this.connectionState = state;
      this.dispatchEvent(new Event('connectionstatechange'));
    }
  }
  window.RTCPeerConnection = FakePC;

  window.fetch = (url, opts) => {
    const target = String(url);
    if (target === '/offer') {
      return Promise.resolve(json({
        type: 'answer', sdp: 'v=0 fake answer', sessionid: 'sid-0',
      }));
    }
    if (target === '/api/show/state') {
      return Promise.resolve(json({
        code: 0,
        data: window.__testShowState || {
          meeting: null, program: { scene: 'avatar_live' },
          stage: {}, avatar: {},
        },
      }));
    }
    if (target === '/api/avatar') {
      return Promise.resolve(json({ code: 0, data: { avatars: [] } }));
    }
    if (target === '/api/programme') {
      return Promise.resolve(json({ code: 0, data: { voice: '' } }));
    }
    if (target === '/api/host/status') {
      return Promise.resolve(json({ code: 0, data: { brain: null } }));
    }
    if (target === '/api/meeting/list') {
      return Promise.resolve(json({ code: 0, data: { meetings: [] } }));
    }
    if (target.startsWith('/api/show/frame')) {
      if (window.__framePending) return new Promise(() => {});
      return realFetch(url, opts);
    }
    return realFetch(url, opts);
  };
})();
"""

FALLBACK_SETUP = r"""
() => {
  window.__framePending = true;
  window.WebSocket = class {
    constructor() {}
    close() {}
    send() {}
  };
}
"""

CAPTURE_TIMER = r"""
() => {
  window.__capturedTimers = new Map();
  const realSet = window.setTimeout.bind(window);
  const realClear = window.clearTimeout.bind(window);
  let nextId = 900000;
  window.setTimeout = (fn, ms, ...args) => {
    if (ms >= 8000) {
      const id = ++nextId;
      window.__capturedTimers.set(id, { fn, ms });
      return id;
    }
    return realSet(fn, ms, ...args);
  };
  window.clearTimeout = (id) => {
    window.__capturedTimers.delete(id);
    return realClear(id);
  };
  window.__fireCaptured = (ms) => {
    const entries = [...window.__capturedTimers.entries()]
      .filter(([, timer]) => timer.ms === ms);
    entries.forEach(([id]) => window.__capturedTimers.delete(id));
    entries.forEach(([, timer]) => timer.fn());
  };
}
"""

SPEED_WATCH = r"""
() => {
  const realSet = window.setTimeout.bind(window);
  window.setTimeout = (fn, ms, ...args) =>
    realSet(fn, ms === 1500 ? 100 : ms, ...args);
}
"""


class Quiet(SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


class StageIssue908BrowserTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _playwright_or_skip()
        cls.server = ThreadingHTTPServer(
            ("127.0.0.1", 0),
            partial(Quiet, directory=str(WEB_DIR)),
        )
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base_url = "http://127.0.0.1:%d" % cls.server.server_address[1]
        from playwright.sync_api import sync_playwright
        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch(
            headless=True,
            args=["--no-sandbox", "--autoplay-policy=no-user-gesture-required"],
        )

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()
        cls.server.shutdown()
        cls.server.server_close()

    def open_page(self, query="?show_control=0"):
        page = self.browser.new_page(viewport={"width": 1280, "height": 800})
        self.addCleanup(page.close)
        errors = []
        page.on("pageerror", lambda err: errors.append(str(err)))
        page.errors = errors
        page.add_init_script(INIT_SCRIPT)
        page.goto(self.base_url + "/index.html" + query, wait_until="domcontentloaded")
        return page

    def play_canvas_video(self, page):
        page.evaluate(
            """async () => {
                const canvas = document.createElement('canvas');
                canvas.width = 320;
                canvas.height = 180;
                const ctx = canvas.getContext('2d');
                const stream = canvas.captureStream(15);
                let n = 0;
                window.__paintTimer = setInterval(() => {
                    ctx.fillStyle = ++n % 2 ? '#234' : '#432';
                    ctx.fillRect(0, 0, canvas.width, canvas.height);
                }, 60);
                const video = document.getElementById('video');
                video.muted = true;
                video.srcObject = stream;
                await video.play();
            }"""
        )
        page.wait_for_function(
            "video.readyState >= 2 && video.videoWidth === 320"
            " && video.currentTime > 0.12"
        )

    # ── item 1: frameFallback startTimer / active cleanup ──────────────
    def test_opening_timer_and_active_fallback_are_stopped_by_standby_fail_stop(self):
        for action in ("restoreAudienceStandby()", "failOpening('boom')", "stop()"):
            with self.subTest(action=action):
                page = self.open_page()
                page.evaluate(FALLBACK_SETUP)
                page.evaluate(CAPTURE_TIMER)
                page.evaluate("beginOpening()")
                page.evaluate(action)
                page.evaluate("window.__fireCaptured(8000)")
                state = page.evaluate(
                    """() => ({
                        fallback: window.__kunyuFrameFallback.active,
                        lowAudio: _lowAudio.active,
                        timers: window.__capturedTimers.size,
                    })"""
                )
                self.assertEqual(state, {"fallback": False, "lowAudio": False, "timers": 0})

                page.evaluate("startFrameFallback()")
                self.assertTrue(page.evaluate("window.__kunyuFrameFallback.active"))
                page.evaluate(action)
                state = page.evaluate(
                    """() => ({
                        fallback: window.__kunyuFrameFallback.active,
                        lowAudio: _lowAudio.active,
                    })"""
                )
                self.assertEqual(state, {"fallback": False, "lowAudio": False})
                self.assertEqual(page.errors, [])

    # ── item 2: operator watch after reconnect / freeze detection ──────
    def _connected_playing_stage(self, page):
        page.evaluate(SPEED_WATCH)
        page.evaluate("start()")
        page.wait_for_function("window.__pcs.length === 1 && sessionid === 'sid-0'")
        page.evaluate("window.__pcs[0].setConnectionState('connected')")
        page.wait_for_function("connState === 'connected'")
        self.play_canvas_video(page)

    def test_operator_watch_is_cancelled_when_connection_recovers(self):
        page = self.open_page()
        self._connected_playing_stage(page)
        page.evaluate("window.__pcs[0].setConnectionState('disconnected')")
        page.evaluate("window.__pcs[0].setConnectionState('connected')")
        page.evaluate("document.getElementById('video').pause()")
        page.wait_for_timeout(350)
        state = page.evaluate(
            "({conn: connState, sid: sessionid, pc: window.__pcs.length})"
        )
        self.assertEqual(state, {"conn": "connected", "sid": "sid-0", "pc": 1})
        self.assertEqual(page.errors, [])

    def test_operator_watch_tracks_current_time_and_detects_freeze(self):
        page = self.open_page()
        self._connected_playing_stage(page)
        page.evaluate(
            """() => {
                const video = document.getElementById('video');
                window.__ct = 0.1;
                Object.defineProperty(video, 'currentTime', {
                    configurable: true,
                    get: () => window.__ct,
                    set: () => {},
                });
            }"""
        )
        page.evaluate("window.__pcs[0].setConnectionState('disconnected')")
        page.evaluate("window.__ct = 0.5")
        page.wait_for_timeout(350)
        state = page.evaluate("({conn: connState, sid: sessionid})")
        self.assertEqual(state, {"conn": "idle", "sid": None})
        self.assertEqual(page.errors, [])

    # ── item 3: frameFallback first-frame grace and delay threshold ────
    def test_frame_fallback_survives_first_500ms_without_first_frame(self):
        page = self.open_page()
        page.evaluate(FALLBACK_SETUP)
        page.evaluate("startFrameFallback()")
        page.wait_for_timeout(700)
        state = page.evaluate(
            """() => ({
                active: window.__kunyuFrameFallback.active,
                badge: document.getElementById('frameFallbackBadge')?.textContent || '',
            })"""
        )
        self.assertTrue(state["active"], state)
        self.assertNotIn("不可用", state["badge"])
        self.assertEqual(page.errors, [])

    def test_frame_fallback_shows_delay_warning_before_stopping(self):
        page = self.open_page()
        page.evaluate(FALLBACK_SETUP)
        page.evaluate(
            """() => {
                const realNow = performance.now.bind(performance);
                performance.now = () => realNow() + 10000;
            }"""
        )
        page.evaluate("startFrameFallback()")
        page.wait_for_timeout(650)
        page.evaluate(
            """() => {
                _frameFallback.lastFrameAt = performance.now() - 3500;
                updateFrameBadge();
            }"""
        )
        badge = page.evaluate(
            "document.getElementById('frameFallbackBadge').textContent"
        )
        self.assertIn("画面延迟", badge)
        page.wait_for_timeout(550)
        self.assertTrue(page.evaluate("window.__kunyuFrameFallback.active"))
        page.evaluate("_frameFallback.lastFrameAt = performance.now() - 6000")
        page.wait_for_timeout(550)
        self.assertFalse(page.evaluate("window.__kunyuFrameFallback.active"))
        self.assertEqual(page.errors, [])

    # ── item 4: standalone mode overlay does not clear subtitles/inert ──
    def test_standalone_overlay_leaves_subtitles_and_page_alone(self):
        page = self.open_page()
        self.assertTrue(page.evaluate("window.__kunyuStandalone === true"))
        page.evaluate(
            """() => {
                window.__testShowState = {
                    meeting: { running: false, state: 'idle' },
                    program: { scene: 'avatar_live' }, stage: {}, avatar: {},
                };
                showSubtitleCue('独立模式字幕', '小泰');
            }"""
        )
        page.wait_for_timeout(1800)
        state = page.evaluate(
            """() => ({
                text: document.getElementById('vcLine').textContent,
                show: document.getElementById('videoCaption').classList.contains('show'),
                overlayHidden: document.getElementById('meetingPhaseOverlay').hidden,
            })"""
        )
        self.assertIn("独立模式字幕", state["text"], state)
        self.assertTrue(state["show"], state)
        self.assertTrue(state["overlayHidden"], state)
        self.assertEqual(page.errors, [])

    def test_standalone_overlay_ignores_historical_closed_state(self):
        page = self.open_page()
        self.assertTrue(page.evaluate("window.__kunyuStandalone === true"))
        inert_before = page.evaluate("document.querySelectorAll('[inert]').length")
        page.evaluate(
            """() => {
                const now = Date.now();
                window.__testShowState = {
                    meeting: {
                        running: false, state: 'closed', phase: 'closed',
                        started_at: now - 60000, ended_at: now, title: '历史会议',
                    },
                    program: { scene: 'avatar_live' }, stage: {}, avatar: {},
                };
            }"""
        )
        page.wait_for_timeout(1800)
        state = page.evaluate(
            """() => ({
                overlayHidden: document.getElementById('meetingPhaseOverlay').hidden,
                closedClass: document.body.classList.contains('meeting-phase-closed'),
                inerted: document.querySelectorAll('[inert]').length,
                headerInert: document.querySelector('body > .site-header')?.inert === true,
                mainInert: document.querySelector('body > main.page')?.inert === true,
            })"""
        )
        self.assertEqual(
            state,
            {
                "overlayHidden": True,
                "closedClass": False,
                "inerted": inert_before,
                "headerInert": False,
                "mainInert": False,
            },
        )
        self.assertEqual(page.errors, [])

    # ── item 5: start() audio track binding ────────────────────────────
    def test_audio_track_only_uses_event_track_and_mixed_stream_excludes_video(self):
        page = self.open_page()
        page.evaluate("start()")
        page.wait_for_function("window.__pcs.length === 1 && sessionid === 'sid-0'")

        # track-only renegotiation: evt.streams is empty.
        page.evaluate(
            """async () => {
                const ctx = new AudioContext();
                await ctx.resume().catch(() => {});
                const dest = ctx.createMediaStreamDestination();
                const osc = ctx.createOscillator();
                osc.connect(dest);
                osc.start();
                window.__audioTrack = dest.stream.getAudioTracks()[0];
                const evt = new Event('track');
                evt.track = window.__audioTrack;
                evt.streams = [];
                window.__pcs[0].dispatchEvent(evt);
            }"""
        )
        state = page.evaluate(
            """() => {
                const stream = document.getElementById('audio').srcObject;
                return {
                    isStream: stream instanceof MediaStream,
                    audio: stream ? stream.getAudioTracks().length : -1,
                    video: stream ? stream.getVideoTracks().length : -1,
                    id: stream && stream.getAudioTracks()[0]
                        ? stream.getAudioTracks()[0].id : '',
                    want: window.__audioTrack.id,
                };
            }"""
        )
        self.assertTrue(state["isStream"], state)
        self.assertEqual(state["audio"], 1, state)
        self.assertEqual(state["video"], 0, state)
        self.assertEqual(state["id"], state["want"], state)

        # Event without streams must not throw.
        page.evaluate(
            """() => {
                const evt = new Event('track');
                evt.track = window.__audioTrack;
                window.__pcs[0].dispatchEvent(evt);
            }"""
        )
        self.assertEqual(page.errors, [])

        # A reused mixed stream must not attach its video track to #audio.
        page.evaluate(
            """() => {
                const canvas = document.createElement('canvas');
                canvas.width = 16; canvas.height = 16;
                const videoTrack = canvas.captureStream(1).getVideoTracks()[0];
                window.__mixedStream = new MediaStream([videoTrack, window.__audioTrack]);
                const evt = new Event('track');
                evt.track = window.__audioTrack;
                evt.streams = [window.__mixedStream];
                window.__pcs[0].dispatchEvent(evt);
            }"""
        )
        mixed = page.evaluate(
            """() => {
                const stream = document.getElementById('audio').srcObject;
                return {
                    audio: stream ? stream.getAudioTracks().length : -1,
                    video: stream ? stream.getVideoTracks().length : -1,
                };
            }"""
        )
        self.assertEqual(mixed, {"audio": 1, "video": 0})
        self.assertEqual(page.errors, [])

    # ── item 6: switchStageMedia audio branch stops low-band audio ─────
    def test_switch_stage_media_audio_track_stops_low_audio(self):
        page = self.open_page()
        page.evaluate(
            """() => {
                window.ShowAgent = {
                    mediaAvailable: () => true,
                    supportsMediaResume: true,
                    mediaTicket: async () => 'fixture-ticket',
                };
                window.KunyuStageMedia = {
                    supported: () => true,
                    hasTurn: () => false,
                    open(opts) {
                        window.__stageLink = opts;
                        return { close() {}, transport: 'https' };
                    },
                };
                pc = null;
                connectSeq = 0;
                manualDisconnect = false;
                _lowAudio.active = true;
                _lowAudio.connected = true;
            }"""
        )
        page.evaluate("switchStageMedia(connectSeq, null)")
        page.evaluate(
            """async () => {
                const ctx = new AudioContext();
                await ctx.resume().catch(() => {});
                const dest = ctx.createMediaStreamDestination();
                const osc = ctx.createOscillator();
                osc.connect(dest);
                osc.start();
                window.__switchTrackCtx = ctx;
                window.__stageLink.onTrack(dest.stream.getAudioTracks()[0]);
            }"""
        )
        state = page.evaluate(
            """() => ({
                lowActive: _lowAudio.active,
                lowConnected: _lowAudio.connected,
                audioAttached: !!document.getElementById('audio').srcObject,
            })"""
        )
        self.assertEqual(
            state, {"lowActive": False, "lowConnected": False, "audioAttached": True}
        )
        self.assertEqual(page.errors, [])

    # ── item 7: watchDisplayFirstFrame cleanup + remote stream ─────────
    def test_watch_display_first_frame_cleans_listeners_and_records_stream(self):
        page = self.open_page()
        state = page.evaluate(
            """() => {
                const video = document.getElementById('video');
                const added = [], removed = [], cancelled = [];
                const add = video.addEventListener.bind(video);
                const remove = video.removeEventListener.bind(video);
                video.addEventListener = (type, fn, opts) => {
                    added.push(type);
                    return add(type, fn, opts);
                };
                video.removeEventListener = (type, fn, opts) => {
                    removed.push(type);
                    return remove(type, fn, opts);
                };
                video.requestVideoFrameCallback = () => 77;
                video.cancelVideoFrameCallback = (id) => { cancelled.push(id); };
                const stream = new MediaStream();
                displayPc = {};
                displayGen = 5;
                _remoteVideoStream = null;
                clearFirstFrameWatch();
                watchDisplayFirstFrame(displayPc, 5, stream);
                const afterWatch = {
                    remote: _remoteVideoStream === stream,
                    hasCleanup: typeof _removeFirstFrameWatch === 'function',
                };
                clearFirstFrameWatch();
                return {
                    afterWatch,
                    added,
                    removed,
                    cancelled,
                    cleanup: _removeFirstFrameWatch,
                };
            }"""
        )
        self.assertTrue(state["afterWatch"]["remote"], state)
        self.assertTrue(state["afterWatch"]["hasCleanup"], state)
        self.assertEqual(sorted(state["added"]), ["loadeddata", "playing", "resize", "timeupdate"])
        self.assertEqual(sorted(state["removed"]), sorted(state["added"]))
        self.assertEqual(state["cancelled"], [77])
        self.assertIsNone(state["cleanup"])
        self.assertEqual(page.errors, [])

    # ── item 8: setStageGraphicLayout class mapping ────────────────────
    def test_stage_graphic_layout_uses_defined_graphic_over_class(self):
        page = self.open_page()
        state = page.evaluate(
            """() => {
                const frame = document.getElementById('videoFrame');
                const big = document.querySelector('.bigscreen-video-wrap');
                const snapshot = () => ({
                    frame: [...frame.classList],
                    big: big ? [...big.classList] : [],
                });
                setStageGraphicLayout(true, 'over_shoulder');
                const on = snapshot();
                setStageGraphicLayout(false);
                const off = snapshot();
                setStageGraphicLayout(true);
                const fallback = snapshot();
                setStageGraphicLayout(false);
                return { on, off, fallback };
            }"""
        )
        for key in ("on", "fallback"):
            self.assertIn("graphic-over", state[key]["frame"], state)
            self.assertNotIn("graphic-over_shoulder", state[key]["frame"], state)
            if state[key]["big"]:
                self.assertIn("graphic-over", state[key]["big"], state)
        self.assertNotIn("graphic-over", state["off"]["frame"], state)
        self.assertNotIn("graphic-over_shoulder", state["off"]["frame"], state)
        if state["off"]["big"]:
            self.assertNotIn("graphic-over", state["off"]["big"], state)
        self.assertEqual(page.errors, [])

    # ── item 9: rendered nested-list page keeps indentation/numbering ──
    def test_sidebar_nested_list_pages_keep_indent_and_sequence(self):
        page = self.open_page()
        state = page.evaluate(
            """() => {
                const lib = window.KunyuStageSidebar;
                const blocks = lib.parseBlocks(
                    '1. 甲\\n   - 甲一\\n   - 甲二\\n2. 乙\\n   - 乙一\\n   - 乙二');
                const pages = lib.paginateBlocks(blocks,
                    {maxRows: 2, maxBlocks: 4, maxListItems: 2});
                const root = document.createElement('div');
                root.innerHTML = '<span data-ss-kind></span>'
                    + '<div data-ss-body></div><span data-ss-cites></span>';
                document.body.appendChild(root);
                const shapes = pages.map((pageBlocks) => {
                    lib.renderInto(root, pageBlocks, '资料', [], {silent: true});
                    const body = root.querySelector('[data-ss-body]');
                    const list = body.querySelector('.ss-list');
                    return {
                        tag: list ? list.tagName : '',
                        start: list ? list.getAttribute('start') : null,
                        directItems: Array.from(body.querySelectorAll('.ss-list > li'))
                            .map((li) => li.textContent),
                        nestedLists: body.querySelectorAll('.ss-list .ss-list').length,
                        continuation: body.querySelectorAll('.ss-continuation').length,
                        allText: body.textContent,
                    };
                });
                root.remove();
                return shapes;
            }"""
        )
        self.assertEqual(len(state), 3, state)
        # Page 1: 甲 + nested 甲一.
        self.assertEqual(state[0]["tag"], "OL")
        self.assertEqual(state[0]["nestedLists"], 1)
        self.assertIn("甲一", state[0]["allText"])
        # Page 2: leading nested 甲二 must stay indented; 乙 continues at 2.
        self.assertEqual(state[1]["tag"], "OL")
        self.assertEqual(state[1]["start"], "2")
        self.assertGreaterEqual(state[1]["nestedLists"], 1)
        self.assertIn("甲二", state[1]["allText"])
        self.assertIn("乙", state[1]["directItems"])
        # Page 3: two nested children remain inside a nested list, not root.
        self.assertEqual(state[2]["nestedLists"], 1)
        self.assertIn("乙一", state[2]["allText"])
        self.assertIn("乙二", state[2]["allText"])
        self.assertEqual(page.errors, [])


if __name__ == "__main__":
    unittest.main()
