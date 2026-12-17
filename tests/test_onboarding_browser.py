"""Click through the real onboarding pages. No remote HTTP, live WS, meeting or microphone."""
import json
import mimetypes
import os
import unittest
from pathlib import Path
from urllib.parse import urlsplit

from deploy.relay.kunyu_path_proxy import rewrite_text

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None


WEB = Path(__file__).resolve().parents[1] / "web"
ORIGIN = "https://guide.invalid"
PAGES = ["index.html", "kickoff.html", "meeting-agenda.html", "console-next.html",
         "console-next.html", "host.html", "minutes.html"]
LAYER = ".kon-layer:not([hidden])"
NEXT = ".kon-layer .kon-next"
TRIAL = ".kon-rehearse"
REHEARSAL = "console-next.html?rehearsal=1&remote=1"
PREV = ".kon-layer .kon-prev"
LAUNCHER = ".kon-launcher"


@unittest.skipUnless(sync_playwright, "requires Playwright")
class OnboardingClicks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        exe = (os.environ.get("CHROMIUM_BIN") or os.environ.get("KUNYU_TEST_CHROMIUM")
               or pw.chromium.executable_path)
        if not Path(exe).is_file():
            raise unittest.SkipTest("requires Chromium")
        cls.browser = pw.chromium.launch(executable_path=exe)
        cls.addClassCleanup(cls.browser.close)

    def route(self, route):
        req = route.request
        path = urlsplit(req.url).path
        if req.resource_type == "document":
            self.documents.append(path)
            if self.on_document:
                change, self.on_document = self.on_document, None
                change()
        if not req.url.startswith(self.entry):
            return route.abort()
        key = path[len(self.prefix) + 1:] or 'index.html'
        if req.method != "GET":
            self.writes.append(key)
            return route.fulfill(status=405, body="")
        if req.resource_type == "image":
            return route.fulfill(content_type="image/svg+xml",
                                 body='<svg xmlns="http://www.w3.org/2000/svg" width="90" height="24"/>')
        if key in ("api/host/status", "api/show/state"):
            if self.unavailable:
                return route.fulfill(status=503, body="")
            data = self.host if key == "api/host/status" else self.show
            return route.fulfill(json={"code": 0, "data": data})
        if key.startswith("api/"):
            return route.fulfill(json={"code": 0, "data": []})
        asset = (WEB / key).resolve()
        if WEB not in asset.parents or not asset.is_file() or key == self.blocked:
            return route.fulfill(status=404, body="")
        body = asset.read_bytes()
        mime = mimetypes.guess_type(key)[0] or "application/octet-stream"
        if self.prefix and key.endswith((".html", ".js", ".css")):
            body = rewrite_text(body, self.prefix, mime, ORIGIN + self.prefix)
        return route.fulfill(content_type=mime, body=body)

    def idle(self):
        self.host = {"running": False, "brain": None}
        self.show = {"stage": {"online": True, "connected": True, "stale": False,
                               "page": "index.html", "last_seen_age_sec": 0, "viewport": {"visible": False}},
                     "meeting": {"running": False, "state": None, "phase": None},
                     "program": {"scene": "avatar_live"}, "graphic": {"program": None},
                     "avatar": {"conn": "idle", "recording": False, "speaking": False},
                     "display": {"bigscreen": False}}
        self.unavailable = False

    def start(self, prefix="/kunyu", width=390):
        self.touch = width < 600
        self.prefix, self.entry = prefix, ORIGIN + prefix + "/"
        self.idle()
        self.blocked = ""
        self.on_document = None
        self.documents, self.writes, self.errors = [], [], []
        ctx = self.browser.new_context(
            has_touch=self.touch, is_mobile=self.touch,
            viewport={"width": width, "height": {320: 680, 390: 844, 1366: 768}[width]})
        self.addCleanup(ctx.close)
        ctx.route("**/*", self.route)
        self.stage_sockets = []
        ctx.route_web_socket("**/*", lambda ws: self.stage_sockets.append(ws)
                             if urlsplit(ws.url).path.endswith("/api/show/ws") else None)
        self.page = p = ctx.new_page()
        p.set_default_timeout(4000)
        p.on("pageerror", lambda error: self.errors.append(str(error)))
        return p

    def click(self, selector):
        target = self.page.locator(selector)
        target.tap() if self.touch else target.click()

    def step(self, n, query=""):
        self.page.locator(LAYER + " .kon-progress", has_text=f"{n} / 7").wait_for()
        self.assertEqual(self.page.url, self.entry + PAGES[n-1] + query)
        self.assertTrue(self.page.locator(".kon-card").evaluate("""el => {
            const hole = document.querySelector('.kon-hole');
            const r = el.getBoundingClientRect();
            return !hole.hidden && r.left >= 0 && r.right <= innerWidth && r.top >= 0 && r.bottom <= innerHeight &&
                [...el.querySelectorAll('button')].every(b => {
                    const box = b.getBoundingClientRect();
                    return document.elementFromPoint(box.x + box.width/2, box.y + box.height/2) === b;
                });
        }"""))

    def assertQuiet(self):
        self.assertEqual(self.page.locator(LAYER + ", .kon-prompt").count(), 0)
        self.assertFalse(self.writes)
        self.assertFalse(self.errors)

    def test_real_tour_in_both_mounts(self):
        for width in (320, 390, 1366):
            for prefix in ("", "/kunyu"):
                with self.subTest(width=width, prefix=prefix):
                    p = self.start(prefix, width)
                    p.goto(self.entry + PAGES[0])
                    self.click(".kon-prompt .kon-tour")
                    self.step(1)
                    previous = 1
                    for n in (2, 3, 4, 5, 6, 7, 6, 5, 6, 7):
                        self.click(PREV if n < previous else NEXT)
                        self.step(n)
                        previous = n
                    self.click(NEXT)
                    p.wait_for_url(self.entry + PAGES[0])
                    p.locator(LAUNCHER).wait_for()
                    self.assertQuiet()
                    self.assertTrue(p.evaluate("JSON.parse(localStorage.kunyu_onboarding_v1).done"))
                    self.assertTrue(all(path.startswith(prefix + "/") for path in self.documents))
                    p.context.close()

    def test_rehearsal_shortcuts_are_explicit_and_do_not_start_a_meeting(self):
        for step, width, prefix in ((0, 320, "/kunyu"), (1, 390, ""), (3, 390, "/kunyu"), (7, 1366, "/kunyu")):
            with self.subTest(step=step):
                p = self.start(prefix, width)
                p.goto(self.entry + PAGES[0] + "?test=1#local")
                if step:
                    self.click(LAUNCHER)
                    self.step_after_home(step)
                trial = p.locator(TRIAL)
                trial.wait_for()
                self.assertEqual(trial.inner_text(), "去本机彩排")
                self.assertTrue(trial.evaluate("""el => {
                    const b = el.getBoundingClientRect();
                    return b.width >= 44 && b.height >= 44 && b.left >= 0 && b.right <= innerWidth &&
                        b.top >= 0 && b.bottom <= innerHeight &&
                        document.elementFromPoint(b.x + b.width/2, b.y + b.height/2) === el;
                }"""))
                if step == 1:
                    self.assertTrue(trial.evaluate("el => el === document.activeElement"))
                    p.keyboard.press("Enter")
                else:
                    self.click(TRIAL)
                p.wait_for_url(self.entry + REHEARSAL)
                p.locator("#directorGuide #guideNext").wait_for()
                self.assertIsNone(p.evaluate("sessionStorage.getItem('kunyu_onboarding_active')"))
                self.assertQuiet()
                p.go_back()
                p.locator(LAUNCHER).wait_for()
                self.assertQuiet()
                p.context.close()

    def step_after_home(self, end):
        self.page.locator(LAYER + " .kon-progress", has_text="1 / 7").wait_for()
        for i in range(2, end + 1):
            self.click(NEXT)
            self.step(i)

    def test_rehearsal_rechecks_and_deep_link_exit(self):
        p = self.start()
        for query in ("?role=display", "?role=viewer", "?viewer=1"):
            p.goto(self.entry + PAGES[0] + query)
            self.click(LAUNCHER)
            p.locator(LAUNCHER, has_text="当前页不适用").wait_for()
            self.assertQuiet()
        p.goto(self.entry + PAGES[0])
        self.click(LAUNCHER)
        self.step(1)
        self.host["running"] = True
        self.click(TRIAL)
        p.locator(LAUNCHER, has_text="会议未确认空闲").wait_for()
        self.assertEqual(p.url, self.entry + PAGES[0])
        self.assertQuiet()
        self.idle()
        url = self.entry + PAGES[-1] + "#local"
        p.goto(url)
        self.click(LAUNCHER)
        p.locator(LAYER + " .kon-progress", has_text="7 / 7").wait_for()
        self.click(NEXT)
        self.assertEqual(p.url, url)
        self.assertQuiet()

    def test_dismiss_reload_and_legacy_active(self):
        p = self.start()
        p.goto(self.entry + PAGES[0])
        self.click(".kon-prompt .kon-skip")
        p.reload()
        p.wait_for_timeout(850)
        self.assertQuiet()
        p.evaluate("sessionStorage.setItem('kunyu_onboarding_active', '1')")
        self.host["running"] = True
        p.goto(self.entry + PAGES[1])
        p.locator(LAUNCHER).wait_for()
        self.assertQuiet()
        self.assertIsNone(p.evaluate("sessionStorage.getItem('kunyu_onboarding_active')"))
        self.host["running"] = False
        self.click(LAUNCHER)
        self.step(2)
        p.reload()
        p.locator(LAUNCHER).wait_for()
        self.assertQuiet()

    def test_button_and_next_recheck_the_authorities(self):
        p = self.start()
        url = self.entry + PAGES[1]
        for case, label in (("host", "会议未确认空闲"), ("closing", "会议未确认空闲"),
                            ("missing", "会议未确认空闲"), ("meeting", "会议未确认空闲"),
                            ("screen", "大屏已开启"), ("visible", "大屏已开启"),
                            ("unknown", "大屏未确认"), ("stale", "大屏未确认"),
                            ("partial", "大屏未确认"), ("no-display", "大屏未确认"),
                            ("other-screen", "大屏未确认"), ("unknown-age", "大屏未确认"),
                            ("missing-phase", "会议未确认空闲"), ("missing-scene", "播出状态未确认"),
                            ("missing-graphic", "播出状态未确认"), ("missing-avatar", "播出状态未确认"),
                            ("speaking", "正在播出"), ("recording", "正在播出"),
                            ("blackout", "正在播出"),
                            ("outage", "状态未确认")):
            with self.subTest(case=case):
                self.idle()
                p.goto(url)
                self.click(LAUNCHER)
                self.step(2)
                if case == "host":
                    self.host["running"] = True
                elif case == "closing":
                    self.host["brain"] = {"state": "closing"}
                elif case == "missing":
                    self.show["meeting"] = {}
                elif case == "meeting":
                    self.show["meeting"]["running"] = True
                elif case == "screen":
                    self.show["display"]["bigscreen"] = True
                elif case == "visible":
                    self.show["stage"]["viewport"]["visible"] = True
                elif case == "unknown":
                    self.show["stage"]["viewport"] = None
                elif case == "stale":
                    self.show["stage"]["stale"] = True
                elif case == "partial":
                    del self.show["stage"]["stale"]
                elif case == "no-display":
                    del self.show["display"]
                elif case == "other-screen":
                    self.show["stage"]["page"] = "viewer"
                elif case == "unknown-age":
                    self.show["stage"]["last_seen_age_sec"] = None
                elif case == "missing-phase":
                    del self.show["meeting"]["phase"]
                elif case == "missing-scene":
                    del self.show["program"]
                elif case == "missing-graphic":
                    del self.show["graphic"]["program"]
                elif case == "missing-avatar":
                    del self.show["avatar"]["speaking"]
                elif case in ("speaking", "recording"):
                    self.show["avatar"][case] = True
                elif case == "blackout":
                    self.show["program"] = {"scene": "blackout"}
                else:
                    self.unavailable = True
                self.click(NEXT)
                p.locator(LAUNCHER, has_text=label).wait_for()
                self.assertEqual(p.url, url)
                self.assertQuiet()
                self.click(LAUNCHER)
                p.locator(LAUNCHER, has_text=label).wait_for()
                self.assertQuiet()

    def test_home_own_stage_viewport_opens_guide(self):
        # 首页自己就是舞台页：stage.page=index.html 时 viewport.visible=true 只是
        # “这个窗口没被最小化”，不能当成“在别处投屏”而把引导锁死（#355）。
        for width in (390, 1366):
            with self.subTest(width=width):
                p = self.start(width=width)
                self.show["stage"]["viewport"]["visible"] = True
                p.goto(self.entry + PAGES[0])
                p.locator(".kon-prompt").wait_for()
                self.click(".kon-prompt .kon-tour")
                self.step(1)
                self.assertTrue(p.evaluate("""() => {
                    const h = document.querySelector('.site-header').getBoundingClientRect();
                    const hole = document.querySelector('.kon-hole').getBoundingClientRect();
                    // 挖孔必须落在首页页头上（全宽页头左右会被夹到窗口内）。
                    return Math.abs(hole.top - Math.max(6, h.top - 6)) < 1.5 &&
                        Math.abs(hole.left - Math.max(6, h.left - 6)) < 1.5;
                }"""))
                p.keyboard.press("Escape")
                self.assertQuiet()
                self.click(LAUNCHER)
                self.step(1)
                p.keyboard.press("Tab")
                self.assertTrue(p.locator(".kon-skip").evaluate("el=>el===document.activeElement"))
                self.click(".kon-skip")
                self.assertQuiet()
                # 编导台确实开了大屏：仍然拦。
                self.show["display"]["bigscreen"] = True
                self.click(LAUNCHER)
                p.locator(LAUNCHER, has_text="大屏已开启").wait_for()
                self.assertQuiet()
                # 带基线/彩排参数的首页不算普通首页。
                p.goto(self.entry + PAGES[0] + "?baseline=1")
                self.click(LAUNCHER)
                p.locator(LAUNCHER, has_text="当前页不适用").wait_for()
                self.assertQuiet()
                p.context.close()

    def test_status_changes_during_navigation_do_not_resume_or_replay(self):
        p = self.start()
        dest = self.entry + PAGES[2]
        for case, label in (("live", "会议未确认空闲"), ("unknown", "大屏未确认"),
                            ("screen", "大屏已开启"), ("outage", "状态未确认")):
            with self.subTest(case=case):
                self.idle()
                p.goto(self.entry + PAGES[1])
                self.click(LAUNCHER)
                self.step(2)

                def change():
                    if case == "live":
                        self.show["meeting"]["running"] = True
                    elif case == "unknown":
                        self.show["stage"] = {}
                    elif case == "screen":
                        self.show["stage"]["viewport"]["visible"] = True
                    else:
                        self.unavailable = True

                self.on_document = change
                self.click(NEXT)
                p.wait_for_url(dest)
                p.locator(LAUNCHER, has_text=label).wait_for()
                self.assertQuiet()
                self.assertIsNone(p.evaluate("sessionStorage.getItem('kunyu_onboarding_active')"))
                self.idle()
                p.reload()
                p.locator(LAUNCHER).wait_for()
                self.assertQuiet()

    def test_unregistered_display_is_manual_only(self):
        p = self.start()
        self.show["stage"] = {"online": False, "connected": False, "stale": False,
                              "page": None, "last_seen_age_sec": None, "viewport": None}
        p.goto(self.entry + PAGES[0])
        p.locator(LAUNCHER).wait_for()
        p.wait_for_timeout(950)
        self.assertQuiet()
        self.click(LAUNCHER)
        self.step(1)
        self.click(NEXT)
        self.step(2)
        del self.show["avatar"]["recording"]
        self.click(NEXT)
        p.locator(LAUNCHER, has_text="播出状态未确认").wait_for()
        self.assertQuiet()
        self.show["avatar"]["recording"] = False
        self.click(LAUNCHER)
        self.step(2)
        self.show["stage"]["last_seen_age_sec"] = 1  # Disconnect does not mean output stopped.
        self.click(NEXT)
        p.locator(LAUNCHER, has_text="大屏未确认").wait_for()
        self.assertQuiet()

    def test_prompt_race_live_events_and_history(self):
        p = self.start()
        p.goto(self.entry)
        p.locator(LAUNCHER).wait_for()
        self.host["running"] = True
        p.wait_for_timeout(950)
        self.assertQuiet()
        self.idle()
        for event in ("document.body.classList.add('directed-projection')",
                      "window.dispatchEvent(new PageTransitionEvent('pageshow', {persisted:true}))",
                      "window.dispatchEvent(new CustomEvent('kunyu-show-meeting-state',{detail:{running:true}}))"):
            p.goto(self.entry + PAGES[1])
            self.click(LAUNCHER)
            self.step(2)
            p.evaluate(event)
            p.locator(LAYER).wait_for(state="hidden")
            self.assertQuiet()
        p.goto(self.entry + PAGES[1])
        self.click(LAUNCHER)
        self.step(2)
        self.click(NEXT)
        self.step(3)
        p.go_back()
        p.locator(LAUNCHER).wait_for()
        self.assertQuiet()

    def test_flagged_pages_and_failed_resources(self):
        p = self.start()
        for query in ("?baseline=1", "?rehearsal=1", "?director_screen=1", "?program_output=1"):
            with self.subTest(query=query):
                p.goto(self.entry + PAGES[1] + query)
                if query.startswith(("?baseline", "?rehearsal")):
                    self.click(LAUNCHER)
                    p.locator(LAUNCHER, has_text="当前页不适用").wait_for()
                else:
                    self.assertEqual(p.locator(LAUNCHER).count(), 0)
                self.assertQuiet()
        for asset in ("assets/onboarding.css", "assets/js/onboarding.js"):
            self.blocked = asset
            p.goto(self.entry + PAGES[1])
            p.locator("#kunyuThemeToggle").wait_for()
            p.wait_for_timeout(200)
            self.assertEqual(p.locator(LAUNCHER).count(), 0)
            self.assertQuiet()

    def test_stale_handoffs_keyboard_and_recheck(self):
        p = self.start()
        p.goto(self.entry + PAGES[1])
        for spec in ("{step:1, path:location.pathname, at:Date.now()-31000}",
                     "{step:1, path:'/kickoff.html', at:Date.now()}",
                     "{step:4, path:location.pathname, at:Date.now()}", "'legacy'"):
            p.evaluate("sessionStorage.kunyu_onboarding_active = JSON.stringify(" + spec + ")")
            p.goto(self.entry + PAGES[1])
            p.locator(LAUNCHER).wait_for()
            self.assertIsNone(p.evaluate("sessionStorage.getItem('kunyu_onboarding_active')"))
            self.assertQuiet()
        self.click(LAUNCHER)
        self.step(2)
        p.keyboard.press("Tab")
        self.assertTrue(p.locator(".kon-skip").evaluate("el=>el===document.activeElement"))
        p.keyboard.press("Escape")
        self.assertQuiet()
        self.click(LAUNCHER)
        self.step(2)
        self.host["running"] = True
        p.locator(LAYER).wait_for(state="hidden", timeout=5500)
        self.assertQuiet()

    def test_fullscreen_and_embedded_stage_do_not_resume(self):
        p = self.start(width=1366)
        p.goto(self.entry + PAGES[0])
        p.locator(LAUNCHER).wait_for()
        p.evaluate("document.documentElement.requestFullscreen()")
        p.wait_for_timeout(950)
        self.assertTrue(p.evaluate("!!document.fullscreenElement"))
        self.assertQuiet()
        p.evaluate("document.exitFullscreen()")
        p.goto(self.entry + PAGES[1])
        p.evaluate("""() => {
            sessionStorage.kunyu_onboarding_active = '1';
            const frame = document.createElement('iframe');
            frame.src = 'index.html?director_screen=1';
            document.body.appendChild(frame);
        }""")
        frame = p.frame_locator('iframe[src*="director_screen"]')
        frame.locator(".site-header").wait_for(state="attached")
        p.wait_for_timeout(950)
        self.assertEqual(frame.locator(".kon-launcher, .kon-layer, .kon-prompt").count(), 0)
        self.assertEqual(p.evaluate("sessionStorage.getItem('kunyu_onboarding_active')"), "1")
        self.assertQuiet()

    def test_live_overlays_take_precedence_immediately(self):
        p = self.start()
        p.goto(self.entry + PAGES[0])
        for name in ("guestStandby", "showBlackout", "showQaCard", "meetingPhaseOverlay",
                     "stageDeckPage", "showLowerThird", "bigscreen"):
            with self.subTest(name=name):
                self.click(LAUNCHER)
                self.step(1)
                p.evaluate("id => document.getElementById(id).hidden = false", name)
                p.locator(LAYER).wait_for(state="hidden", timeout=700)
                self.assertQuiet()
                p.evaluate("id => document.getElementById(id).hidden = true", name)

    def test_ordinary_home_never_jumps_to_rehearsal_during_blackout(self):
        p = self.start()
        p.goto(self.entry + PAGES[0])
        self.click(LAUNCHER)
        self.step(1)
        self.show["program"] = {"scene": "blackout"}
        self.click(TRIAL)
        p.locator(LAUNCHER, has_text="正在播出").wait_for()
        self.assertEqual(p.url, self.entry + PAGES[0])
        self.assertQuiet()

    def test_real_stage_events_dismiss_the_guide(self):
        for prefix in ("", "/kunyu"):
            p = self.start(prefix)
            for scene, overlay in (("holding", "guestStandby"), ("emergency_line", "guestStandby"),
                                   ("blackout", "showBlackout"), ("qa_card", "showQaCard")):
                with self.subTest(prefix=prefix, scene=scene):
                    self.stage_sockets.clear()
                    # 普通首页延后显示旧黑场。明确的播出页才需要看见黑场并立即让位。
                    query = "?show_control=1" if scene == "blackout" else ""
                    p.goto(self.entry + PAGES[0] + query)
                    self.click(LAUNCHER)
                    self.step(1, query)
                    self.assertTrue(self.stage_sockets)
                    self.stage_sockets[-1].send(json.dumps({"type": "state", "data": {
                        "revision": 2, "meeting": {"running": False, "state": "idle"},
                        "program": {"scene": scene, "data": {"title": "Test", "question": "Test?"}},
                        "display": {"bigscreen": False},
                    }}))
                    p.locator("#" + overlay + ":not([hidden])").wait_for()
                    p.locator(LAYER).wait_for(state="hidden", timeout=700)
                    self.assertQuiet()
            p.context.close()
