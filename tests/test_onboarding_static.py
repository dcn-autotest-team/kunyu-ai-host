"""#235 回归：失败安全入口、自动门禁、入口-only 跳页与 7 步锚点。"""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PAGES = ("index.html", "kickoff.html", "meeting-agenda.html",
         "console-next.html", "host.html", "minutes.html")


class OnboardingGuardTest(unittest.TestCase):
    def test_theme_js_loads_onboarding_fail_safe_on_step_pages_only(self):
        js = (ROOT / "web/assets/theme.js").read_text(encoding="utf-8")
        for page in PAGES:
            self.assertIn("'%s'" % page, js)
        self.assertIn("loadOnboarding", js)
        self.assertIn("/assets/js/onboarding.js", js)
        self.assertIn("script.onerror = function () {", js)
        self.assertIn("script.onload = function ()", js)

    def test_no_page_injects_onboarding_directly(self):
        for page in PAGES:
            html = (ROOT / "web" / page).read_text(encoding="utf-8")
            with self.subTest(page=page):
                self.assertNotIn("onboarding.js", html)
                self.assertNotIn("onboarding.css", html)

    def test_index_exposes_four_real_anchors(self):
        html = (ROOT / "web/index.html").read_text(encoding="utf-8")
        for key in ("kickoff", "agenda", "console", "minutes"):
            self.assertIn('data-kon="%s"' % key, html)


class OnboardingAutoGuardTest(unittest.TestCase):
    def test_auto_start_requires_meeting_stage_flag_and_api_success(self):
        js = (ROOT / "web/assets/js/onboarding.js").read_text(encoding="utf-8")
        for token in ("function canAutoStart", "/api/host/status", "/api/show/state",
                      "viewport", "baseline", "fullscreen", "AbortController"):
            self.assertIn(token, js)
        self.assertIn("if (!viewportKnown || stageVisible)", js)
        self.assertIn("kunyu_onboarding_v1", js)

    def test_boot_is_fail_safe_and_never_auto_jumps(self):
        js = (ROOT / "web/assets/js/onboarding.js").read_text(encoding="utf-8")
        self.assertIn("function boot", js)
        self.assertIn("try {", js)
        self.assertIn("if (!byUser) return;", js)
        self.assertNotIn("setTimeout(start, 600)", js)
        self.assertIn("canAutoStart().then(function (ok)", js)

    def test_launcher_is_inline_in_the_theme_bar(self):
        css = (ROOT / "web/assets/onboarding.css").read_text(encoding="utf-8")
        self.assertIn("vertical-align: middle;", css)
        self.assertIn(".kon-prompt", css)
        self.assertIn("@media (max-width: 560px)", css)


if __name__ == "__main__":
    unittest.main()
