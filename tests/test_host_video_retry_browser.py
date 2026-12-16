"""Real host controls via the /kunyu/ rewrite. All signaling and peer events are fixtures."""
import os
from pathlib import Path
import unittest
from urllib.parse import urlsplit

from .test_host_video_path import HOST, PEER, sync_playwright
from .test_kunyu_path_proxy import load_proxy


@unittest.skipUnless(sync_playwright, "requires Playwright")
class HostVideoRetry(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        engine = pw.firefox if os.environ.get("KUNYU_TEST_FIREFOX") else pw.chromium
        exe = os.environ.get("KUNYU_TEST_" + engine.name.upper()) or engine.executable_path
        if not Path(exe).is_file():
            raise unittest.SkipTest("requires " + engine.name)
        cls.browser = engine.launch(executable_path=exe)
        cls.addClassCleanup(cls.browser.close)
        cls.proxy = load_proxy()

    def route(self, route):
        req = route.request
        path = urlsplit(req.url).path
        if req.method == "POST":
            self.posts.append(path)
        if path == "/kunyu/offer":
            self.roles.append(req.post_data_json["role"])
            if self.fault == "offer" and len(self.roles) == 1:
                return route.fulfill(status=503, json={"code": 1})
            return route.fulfill(json={"code": 0, "sdp": "", "sessionid": "fixture"})
        if path.startswith("/kunyu/api/"):
            return route.fulfill(json={"code": 0, "data": {"brain": None, "running": False}})
        file = (HOST.parent / path.removeprefix("/kunyu/")).resolve()
        mime = {".html": "text/html", ".css": "text/css", ".js": "application/javascript"}
        if HOST.parent not in file.parents or not file.is_file():
            return route.fulfill(status=404, body="")
        if file.suffix not in mime:
            return route.fulfill(path=str(file))
        kind = mime[file.suffix]
        data = self.proxy.rewrite_text(file.read_bytes(), "/kunyu", kind, "https://host.invalid/kunyu")
        return route.fulfill(body=data, content_type=kind + "; charset=utf-8")

    def check_retry(self, width, theme, fault):
        self.fault, self.posts, self.roles = fault, [], []
        errors = []
        page = self.browser.new_page(viewport={"width": width, "height": 844}, has_touch=True,
                                     is_mobile=self.browser.browser_type.name == "chromium")
        self.addCleanup(page.close)
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.route("**/*", self.route)
        page.add_init_script(PEER + """
            window.captures = 0;
            for (const method of ['getUserMedia', 'getDisplayMedia']) {
                navigator.mediaDevices[method] = async () => { captures++; throw Error(method); };
            }
        """)
        page.set_default_timeout(5000)
        page.goto("https://host.invalid/kunyu/host.html?theme=" + theme)
        page.wait_for_function("booted && !statusUnavailable")
        stage = page.locator("#stage")
        idle = stage.evaluate("e => [e.offsetWidth, e.offsetHeight]")
        page.locator("#btnConnect").tap()
        if fault != "offer":
            page.wait_for_function("videoTrackSeen && sessionid && !connecting")
            if fault == "disconnect":
                page.evaluate("""() => {
                    pc.connectionState = 'failed';
                    pc.dispatchEvent(new Event('connectionstatechange'));
                }""")
            else:
                page.evaluate("openingStartedAt = mediaAnswerAt = performance.now() - 26000; tickOpening()")
        expected = "delayed" if fault == "delayed" else "error"
        page.wait_for_function("phase => stagePhase === phase", arg=expected)
        retry = page.locator("#videoStatusRetry")
        retry.wait_for()
        stage.evaluate("e => e.scrollIntoView({block:'center', behavior:'instant'})")
        # A clipped button can still be 'visible' to Playwright. Check frame containment and hit testing.
        self.assertTrue(stage.evaluate("""stage => {
            const box = stage.getBoundingClientRect(), button = stage.querySelector('#videoStatusRetry');
            const b = button.getBoundingClientRect();
            return b.height >= 44 && b.width >= 44 && document.documentElement.scrollWidth <= innerWidth &&
                ['#videoStatusTitle', '#videoStatusSub', '#videoStatusRetry'].every(sel => {
                    const r = stage.querySelector(sel).getBoundingClientRect();
                    return r.width > 0 && r.height > 0 && r.top >= box.top && r.bottom <= box.bottom &&
                        r.left >= box.left && r.right <= box.right;
                }) && [b.top+6, b.y+b.height/2, b.bottom-6].every(y =>
                    button.contains(document.elementFromPoint(b.x+b.width/2, y)));
        }"""))
        self.assertTrue(page.locator("#btnStart").is_disabled())
        retry.tap()
        page.wait_for_function("videoTrackSeen && sessionid && !connecting")
        self.assertEqual(page.evaluate("stagePhase"), "opening")
        self.assertTrue(page.locator("#btnStart").is_disabled())
        # Only a decoded local frame, not the second successful /offer, can unlock hearing.
        page.evaluate("""() => {
            const c = document.createElement('canvas'), v = document.getElementById('video');
            c.width = 320; c.height = 180;
            const ctx = c.getContext('2d');
            v.srcObject.addTrack(c.captureStream(24).getVideoTracks()[0]);
            v.play().catch(() => {});
            function paint() {
                ctx.fillRect(0, 0, c.width, c.height);
                if (stagePhase === 'opening') requestAnimationFrame(paint);
            }
            paint();
        }""")
        page.wait_for_function("stagePhase === 'live' && !pictureUnavailable()")
        retry.wait_for(state="hidden")
        self.assertEqual(stage.evaluate("e => [e.offsetWidth, e.offsetHeight]"), idle)
        self.assertEqual(self.posts, ["/kunyu/offer"] * 2)
        self.assertEqual(self.roles, ["host", "host"])
        self.assertEqual(page.evaluate("captures"), 0)
        self.assertEqual(errors, [])
        page.close()

    def test_retry_is_tappable_and_waits_for_a_new_frame(self):
        for width in (320, 390):
            for theme in ("dark", "light"):
                for fault in ("disconnect", "offer", "delayed"):
                    with self.subTest(width=width, theme=theme, fault=fault):
                        self.check_retry(width, theme, fault)
