"""#328 页面切片：host.html 双语字幕条 + 舞台 caption WS 回传字段。

静态用例锁 DOM/CSS/接线；浏览器用例只连本机静态服务器，/api/* 全部 mock，
真实 Chromium 在 390×844 与 1440×900 两档检查两行字幕不遮挡控制条/底栏。
舞台页用例在 index.html 上替换 WebSocket 与翻译接口，验证译文随同文 caption
回传（服务端 add_caption 按 text+speaker 合并保留这些字段）。
"""
import json
import re
import threading
import unittest
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

try:
    from playwright.sync_api import sync_playwright
except Exception:  # pragma: no cover - 环境没装 Playwright 时跳过浏览器用例
    sync_playwright = None

REPO_ROOT = Path(__file__).resolve().parents[1]
WEB_DIR = REPO_ROOT / "web"
HOST_HTML = WEB_DIR / "host.html"
SHOW_AGENT = WEB_DIR / "assets" / "js" / "show-agent.js"
STAGE_CONTROL = WEB_DIR / "assets" / "js" / "stage-control.js"
SHOTS = REPO_ROOT / "test-artifacts" / "bilingual-328"

FINAL_TEXT = "鲲语是本次会议的主持人，欢迎大家。"
TRANSLATION = "Kunyu is the host of this meeting. Welcome, everyone."
TERMS = [{"source": "鲲语", "term": "鲲语", "translation": "Kunyu"}]

STATUS = {"running": False, "brain": None}


class HostBilingualStaticTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = HOST_HTML.read_text(encoding="utf-8")
        scripts = re.findall(r"<script[^>]*>(.*?)</script>", cls.html, re.S)
        cls.script = "\n".join(scripts)
        cls.show_agent = SHOW_AGENT.read_text(encoding="utf-8")
        cls.stage_control = STAGE_CONTROL.read_text(encoding="utf-8")

    def test_translation_slot_sits_between_original_and_partial(self):
        cap = self.html[self.html.index('id="stageCaption"'):]
        final = cap.index('id="captionFinal"')
        translation = cap.index('id="captionTranslation"')
        partial = cap.index('id="captionPartial"')
        self.assertLess(final, translation)
        self.assertLess(translation, partial)
        tag = re.search(r'<div class="caption-translation"[^>]*>', self.html)
        self.assertIsNotNone(tag)
        self.assertIn("hidden", tag.group(0))

    def test_translation_is_the_secondary_line(self):
        self.assertIn(".stage-caption .caption-translation", self.html)
        self.assertIn("rgba(255, 255, 255, .82)", self.html)
        self.assertIn(".stage-caption .caption-translation[hidden]", self.html)
        self.assertIn(".stage-caption .caption-translation.is-unavailable", self.html)
        self.assertIn("-webkit-line-clamp: 2", self.html)

    def test_translate_call_is_final_only(self):
        self.assertIn("const CAPTION_TRANSLATE_API = '/api/host/caption/translate'", self.script)
        self.assertIn("const CAPTION_TRANSLATION_NOTICE = '译文暂不可用'", self.script)
        self.assertIn("const CAPTION_LANG_DEFAULT = 'en'", self.script)
        # 请求体只带一句话 + 目标语言，明确 final: true
        self.assertIn("const body = {text: source, lang: lang, final: true}", self.script)
        partial = self.script[self.script.index("function showStagePartial("):]
        partial = partial[:partial.index("\n}\n")]
        self.assertNotIn("requestStageCaptionTranslation", partial)
        # 定稿整句才触发：showStageCaption 与主持人 end 分支各一处
        self.assertEqual(
            self.script.count("requestStageCaptionTranslation(_capBuf);"), 2,
        )

    def test_unavailable_and_http_failure_share_one_fallback(self):
        block = self.script[self.script.index("function requestStageCaptionTranslation("):]
        block = block[:block.index("\n}\n")]
        self.assertIn("!data.translation_unavailable", block)
        self.assertIn("resp.ok", block)
        self.assertIn("showStageCaptionTranslationNotice()", block)
        self.assertNotIn("throw", block)

    def test_stage_pages_carry_translation_fields_with_final_caption(self):
        for script, label in ((self.show_agent, "show-agent"),
                              (self.stage_control, "stage-control")):
            self.assertIn("const CAPTION_TRANSLATE_API = '/api/host/caption/translate'", script, label)
            self.assertIn("let captionTrSeq = 0", script, label)
            self.assertIn("patchCaptionTranslation(payload)", script, label)
            self.assertIn("translation: translation", script, label)
            self.assertIn("translation_unavailable: true", script, label)
            self.assertIn("terms: Array.isArray(data.terms) ? data.terms : []", script, label)
            self.assertIn("final: true", script, label)
            # 只翻定稿：partial 在 trackSubtitle / onSubtitle 里直接 return
            self.assertIn("data.status === 'partial'", script, label)


@unittest.skipUnless(sync_playwright, "Playwright 未安装，跳过浏览器用例")
class HostBilingualBrowserTest(unittest.TestCase):
    """host.html：真实 Chromium，两档视口，截屏 + DOM rect 几何。"""

    @classmethod
    def setUpClass(cls):
        try:
            cls._pw = sync_playwright().start()
            browser_path = str(Path(__import__("os").environ.get("KUNYU_TEST_CHROMIUM", "")))
            opts = {"args": ["--no-sandbox"]}
            if browser_path and Path(browser_path).is_file():
                opts["executable_path"] = browser_path
            cls.browser = cls._pw.chromium.launch(**opts)
        except Exception as exc:  # pragma: no cover
            cls._pw = None
            cls.browser = None
            raise unittest.SkipTest(f"Playwright/Chromium 不可用：{exc}")
        handler = partial(SimpleHTTPRequestHandler, directory=str(WEB_DIR))
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        cls.httpd.daemon_threads = True
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        cls.base_url = f"http://127.0.0.1:{cls.httpd.server_address[1]}/host.html"
        SHOTS.mkdir(parents=True, exist_ok=True)

    @classmethod
    def tearDownClass(cls):
        if getattr(cls, "httpd", None) is not None:
            cls.httpd.shutdown()
            cls.httpd.server_close()
        if getattr(cls, "browser", None) is not None:
            cls.browser.close()
        if getattr(cls, "_pw", None) is not None:
            cls._pw.stop()

    def setUp(self):
        self.requests = []
        self.pending = []
        self.translate_mode = "ok"
        self.errors = []
        self.pages = []

    def tearDown(self):
        for page in self.pages:
            try:
                page.close()
            except Exception:
                pass

    def _route(self, route):
        url = route.request.url
        if "/api/host/caption/translate" in url:
            self.requests.append(json.loads(route.request.post_data or "{}"))
            if self.translate_mode == "pending":
                self.pending.append(route)   # 由用例手动放行：验证过期响应被丢弃
                return
            if self.translate_mode == "fail":
                route.fulfill(status=500, body="upstream down")
                return
            if self.translate_mode == "degraded":
                route.fulfill(json={"code": 0, "data": {
                    "original": FINAL_TEXT, "translation": "", "lang": "en",
                    "terms": [], "translation_unavailable": True, "reason": "circuit_open",
                }})
                return
            route.fulfill(json={"code": 0, "data": {
                "original": FINAL_TEXT, "translation": TRANSLATION, "lang": "en",
                "terms": TERMS, "translation_unavailable": False, "reason": "",
                "cached": False,
            }})
            return
        if "/api/host/status" in url:
            route.fulfill(json={"code": 0, "data": STATUS})
            return
        if "/api/kb/status" in url:
            route.fulfill(json={"code": 0, "data": {"ready": False}})
            return
        if "/api/host/devices" in url:
            route.fulfill(json={"code": 0, "data": []})
            return
        route.fulfill(status=404, json={"code": "notfound"})

    def _open(self, width, height, query=""):
        page = self.browser.new_page(
            viewport={"width": width, "height": height}, is_mobile=width < 640,
        )
        self.pages.append(page)
        page.on("pageerror", lambda error: self.errors.append(str(error)))
        page.route("**/api/**", self._route)
        page.goto(self.base_url + query, wait_until="load")
        page.wait_for_function("typeof pollTimer === 'number'")
        page.evaluate("clearInterval(pollTimer)")
        if width < 640:
            # 真实会中手机底栏：强制显示并让出高度，检查两行字幕不压底栏。
            page.evaluate("""() => {
                document.getElementById('hostMobileBar').hidden = false;
                document.body.classList.add('has-mobile-bar');
            }""")
        page.evaluate("document.getElementById('stage').scrollIntoView({block: 'center'})")
        page.wait_for_timeout(120)
        return page

    def _show_host_final(self, page, text=FINAL_TEXT, speech_id=1):
        page.evaluate("""({text, id}) => {
            handleCaptionEvent({status: 'start', text, _remote_speech_id: id});
            handleCaptionEvent({status: 'end', text, _remote_speech_id: id});
        }""", {"text": text, "id": speech_id})

    @staticmethod
    def _geometry(page):
        return page.evaluate("""() => {
          const rect = el => {
            const b = el.getBoundingClientRect();
            return {top: b.top, bottom: b.bottom, left: b.left, right: b.right,
                    width: b.width, height: b.height};
          };
          const bar = document.getElementById('hostMobileBar');
          const tr = document.getElementById('captionTranslation');
          const style = getComputedStyle(tr);
          return {
            stage: rect(document.getElementById('stage')),
            dock: rect(document.querySelector('.stage-caption-dock')),
            final: rect(document.getElementById('captionFinal')),
            translation: rect(tr),
            actions: rect(document.querySelector('.kt-video-actions')),
            bar: bar.hidden ? null : rect(bar),
            scrollWidth: document.documentElement.scrollWidth,
            innerWidth: innerWidth,
            trText: tr.textContent,
            trHidden: tr.hidden,
            trClass: tr.className,
            trFont: parseFloat(style.fontSize),
            trColor: style.color,
            finText: document.getElementById('captionFinal').textContent,
          };
        }""")

    def test_two_line_dock_inside_stage_at_both_views_of_328(self):
        evidence = []
        for width, height in ((390, 844), (1440, 900)):
            with self.subTest(viewport=f"{width}x{height}"):
                page = self._open(width, height)
                self._show_host_final(page)
                page.wait_for_function(
                    "() => { const e = document.getElementById('captionTranslation');"
                    " return e && !e.hidden && e.textContent; }",
                    timeout=5000,
                )
                geo = self._geometry(page)
                evidence.append({"viewport": f"{width}x{height}", **geo})
                self.assertEqual(geo["trText"], TRANSLATION)
                self.assertIn("鲲语是本次会议的主持人", geo["finText"])
                # 原文在上、译文在下，两条都在字幕坞里
                self.assertGreaterEqual(geo["translation"]["top"], geo["final"]["bottom"] - 1)
                self.assertLessEqual(geo["dock"]["bottom"], geo["stage"]["bottom"] + 1)
                for key in ("final", "translation"):
                    self.assertGreaterEqual(geo[key]["top"], geo["stage"]["top"] - 1)
                    self.assertLessEqual(geo[key]["bottom"], geo["stage"]["bottom"] + 1)
                    self.assertGreaterEqual(geo[key]["left"], geo["stage"]["left"] - 1)
                    self.assertLessEqual(geo[key]["right"], geo["stage"]["right"] + 1)
                # 控制条在画面上方，字幕坞不得压到它
                self.assertLessEqual(geo["actions"]["bottom"], geo["dock"]["top"] + 1)
                if geo["bar"] is not None:
                    # 手机底栏固定在视口底部：画面整体在底栏上方
                    self.assertLessEqual(geo["stage"]["bottom"], geo["bar"]["top"] + 1)
                    self.assertLessEqual(geo["dock"]["bottom"], geo["bar"]["top"] + 1)
                self.assertLessEqual(geo["scrollWidth"], geo["innerWidth"] + 1)
                self.assertGreaterEqual(geo["trFont"], 14)
                self.assertIn("rgba", geo["trColor"])
                page.screenshot(path=str(SHOTS / f"328-{width}-normal.png"))
        (SHOTS / "geometry.json").write_text(
            json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8",
        )
        self.assertEqual(
            [row["trText"] for row in evidence], [TRANSLATION, TRANSLATION],
        )

    def test_degraded_translation_shows_one_light_notice_and_keeps_original(self):
        self.translate_mode = "degraded"
        page = self._open(390, 844)
        self._show_host_final(page)
        page.wait_for_function(
            "() => { const e = document.getElementById('captionTranslation');"
            " return e && !e.hidden && e.textContent === '译文暂不可用'; }",
        )
        geo = self._geometry(page)
        self.assertIn("is-unavailable", geo["trClass"])
        self.assertIn("鲲语是本次会议的主持人", geo["finText"])
        self.assertFalse(self.errors)
        page.screenshot(path=str(SHOTS / "328-390-degraded.png"))

    def test_http_failure_falls_back_to_the_same_notice(self):
        self.translate_mode = "fail"
        page = self._open(390, 844)
        self._show_host_final(page)
        page.wait_for_function(
            "() => { const e = document.getElementById('captionTranslation');"
            " return e && !e.hidden && e.textContent === '译文暂不可用'; }",
        )
        geo = self._geometry(page)
        self.assertIn("鲲语是本次会议的主持人", geo["finText"])
        self.assertFalse(self.errors)
        page.screenshot(path=str(SHOTS / "328-390-api-failure.png"))

    def test_partial_caption_is_never_translated(self):
        page = self._open(390, 844)
        page.evaluate("""() => {
            handleCaptionEvent({status: 'partial', text: '草稿片段', partial: true});
        }""")
        page.wait_for_timeout(400)
        self.assertEqual(self.requests, [])
        self.assertTrue(page.evaluate("document.getElementById('captionTranslation').hidden"))
        self.assertIn("草稿片段", page.locator("#captionPartial").text_content())
        page.screenshot(path=str(SHOTS / "328-390-partial-not-translated.png"))

    def test_stale_translation_after_clear_never_reaches_the_dock(self):
        self.translate_mode = "pending"
        page = self._open(390, 844)
        self._show_host_final(page)
        for _ in range(40):
            if self.pending:
                break
            page.wait_for_timeout(50)
        self.assertTrue(self.pending, "翻译请求没有到达路由")
        page.evaluate("clearStageCaptionNow()")
        self.pending[0].fulfill(json={"code": 0, "data": {
            "original": FINAL_TEXT, "translation": TRANSLATION, "lang": "en",
            "terms": TERMS, "translation_unavailable": False,
        }})
        page.wait_for_timeout(300)
        self.assertTrue(page.evaluate("document.getElementById('captionTranslation').hidden"))
        self.assertEqual(
            page.evaluate("document.getElementById('captionTranslation').textContent"), "",
        )
        self.assertFalse(self.errors)

    def test_target_language_override_still_sends_final(self):
        page = self._open(1440, 900, query="?caption_lang=ja")
        self._show_host_final(page)
        page.wait_for_function("() => !document.getElementById('captionTranslation').hidden")
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(self.requests[0]["lang"], "ja")
        self.assertTrue(self.requests[0]["final"])
        self.assertEqual(self.requests[0]["text"], FINAL_TEXT)


@unittest.skipUnless(sync_playwright, "Playwright 未安装，跳过浏览器用例")
class StageCaptionPayloadBrowserTest(unittest.TestCase):
    """舞台页（index.html）把译文随同文 caption 回传，服务端 add_caption 可合并。"""

    FAKE_WS = """
    window.sockets = []; window.out = [];
    class FakeWS {
      static OPEN = 1; static CONNECTING = 0; static CLOSED = 3;
      constructor(url) { this.url = url; this.readyState = 0; this.bufferedAmount = 0; sockets.push(this); }
      send(data) { try { out.push(JSON.parse(data)); } catch (e) { out.push(String(data)); } }
      close() { this.readyState = 3; }
    }
    window.WebSocket = FakeWS;
    """

    STATE = {
        "revision": 1, "mode": "live",
        "program": {"scene": "avatar_live", "data": {}},
        "captions": {"visible": True, "mode": "all"},
        "audio": {"muted": False},
        "display": {"bigscreen": False},
        "avatar": {"desired": "disconnected"},
        "stage": {"monitor_active": False, "monitor_seq": 0},
    }

    @classmethod
    def setUpClass(cls):
        try:
            cls._pw = sync_playwright().start()
            cls.browser = cls._pw.chromium.launch(args=["--no-sandbox"])
        except Exception as exc:  # pragma: no cover
            cls._pw = None
            cls.browser = None
            raise unittest.SkipTest(f"Playwright/Chromium 不可用：{exc}")
        handler = partial(SimpleHTTPRequestHandler, directory=str(WEB_DIR))
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        cls.httpd.daemon_threads = True
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        cls.root = f"http://127.0.0.1:{cls.httpd.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        if getattr(cls, "httpd", None) is not None:
            cls.httpd.shutdown()
            cls.httpd.server_close()
        if getattr(cls, "browser", None) is not None:
            cls.browser.close()
        if getattr(cls, "_pw", None) is not None:
            cls._pw.stop()

    def setUp(self):
        self.requests = []
        self.mode = "ok"
        self.pages = []

    def tearDown(self):
        for page in self.pages:
            try:
                page.close()
            except Exception:
                pass

    def _route(self, route):
        url = route.request.url
        if "/api/host/caption/translate" in url:
            self.requests.append(json.loads(route.request.post_data or "{}"))
            if self.mode == "degraded":
                route.fulfill(json={"code": 0, "data": {
                    "original": FINAL_TEXT, "translation": "", "lang": "en",
                    "terms": [], "translation_unavailable": True, "reason": "timeout",
                }})
            else:
                route.fulfill(json={"code": 0, "data": {
                    "original": FINAL_TEXT, "translation": TRANSLATION, "lang": "en",
                    "terms": TERMS, "translation_unavailable": False,
                }})
            return
        if "/api/show/state" in url:
            route.fulfill(json={"code": 0, "data": self.STATE})
            return
        route.fulfill(json={"code": 0, "data": {}})

    def _open(self, query):
        page = self.browser.new_page(viewport={"width": 1440, "height": 900})
        self.pages.append(page)
        page.add_init_script(self.FAKE_WS)
        page.route("**/api/**", self._route)
        page.goto(self.root + "/index.html" + query, wait_until="load")
        return page

    @staticmethod
    def _open_stage_ws(page):
        page.evaluate("""() => {
            const w = sockets.find(s => String(s.url).includes('/api/show/ws'));
            w.readyState = 1;
            if (w.onopen) w.onopen();
        }""")

    def test_show_agent_patch_carries_translation_for_final_caption(self):
        page = self._open("?show_control=1")
        page.wait_for_function("window.ShowAgent && typeof ShowAgent.status === 'function'")
        self._open_stage_ws(page)
        page.evaluate("""text => {
            window.dispatchEvent(new CustomEvent('kunyu-stage-caption', {
                detail: {data: {status: 'end', text: text}, speaker: '鲲语', text: text},
            }));
        }""", FINAL_TEXT)
        page.wait_for_function(
            "out.some(m => m.type === 'caption' && m.data && m.data.translation)",
        )
        captions = [
            m["data"] for m in page.evaluate("out")
            if m.get("type") == "caption" and m.get("data", {}).get("text") == FINAL_TEXT
        ]
        self.assertGreaterEqual(len(captions), 2)
        self.assertNotIn("translation", captions[0])
        patch = captions[-1]
        self.assertEqual(patch["translation"], TRANSLATION)
        self.assertEqual(patch["lang"], "en")
        self.assertFalse(patch["translation_unavailable"])
        self.assertEqual(patch["terms"], TERMS)
        self.assertEqual(patch["t"], captions[0]["t"])
        self.assertEqual(patch["speaker"], captions[0]["speaker"])
        self.assertEqual(self.requests[0]["text"], FINAL_TEXT)
        self.assertTrue(self.requests[0]["final"])

    def test_show_agent_degraded_patch_marks_unavailable(self):
        self.mode = "degraded"
        page = self._open("?show_control=1")
        page.wait_for_function("window.ShowAgent && typeof ShowAgent.status === 'function'")
        self._open_stage_ws(page)
        page.evaluate("""text => {
            window.dispatchEvent(new CustomEvent('kunyu-stage-caption', {
                detail: {data: {status: 'end', text: text}, speaker: '鲲语', text: text},
            }));
        }""", FINAL_TEXT)
        page.wait_for_function(
            "out.some(m => m.type === 'caption' && m.data && m.data.translation_unavailable === true)",
        )
        patch = [m["data"] for m in page.evaluate("out")
                 if m.get("type") == "caption" and m["data"].get("translation_unavailable")][-1]
        self.assertNotIn("translation", patch)
        self.assertEqual(patch["lang"], "en")

    def test_show_agent_partial_never_requests_translation(self):
        page = self._open("?show_control=1")
        page.wait_for_function("window.ShowAgent && typeof ShowAgent.status === 'function'")
        self._open_stage_ws(page)
        page.evaluate("""() => {
            window.dispatchEvent(new CustomEvent('kunyu-stage-caption', {
                detail: {data: {status: 'start', text: '开场'}, speaker: '鲲语', text: '开场'},
            }));
            window.dispatchEvent(new CustomEvent('kunyu-stage-caption', {
                detail: {data: {status: 'partial', text: '草稿片段', partial: true},
                          speaker: '鲲语', text: '草稿片段'},
            }));
        }""")
        page.wait_for_timeout(500)
        self.assertEqual(self.requests, [])
        self.assertFalse(page.evaluate(
            "out.some(m => m.type === 'caption' && m.data && m.data.translation)",
        ))

    def test_stage_control_legacy_patch_carries_translation(self):
        page = self._open("?show_control=0")
        page.wait_for_function("() => window.StageControl && typeof StageControl.onSubtitle === 'function'")
        page.evaluate("""text => {
            const w = sockets.find(s => String(s.url).includes('/api/control/ws'));
            w.readyState = 1;
            if (w.onopen) w.onopen();
            StageControl.onSubtitle({status: 'end', text: text}, '鲲语', text);
        }""", FINAL_TEXT)
        page.wait_for_function(
            "out.some(m => m.type === 'caption' && m.data && m.data.translation)",
        )
        patch = [m["data"] for m in page.evaluate("out")
                 if m.get("type") == "caption" and m["data"].get("translation")][-1]
        self.assertEqual(patch["translation"], TRANSLATION)
        self.assertEqual(patch["lang"], "en")
        self.assertFalse(patch["translation_unavailable"])
        self.assertEqual(self.requests[0]["text"], FINAL_TEXT)


if __name__ == "__main__":
    unittest.main()
