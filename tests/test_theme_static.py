"""Static wiring checks for the unified theme layer."""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
THEME_JS = ROOT / "web" / "assets" / "theme.js"
THEME_CSS = ROOT / "web" / "assets" / "theme.css"

PAGES = [
    "web/admin.html",
    "web/admin-en.html",
    "web/avatar.html",
    "web/avatar-en.html",
    "web/avatars.html",
    "web/avatars-en.html",
    "web/docs.html",
    "web/minutes.html",
    "web/tts/index.html",
    "web/tts/index-en.html",
    "web/tts/voice.html",
    "web/virtualcam.html",
    "web/voice_ab.html",
    "web/index-en.html",
    "web/manage.html",
    "web/templates.html",
    "web/host.html",
    "web/meeting-agenda.html",
]


class ThemeStaticTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.js = THEME_JS.read_text(encoding="utf-8")
        cls.css = THEME_CSS.read_text(encoding="utf-8")

    def test_theme_assets_exist_and_are_self_hosted(self):
        self.assertTrue(THEME_JS.is_file(), THEME_JS)
        self.assertTrue(THEME_CSS.is_file(), THEME_CSS)
        self.assertIn("kunyu_theme", self.js)
        self.assertIn("data-theme", self.css)
        self.assertNotIn("cdn.jsdelivr.net", self.js)
        self.assertNotIn("unpkg.com", self.js)

    def test_pages_wire_theme_and_tokens(self):
        for rel in PAGES:
            path = ROOT / rel
            self.assertTrue(path.is_file(), path)
            html = path.read_text(encoding="utf-8")
            self.assertIn("/assets/theme.js", html, rel)
            self.assertIn("data-theme", html, rel)
            # host.html keeps its stage palette inline; all other pages
            # consume the shared token stylesheet.
            if rel != "web/host.html":
                self.assertIn("/assets/theme.css", html, rel)

    def test_narrow_viewport_navbar_brand_can_shrink(self):
        """T-15：kutai 字标是 2221×223 超宽图，375 下必须允许收缩/换行。"""
        for rel in ("web/avatar.html", "web/tts/voice.html", "web/tts/index-en.html"):
            html = (ROOT / rel).read_text(encoding="utf-8")
            self.assertIn("@media (max-width: 767.98px)", html, rel)
            block = html.split("@media (max-width: 767.98px)", 1)[1]
            self.assertIn(".navbar > .container-fluid { flex-wrap: wrap;", block, rel)
            self.assertIn(".navbar-brand { min-width: 0;", block, rel)
            self.assertIn(".navbar-brand img { height: auto; max-width: 200px; }", block, rel)
            self.assertIn("white-space: normal", block, rel)

    def test_voice_page_autoconnects_on_init(self):
        """T-16：两种语言都先读配置，再静默连接；手工操作与首次连接用同一引擎。"""
        for rel in ("web/tts/voice.html", "web/tts/index-en.html"):
            html = (ROOT / rel).read_text(encoding="utf-8")
            self.assertIn('/assets/js/tts-voice-engine.js', html)
            init = html.split("window.addEventListener('DOMContentLoaded'", 1)[1]
            self.assertLess(init.index("loadConfig();"), init.index("checkServerOnInit();"))
        engine = (ROOT / "web/assets/js/tts-voice-engine.js").read_text(encoding="utf-8")
        self.assertIn("checkServerOnInit: () => probe(true)", engine)
        self.assertIn("/v1/audio/voices", engine)
        self.assertIn("renderVoiceList(data)", engine)
        self.assertIn("reset(failure(err, base))", engine)
        self.assertNotIn("showToast", engine)

    def test_voice_page_explains_service_vs_venue_voices(self):
        """T-17：本页是 TTS 服务预设音色，与会场节目音色库（/api/host/voices）不是同一份。"""
        html = (ROOT / "web" / "tts" / "voice.html").read_text(encoding="utf-8")
        self.assertIn("/api/host/voices", html)
        self.assertIn("会场节目音色库", html)
        self.assertIn("TTS 服务预设音色", html)

    def test_theme_key_is_shared_not_page_local(self):
        # manage.html migrates the old page-local key; no new page may write it.
        self.assertNotIn("kunyu_manage_theme", self.js)
        for rel in ("web/index-en.html", "web/manage.html", "web/host.html"):
            html = (ROOT / rel).read_text(encoding="utf-8")
            self.assertNotIn("localStorage.setItem('kunyu_manage_theme'", html, rel)


class TemplateCardContractTest(unittest.TestCase):
    """T-14 / E2E-14 验收契约：卡片主体只读预览，唯一激活入口是「使用此模板」按钮。

    产品口径（2026-12-11）：卡片主体不承载“激活/切换生产”，点主体只打开只读预览浮层
    （既有实现，不新增预览组件）；卡片主体永不直接切换生产。
    """

    @classmethod
    def setUpClass(cls):
        cls.html = (ROOT / "web" / "templates.html").read_text(encoding="utf-8")

    def _between(self, start, end):
        self.assertIn(start, self.html)
        block = self.html.split(start, 1)[1]
        if end:
            self.assertIn(end, block)
            block = block.split(end, 1)[0]
        return block

    def test_card_body_declares_preview_only(self):
        # .tpl-media 是卡片主体唯一可聚焦入口：只声明弹窗语义，不声明开关/激活动作。
        media_tag = self._between('<div class="tpl-media"', "</div>")
        self.assertIn('role="button"', media_tag)
        self.assertIn('aria-haspopup="dialog"', media_tag)
        self.assertIn('aria-label="预览', media_tag)
        self.assertNotIn("aria-pressed", media_tag)
        self.assertNotIn("onclick=", media_tag)
        self.assertNotIn("useTemplate(", media_tag)
        self.assertNotIn("/api/avatar/activate", media_tag)

    def test_grid_click_handler_only_opens_read_only_preview(self):
        click_block = self._between("grid.addEventListener('click'", "grid.addEventListener('keydown'")
        self.assertIn("openPreview(", click_block)
        self.assertNotIn("useTemplate(", click_block)
        self.assertNotIn("fetch(", click_block)
        self.assertNotIn("POST", click_block)
        self.assertNotIn("/api/avatar/activate", click_block)
        self.assertNotIn("aria-pressed", click_block)
        key_block = self._between("grid.addEventListener('keydown'", "function renderState()")
        self.assertIn("openPreview(", key_block)
        self.assertNotIn("useTemplate(", key_block)
        self.assertNotIn("fetch(", key_block)

    def test_open_preview_makes_no_requests(self):
        # 只读预览只拼本地 DOM；一旦出现 fetch/useTemplate 就说明主体混入了生产动作。
        preview_block = self._between("function openPreview(", "function closePreview()")
        self.assertNotIn("fetch(", preview_block)
        self.assertNotIn("useTemplate(", preview_block)
        self.assertNotIn("/api/avatar/activate", preview_block)
        html = self.html
        self.assertEqual(
            html.count("'/api/avatar/activate'"), 1,
            "激活 API 只允许出现在 useTemplate 内",
        )
        use_block = self._between("async function useTemplate(", "refreshState();\n        setInterval")
        self.assertIn("'/api/avatar/activate'", use_block)
        self.assertIn("method: 'POST'", use_block)

    def test_use_template_only_on_explicit_buttons(self):
        # useTemplate 只允许三处：函数定义、「使用此模板」按钮 onclick、页脚回滚按钮 onclick。
        lines = [ln.strip() for ln in self.html.splitlines() if "useTemplate(" in ln]
        definitions = [ln for ln in lines if ln.startswith("async function useTemplate(")]
        self.assertEqual(len(definitions), 1, lines)
        external = [ln for ln in lines if ln not in definitions]
        self.assertEqual(len(external), 2, external)
        for line in external:
            self.assertIn('<button', line)
            self.assertIn('onclick="useTemplate(', line)
        # 「使用此模板」必须且只出现在显式按钮上（另一处是页脚“回滚到 v4”按钮）。
        use_buttons = [ln for ln in external if "使用此模板" in ln]
        self.assertEqual(len(use_buttons), 1, external)
        self.assertNotIn("useTemplate(", self._between("function openPreview(", "function closePreview()"))


if __name__ == "__main__":
    unittest.main()
