"""静态/浏览器检查：host.html 事件包直播叠加（大会信息/倒计时/名牌/下一项/字幕范围）。

叠加必须是可选的：只有 URL 带 ?event_pack= 且事件包带 stage 字段时才出现。
浏览器用例只连本机临时静态服务器，并把 /api/* 全部 mock，不碰 8010/8012。
"""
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
HOST_HTML = REPO_ROOT / "web" / "host.html"
WEB_DIR = REPO_ROOT / "web"


class HostStageOverlayStaticTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = HOST_HTML.read_text(encoding="utf-8")
        scripts = re.findall(r"<script[^>]*>(.*?)</script>", cls.html, re.S)
        cls.script = "\n".join(scripts)

    def test_overlay_ids_exist(self):
        for element_id in (
            "stageCountdown", "stageSpeaker", "stageSpeakerName",
            "stageSpeakerTitle", "stageNext", "stageNextText",
        ):
            self.assertIn(f'id="{element_id}"', self.html, element_id)

    def test_overlay_entry_points_exist(self):
        self.assertIn("function formatStageRemaining(sec)", self.script)
        self.assertIn("function renderStageOverlay(data)", self.script)
        self.assertIn("renderStageOverlay(data);", self.script)
        self.assertIn("function applyStagePackChrome()", self.script)

    def test_format_stage_remaining_rules(self):
        start = self.script.index("function formatStageRemaining(sec)")
        end = self.script.index("\n}\n", start)
        block = self.script[start:end]
        self.assertIn("超时", block)
        self.assertIn("3600", block)
        self.assertIn("pad2(hours)", block)
        self.assertIn("pad2(minutes)", block)
        self.assertIn("pad2(seconds)", block)

    def test_countdown_colors_and_fields(self):
        start = self.script.index("function renderStageOverlay(data)")
        end = self.script.index("\n}\n", start)
        block = self.script[start:end]
        self.assertIn("item_remaining_sec", block)
        self.assertIn("is-warn", block)
        self.assertIn("is-over", block)
        self.assertIn("show_countdown !== false", block)

    def test_speaker_and_next_use_brain_agenda(self):
        start = self.script.index("function renderStageOverlay(data)")
        end = self.script.index("\n}\n", start)
        block = self.script[start:end]
        self.assertIn("brain.agenda", block)
        self.assertIn("speaker_title", block)
        self.assertIn("brain.next", block)
        self.assertIn("show_speaker !== false", block)
        self.assertIn("show_next !== false", block)
        self.assertIn("'下一项：' + nextTitle", block)

    def test_overlay_is_opt_in_by_event_pack_stage(self):
        start = self.script.index("function stagePackConfig()")
        end = self.script.index("\n}\n", start)
        block = self.script[start:end]
        self.assertIn("if (!EVENT_PACK_ID || !pack || !pack.stage", block)
        self.assertIn("typeof pack.stage !== 'object'", block)

    def test_no_pack_or_no_brain_hides_new_elements(self):
        start = self.script.index("function renderStageOverlay(data)")
        end = self.script.index("\n}\n", start)
        block = self.script[start:end]
        for needle in (
            "const enabled = !!cfg",
            "const live = !!(enabled && brain && brain.state !== 'closed')",
            "cd.hidden = true",
            "sp.hidden = true",
            "nx.hidden = true",
        ):
            self.assertIn(needle, block, needle)

    def test_host_only_hides_caption_partial(self):
        self.assertIn("is-host-only", self.script)
        self.assertIn("mode === 'host_only'", self.script)
        self.assertIn(".stage-caption.is-host-only .caption-partial", self.html)
        # partial 仍由旧 showStagePartial 更新，只靠 class 隐藏
        self.assertIn("function showStagePartial(", self.script)

    def test_captions_off_hides_whole_dock(self):
        self.assertIn("is-captions-off", self.script)
        self.assertIn("mode === 'off'", self.script)
        self.assertIn(".stage-caption.is-captions-off", self.html)

    def test_event_title_toggle_and_window_mode_visibility(self):
        self.assertIn("show_event_title === false", self.script)
        self.assertIn("#stage.is-pack-title-hidden .stage-title", self.html)
        self.assertIn("#stage.is-pack-stage:not(:fullscreen) .stage-overlay", self.html)

    def test_pack_load_applies_stage_flags_immediately(self):
        start = self.script.index("async function loadEventPack(")
        end = self.script.index("\n}\n", start)
        block = self.script[start:end]
        self.assertIn("applyStagePackChrome();", block)
        self.assertIn("renderStageOverlay({ brain: lastBrain });", block)

    def test_pack_content_is_text_content_only(self):
        self.assertIn("nxText.textContent = '下一项：' + nextTitle", self.script)
        self.assertNotIn("stageSpeakerName').innerHTML", self.script)
        self.assertNotIn("stageNextText').innerHTML", self.script)


@unittest.skipUnless(sync_playwright, "playwright 未安装，跳过浏览器用例")
class HostStageOverlayBrowserTest(unittest.TestCase):
    """本地静态服务器 + mock API：验证带/不带 event_pack 的可见性差异。"""

    PACK_ID = "stage-overlay-test"
    PACK_ID_OFF = "stage-overlay-off"
    STATUS = {
        "running": True,
        "capture": "server",
        "agenda_editable": False,
        "brain": {
            "state": "discussing",
            "current": 0,
            "agenda": [
                {
                    "title": "开场与大会致辞", "minutes": 10, "start_at": "09:00",
                    "speaker": "张伟", "speaker_title": "神州鲲泰 总经理",
                },
                {
                    "title": "主旨演讲：从自动化到智能体", "minutes": 25, "start_at": "09:10",
                    "speaker": "李娜", "speaker_title": "神州鲲泰 首席科学家",
                },
            ],
            "item_remaining_sec": 45,
            "next": {"index": 1, "title": "主旨演讲：从自动化到智能体", "minutes": 25},
            "transcript": [],
            "host_log": [],
            "partial": "",
            "speaking": False,
        },
    }

    @classmethod
    def setUpClass(cls):
        try:
            cls._pw = sync_playwright().start()
            cls.browser = cls._pw.chromium.launch(args=["--no-sandbox"])
        except Exception as exc:  # pragma: no cover - 浏览器不可用时只跳过本类
            cls._pw = None
            cls.browser = None
            raise unittest.SkipTest(f"Playwright/Chromium 不可用：{exc}")

        handler = partial(SimpleHTTPRequestHandler, directory=str(WEB_DIR))
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        cls.httpd.daemon_threads = True
        cls._thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls._thread.start()
        cls.base_url = f"http://127.0.0.1:{cls.httpd.server_address[1]}/host.html"

    @classmethod
    def tearDownClass(cls):
        if getattr(cls, "httpd", None) is not None:
            cls.httpd.shutdown()
            cls.httpd.server_close()
        if getattr(cls, "browser", None) is not None:
            cls.browser.close()
        if getattr(cls, "_pw", None) is not None:
            cls._pw.stop()

    def _pack(self, captions):
        agenda = []
        for item in self.STATUS["brain"]["agenda"]:
            agenda.append({
                "id": item["title"][:12],
                "title": item["title"],
                "minutes": item["minutes"],
                "start_at": item["start_at"],
                "speaker": item["speaker"],
                "speaker_title": item["speaker_title"],
                "status": "pending",
            })
        return {
            "code": 0,
            "data": {
                "id": self.PACK_ID,
                "title": "2026 神州鲲泰生态大会",
                "meeting_id": "stage-overlay-mock",
                "stage": {
                    "show_event_title": True,
                    "show_next": True,
                    "show_countdown": True,
                    "show_speaker": True,
                    "captions": captions,
                },
                "agenda": agenda,
            },
        }

    def _route(self, route):
        url = route.request.url
        if "/api/host/status" in url:
            route.fulfill(json={"code": 0, "data": self.STATUS})
        elif "/api/event/pack" in url:
            mode = "off" if f"name={self.PACK_ID_OFF}" in url else "host_only"
            route.fulfill(json=self._pack(mode))
        elif "/api/kb/status" in url:
            route.fulfill(json={"code": 0, "data": {"ready": False}})
        elif "/api/host/devices" in url:
            route.fulfill(json={"code": 0, "data": []})
        else:
            route.fulfill(status=404, json={"code": "notfound"})

    def _open(self, query=""):
        page = self.browser.new_page(viewport={"width": 1366, "height": 768})
        page.route("**/api/**", self._route)
        page.goto(self.base_url + query, wait_until="domcontentloaded")
        return page

    def test_overlay_visible_with_event_pack(self):
        page = self._open(f"?event_pack={self.PACK_ID}")
        try:
            page.wait_for_function(
                "document.getElementById('stageCountdown') && !document.getElementById('stageCountdown').hidden",
                timeout=5000,
            )
            cd = page.locator("#stageCountdown")
            self.assertTrue(cd.is_visible())
            self.assertEqual(cd.text_content().strip(), "00:45")
            self.assertIn("is-warn", cd.get_attribute("class") or "")
            self.assertTrue(page.locator("#stageSpeaker").is_visible())
            self.assertEqual(page.locator("#stageSpeakerName").text_content().strip(), "张伟")
            self.assertEqual(
                page.locator("#stageSpeakerTitle").text_content().strip(), "神州鲲泰 总经理",
            )
            self.assertTrue(page.locator("#stageNext").is_visible())
            self.assertEqual(
                page.locator("#stageNextText").text_content().strip(),
                "下一项：主旨演讲：从自动化到智能体 · 09:10",
            )
            self.assertIn("is-pack-stage", page.locator("#stage").get_attribute("class") or "")
            self.assertIn(
                "is-host-only",
                page.locator("#stageCaption").get_attribute("class") or "",
            )
            self.assertEqual(
                page.locator("#captionPartial").evaluate("el => getComputedStyle(el).display"),
                "none",
            )
            self.assertEqual(
                page.locator(".stage-title").text_content().strip(),
                "2026 神州鲲泰生态大会",
            )
        finally:
            page.close()

    def test_confirmed_guest_is_not_projected_in_host_only(self):
        page = self._open(f"?event_pack={self.PACK_ID}")
        try:
            page.wait_for_selector("#stageCaption.is-host-only", state="attached")
            page.evaluate("handleCaptionEvent({from:'user',status:'final',text:'会场提问'})")
            self.assertFalse(page.get_by_text("会场提问", exact=True).is_visible())
            page.evaluate("handleCaptionEvent({status:'start',text:'主持回答'}); handleCaptionEvent({status:'end',text:'主持回答'})")
            self.assertTrue(page.get_by_text("主持回答", exact=True).is_visible())
        finally:
            page.close()

    def test_host_holds_first_phrase_without_audio_progress(self):
        page = self._open(f"?event_pack={self.PACK_ID}")
        try:
            page.wait_for_selector("#stageCaption.is-host-only", state="attached")
            page.clock.install()
            page.evaluate("handleCaptionEvent({status:'start',text:'先核对名单，下一项是预算，最后确认时间。',_remote_speech_id:31})")
            words = page.locator("#captionFinal .caption-text")
            self.assertEqual(words.text_content(), "先核对名单，")
            page.clock.fast_forward(4000)
            self.assertEqual(words.text_content(), "先核对名单，")
            page.evaluate("handleCaptionEvent({status:'end',cancelled:true,_remote_speech_id:31})")
            self.assertEqual(page.locator("#captionFinal").text_content(), "")
        finally:
            page.close()

    def test_cancelled_and_late_ends_do_not_replace_current_phrase(self):
        page = self._open(f"?event_pack={self.PACK_ID}")
        try:
            page.wait_for_selector("#stageCaption.is-host-only", state="attached")
            page.evaluate("""() => {
                handleCaptionEvent({status:'start',text:'旧句，未播完',_remote_speech_id:7});
                handleCaptionEvent({status:'end',cancelled:true,_remote_speech_id:7});
                handleCaptionEvent({status:'end',text:'旧句，未播完',_remote_speech_id:7});
            }""")
            self.assertEqual(page.locator("#captionFinal").text_content(), "")
            page.evaluate("""() => {
                handleCaptionEvent({status:'start',text:'新句，稍后再说尾句。',_remote_speech_id:8});
                handleCaptionEvent({status:'end',text:'迟到',_remote_speech_id:6});
                handleCaptionEvent({source:'guest',speaker:'嘉宾甲',status:'final',text:'场内插话'});
            }""")
            self.assertEqual(page.locator(".caption-final .caption-text").text_content(), "新句，")
        finally:
            page.close()

    def test_captions_off_hides_caption_dock(self):
        page = self._open(f"?event_pack={self.PACK_ID_OFF}")
        try:
            page.wait_for_function(
                "document.getElementById('stageCaption').classList.contains('is-captions-off')",
                timeout=5000,
            )
            self.assertEqual(
                page.locator("#stageCaption").evaluate("el => getComputedStyle(el).display"),
                "none",
            )
        finally:
            page.close()

    def test_no_event_pack_keeps_legacy_stage(self):
        page = self._open("")
        try:
            page.wait_for_timeout(1500)  # 让至少一次 /api/host/status 渲染完成
            self.assertTrue(page.locator("#stageCountdown").is_hidden())
            self.assertTrue(page.locator("#stageSpeaker").is_hidden())
            self.assertTrue(page.locator("#stageNext").is_hidden())
            self.assertNotIn("is-pack-stage", page.locator("#stage").get_attribute("class") or "")
            self.assertNotIn(
                "is-host-only",
                page.locator("#stageCaption").get_attribute("class") or "",
            )
        finally:
            page.close()


if __name__ == "__main__":
    unittest.main()
