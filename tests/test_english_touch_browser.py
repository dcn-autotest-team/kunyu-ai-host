"""#493: English tools have real, distinct tap targets. No network or mutation."""
import os
from pathlib import Path
import unittest
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright


WEB = Path(__file__).resolve().parents[1] / "web"
PAGES = ("index-en.html", "admin-en.html", "avatar-en.html", "avatars-en.html", "tts/index-en.html")

# Check actual boxes, not theoretical ::after areas that can overlap a neighbour.
# The native checkbox itself may stay small: its 44×44 label is the real target.
AUDIT = """() => {
    const visible = el => el.checkVisibility({checkOpacity:true, checkVisibilityCSS:true}) &&
        el.getBoundingClientRect().width && el.getBoundingClientRect().height;
    const result = {total: 0, lt44: 0, lt24: 0, minTextPx: 12, issues: [], overflow: []};
    for (const el of document.querySelectorAll(
        'button, a[href], input:not([type=hidden]), select, textarea, [role=button], label[for], summary'
    )) {
        if (!visible(el)) continue;
        result.total++;
        const {width, height} = el.getBoundingClientRect();
        const label = el.type === 'checkbox' && el.closest('label');
        if (label && label.getBoundingClientRect().width >= 44 &&
            label.getBoundingClientRect().height >= 44) continue;
        if (width < 24 || height < 24) result.lt24++;
        if (width < 44 || height < 44) {
            result.lt44++;
            result.issues.push('target: ' + el.outerHTML.slice(0, 90));
        }
    }
    for (const el of document.body.querySelectorAll('*')) {
        if (!visible(el)) continue;
        const fs = parseFloat(getComputedStyle(el).fontSize);
        if (fs < result.minTextPx &&
            [...el.childNodes].some(n => n.nodeType === 3 && n.textContent.trim()))
            result.minTextPx = fs;
        if (fs < 12 && [...el.childNodes].some(n => n.nodeType === 3 && n.textContent.trim()))
            result.issues.push('small text: ' + el.outerHTML.slice(0, 90));
    }
    for (const el of document.querySelectorAll('html, #voiceListContainer'))
        if (el.scrollWidth > el.clientWidth + 1)
            result.overflow.push('overflow: ' + (el.id || el.tagName));
    return result;
}"""


class EnglishTouchBrowser(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        firefox = os.getenv("KUNYU_TEST_FIREFOX")
        cls.browser = (pw.firefox if firefox else pw.chromium).launch(
            executable_path=firefox or os.getenv("KUNYU_TEST_CHROMIUM"))
        cls.addClassCleanup(cls.browser.close)

    def serve(self, route):
        req = route.request
        url = urlsplit(req.url)
        if req.method != "GET" or url.hostname != "fixture.invalid":
            self.unexpected.append((req.method, url.path))
            return route.abort()
        path = url.path.removeprefix("/kunyu/").lstrip("/")
        if path in ("_tts/v1/audio/voices", "v1/audio/voices"):
            return route.fulfill(json={"voices": ["Preset"], "uploaded_voices": [
                {"name": f"Voice-{i}", "ref_text": "Sample" * 12} for i in range(16)]})
        if path.startswith("api/"):
            data = {"avatars": [{"avatar_id": f"avatar-{i}", "name": f"Sample {i}",
                                 "status": "completed"} for i in range(14)],
                    "tasks": [{"task_id": "1", "avatar_id": "avatar-0", "model_type": "wav2lip",
                               "status": "completed", "created_at": 1700000000}]}
            return route.fulfill(json={"code": 0, "data": data})
        if path == "VERSION":
            return route.fulfill(body="test")
        asset = (WEB / path).resolve()
        if asset.is_relative_to(WEB) and asset.is_file():
            return route.fulfill(path=asset)
        return route.fulfill(status=404)

    def test_real_targets(self):
        for width, height, base in [(390, 844, "https://fixture.invalid/kunyu/"),
                                    (1440, 900, "http://fixture.invalid:8002/")]:
            for theme in ("dark", "light"):
                with self.browser.new_context(viewport={"width": width, "height": height},
                                              has_touch=width == 390, service_workers="block") as ctx:
                    self.unexpected = []
                    ctx.route("**/*", self.serve)
                    page = ctx.new_page()
                    page.on("pageerror", lambda e: self.unexpected.append(str(e)))
                    for name in PAGES:
                        with self.subTest(width=width, theme=theme, page=name):
                            page.goto(base + name + "?theme=" + theme)
                            expect(page.locator("html")).to_have_attribute("data-theme", theme)
                            if name == "avatars-en.html":
                                expect(page.locator("#avatarGrid .card-actions")).to_have_count(14)
                            if name == "avatar-en.html":
                                expect(page.locator("#taskList .badge")).to_be_visible()
                            if name == "tts/index-en.html":
                                expect(page.locator(".badge-uploaded")).to_have_count(16)
                                page.select_option("#synthTaskType", "VoiceDesign")
                                page.select_option("#synthTaskType", "Base")
                            page.evaluate("document.fonts.ready")
                            self.assert_baseline(page, name)
                            self.check_known_text(page, name)
                            if name == "avatar-en.html":
                                page.locator('a[data-bs-toggle="collapse"]').click()
                                expect(page.locator("#advancedParams")).to_be_visible()
                                self.assert_baseline(page, name + " (advanced open)")
                            if name == "tts/index-en.html":
                                self.check_voice_actions(page, width == 390)
                            self.assertEqual([], self.unexpected)

    def assert_baseline(self, page, label):
        res = page.evaluate(AUDIT)
        self.assertGreater(res["total"], 0, label)
        self.assertEqual([], res["issues"], label)
        self.assertEqual(0, res["lt44"], label)
        self.assertEqual(0, res["lt24"], label)
        self.assertEqual([], res["overflow"], label)
        self.assertGreaterEqual(res["minTextPx"], 12, label)

    def check_known_text(self, page, name):
        # #493: these were the 11px/11.2px status labels called out by QA.
        selectors = {".session-badge", ".en-sid"} if name == "index-en.html" else set()
        if name == "tts/index-en.html":
            sizes = page.locator(".badge-uploaded").evaluate_all(
                "els => els.map(e => parseFloat(getComputedStyle(e).fontSize))")
            self.assertEqual(16, len(sizes))
            self.assertTrue(min(sizes) >= 12, sizes)
        for selector in selectors:
            loc = page.locator(selector).first
            self.assertGreaterEqual(
                float(loc.evaluate("e => parseFloat(getComputedStyle(e).fontSize)")), 12, selector)

    def check_voice_actions(self, page, touch):
        row = page.locator(".voice-table tbody tr").last
        def hit(target, top):
            target.scroll_into_view_if_needed()
            b = target.bounding_box()
            action = target.tap if touch else target.click
            action(position={"x": b["width"] / 2, "y": 2 if top else b["height"] - 3}, timeout=5000)

        for top in (True, False):
            hit(page.locator("label[for=serverUrl]"), top)
            expect(page.locator("#serverUrl")).to_be_focused()
            page.select_option("#synthVoice", "Preset")
            hit(row.get_by_title("Use this voice"), top)
            expect(page.locator("#synthVoice")).to_have_value("Voice-15")
            expect(page.locator("#synthText")).to_be_focused()
            expect(page.locator("#synthText")).to_be_in_viewport()
            hit(row.get_by_title("Delete this voice"), top)
            dialog = page.locator("dialog[open]")
            expect(dialog).to_contain_text('Delete voice "Voice-15"?')
            dialog.get_by_role("button", name="Cancel").click()
            expect(dialog).to_have_count(0)
            expect(page.locator(".badge-uploaded")).to_have_count(16)
