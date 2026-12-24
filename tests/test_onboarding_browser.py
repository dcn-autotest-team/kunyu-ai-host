"""Browser contract for the in-context console-next onboarding (#235).

No remote HTTP, live WS, meeting or microphone. Console pages are served from
the real web/ files with a synthetic idle host/show so the simple desk mounts.
"""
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
CONSOLE = "console-next.html?rehearsal=1&remote=1"
LAYER = ".kon-layer:not([hidden])"
NEXT = ".kon-layer .kon-next"
SKIP = ".kon-layer .kon-skip"
LAUNCHER = ".kon-launcher"
RUN = "qa-program"
MEETING = "qa-meeting"
PLAN = {"schema": "kunyu-kickoff-plan/1", "cues": [
    dict(id=key, title=title, kind=kind, minutes=minutes, owner="", content=title + "串词",
         backup="", topic="", question="", backupQuestion="")
    for key, title, kind, minutes in [
        ("opening", "开场致辞", "fixed", 5), ("reserve", "机动", "buffer", 0),
        ("review", "季度回顾", "human", 15), ("closing", "总结与闭幕", "fixed", 5)]
]}
STEPS = [
    ("#guideNext", "只需要按这个按钮"),
    ("#guideDetails > summary", "更多操作"),
    ("#guideStageLink", "直播大屏"),
]
HOME_STEPS = [
    ("#homeStartMeetingTop", "开始会议"),
    ("#manageTrigger", "更多操作"),
    (".site-header .brand", "直播大屏"),
]


@unittest.skipUnless(sync_playwright, "requires Playwright")
class OnboardingNotion(unittest.TestCase):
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

    def idle(self):
        self.host = {"running": False, "brain": None}
        self.show = {
            "revision": 17, "lease": None,
            "program": {"scene": "avatar_live", "data": {}},
            "preview": {"scene": "avatar_live", "data": {}},
            "graphic": {"program": None, "preview": None},
            "display": {"presenter": "a924-glide-b", "bigscreen": False},
            "captions": {"visible": True, "mode": "all"}, "audio": {"muted": False},
            "stage": {"online": True, "connected": True, "page": "index.html", "stale": False,
                      "last_seen_age_sec": 0,
                      "output_local_muted": False,
                      "viewport": {"visible": True, "width": 1920, "height": 1080},
                      "applied_revision": 17},
            "meeting": {"running": False, "state": "idle", "phase": None, "instance_id": "qa-instance",
                        "meeting_key": ""},
            "avatar": {"desired": "disconnected", "conn": "idle", "sessionid": None,
                       "recording": False, "speaking": False,
                       "video": {"presented": False, "width": 0, "height": 0, "last_frame_age_ms": 0}},
        }
        self.unavailable = False

    def route(self, route):
        req = route.request
        path = urlsplit(req.url).path
        if not req.url.startswith(self.entry):
            return route.abort()
        key = path[len(self.prefix) + 1:] or "index.html"
        if req.resource_type == "image":
            return route.fulfill(content_type="image/svg+xml",
                                 body='<svg xmlns="http://www.w3.org/2000/svg" width="90" height="24"/>')
        if key == "api/show/fixed-cache":
            return route.fulfill(json={"code": 0, "data": {"state": "ready"}})
        if key == "api/show/prewarm-agenda":
            return route.fulfill(json={"code": 0, "data": {"state": "ready"}})
        if key == "api/show/frame":
            return route.fulfill(status=204)
        if key == "api/show/rehearsal-plan":
            return route.fulfill(status=404, body="")
        if key in ("api/host/status", "api/show/state"):
            if self.unavailable:
                return route.fulfill(status=503, body="")
            data = self.host if key == "api/host/status" else self.show
            return route.fulfill(json={"code": 0, "data": data})
        if key.startswith("api/"):
            if req.method != "GET":
                self.writes.append(key)
                return route.fulfill(json={"code": 0, "data": {}})
            data = {
                "api/avatar": {"avatars": []},
                "api/show/decks": {"decks": []},
                "api/host/voices": {"voices": ["zh_meet_f01"], "default": "zh_meet_f01"},
                "api/programme": {"voice": "zh_meet_f01"},
                "api/templates": {"templates": [], "count": 0},
                "api/show/meeting-session": None,
            }.get(key, [])
            return route.fulfill(json={"code": 0, "data": data})
        self.assets.append(key)
        asset = (WEB / key).resolve()
        if WEB not in asset.parents or not asset.is_file() or key == self.blocked:
            return route.fulfill(status=404, body="")
        body = asset.read_bytes()
        mime = mimetypes.guess_type(key)[0] or "application/octet-stream"
        if self.prefix and key.endswith((".html", ".js", ".css")):
            body = rewrite_text(body, self.prefix, mime, ORIGIN + self.prefix)
        return route.fulfill(content_type=mime, body=body)

    def start(self, prefix="", width=390, blocked=""):
        self.touch = width < 600
        self.prefix, self.entry = prefix, ORIGIN + prefix + "/"
        self.idle()
        self.blocked = blocked
        self.documents, self.writes, self.assets, self.errors = [], [], [], []
        ctx = self.browser.new_context(
            has_touch=self.touch, is_mobile=self.touch,
            viewport={"width": width, "height": {320: 680, 390: 844, 1366: 768, 1440: 900}[width]})
        self.addCleanup(ctx.close)
        ctx.route("**/*", self.route)
        ctx.route_web_socket("**/*", lambda ws: None)
        self.page = p = ctx.new_page()
        p.set_default_timeout(5000)
        p.on("pageerror", lambda error: self.errors.append(str(error)))
        p.on("framenavigated", lambda frame: self.documents.append(urlsplit(frame.url).path)
             if frame == p.main_frame else None)
        return p

    def click(self, selector):
        target = self.page.locator(selector)
        target.tap() if self.touch else target.click()

    def open_simple_desk(self, query=CONSOLE):
        p = self.page
        p.goto(self.entry + query)
        p.locator("#directorGuide").wait_for()
        p.locator("#directorGuide #guideNext").wait_for()
        p.locator(LAUNCHER).wait_for()
        return p

    def assertQuiet(self):
        self.assertEqual(self.page.locator(LAYER + ", .kon-prompt").count(), 0)
        self.assertFalse(self.errors)

    def assert_step(self, n, anchor, title, anchored=True):
        p = self.page
        p.locator(LAYER + " .kon-progress").wait_for()
        p.wait_for_timeout(260)  # 等挖孔 180ms 过渡落位
        self.assertEqual(p.locator(LAYER + " .kon-progress").inner_text(), f"{n} / 3")
        self.assertEqual(p.locator(LAYER + " .kon-title").inner_text(), title)
        self.assertTrue(p.locator(LAYER + " .kon-body").inner_text().strip())
        self.assertEqual(p.locator(LAYER + " .kon-skip").inner_text(), "跳过")
        self.assertEqual(p.locator(LAYER + " " + NEXT.split()[-1]).inner_text(),
                         "完成" if n == 3 else "下一步")
        self.assertTrue(p.locator(LAYER + " .kon-card").evaluate("""el => {
            const r = el.getBoundingClientRect();
            return r.left >= -1 && r.right <= innerWidth + 1 && r.top >= -1 && r.bottom <= innerHeight + 1 &&
                [...el.querySelectorAll('button')].every(b => {
                    const box = b.getBoundingClientRect();
                    return document.elementFromPoint(box.x + box.width / 2, box.y + box.height / 2) === b;
                });
        }"""))
        if anchored:
            detail = p.locator(LAYER + " .kon-card").evaluate("""(el, sel) => {
                const anchor = document.querySelector(sel);
                const hole = document.querySelector('.kon-hole');
                if (!anchor || hole.hidden) return {ok: false, why: 'missing-or-hidden'};
                const a = anchor.getBoundingClientRect(), h = hole.getBoundingClientRect();
                const c = el.getBoundingClientRect();
                const covers = h.left <= a.left + 1 && h.right >= a.right - 1 &&
                    h.top <= a.top + 1 && h.bottom >= a.bottom - 1;
                const overlaps = !(c.right <= h.left || c.left >= h.right || c.bottom <= h.top || c.top >= h.bottom);
                return {ok: covers && !overlaps, covers, overlaps, anchor: sel,
                    a: [a.left, a.top, a.right, a.bottom], h: [h.left, h.top, h.right, h.bottom],
                    c: [c.left, c.top, c.right, c.bottom]};
            }""", anchor)
            self.assertTrue(detail["ok"], detail)
        else:
            self.assertTrue(p.locator(LAYER + " .kon-hole").evaluate("el => el.hidden"))
            self.assertTrue(p.locator(LAYER + " .kon-card").evaluate("""el => {
                const r = el.getBoundingClientRect();
                return Math.abs((r.left + r.right) / 2 - innerWidth / 2) < innerWidth * 0.25 &&
                    r.top >= -1 && r.bottom <= innerHeight + 1;
            }"""))

    def test_three_anchored_steps_on_simple_desk(self):
        for width in (320, 390, 1366):
            for prefix in ("", "/kunyu"):
                with self.subTest(width=width, prefix=prefix):
                    p = self.start(prefix, width)
                    self.open_simple_desk()
                    before = list(self.documents)
                    self.click(LAUNCHER)
                    for i, (anchor, title) in enumerate(STEPS, start=1):
                        if i == 3:
                            visible = p.locator(anchor).evaluate("""el => {
                                const r = el.getBoundingClientRect();
                                return r.width > 2 && r.height > 2;
                            }""")
                            self.assert_step(i, anchor, title, anchored=visible)
                        else:
                            self.assert_step(i, anchor, title)
                        self.assertNotIn("会议未确认空闲", p.locator(LAYER).inner_text())
                        if i == 1:
                            p.keyboard.press("Tab")
                            self.assertEqual(p.locator(LAYER + " .kon-skip").evaluate("el => el === document.activeElement"), True)
                        self.click(NEXT)
                    p.locator(LAYER).wait_for(state="hidden")
                    self.assertEqual(self.documents, before)
                    self.assertEqual(p.url, self.entry + CONSOLE)
                    self.assertTrue(p.evaluate("JSON.parse(localStorage.kunyu_onboarding_v2).done"))
                    self.assertIsNone(p.evaluate("sessionStorage.getItem('kunyu_onboarding_active')"))
                    p.locator(LAUNCHER).wait_for()
                    self.assertFalse(self.errors)
                    p.context.close()

    def test_skip_escape_replay_and_legacy_v1(self):
        p = self.start(width=1366)
        self.open_simple_desk()
        self.click(LAUNCHER)
        self.assert_step(1, *STEPS[0])
        self.click(SKIP)
        p.locator(LAYER).wait_for(state="hidden")
        self.assertTrue(p.evaluate("JSON.parse(localStorage.kunyu_onboarding_v2).done"))
        self.click(LAUNCHER)
        self.assert_step(1, *STEPS[0])
        p.keyboard.press("Escape")
        p.locator(LAYER).wait_for(state="hidden")
        self.assertTrue(p.locator(LAUNCHER).is_visible())
        # Manual replay works even after completion and for a v1-completed user.
        p.evaluate("localStorage.setItem('kunyu_onboarding_v1', JSON.stringify({done: true, prompted: true}))")
        p.evaluate("localStorage.removeItem('kunyu_onboarding_v2')")
        p.reload()
        p.locator("#directorGuide #guideNext").wait_for()
        self.click(LAUNCHER)
        self.assert_step(1, *STEPS[0])
        p.keyboard.press("Escape")
        p.locator(LAYER).wait_for(state="hidden")
        self.assertTrue(p.evaluate("JSON.parse(localStorage.kunyu_onboarding_v2).done"))
        self.assertFalse(self.errors)
        p.context.close()

    def test_manual_open_works_when_meeting_busy_or_state_unknown(self):
        for case in ("busy", "unavailable", "projecting"):
            with self.subTest(case=case):
                p = self.start(width=1366)
                if case == "busy":
                    self.host = {"running": True, "brain": {"state": "discussing"}}
                    self.show["meeting"].update({"running": True, "state": "discussing"})
                    self.show["program"] = {"scene": "avatar_live", "data": {}}
                elif case == "projecting":
                    self.show["display"]["bigscreen"] = True
                    self.show["program"] = {"scene": "blackout", "data": {}}
                    self.show["stage"]["viewport"]["visible"] = True
                else:
                    self.unavailable = True
                p.goto(self.entry + CONSOLE)
                p.locator(LAUNCHER).wait_for()
                self.click(LAUNCHER)
                self.assert_step(1, *STEPS[0])
                text = p.locator(LAYER).inner_text()
                for phrase in ("会议未确认空闲", "当前页不适用", "状态未确认", "大屏未确认"):
                    self.assertNotIn(phrase, text)
                self.click(NEXT)
                self.assert_step(2, *STEPS[1])
                self.click(NEXT)
                target_visible = p.locator(STEPS[2][0]).evaluate("""el => {
                    const r = el.getBoundingClientRect();
                    return r.width > 2 && r.height > 2;
                }""")
                self.assert_step(3, *STEPS[2], anchored=target_visible)
                p.keyboard.press("Escape")
                p.locator(LAYER).wait_for(state="hidden")
                self.assertFalse(self.errors)
                p.context.close()

    def test_full_desk_uses_centered_fallback_without_crashing(self):
        p = self.start(width=1366)
        self.open_simple_desk()
        self.click("#guideDetails > summary")
        self.click("#guideAdvanced")
        p.locator("#directorGuide.dg-full").wait_for(state="attached")
        p.locator("#guideAdvanced").wait_for()
        p.locator(LAUNCHER).wait_for()
        self.assertTrue(p.locator(LAUNCHER).evaluate("el => el.getBoundingClientRect().width > 2"))
        self.click(LAUNCHER)
        self.assert_step(1, *STEPS[0], anchored=False)
        self.click(NEXT)
        self.assert_step(2, *STEPS[1], anchored=False)
        self.click(NEXT)
        target_visible = p.locator(STEPS[2][0]).evaluate("""el => {
            const r = el.getBoundingClientRect();
            return r.width > 2 && r.height > 2;
        }""")
        self.assert_step(3, *STEPS[2], anchored=target_visible)
        self.click(NEXT)
        p.locator(LAYER).wait_for(state="hidden")
        self.assertTrue(p.evaluate("JSON.parse(localStorage.kunyu_onboarding_v2).done"))
        self.assertFalse(self.errors)
        p.context.close()

    def test_auto_prompt_only_on_index_first_visit_and_safe_idle(self):
        p = self.start(width=1366)
        p.goto(self.entry + "index.html")
        p.locator(".kon-prompt").wait_for()
        self.assertEqual(p.locator(LAUNCHER).count(), 1)
        self.assertTrue(p.locator(LAUNCHER).is_visible())
        self.assertIn("新手引导", p.locator(".kon-prompt").inner_text())
        self.click(".kon-prompt .kon-ack")
        p.locator(".kon-prompt").wait_for(state="detached")
        p.reload()
        p.wait_for_timeout(900)
        self.assertQuiet()
        self.assertTrue(p.evaluate("JSON.parse(localStorage.kunyu_onboarding_v2).prompted"))
        p.context.close()

        # 会议进行中、投屏中、全屏或彩排参数：不自动提示。
        for case in ("meeting", "bigscreen", "rehearsal", "fullscreen", "display"):
            with self.subTest(case=case):
                p = self.start(width=1366)
                if case == "meeting":
                    self.host = {"running": True, "brain": {"state": "discussing"}}
                    self.show["meeting"].update({"running": True, "state": "discussing"})
                elif case == "bigscreen":
                    self.show["display"]["bigscreen"] = True
                query = "index.html?rehearsal=1" if case == "rehearsal" else "index.html"
                p.goto(self.entry + query)
                if case == "fullscreen":
                    p.evaluate("document.documentElement.requestFullscreen()")
                    p.wait_for_timeout(200)
                    if not p.evaluate("!!document.fullscreenElement"):
                        p.context.close()
                        continue
                if case == "display":
                    p.goto(self.entry + "index.html?role=display")
                p.wait_for_timeout(1000)
                self.assertQuiet()
                p.context.close()

        # 首页自己就是舞台页时，本窗 viewport.visible 不等于别处投屏（#355）。
        p = self.start(width=1366)
        self.show["stage"]["viewport"]["visible"] = True
        p.goto(self.entry + "index.html")
        p.locator(".kon-prompt").wait_for()
        self.assertEqual(p.locator(LAUNCHER).count(), 1)
        p.context.close()

    def test_stage_page_never_shows_prompt_or_launcher(self):
        for query in ("index.html?show_control=1", "index.html?show_control=1&rundown_id=demo",
                      "index.html?rundown_id=demo", "index.html?viewer=1",
                      "index.html?role=viewer", "index.html?session=demo"):
            with self.subTest(query=query):
                p = self.start(width=1366)
                p.goto(self.entry + query)
                p.wait_for_timeout(1100)
                self.assertEqual(p.locator(".kon-prompt").count(), 0)
                self.assertEqual(p.locator(".kon-launcher").count(), 0)
                self.assertEqual(p.locator(".kon-layer").count(), 0)
                self.assertFalse(self.errors)
                p.context.close()

    def test_home_launcher_runs_home_tour_in_place(self):
        for width in (1440, 390):
            for prefix in ("", "/kunyu"):
                with self.subTest(width=width, prefix=prefix):
                    p = self.start(prefix, width)
                    p.goto(self.entry + "index.html")
                    p.locator(LAUNCHER).wait_for()
                    self.assertEqual(p.locator(LAUNCHER).inner_text(), "新手引导")
                    box = p.locator(LAUNCHER).evaluate("""el => {
                        const r = el.getBoundingClientRect();
                        const inner = document.querySelector('.header-inner');
                        return {left: r.left, right: r.right, width: r.width, height: r.height,
                            vw: innerWidth, overflow: inner.scrollWidth - inner.clientWidth};
                    }""")
                    self.assertGreater(box["width"], 2)
                    self.assertGreaterEqual(box["height"], 44)
                    self.assertGreaterEqual(box["left"], 0)
                    self.assertLessEqual(box["right"], box["vw"] + 1)
                    self.assertLessEqual(box["overflow"], 1, box)
                    # 已完成的老用户也可在首页重看，不被状态拦截，也不跳编导台。
                    p.evaluate("localStorage.setItem('kunyu_onboarding_v2', JSON.stringify({done: true, prompted: true}))")
                    before = list(self.documents)
                    self.click(LAUNCHER)
                    for i, (anchor, title) in enumerate(HOME_STEPS, start=1):
                        if i == 1:
                            actual = ".home-start-btn" if width < 600 else "#homeStartMeetingTop"
                        else:
                            actual = anchor
                        self.assert_step(i, actual, title)
                        self.assertNotIn("会议未确认空闲", p.locator(LAYER).inner_text())
                        self.click(NEXT)
                    p.locator(LAYER).wait_for(state="hidden")
                    self.assertEqual(p.url, self.entry + "index.html")
                    self.assertEqual(self.documents, before)
                    self.assertTrue(p.evaluate("JSON.parse(localStorage.kunyu_onboarding_v2).done"))
                    self.assertIsNone(p.evaluate("sessionStorage.getItem('kunyu_onboarding_start')"))
                    # 刷新不再自动重开；手动入口仍可用。
                    p.reload()
                    p.locator(LAUNCHER).wait_for()
                    p.wait_for_timeout(350)
                    self.assertEqual(p.locator(LAYER).count(), 0)
                    self.click(LAUNCHER)
                    self.assert_step(1, ".home-start-btn" if width < 600 else "#homeStartMeetingTop", "开始会议")
                    p.keyboard.press("Escape")
                    p.locator(LAYER).wait_for(state="hidden")
                    self.assertFalse(self.errors)
                    p.context.close()

    def test_launcher_only_on_index_and_console_and_fail_safe_assets(self):
        p = self.start(width=1366)
        for page in ("kickoff.html", "meeting-agenda.html", "host.html", "minutes.html"):
            with self.subTest(page=page):
                self.assets.clear()
                p.goto(self.entry + page)
                p.wait_for_timeout(350)
                self.assertEqual(p.locator(LAUNCHER).count(), 0)
                self.assertEqual(p.locator(".kon-layer").count(), 0)
                self.assertFalse(any("onboarding" in a for a in self.assets), page)
                self.assertFalse(self.errors)
        p.goto(self.entry + "index.html")
        p.locator(LAUNCHER).wait_for()
        self.assertTrue(p.locator(LAUNCHER).is_visible())
        self.assertEqual(p.locator(".kon-layer").count(), 0)
        self.assertFalse(self.errors)
        for blocked in ("assets/js/onboarding.js", "assets/onboarding.css"):
            with self.subTest(blocked=blocked):
                p.context.close()
                p = self.start(width=1366, blocked=blocked)
                p.goto(self.entry + CONSOLE)
                p.locator("#directorGuide #guideNext").wait_for()
                p.wait_for_timeout(350)
                self.assertEqual(p.locator(LAUNCHER).count(), 0)
                self.assertEqual(p.locator(".kon-layer").count(), 0)
                self.assertEqual(p.locator(".kon-prompt").count(), 0)
                self.assertTrue(p.locator("#directorGuide #guideNext").is_visible())
                self.assertFalse(self.errors)
        p.context.close()

    def test_light_theme_computed_colors_and_contrast(self):
        read_js = """(selectors) => {
            const parse = (s) => {
                const m = s.match(/rgba?\\(([^)]+)\\)/);
                if (!m) return null;
                const p = m[1].split(',').map(v => parseFloat(v));
                return {r: p[0], g: p[1], b: p[2], a: p.length > 3 ? p[3] : 1};
            };
            const over = (c, bg) => ({
                r: c.r * c.a + bg.r * (1 - c.a),
                g: c.g * c.a + bg.g * (1 - c.a),
                b: c.b * c.a + bg.b * (1 - c.a), a: 1});
            const lum = (c) => {
                const f = (v) => { v /= 255; return v <= 0.04045 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4); };
                return 0.2126 * f(c.r) + 0.7152 * f(c.g) + 0.0722 * f(c.b);
            };
            const contrast = (fg, bg) => {
                const a = lum(fg), b = lum(bg);
                return (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05);
            };
            const out = {};
            for (const sel of selectors) {
                const el = document.querySelector(sel);
                if (!el) continue;
                const cs = getComputedStyle(el);
                let bg = parse(cs.backgroundColor), node = el;
                while ((!bg || bg.a === 0) && node.parentElement) {
                    node = node.parentElement;
                    bg = parse(getComputedStyle(node).backgroundColor);
                }
                out[sel] = {color: cs.color, backgroundColor: cs.backgroundColor,
                    outlineColor: cs.outlineColor, boxShadow: cs.boxShadow};
                if (bg && bg.a > 0) {
                    const eff = over(bg, {r: 255, g: 255, b: 255, a: 1});
                    out[sel].contrast = contrast(parse(cs.color), eff);
                }
            }
            return out;
        }"""
        selectors = [LAYER + " .kon-card", LAYER + " .kon-body", LAYER + " .kon-progress",
                     LAYER + " .kon-skip", LAYER + " .kon-hole"]
        p = self.start(width=1366)
        self.open_simple_desk()
        self.click(LAUNCHER)
        self.assert_step(1, *STEPS[0])
        dark = p.evaluate(read_js, selectors)
        p.evaluate("window.KunyuTheme.set('light')")
        p.wait_for_timeout(100)
        light = p.evaluate(read_js, selectors)
        card, body = LAYER + " .kon-card", LAYER + " .kon-body"
        self.assertEqual(dark[card]["backgroundColor"], "rgba(18, 20, 24, 0.82)")
        self.assertEqual(dark[card]["color"], "rgb(245, 247, 250)")
        self.assertEqual(dark[body]["color"], "rgb(198, 203, 212)")
        self.assertEqual(dark[LAYER + " .kon-hole"]["outlineColor"], "rgba(255, 255, 255, 0.28)")
        self.assertEqual(light[card]["backgroundColor"], "rgba(255, 255, 255, 0.94)")
        self.assertEqual(light[card]["color"], "rgb(24, 24, 27)")
        self.assertEqual(light[body]["color"], "rgb(63, 63, 70)")
        self.assertEqual(light[LAYER + " .kon-progress"]["color"], "rgb(82, 82, 91)")
        self.assertEqual(light[LAYER + " .kon-skip"]["color"], "rgb(82, 82, 91)")
        self.assertEqual(light[LAYER + " .kon-hole"]["outlineColor"], "rgba(24, 24, 27, 0.6)")
        self.assertIn("rgba(24, 24, 27, 0.38)", light[LAYER + " .kon-hole"]["boxShadow"])
        for sel in (card, body, LAYER + " .kon-progress", LAYER + " .kon-skip"):
            with self.subTest(sel=sel):
                self.assertNotEqual(light[sel]["color"], dark[sel]["color"])
                self.assertGreaterEqual(light[sel]["contrast"], 4.5)
        self.assertFalse(self.errors)
        p.context.close()

        # 首页底部自动提示卡同样有浅色变体。
        p = self.start(width=1366)
        p.goto(self.entry + "index.html")
        p.locator(".kon-prompt").wait_for()
        prompt = p.locator(".kon-prompt")
        dark_bg = prompt.evaluate("el => getComputedStyle(el).backgroundColor")
        p.evaluate("window.KunyuTheme.set('light')")
        p.wait_for_timeout(100)
        prompt_dark = p.evaluate(read_js, [".kon-prompt", ".kon-prompt-copy span", ".kon-prompt .kon-ack"])
        light_prompt = p.evaluate(read_js, [".kon-prompt", ".kon-prompt-copy span", ".kon-prompt .kon-ack"])
        self.assertEqual(dark_bg, "rgba(18, 20, 24, 0.9)")
        self.assertEqual(light_prompt[".kon-prompt"]["backgroundColor"], "rgba(255, 255, 255, 0.96)")
        self.assertEqual(light_prompt[".kon-prompt"]["color"], "rgb(24, 24, 27)")
        self.assertEqual(light_prompt[".kon-prompt-copy span"]["color"], "rgb(82, 82, 91)")
        self.assertGreaterEqual(light_prompt[".kon-prompt-copy span"]["contrast"], 4.5)
        self.assertEqual(prompt_dark[".kon-prompt .kon-ack"]["backgroundColor"], "rgb(215, 0, 27)")
        self.assertEqual(light_prompt[".kon-prompt .kon-ack"]["backgroundColor"], "rgb(215, 0, 27)")
        self.assertFalse(self.errors)
        p.context.close()

    def test_auto_prompt_closes_when_live_state_starts(self):
        p = self.start(width=1366)
        p.goto(self.entry + "index.html")
        p.locator(".kon-prompt").wait_for()
        p.evaluate("document.body.classList.add('directed-projection')")
        p.locator(".kon-prompt").wait_for(state="detached")
        self.assertFalse(self.errors)
        p.context.close()


if __name__ == "__main__":
    unittest.main()
