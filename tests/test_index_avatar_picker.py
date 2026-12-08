"""index.html 形象选择器：主题化下拉的回归测试。

线上口径：
- 「形象」不再用系统原生 popup：选项带缩略图、按「已加载 / 可切换」分组，
  列表限高可滚动，深色/浅色主题都跟随 --kt-* 配色；
- 原生 select 仍以同一个 id 存值（/offer 与切换逻辑读它），只是不展示；
- 打开后菜单要向上/向下找能放下的方向，不能被卡片 overflow 裁掉。
"""
import json
import threading
import unittest
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

WEB_DIR = Path(__file__).resolve().parent.parent / "web"

AVATARS = [
    {
        "avatar_id": "tpl_warm_studio_woman",
        "name": "暖光演播室女主持（T13 模板）",
        "status": "completed",
        "renderable": True,
        "thumbnail": "/assets/kutai-logo.png",
    },
    {
        "avatar_id": "tpl_dark_stage_man",
        "name": "深蓝灯光舞台男主持（T22 模板）",
        "status": "completed",
        "renderable": False,
        "thumbnail": "/assets/kutai-logo.png",
    },
    {
        "avatar_id": "tpl_stage_man",
        "name": "品牌舞台男主持（T01 模板）",
        "status": "completed",
        "renderable": False,
        "thumbnail": "/assets/kutai-logo.png",
    },
    {
        "avatar_id": "tpl_stage_man_illustrated",
        "name": "品牌舞台插画男主持（T04 模板）",
        "status": "completed",
        "renderable": False,
    },
    {
        "avatar_id": "tpl_meeting_room_man",
        "name": "坐姿会议室男主持（T16 模板）",
        "status": "completed",
        "renderable": False,
    },
    {
        "avatar_id": "tpl_white_studio_woman",
        "name": "白棚女主持（T19 模板）",
        "status": "completed",
        "renderable": False,
    },
    {
        "avatar_id": "tpl_led_hall_man",
        "name": "LED 演播厅男主持（T28 模板）",
        "status": "completed",
        "renderable": False,
    },
    {
        "avatar_id": "a36",
        "name": "鲲语（默认形象）",
        "status": "completed",
        "renderable": False,
    },
]


VOICES = {
    "code": 0,
    "data": {
        "default": "zh_meet_m01",
        "voices": ["zh_meet_m01", "zh_meet_f03", "lele", "clone_1"],
        "uploaded_voices": [
            {"name": "clone_1", "consent": "user-clone", "speaker_description": "客户声音 A"},
        ],
        "display_names": {"clone_1": "客户声音 A"},
    },
}


def init_script(theme, avatars):
    return r"""
(() => {
  try { localStorage.setItem('kunyu_theme', __THEME__); } catch (e) {}
  const RealResponse = window.Response;
  const realFetch = window.fetch.bind(window);
  const json = (body) => Promise.resolve(new RealResponse(
    JSON.stringify(body), {status: 200, headers: {'Content-Type': 'application/json'}}));
  window.fetch = (url, opts) => {
    const target = String(url);
    if (target === '/api/avatar') return json({code: 0, data: {avatars: __AVATARS__}});
    if (target === '/api/host/voices') return json(__VOICES__);
    if (target === '/api/admin/config') return json({code: 0, data: {config: {}}});
    if (target.indexOf('/api/') === 0) return json({code: 1, msg: 'stub'});
    return realFetch(url, opts);
  };
})();
""".replace("__THEME__", json.dumps(theme)) \
   .replace("__AVATARS__", json.dumps(avatars, ensure_ascii=False)) \
   .replace("__VOICES__", json.dumps(VOICES, ensure_ascii=False))


class QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass


class IndexAvatarPickerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            import playwright.sync_api  # noqa: F401
        except Exception as exc:  # pragma: no cover
            raise unittest.SkipTest("playwright not installed") from exc
        cls.server = ThreadingHTTPServer(
            ("127.0.0.1", 0), partial(QuietHandler, directory=str(WEB_DIR))
        )
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base_url = "http://127.0.0.1:%d" % cls.server.server_address[1]

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def open_page(self, browser, theme="dark"):
        page = browser.new_page(viewport={"width": 1280, "height": 900})
        page.add_init_script(init_script(theme, AVATARS))
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(self.base_url + "/index.html", wait_until="domcontentloaded")
        page.wait_for_function(
            "document.getElementById('offerAvatar').options.length >= 8",
            timeout=8000,
        )
        return page, errors

    def test_picker_groups_and_theme_and_selection(self):
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page, errors = self.open_page(browser, "dark")

            # 默认把「当前正在渲染」的形象显示在 trigger 上，短名 + 模板标签
            self.assertEqual(page.locator("#offerAvatarLabel").inner_text(), "暖光演播室女主持")
            self.assertEqual(page.locator("#offerAvatarTags").inner_text(), "T13")
            self.assertEqual(
                page.evaluate("document.getElementById('offerAvatar').value"),
                "tpl_warm_studio_woman",
            )
            self.assertTrue(page.evaluate(
                "getComputedStyle(document.getElementById('offerAvatar')).position === 'absolute'"
            ))

            # 原生 select 只收 renderable 或模板项，a36 这类仍按下拉规则过滤
            values = page.evaluate(
                "Array.from(document.getElementById('offerAvatar').options).map(o => o.value)"
            )
            self.assertEqual(values, [
                "", "tpl_warm_studio_woman", "tpl_dark_stage_man", "tpl_stage_man",
                "tpl_stage_man_illustrated", "tpl_meeting_room_man",
                "tpl_white_studio_woman", "tpl_led_hall_man",
            ])

            page.click("#offerAvatarTrigger")
            page.wait_for_function(
                "document.getElementById('avatarMenu').hidden === false", timeout=3000
            )
            self.assertEqual(
                page.get_attribute("#offerAvatarTrigger", "aria-expanded"), "true"
            )
            self.assertEqual(
                page.locator("#avatarMenu").evaluate("el => getComputedStyle(el).backgroundColor"),
                "rgb(20, 22, 27)",
            )
            groups = page.evaluate(
                "Array.from(document.querySelectorAll('#avatarMenu .picker-group-label'))"
                ".map(g => g.textContent)"
            )
            self.assertEqual(groups, ["已加载 · 可直接使用", "可切换 · 开始前约 1–2 秒"])
            roles = page.evaluate(
                "Array.from(document.querySelectorAll('#avatarMenu [role=option]'))"
                ".map(o => o.dataset.value)"
            )
            self.assertEqual(roles, [
                "", "tpl_warm_studio_woman", "tpl_dark_stage_man", "tpl_stage_man",
                "tpl_stage_man_illustrated", "tpl_meeting_room_man",
                "tpl_white_studio_woman", "tpl_led_hall_man",
            ])
            self.assertEqual(
                page.locator("#avatarMenu [aria-selected=true]").get_attribute("data-value"),
                "tpl_warm_studio_woman",
            )
            # 分组说明只在组头上，不在每行重复
            notes = page.evaluate(
                "Array.from(document.querySelectorAll('#avatarMenu .po-note'))"
                ".map(n => n.textContent).filter(Boolean)"
            )
            self.assertEqual(notes, ["跟随服务端当前配置", "当前渲染"])

            # 菜单在卡片内弹出时不能被 overflow:hidden 裁掉（应向上展开）
            self.assertTrue(page.evaluate("""
                (() => {
                  const menu = document.getElementById('avatarMenu');
                  const card = menu.closest('.stage-card');
                  const m = menu.getBoundingClientRect();
                  const c = card.getBoundingClientRect();
                  const list = document.getElementById('avatarMenuList');
                  return menu.classList.contains('is-up')
                      && m.top >= c.top && m.bottom <= c.bottom
                      && list.scrollHeight > list.clientHeight;
                })()
            """))

            # 选中可切换项：写回原生 select、更新 trigger、关闭菜单
            page.click("#avatarMenu [data-value='tpl_dark_stage_man']")
            self.assertTrue(page.evaluate("document.getElementById('avatarMenu').hidden"))
            self.assertEqual(
                page.evaluate("document.getElementById('offerAvatar').value"),
                "tpl_dark_stage_man",
            )
            self.assertEqual(page.locator("#offerAvatarLabel").inner_text(), "深蓝灯光舞台男主持")
            self.assertIn("T22", page.locator("#offerAvatarTags").inner_text())
            self.assertIn("待应用", page.locator("#offerAvatarTags").inner_text())
            self.assertEqual(errors, [])

            # 键盘：重新打开后 ArrowDown + Enter 选中下一项
            page.click("#offerAvatarTrigger")
            page.keyboard.press("ArrowDown")
            page.keyboard.press("Enter")
            self.assertTrue(page.evaluate("document.getElementById('avatarMenu').hidden"))
            self.assertNotEqual(
                page.evaluate("document.getElementById('offerAvatar').value"),
                "tpl_dark_stage_man",
            )

            # 音色下拉复用同一套主题组件：分组 + 克隆/慢速提示 + 会话级生效说明
            page.wait_for_function(
                "document.getElementById('offerRefAudio').options.length >= 5",
                timeout=8000,
            )
            self.assertEqual(page.locator("#offerRefAudioLabel").inner_text(), "服务端默认音色")
            self.assertEqual(page.locator("#offerRefAudioTags").inner_text(), "zh_meet_m01")
            page.click("#advancedToggle")
            page.click("#offerRefAudioTrigger")
            page.wait_for_function(
                "document.getElementById('voiceMenu').hidden === false", timeout=3000
            )
            voice_groups = page.evaluate(
                "Array.from(document.querySelectorAll('#voiceMenu .picker-group-label'))"
                ".map(g => g.textContent)"
            )
            self.assertEqual(voice_groups, ["预置音色", "克隆音色"])
            self.assertIn(
                "重新打开画面", page.locator("#voiceMenu .picker-menu-note").inner_text()
            )
            self.assertIn(
                "仅限内部测试", page.locator("#voiceMenu [data-value='clone_1'] .po-note").inner_text()
            )
            page.click("#voiceMenu [data-value='clone_1']")
            self.assertEqual(
                page.evaluate("document.getElementById('offerRefAudio').value"), "clone_1"
            )
            self.assertEqual(page.locator("#offerRefAudioLabel").inner_text(), "客户声音 A")
            voice_tags = page.locator("#offerRefAudioTags").inner_text()
            self.assertIn("克隆", voice_tags)
            self.assertIn("待应用", voice_tags)
            self.assertEqual(
                page.evaluate("localStorage.getItem('kunyu_host_voice_v1')"), "clone_1"
            )
            self.assertEqual(errors, [])

            # 浅色主题：同一菜单跟随 token 变白底
            light, light_errors = self.open_page(browser, "light")
            light.click("#offerAvatarTrigger")
            self.assertEqual(
                light.locator("#avatarMenu").evaluate("el => getComputedStyle(el).backgroundColor"),
                "rgb(255, 255, 255)",
            )
            self.assertEqual(light_errors, [])
            browser.close()


if __name__ == "__main__":
    unittest.main()
