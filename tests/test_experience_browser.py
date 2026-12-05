"""隔离的页面回归。可单独运行 BrowserCompatibilityTest 或 BrowserTargetTest。

KUNYU_EXPERIENCE_SOURCE_ROOT 可指定静态源码树，默认使用本文件所在仓库。
"""

import os
import re
import threading
import unittest
from collections import Counter
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright


PAGES = {
    "/": "web/index.html",
    "/index.html": "web/index.html",
    "/host.html": "web/host.html",
    "/event/console.html": "event_host/web/console.html",
    "/favicon.ico": "web/assets/kutai-logo.png",
}
PACK_ID = "experience-browser-test"
AVATAR_ID = "experience-mock-avatar"
HOST_FINAL = "接下来进入第二项议程。"
ROOM_FINAL = "这是会场转写的完整句子。"
ROOM_PARTIAL = "这是会场转写的中间结果"
AGENDA = [
    {"title": "项目进展", "minutes": 10, "start_at": "09:00", "speaker": "张伟",
     "speaker_title": "项目负责人", "status": "active"},
    {"title": "风险确认", "minutes": 15, "start_at": "09:10", "status": "pending"},
]
PACK = {
    "id": PACK_ID, "meeting_id": PACK_ID, "title": "浏览器隔离测试会议", "agenda": AGENDA,
    "stage": {"captions": "host_only", "show_event_title": True, "show_speaker": True,
              "show_next": True, "show_countdown": True},
}
READ_MOCKS = {
    "/api/avatar": {"avatars": [{"avatar_id": AVATAR_ID, "status": "completed"}]},
    "/api/event/packs": {"items": [PACK]},
    "/api/event/health": {"checks": [{"name": "render", "ok": True}, {"name": "llm", "ok": True}]},
    "/api/host/devices": [],
    "/api/host/voices": {"voices": ["zh_female_ref1"], "uploaded_voices": []},
    "/api/kb/status": {"ready": False},
}


def _meeting():
    return {
        "state": "discussing", "current": 0, "agenda": AGENDA, "item_remaining_sec": 45,
        "next": {"index": 1, **AGENDA[1]}, "transcript": [], "host_log": [],
        "partial": "", "speaking": False,
    }


def _static_path(path):
    return path in PAGES or path == "/baseline/player.js" or path.startswith(("/assets/", "/vendor/"))


class _StaticFiles(SimpleHTTPRequestHandler):
    def translate_path(self, url):
        path = urlsplit(url).path
        if path in PAGES:
            return str(Path(self.directory) / PAGES[path])
        return super().translate_path("/web" + path)

    def send_head(self):
        url = urlsplit(self.path)
        local_address = f"127.0.0.1:{self.server.server_port}"
        if (url.scheme or url.netloc) and (url.scheme, url.netloc) != ("http", local_address):
            self.send_error(403)
            return None
        branch = "event_host/web" if url.path.startswith("/event/") else "web"
        file = Path(self.translate_path(self.path)).resolve()
        if not _static_path(url.path) or not file.is_relative_to(Path(self.directory) / branch) or not file.is_file():
            self.send_error(404)
            return None
        return super().send_head()

    def log_message(self, *args):
        pass


FAKE_MEDIA = """
(() => {
    const mock = window.__experienceMock = {peers: 0, capture: [], channel: null};
    for (const name of ['getUserMedia', 'getDisplayMedia']) {
        if (navigator.mediaDevices) navigator.mediaDevices[name] = () => {
            mock.capture.push(name);
            return Promise.reject(new DOMException('Test capture is disabled', 'NotAllowedError'));
        };
    }
    class Channel extends EventTarget {
        readyState = 'open';
        emit(payload) {
            const message = new MessageEvent('message', {data: JSON.stringify(payload)});
            this.onmessage?.(message);
            this.dispatchEvent(message);
        }
        close() { this.readyState = 'closed'; }
    }
    class Peer extends EventTarget {
        constructor() {
            super();
            mock.peers++;
            this.signalingState = 'stable';
            this.iceGatheringState = 'complete';
            this.connectionState = 'new';
        }
        addTransceiver() {}
        createDataChannel() { return mock.channel = new Channel(); }
        async createOffer() { return {type: 'offer', sdp: 'v=0'}; }
        async setLocalDescription(offer) {
            this.localDescription = offer;
            this.signalingState = 'have-local-offer';
        }
        async setRemoteDescription() {
            this.signalingState = 'stable';
            this.connectionState = 'connected';
            this.dispatchEvent(new Event('connectionstatechange'));
            // 本地画布帧走真实 track/首帧回调，无需设备或媒体服务。
            const canvas = document.createElement('canvas');
            canvas.width = 160;
            canvas.height = 90;
            const ctx = canvas.getContext('2d');
            const stream = canvas.captureStream(10);
            this.track = stream.getVideoTracks()[0];
            const event = Object.assign(new Event('track'), {track: this.track, streams: [stream]});
            this.dispatchEvent(event);
            let frame = 0;
            this.paint = setInterval(() => {
                ctx.fillStyle = frame++ % 2 ? '#323840' : '#343a42';
                ctx.fillRect(0, 0, canvas.width, canvas.height);
            }, 100);
        }
        async getStats() { return new Map(); }
        close() {
            this.signalingState = this.connectionState = 'closed';
            clearInterval(this.paint);
            this.track?.stop();
        }
    }
    window.RTCPeerConnection = window.webkitRTCPeerConnection = Peer;
})();
"""


class _BrowserFixture(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        default_root = Path(__file__).resolve().parents[1]
        cls.source_root = Path(os.environ.get("KUNYU_EXPERIENCE_SOURCE_ROOT", default_root)).resolve()
        if not (cls.source_root / "web").is_dir():
            raise FileNotFoundError(f"找不到 web 目录：{cls.source_root}")
        handler = partial(_StaticFiles, directory=str(cls.source_root))
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        cls.addClassCleanup(server.server_close)
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        cls.addClassCleanup(worker.join)
        cls.addClassCleanup(server.shutdown)
        cls.address = f"127.0.0.1:{server.server_port}"
        cls.origin = f"http://{cls.address}"
        playwright = sync_playwright().start()
        cls.addClassCleanup(playwright.stop)
        cls.browser = playwright.chromium.launch(headless=True, proxy={
            "server": cls.origin, "bypass": f"<-loopback>,{cls.address}",
        })
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.brain = None
        self.capture = "server"
        self.reject_offer = False
        self.requests = Counter()
        self.unexpected = []
        self.page_errors = []
        context = self.browser.new_context(viewport={"width": 1920, "height": 1080}, service_workers="block")
        self.addCleanup(self._assert_fixture_clean)
        self.addCleanup(context.close)
        context.route("**/*", self._route)
        context.route_web_socket("**/*", self._reject_websocket)
        context.add_init_script(FAKE_MEDIA)
        self.page = context.new_page()
        self.page.set_default_timeout(3500)
        self.page.on("pageerror", lambda error: self.page_errors.append(str(error)))

    def _assert_fixture_clean(self):
        self.assertEqual(self.unexpected, [], "页面发起了未配置的请求")
        self.assertEqual(self.page_errors, [], "页面出现未捕获异常")

    def _reject_websocket(self, route):
        self.unexpected.append(f"WebSocket {route.url}")
        route.close(code=1008, reason="Test sockets are disabled")

    def _route(self, route):
        request = route.request
        url = urlsplit(request.url)
        method, path = request.method, url.path
        if (url.scheme, url.netloc) != ("http", self.address):
            self.unexpected.append(request.url)
            route.abort()
            return
        self.requests[method, path] += 1
        if method in ("GET", "HEAD") and _static_path(path):
            route.continue_()
            return
        if (method, path) == ("POST", "/offer"):
            if self.reject_offer:
                route.fulfill(status=503, json={"code": "mock_unavailable", "msg": "模拟画面连接失败"})
            else:
                route.fulfill(json={"type": "answer", "sdp": "v=0", "sessionid": "experience-mock"})
            return
        if (method, path) == ("POST", "/api/host/webrtc-stats"):
            data = {}
        elif method == "GET" and path == "/api/host/status":
            data = {"running": self.brain is not None, "capture": self.capture, "brain": self.brain}
            if self.capture == "none" and self.brain is not None:
                data.update({"meeting_live": True, "capture_active": False})
            else:
                data.update({"meeting_live": self.brain is not None,
                             "capture_active": self.brain is not None})
        elif method == "GET" and path in READ_MOCKS:
            data = READ_MOCKS[path]
        elif method == "GET" and parse_qs(url.query).get("name") == [PACK_ID] and path == "/api/event/pack":
            data = PACK
        elif method == "GET" and parse_qs(url.query).get("name") == [PACK_ID] and path == "/api/event/state":
            data = {"pack": PACK, "live": {**_meeting(), "available": True}}
        else:
            self.unexpected.append(f"{method} {path}")
            route.fulfill(status=404, json={"code": "unmocked"})
            return
        route.fulfill(json={"code": 0, "data": data})

    def _open(self, path):
        result = self.page.goto(self.origin + path, wait_until="load")
        self.assertEqual(result.status, 200, f"{path} ({self.source_root})")

    def _assert_passive(self):
        self.page.clock.run_for(1500)
        media = self.page.evaluate("({peers: __experienceMock.peers, capture: __experienceMock.capture})")
        self.assertEqual(media, {"peers": 0, "capture": []})
        mutations = [key for key in self.requests if key[0] not in ("GET", "HEAD") or key[1] == "/offer"]
        self.assertEqual(mutations, [])

    def _open_pack(self, layout=""):
        self._open(f"/host.html?event_pack={PACK_ID}{layout}")
        expect(self.page.locator("#stage .stage-title")).to_have_text(PACK["title"])

    def _open_video(self):
        self.page.locator("#btnConnect").click()
        expect(self.page.locator("#sessionBadgeText")).to_have_text("画面已打开")
        expect(self.page.locator("#stage #video")).to_have_css("opacity", "1")

    def _emit_caption(self, status, text, **metadata):
        self.page.evaluate("event => __experienceMock.channel.emit(event)", {"status": status, "text": text, **metadata})

    def _fullscreen(self):
        self.page.locator("#btnStage").click()
        expect(self.page.locator("#stage:fullscreen")).to_have_count(1)

    def _box(self, selector):
        box = self.page.locator(selector).bounding_box()
        self.assertIsNotNone(box, selector)
        return box

    def _assert_fullscreen_video(self):
        stage, video = self._box("#stage:fullscreen"), self._box("#stage #video")
        for axis in ("x", "y", "width", "height"):
            self.assertAlmostEqual(video[axis], stage[axis], delta=2, msg=axis)


class BrowserCompatibilityTest(_BrowserFixture):
    def test_home_opens_passively(self):
        self.page.clock.install()
        self._open("/index.html")
        expect(self.page).to_have_title(re.compile("鲲语"))
        self._assert_passive()

    def test_customer_demo_opens_passively(self):
        self.page.clock.install()
        self._open("/index.html?mode=demo")
        expect(self.page.locator("#btnStart")).to_be_visible()
        self._assert_passive()

    def test_legacy_avatar_link_selects_avatar_without_signaling(self):
        self.page.clock.install()
        self._open(f"/index.html?avatar={AVATAR_ID}")
        avatar = self.page.locator("#offerAvatar")
        expect(avatar).to_be_visible()
        expect(avatar).to_have_value(AVATAR_ID)
        self._assert_passive()

    def test_director_console_polls_without_opening_a_session(self):
        self.page.clock.install()
        self._open(f"/event/console.html?pack={PACK_ID}")
        expect(self.page.locator("#curState")).to_have_text("进行中")
        expect(self.page.locator("#curTitle")).to_have_text(AGENDA[0]["title"])
        self._assert_passive()
        self.assertGreaterEqual(self.requests["GET", "/api/event/state"], 2)

    def test_classic_fullscreen_covers_stage_and_keeps_clock_and_title(self):
        self._open("/host.html")
        expect(self.page.locator("#stage .stage-overlay")).to_be_hidden()
        self._open_video()
        self._fullscreen()
        expect(self.page.locator("#stage .stage-title")).to_have_text("鲲语 · AI 会议主持")
        expect(self.page.locator("#stageClock")).to_be_visible()
        expect(self.page.locator("#stageClock")).to_have_text(re.compile(r"\d\d:\d\d"))
        expect(self.page.locator("#stage .stage-ai-frame")).to_be_hidden()
        self._assert_fullscreen_video()
        self.page.evaluate("() => document.exitFullscreen()")
        expect(self.page.locator("#stage:fullscreen")).to_have_count(0)
        expect(self.page.locator("#stage .stage-overlay")).to_be_hidden()
        self.assertEqual(self.requests["POST", "/offer"], 1)


class BrowserTargetTest(_BrowserFixture):
    def test_home_has_task_links_and_hides_demo_controls(self):
        self._open("/index.html")
        for control in ("#btnStart", "#btnRecToggle", "#txtMessage", ".hero-meta .btn-outline-custom"):
            with self.subTest(control=control):
                expect(self.page.locator(control)).to_be_hidden()
        for path in ("/host.html", "/index.html?mode=demo"):
            with self.subTest(path=path):
                expect(self.page.locator(f'main a[href="{path}"]:visible').first).to_be_visible()

    def test_host_only_status_shows_host_and_hides_room_final_and_partial(self):
        self.brain = _meeting()
        self.brain.update(transcript=[{"t": 1, "text": ROOM_FINAL}], partial=ROOM_PARTIAL)
        self._open_pack()
        transcript = self.page.locator("#transcript")
        expect(transcript).to_contain_text(ROOM_FINAL)
        expect(transcript).to_contain_text(ROOM_PARTIAL)
        caption = self.page.locator("#stageCaption")
        for text in (ROOM_FINAL, ROOM_PARTIAL):
            with self.subTest(room_caption=text):
                self.assertFalse(caption.get_by_text(text, exact=True).is_visible())
        with self.subTest(room_only_empty=True):
            self.assertFalse(caption.is_visible(), "会场转写不应让大屏出现空字幕条")
        self.brain.update(host_log=[{"t": 2, "kind": "speak", "text": HOST_FINAL}], speaking=True)
        expect(caption.get_by_text(HOST_FINAL, exact=True)).to_be_visible()
        expect(caption.get_by_text(ROOM_PARTIAL, exact=True)).to_be_hidden()

    def test_host_only_data_channel_ignores_room_final_and_partial(self):
        self.brain = _meeting()
        self._open_pack()
        self._open_video()
        caption = self.page.locator("#stageCaption")
        self._emit_caption("partial", ROOM_PARTIAL, source="user")
        with self.subTest(room_only_partial=True):
            self.assertFalse(caption.is_visible(), "会场 partial 不应让大屏出现空字幕条")
        for status, text in (("partial", ROOM_PARTIAL), ("final", ROOM_FINAL), ("end", ROOM_FINAL)):
            with self.subTest(status=status):
                self._emit_caption("start", HOST_FINAL)
                host_line = caption.get_by_text(HOST_FINAL, exact=True)
                expect(host_line).to_be_visible()
                self._emit_caption(status, text, from_="user")
                self.assertTrue(host_line.is_visible(), "会场字幕不应替换正在显示的主持字幕")
                self.assertFalse(caption.get_by_text(text, exact=True).is_visible())

    def test_split_fullscreen_places_agenda_left_video_right_and_caption_below(self):
        self.brain = _meeting()
        self._open_pack("&stage_layout=split")
        self.assertLess(self._box("#stage")["width"], 700)
        expect(self.page.locator("#stage .stage-ai-frame")).to_be_hidden()
        self._open_video()
        self._emit_caption("start", HOST_FINAL)
        self._fullscreen()
        expect(self.page.locator("#stage .stage-ai-frame")).to_be_visible()
        for selector, text in (("#stageNow", AGENDA[0]["title"]), ("#stageNextText", AGENDA[1]["title"]),
                               ("#stageSpeakerName", AGENDA[0]["speaker"]), ("#stageCountdown", "00:45")):
            element = self.page.locator(selector)
            expect(element).to_be_visible()
            expect(element).to_contain_text(text)
        stage, video = self._box("#stage:fullscreen"), self._box("#stage #video")
        agenda, caption = self._box("#stage .stage-bottom-left"), self._box("#stageCaption")
        self.assertLess(agenda["x"] + agenda["width"], video["x"] + 2)
        self.assertTrue(0.30 < video["width"] / stage["width"] < 0.55, video)
        self.assertAlmostEqual(video["width"] / video["height"], 16 / 9, delta=0.05)
        self.assertGreater(caption["width"] / stage["width"], 0.8)
        self.assertGreaterEqual(caption["y"], max(agenda["y"] + agenda["height"], video["y"] + video["height"]) - 2)
        expect(self.page.locator("#stageCaption")).to_contain_text(HOST_FINAL)

    def test_clean_fullscreen_keeps_video_and_hides_presentation_chrome(self):
        self.brain = _meeting()
        self._open_pack("&stage_layout=clean")
        self._open_video()
        self._emit_caption("start", HOST_FINAL)
        expect(self.page.locator("#stageCaption").get_by_text(HOST_FINAL, exact=True)).to_be_visible()
        self._fullscreen()
        for selector in (".stage-top", ".stage-lower", ".stage-hint", ".stage-ai-frame", "#stageCaption"):
            with self.subTest(chrome=selector):
                expect(self.page.locator(f"#stage {selector}")).to_be_hidden()
        expect(self.page.locator("#stage #video")).to_have_css("opacity", "1")
        self._assert_fullscreen_video()

    def test_meeting_without_capture_shows_only_playback_and_offers_enable(self):
        self.brain = _meeting()
        self.capture = "none"
        self._open("/host.html")
        expect(self.page.locator("#asrText")).to_have_text("仅播放")
        start = self.page.locator("#btnStart")
        expect(start).to_be_visible()
        expect(start).to_contain_text("恢复听会")
        expect(start).to_be_disabled()

    def test_split_safe_area_at_4k_and_ultrawide(self):
        for width, height, min_caption_px in ((3840, 2160, 80), (2560, 1080, 42)):
            with self.subTest(viewport=f"{width}x{height}"):
                if self.page.evaluate("() => !!document.fullscreenElement"):
                    self.page.evaluate("() => document.exitFullscreen()")
                    expect(self.page.locator("#stage:fullscreen")).to_have_count(0)
                self.page.set_viewport_size({"width": width, "height": height})
                self.brain = _meeting()
                self._open_pack("&stage_layout=split")
                self._open_video()
                self._emit_caption("start", HOST_FINAL)
                self._fullscreen()
                stage = self._box("#stage:fullscreen")
                video = self._box("#stage #video")
                agenda = self._box("#stage .stage-bottom-left")
                caption = self._box("#stageCaption")
                self.assertTrue(0.36 <= video["width"] / stage["width"] <= 0.44, video)
                self.assertAlmostEqual(video["width"] / video["height"], 16 / 9, delta=0.04)
                edge = video["x"] + video["width"]
                self.assertTrue(
                    stage["x"] + stage["width"] * 0.92 <= edge <= stage["x"] + stage["width"] * 0.96,
                    video,
                )
                self.assertGreaterEqual(agenda["x"], stage["x"] + stage["width"] * 0.04)
                self.assertGreaterEqual(caption["width"], stage["width"] * 0.85)
                self.assertGreaterEqual(caption["y"], agenda["y"] + agenda["height"] - 2)
                font_px = float(self.page.locator("#stageCaption").evaluate(
                    "el => parseFloat(getComputedStyle(el).fontSize)"
                ))
                self.assertGreaterEqual(font_px, min_caption_px, font_px)
                self.page.evaluate("() => { if (document.fullscreenElement) document.exitFullscreen(); }")
                self.page.wait_for_timeout(100)

    def test_clean_fullscreen_keeps_connection_failure_and_retry_visible(self):
        self.reject_offer = True
        self._open("/host.html?stage_layout=clean")
        self.page.locator("#btnConnect").click()
        retry = self.page.locator("#videoStatusRetry")
        expect(retry).to_be_visible()
        self._fullscreen()
        failure = self.page.locator("#stage:fullscreen #videoStatusTitle")
        expect(failure).to_be_visible()
        expect(failure).to_have_text("画面没有打开")
        self.reject_offer = False
        retry.click()
        expect(self.page.locator("#stage:fullscreen #videoStatus")).to_be_hidden()
        expect(self.page.locator("#stage:fullscreen #video")).to_have_css("opacity", "1")
        self.assertEqual(self.requests["POST", "/offer"], 2)


if __name__ == "__main__":
    unittest.main()
