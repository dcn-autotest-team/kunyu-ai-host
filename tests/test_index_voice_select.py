"""index.html 高级设置：音色下拉与动作编排显隐回归。

线上口径：
- 「参考音频 / 音色名」是 TTS 音色库的选项，不应让用户手填；
- 当前 omnitts/Qwen3-TTS 不需要页面填写参考文本，音色库自带；
- 动作编排只在服务端 customvideo_config 有配置时显示，避免无效按钮。
"""
import json
import threading
import unittest
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

WEB_DIR = Path(__file__).resolve().parent.parent / "web"

VOICES = {
    "code": 0,
    "data": {
        "default": "zh_female_ref1",
        "voices": ["zh_female_ref1", "clone_1"],
        "uploaded_voices": [{"name": "clone_1", "ref_text": "参考文本"}],
    },
}


def init_script(customopt):
    return r"""
(() => {
  const RealResponse = window.Response;
  const realFetch = window.fetch.bind(window);
  window.__adminConfig = __CUSTOMOPT__;
  window.fetch = (url, opts) => {
    const target = String(url);
    const json = (body) => Promise.resolve(new RealResponse(
      JSON.stringify(body), {status: 200, headers: {'Content-Type': 'application/json'}}));
    if (target === '/api/host/voices') return json(__VOICES__);
    if (target === '/api/admin/config') return json({
      code: 0, data: {config: {customopt: window.__adminConfig}},
    });
    if (target === '/api/avatar') return json({code: 0, data: {avatars: []}});
    return realFetch(url, opts);
  };
})();
""".replace("__CUSTOMOPT__", json.dumps(customopt, ensure_ascii=False)) \
   .replace("__VOICES__", json.dumps(VOICES, ensure_ascii=False))


class QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass


class IndexVoiceSelectTest(unittest.TestCase):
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

    def open_page(self, browser, customopt):
        page = browser.new_page()
        page.add_init_script(init_script(customopt))
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(self.base_url + "/index.html", wait_until="domcontentloaded")
        page.wait_for_function(
            "document.querySelectorAll('#offerRefAudio option').length >= 3",
            timeout=8000,
        )
        page.click("#advancedToggle")
        return page, errors

    def test_voice_is_library_dropdown_and_action_block_hidden(self):
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page, errors = self.open_page(browser, [])
            options = page.evaluate(
                "Array.from(document.querySelectorAll('#offerRefAudio option'))"
                ".map(o => ({value: o.value, text: o.textContent}))"
            )
            self.assertEqual(options[0]["value"], "")
            self.assertIn("zh_female_ref1", options[0]["text"])
            values = [o["value"] for o in options]
            self.assertIn("zh_female_ref1", values)
            self.assertIn("clone_1", values)
            self.assertIn(
                "内部测试·禁商用",
                next(o["text"] for o in options if o["value"] == "clone_1"))
            self.assertNotIn(
                "内部测试",
                next(o["text"] for o in options if o["value"] == "zh_female_ref1"))

            groups = page.evaluate(
                "Array.from(document.querySelectorAll('#offerRefAudio optgroup'))"
                ".map(g => g.label)"
            )
            self.assertEqual(groups, ["预置音色", "克隆音色"])

            page.select_option("#offerRefAudio", "clone_1")
            self.assertEqual(
                page.evaluate("localStorage.getItem('kunyu_host_voice_v1')"), "clone_1"
            )
            self.assertEqual(page.locator("#offerRefText").count(), 0)
            self.assertNotIn("offerRefText", page.content())
            self.assertTrue(page.evaluate("document.getElementById('actionChoreo').hidden"))
            self.assertEqual(errors, [])
            browser.close()

    def test_action_block_appears_when_server_has_custom_actions(self):
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page, errors = self.open_page(
                browser, [{"audiotype": 2, "name": "挥手", "imgpath": "/tmp/a"}]
            )
            self.assertFalse(page.evaluate("document.getElementById('actionChoreo').hidden"))
            options = page.evaluate(
                "Array.from(document.querySelectorAll('#audiotypeVal option'))"
                ".map(o => ({value: o.value, text: o.textContent}))"
            )
            self.assertEqual(options[0], {"value": "0", "text": "正常待机"})
            self.assertEqual(options[1]["value"], "2")
            self.assertIn("挥手", options[1]["text"])
            self.assertEqual(errors, [])
            browser.close()


if __name__ == "__main__":
    unittest.main()
