"""静态检查：舞台页/主持页的屏幕资料侧栏没有被后续改版误删。"""
import base64
import hashlib
import unittest
from pathlib import Path

WEB_DIR = Path(__file__).resolve().parent.parent / "web"


class StageSidebarStaticTest(unittest.TestCase):
    def test_shared_assets_exist(self):
        self.assertTrue((WEB_DIR / "assets" / "js" / "stage-sidebar.js").is_file())
        self.assertTrue((WEB_DIR / "assets" / "stage-sidebar.css").is_file())

    def test_markdown_it_is_vendored_with_license(self):
        vendor = WEB_DIR / "vendor" / "markdown-it" / "15.0.3"
        self.assertTrue((vendor / "markdown-it.umd.min.js").is_file())
        self.assertTrue((vendor / "LICENSE").is_file())
        self.assertTrue((vendor / "README.md").is_file())
        notice = (WEB_DIR.parent / "NOTICE").read_text(encoding="utf-8")
        self.assertIn("markdown-it 15.0.3", notice)

    def test_vendored_umd_matches_npm_integrity(self):
        # 与 npm registry 的 dist.integrity 对齐，防止文件被误改/替换。
        payload = (WEB_DIR / "vendor" / "markdown-it" / "15.0.3"
                   / "markdown-it.umd.min.js").read_bytes()
        digest = base64.b64encode(hashlib.sha512(payload).digest()).decode()
        self.assertEqual(
            digest,
            "laLRpIWeZO46pTZ9+U5bg8LSdhEPFDU8oiv+3WfgLZH/3L4v4VHHyWLbg7XQ55B4xQnoSsLQ0iW/qiiLAti0IQ==",
        )

    def test_theme_overrides_are_contained(self):
        # theme.css 的全局 table/th/h1-h6 !important 规则不能把深色资料层刷成
        # 浅色主题的深字/白底；这些显式锁定是浅色主题可读性的回归门禁。
        css = (WEB_DIR / "assets" / "stage-sidebar.css").read_text(encoding="utf-8")
        self.assertIn("html[data-theme] .ss-table", css)
        self.assertIn("html[data-theme] .ss-h", css)
        self.assertIn("overscroll-behavior: contain", css)

    def test_pages_load_markdown_it_before_sidebar(self):
        for name in ("index.html", "host.html"):
            html = (WEB_DIR / name).read_text(encoding="utf-8")
            vendor = html.index("/vendor/markdown-it/15.0.3/markdown-it.umd.min.js")
            sidebar = html.index("/assets/js/stage-sidebar.js")
            self.assertLess(vendor, sidebar, name)

    def test_index_has_stage_and_bigscreen_sidebars(self):
        html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
        self.assertIn('id="stageSidebar"', html)
        self.assertIn('id="bigscreenSidebar"', html)
        self.assertIn("/assets/js/stage-sidebar.js", html)
        self.assertIn("/assets/stage-sidebar.css", html)
        self.assertIn("startStageSidebarPolling()", html)
        self.assertIn("function stageSidebarFromChannel(data)", html)
        self.assertIn("closeStageSidebar()", html)

    def test_legacy_console_graphic_source_is_wired(self):
        # 资料是独立 DSK 源：编导台能预览/TAKE/清屏/翻页，舞台只用 show state。
        # console.html 自 2026-12-10 起是跳转页（落到 console-next），带这些控件的
        # 旧界面保留在 console-legacy.html 作为回滚入口，所以这里守回滚页。
        html = (WEB_DIR / "console-legacy.html").read_text(encoding="utf-8")
        self.assertIn('id="btnGraphicSource"', html)
        self.assertIn('data-drawer-panel="graphic"', html)
        self.assertIn('id="btnGraphicPreview"', html)
        self.assertIn('id="btnGraphicTake"', html)
        self.assertIn('id="btnGraphicClear"', html)
        self.assertIn('id="btnGraphicNext"', html)
        self.assertIn("/vendor/markdown-it/15.0.3/markdown-it.umd.min.js", html)
        self.assertIn("/assets/js/stage-sidebar.js", html)
        js = (WEB_DIR / "assets" / "console.js").read_text(encoding="utf-8")
        for action in ("graphic_preview", "graphic_take", "graphic_clear",
                       "graphic_page"):
            self.assertIn(action, js)
        stage = (WEB_DIR / "index.html").read_text(encoding="utf-8")
        self.assertIn("kunyuApplyProgramGraphic", stage)
        self.assertIn("graphic-side", stage)
        sidebar = (WEB_DIR / "assets" / "js" / "stage-sidebar.js").read_text(
            encoding="utf-8")
        self.assertIn("paginateBlocks", sidebar)

    def test_host_fullscreen_sidebar_is_wired(self):
        html = (WEB_DIR / "host.html").read_text(encoding="utf-8")
        self.assertIn('id="hostStageSidebar"', html)
        self.assertIn("/assets/js/stage-sidebar.js", html)
        self.assertIn("/assets/stage-sidebar.css", html)
        self.assertIn("renderHostStageSidebar(brain)", html)
        self.assertIn("closeHostStageSidebar()", html)

    def test_css_scopes_host_sidebar_to_fullscreen(self):
        css = (WEB_DIR / "assets" / "stage-sidebar.css").read_text(encoding="utf-8")
        self.assertIn("#stage:fullscreen .host-sidebar", css)
        self.assertIn("#stage:fullscreen.has-sidebar .stage-caption-dock", css)
        # 资料层只覆盖画面，不能再压缩视频宽度（直播构图保持不变）。
        self.assertNotIn("#stage:fullscreen.has-sidebar #video", css)


if __name__ == "__main__":
    unittest.main()
