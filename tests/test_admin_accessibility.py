"""Local Chromium regressions for the voice comparison layout and avatar form labels."""
import mimetypes
import os
from pathlib import Path
import unittest
from urllib.parse import unquote, urlsplit

WEB = Path(__file__).resolve().parents[1] / "web"
ORIGIN = "http://127.0.0.1:8080"
VOICE_AB = {
    "sentences": [{"label": "测试句", "text": "请对比 A、B 两种声音。", "files": {"A": "a.wav", "B": "b.wav"}}],
    "voices": {"A": "测试音色A", "B": "测试音色B"},
}

class AdminAccessibilityTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:
            raise unittest.SkipTest("Playwright is not installed") from exc
        cls.pw = sync_playwright().start()
        path = os.environ.get("KUNYU_CHROMIUM_PATH")
        try:
            cls.browser = cls.pw.chromium.launch(**({"executable_path": path} if path else {}))
        except Exception:
            cls.pw.stop()
            raise

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()

    def setUp(self):
        self.page = self.browser.new_page(viewport={"width": 1280, "height": 860})
        self.addCleanup(self.page.close)
        self.page.set_default_timeout(5000)
        self.page.route("**/*", self.route)

    def route(self, route):
        # No service calls and no files outside the static web root.
        req = urlsplit(route.request.url)
        if req.netloc != "127.0.0.1:8080":
            return route.abort()
        if req.path.startswith("/api/"):
            data = {}
            if req.path == "/api/tts/ab":
                data = VOICE_AB
            elif req.path == "/api/avatar":
                data = {"avatars": [{"avatar_id": "local-demo", "name": "本地形象", "status": "completed"}]}
            return route.fulfill(json={"code": 0, "data": data})
        path = WEB / unquote(req.path.lstrip("/"))
        if ".." in path.relative_to(WEB).parts or not path.is_file():
            return route.fulfill(status=404,body="")
        return route.fulfill(content_type=mimetypes.guess_type(path.name)[0] or "application/octet-stream",
                             body=path.read_bytes())

    def test_voice_ab_mobile_and_desktop(self):
        p = self.page
        p.goto(ORIGIN + "/voice_ab.html")
        p.locator("#s0B").wait_for()
        p.locator("#kunyuThemeToggle").wait_for()
        p.evaluate("document.fonts.ready")
        for width in (390, 320, 430, 1280):
            with self.subTest(width=width):
                p.set_viewport_size({"width": width, "height": 860})
                geom = p.evaluate("""() => {
                  const rect = e => { const r=e.getBoundingClientRect(); return [r.left,r.right,r.top,r.bottom] };
                  return { doc: document.documentElement.scrollWidth, viewport: innerWidth,
                           visible: [...document.querySelectorAll('header img,.page-links a,#kunyuThemeToggle,.ab-player audio,.ab-actions button')].map(rect),
                           players: [...document.querySelectorAll('.ab-player')].map(rect),
                           logoLoaded: document.querySelector('header img').naturalWidth > 0 };
                }""")
                self.assertTrue(geom["logoLoaded"])
                self.assertEqual(geom["doc"], width, geom)
                for left,right,top,bottom in geom["visible"]:
                    self.assertGreaterEqual(left,-.5,geom)
                    self.assertLessEqual(right,width+.5,geom)
                    self.assertGreater(right-left,0)
                a,b = geom["players"]
                if width < 800:
                    self.assertLessEqual(a[3],b[2])
                else:
                    self.assertEqual(a[2],b[2])
                    self.assertLessEqual(a[1],b[0])
        p.set_viewport_size({"width": 390, "height": 860})
        p.locator(".page-links a").last.focus()
        p.keyboard.press("Tab")
        self.assertEqual(p.evaluate("document.activeElement.id"),"kunyuThemeToggle")
        p.keyboard.press("Enter")
        self.assertEqual(p.locator("html").get_attribute("data-theme"),"light")
        p.reload()
        self.assertEqual(p.locator("html").get_attribute("data-theme"),"light")
        p.get_by_role("button", name="显示音色名").click()
        self.assertEqual(p.locator(".ab-name").first.inner_text(),"测试音色A")

    def test_avatar_dialogs_have_names_and_operable_labels(self):
        p = self.page
        p.goto(ORIGIN + "/manage.html#avatars")
        for which,title,trigger,fields in (
            ("createModal","新建形象","新建形象",
             (("名称","name"),("Avatar ID","avatar_id"),("算法模型","model_type"),("Face大小","img_size"),("描述","description"))),
            ("editModal","编辑形象","编辑",(("名称","name"),("描述","description")))):
            with self.subTest(dialog=which):
                button=p.locator('button[onclick="openCreate()"]' if which=="createModal" else 'button[onclick^="openEdit("]').first
                button.focus()
                p.keyboard.press("Enter")
                modal=p.locator("#"+which)
                modal.wait_for(state="visible")
                # Wait for Bootstrap's animation before testing its native focus trap.
                p.wait_for_function("id => document.activeElement.id === id", arg=which)
                try:
                    with self.subTest(accessible_name=title):
                        self.assertEqual(p.get_by_role("dialog",name=title,exact=True).count(),1)
                    with self.subTest(accessible_close=which):
                        self.assertEqual(modal.get_by_role("button",name="关闭").count(),1)
                    p.keyboard.press("Tab")
                    self.assertTrue(modal.locator(".btn-close").evaluate("e=>e===document.activeElement"))
                    for label, name in fields:
                        with self.subTest(field=name):
                            l=modal.locator("label").filter(has_text=label)
                            l.click()
                            field=modal.locator('[name="'+name+'"]')
                            self.assertTrue(field.evaluate("e=>e===document.activeElement"), label)
                            self.assertEqual(field.get_attribute("id"), l.get_attribute("for"))
                    if which=="createModal":
                        # Don't open a real file picker in CI.
                        self.assertEqual(modal.get_by_label("视频文件").count(),1)
                finally:
                    p.keyboard.press("Escape")
                    modal.wait_for(state="hidden")

    def test_voice_policy_is_a_note_not_a_dead_link(self):
        p=self.page
        p.goto(ORIGIN + "/manage.html#tts")
        # 使用限制是音色库面板里的常驻提示（role=note + aria-label），
        # 不依赖「新建克隆音色」弹窗打开就能被操作员/读屏发现。
        note=p.get_by_role("note",name="内部测试音色使用限制")
        self.assertEqual(note.count(),1)
        text=note.inner_text()
        self.assertIn("不可用于对外",text)
        self.assertIn("不可用于对外商业演示、客户交付或公开发布",text)
        self.assertEqual(note.locator("a[href]").count(),0)
        self.assertEqual(note.locator("a").count(),0)
        # 克隆表单里保留同一份文案作为就地提示，但不重复注册 role，避免读屏重复播报。
        p.get_by_role("button",name="新建克隆音色").click()
        inline=p.locator(".clone-policy-note-inline")
        inline.wait_for()
        self.assertIn("不可用于对外商业演示、客户交付或公开发布",inline.inner_text())
        self.assertEqual(inline.locator("a[href]").count(),0)

if __name__ == "__main__":
    unittest.main()
