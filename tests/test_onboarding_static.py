"""#235 回归：失败安全入口、首页自动门禁、首页一次性跳转与编导台 3 步就地引导。"""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PAGES = ("index.html", "kickoff.html", "meeting-agenda.html",
         "console-next.html", "host.html", "minutes.html")


def _luminance(hex_color):
    values = [int(hex_color[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    linear = [v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4 for v in values]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def _contrast(fg, bg):
    a, b = sorted((_luminance(fg), _luminance(bg)), reverse=True)
    return (a + 0.05) / (b + 0.05)


class OnboardingStaticTest(unittest.TestCase):
    def test_theme_loads_onboarding_only_on_index_and_console(self):
        js = (ROOT / "web/assets/theme.js").read_text(encoding="utf-8")
        self.assertIn("var KON_PAGES = ['index.html', 'console-next.html'];", js)
        for page in ("kickoff.html", "meeting-agenda.html", "host.html", "minutes.html"):
            self.assertNotIn("'%s'" % page, js.split("var KON_PAGES", 1)[1].split("]", 1)[0])
        self.assertIn("loadOnboarding", js)
        self.assertIn("/assets/js/onboarding.js?v=20261225-header-utils", js)
        self.assertIn("/assets/onboarding.css?v=20261222-light-theme", js)
        self.assertIn("script.onerror = function () {", js)
        self.assertIn("script.onload = function ()", js)

    def test_no_page_injects_onboarding_directly(self):
        for page in PAGES:
            html = (ROOT / "web" / page).read_text(encoding="utf-8")
            with self.subTest(page=page):
                self.assertNotIn("onboarding.js", html)
                self.assertNotIn("onboarding.css", html)

    def test_console_and_home_steps_are_in_context(self):
        js = (ROOT / "web/assets/js/onboarding.js").read_text(encoding="utf-8")
        console_steps = js.split("var CONSOLE_STEPS = [", 1)[1].split("];", 1)[0]
        for selector in ("#guideNext", "#guideDetails > summary", "#guideStageLink"):
            self.assertIn(selector, console_steps)
        for title in ("只需要按这个按钮", "更多操作", "直播大屏"):
            self.assertIn(title, console_steps)
        home_steps = js.split("var HOME_STEPS = [", 1)[1].split("];", 1)[0]
        for selector in ("#homeStartMeetingTop", ".home-start-btn", "#homeStartMeeting", "#coverExperience",
                         "#manageTrigger", ".site-header .brand"):
            self.assertIn(selector, home_steps)
        for title in ("开始会议", "更多操作", "直播大屏"):
            self.assertIn(title, home_steps)
        for token in ("kunyu_onboarding_v2", "kunyu_onboarding_v1", "'下一步'", "'完成'", "'跳过'", "Escape",
                      "currentSteps", "resolveTarget", "launcher.addEventListener('click', start);"):
            self.assertIn(token, js)
        self.assertNotIn("openFromHome", js)
        self.assertNotIn("kunyu_onboarding_start", js)
        self.assertNotIn("sessionStorage", js)
        self.assertNotIn("location.assign", js)
        for forbidden in ("kunyu_onboarding_active", "takeHandoff", "leaveFor", "fromHome",
                          "会议未确认空闲", "当前页不适用", "播出状态未确认", "大屏未确认", "正在播出"):
            self.assertNotIn(forbidden, js)
        index_branch = js.split("if (pageName() !== 'index.html') return;", 1)[1]
        self.assertNotIn("takeStartRequest", index_branch)
        self.assertIn("if (!isOpen) return;", js)
        # 首页首访轻提示指向主页三步，不再指路编导台。
        self.assertIn("第一次使用？先看主页新手引导", js)
        self.assertNotIn("想在开会前先熟悉编导台", js)
        self.assertNotIn("进入编导台后，点右上角", js)

    def test_stage_page_exits_before_launcher_and_prompt(self):
        js = (ROOT / "web/assets/js/onboarding.js").read_text(encoding="utf-8")
        self.assertIn("function isStageView()", js)
        self.assertIn("document.body.classList.contains('stage-page')", js)
        for key in ("show_control", "rundown_id", "viewer", "role", "director_screen", "session"):
            self.assertIn("'%s'" % key, js.split("function isStageView()", 1)[1].split("}", 1)[0])
        self.assertIn("if (isHome() && isStageView()) return;", js)
        self.assertGreaterEqual(js.count("isStageView()"), 3)

    def test_auto_prompt_guard_remains_fail_closed(self):
        js = (ROOT / "web/assets/js/onboarding.js").read_text(encoding="utf-8")
        for token in ("function canAutoStart", "/api/host/status", "/api/show/state",
                      "viewport", "baseline", "fullscreen", "AbortController"):
            self.assertIn(token, js)
        self.assertIn("if (!viewportKnown || projecting)", js)
        self.assertIn("if (pageName() !== 'index.html') return;", js)

    def test_boot_is_fail_safe_and_manual_open_does_not_guard(self):
        js = (ROOT / "web/assets/js/onboarding.js").read_text(encoding="utf-8")
        self.assertIn("function boot", js)
        self.assertIn("try {", js)
        self.assertNotIn("setTimeout(start, 600)", js)
        self.assertIn("canAutoStart().then(function (ok)", js)
        self.assertIn("function start() {", js)
        start = js.split("function start() {", 1)[1].split("}", 1)[0]
        self.assertIn("showStep(0)", start)
        self.assertNotIn("canAutoStart", start)
        self.assertNotIn("localSafe", start)

    def test_launcher_on_index_and_console_with_mobile_hit_area(self):
        js = (ROOT / "web/assets/js/onboarding.js").read_text(encoding="utf-8")
        self.assertIn("if (!(isConsole() || isHome()) || window.self !== window.top) return;", js)
        self.assertIn("placeLauncher", js)
        self.assertIn("launcher.addEventListener('click', start);", js)
        self.assertIn("function start() {", js)
        start = js.split("function start() {", 1)[1].split("}", 1)[0]
        self.assertIn("showStep(0)", start)
        self.assertNotIn("canAutoStart", start)
        self.assertNotIn("autoSafe", start)
        css = (ROOT / "web/assets/onboarding.css").read_text(encoding="utf-8")
        self.assertIn("vertical-align: middle;", css)
        self.assertIn(".kon-prompt", css)
        self.assertIn("#directorGuide .kon-launcher", css)
        self.assertIn(".site-header .kon-launcher", css)
        self.assertIn("@media (max-width: 560px)", css)
        guide_css = (ROOT / "web/assets/director-guide.css").read_text(encoding="utf-8")
        self.assertNotIn(".kon-launcher", guide_css)

    def test_light_theme_surfaces_and_contrast(self):
        css = (ROOT / "web/assets/onboarding.css").read_text(encoding="utf-8")
        # 暗色主题保持不变
        self.assertIn("background: rgba(18, 20, 24, .82);", css)
        self.assertIn("color: #F5F7FA;", css)
        light = css.split('html[data-theme="light"] .kon-hole', 1)[1]
        for selector in ('.kon-card', '.kon-body', '.kon-progress', '.kon-btn.kon-skip', '.kon-prompt',
                         '.kon-prompt-copy span', '.kon-btn:not(.kon-btn-primary)'):
            self.assertIn('html[data-theme="light"] ' + selector, css)
        self.assertIn("outline-color: rgba(24, 24, 27, .6);", light.split("}", 1)[0])
        self.assertIn("background: rgba(255, 255, 255, .94);", light.split(".kon-card", 1)[1].split("}", 1)[0])
        self.assertIn("background: rgba(255, 255, 255, .96);", light.split(".kon-prompt ", 1)[1].split("}", 1)[0])
        # 红主按钮保持不变
        self.assertIn(".kon-btn-primary { border-color: transparent; background: #D7001B; color: #fff;", css)
        self.assertNotIn('html[data-theme="light"] .kon-btn-primary', css)
        # 浅色卡片（白底）上的文字对比度：正文 >=4.5，次要文字 >=3
        self.assertGreaterEqual(_contrast("#18181B", "#FFFFFF"), 4.5)
        self.assertGreaterEqual(_contrast("#3F3F46", "#FFFFFF"), 4.5)
        self.assertGreaterEqual(_contrast("#52525B", "#FFFFFF"), 4.5)
        self.assertGreaterEqual(_contrast("#27272A", "#FFFFFF"), 4.5)


    def test_stage_page_background_and_home_min_height(self):
        css = (ROOT / "web/assets/theme.css").read_text(encoding="utf-8")
        self.assertIn("html[data-theme] body.stage-page,", css)
        self.assertIn("html[data-theme]:has(body.stage-page)", css)
        self.assertIn("background: #050506 !important;", css.split("body.stage-page", 1)[1].split("}", 1)[0])
        html = (ROOT / "web/index.html").read_text(encoding="utf-8")
        self.assertIn("min-height: calc(100svh - 67px);", html)
        self.assertNotIn("min-height: calc(100svh - 61px);", html)

if __name__ == "__main__":
    unittest.main()
