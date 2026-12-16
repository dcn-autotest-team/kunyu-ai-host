"""#493: English tools have real, distinct tap targets. No network or mutation."""
import os
from pathlib import Path
import unittest
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright


WEB = Path(__file__).resolve().parents[1] / "web"
PAGES = ("index-en.html", "admin-en.html", "avatar-en.html", "avatars-en.html", "tts/index-en.html")

# Check actual boxes, not theoretical ::after areas that can overlap a neighbour.
AUDIT = """() => {
    const visible = el => el.checkVisibility({checkOpacity:true, checkVisibilityCSS:true}) &&
        el.getBoundingClientRect().width && el.getBoundingClientRect().height;
    const small = el => {
        const {width, height} = el.getBoundingClientRect();
        return width < 44 || height < 44;
    };
    const issues = [];
    for (const el of document.querySelectorAll(
        'button, a[href], input:not([type=hidden]), select, textarea, [role=button], label[for], summary'
    )) {
        if (!visible(el) || !small(el)) continue;
        const label = el.type === 'checkbox' && el.closest('label');
        if (!label || small(label)) issues.push(el.outerHTML.slice(0, 90));
    }
    for (const el of document.body.querySelectorAll('*')) {
        if (visible(el) && parseFloat(getComputedStyle(el).fontSize) < 12 &&
            [...el.childNodes].some(n => n.nodeType === 3 && n.textContent.trim()))
            issues.push('small text: ' + el.outerHTML.slice(0, 90));
    }
    for (const el of document.querySelectorAll('html, #voiceListContainer'))
        if (el.scrollWidth > el.clientWidth + 1) issues.push('overflow: ' + (el.id || el.tagName));
    return issues;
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
            data = {"avatars": [{"avatar_id": "test", "name": "Sample", "status": "completed"}],
                    "tasks": [{"task_id": "1", "avatar_id": "test", "model_type": "wav2lip",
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
                                expect(page.locator("#avatarGrid .card-actions")).to_be_visible()
                            if name == "avatar-en.html":
                                expect(page.locator("#taskList .badge")).to_be_visible()
                            if name == "tts/index-en.html":
                                expect(page.locator(".badge-uploaded")).to_have_count(16)
                                page.select_option("#synthTaskType", "VoiceDesign")
                                page.select_option("#synthTaskType", "Base")
                            page.evaluate("document.fonts.ready")
                            self.assertEqual([], page.evaluate(AUDIT))
                            if name == "tts/index-en.html":
                                self.check_voice_actions(page, width == 390)
                            self.assertEqual([], self.unexpected)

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
