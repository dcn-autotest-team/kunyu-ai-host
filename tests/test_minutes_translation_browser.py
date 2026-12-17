"""#328 主持人纪要：真浏览器点击、切会、双语下载。仅翻译服务与会议数据用本地夹具。"""
import os
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright

from deploy.relay.kunyu_path_proxy import rewrite_text


WEB = Path(__file__).resolve().parents[1] / "web"
ORIGIN = "https://minutes.test"
FILES = {"A & B.md": "alpha", "second.md": "beta"}


def source(meeting_id):
    return f"# {meeting_id} 周会\n## 对话记录\n- 00:00:01 {meeting_id} 发言\n"


class MinutesTranslationBrowser(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        cls.browser = pw.chromium.launch(executable_path=os.getenv("CHROMIUM_BIN"))
        cls.addClassCleanup(cls.browser.close)

    def open(self, width=375, prefix="/kunyu", latest=False):
        page = self.browser.new_page(viewport={"width": width, "height": 860})
        self.addCleanup(page.close)
        self.errors, self.requests = [], []
        self.mode = "ok"
        self.held = None
        page.on("pageerror", lambda exc: self.errors.append(str(exc)))
        page.set_default_timeout(7000)

        def serve(route):
            url = urlsplit(route.request.url)
            if url.netloc != "minutes.test" or not url.path.startswith(prefix + "/"):
                self.errors.append("unexpected origin/path: " + url.path)
                return route.abort()
            path = url.path[len(prefix):]
            if path == "/api/host/minutes/list":
                items = [{"file": key, "meeting_id": value} for key, value in FILES.items()]
                return route.fulfill(json={"data": {"items": [] if latest else items}})
            if path == "/api/host/minutes":
                params = parse_qs(url.query)
                file = params.get("file", [next(iter(FILES))])[0]
                meeting = FILES[file]
                if "lang" not in params:
                    headers = {"X-Minutes-File": file, "X-Minutes-Meeting-Id": meeting} if latest else {}
                    return route.fulfill(body=source(meeting), content_type="text/markdown", headers=headers)
                self.requests.append((route.request.method, params))
                lang = params["lang"][0]
                data = {"md": f"# {meeting}/{lang}\n- <b>Keep as text</b>\n" + "Q" * 180,
                        "file": file, "meeting_id": meeting, "lang": lang,
                        "translated": 3, "total": 3, "truncated": False, "translation_unavailable": False}
                if self.mode == "slow":
                    self.held = (route, data)
                    return
                if self.mode == "offline":
                    return route.abort()
                if self.mode == "reject":
                    return route.fulfill(status=403, body="internal details")
                if self.mode == "unavailable":
                    data.update(translation_unavailable=True, translated=0, md=source(meeting))
                if self.mode == "unchanged":
                    data.update(translated=1, md=source(meeting))  # 旧接口只译出半行，最终仍是原文
                if self.mode == "wrong":
                    data["file"] = "other.md"
                if self.mode == "partial":
                    data.update(translated=1, md=data["md"] + "\n- 原句")
                if self.mode == "cap":
                    data["truncated"] = True
                return route.fulfill(json={"code": 0, "data": data})
            if path.startswith("/api/public/"):
                self.errors.append("unexpected share endpoint")
            if path.startswith("/api/"):
                return route.fulfill(json={"data": {}})
            asset = WEB / path[1:]
            mime = {".js": "application/javascript", ".css": "text/css", ".html": "text/html"}
            if asset.suffix not in mime or not asset.is_file():
                return route.fulfill(status=404)
            content = asset.read_bytes()
            if prefix:
                content = rewrite_text(content, prefix, mime[asset.suffix], ORIGIN + prefix)
            route.fulfill(body=content, content_type=mime[asset.suffix] + "; charset=utf-8")

        page.route("**/*", serve)
        page.goto(ORIGIN + prefix + "/minutes.html")
        expect(page.locator("#paper h1")).to_contain_text("alpha")
        page.get_by_role("tab", name="双语全文").click()
        self.lang = page.get_by_label("译文语言")
        self.save = page.get_by_role("button", name="导出双语 TXT")
        self.body = page.locator("#translationBody")
        self.status = page.locator("#translationStatus")
        expect(self.body).to_contain_text("alpha 发言")
        self.assertEqual(self.requests, [])
        return page

    def test_bilingual_read_download_and_restore(self):
        for prefix, width in (("", 1440), ("/kunyu", 375), ("/kunyu", 320)):
            with self.subTest(prefix=prefix, width=width):
                page = self.open(width, prefix)
                for code in ("en", "ja", "ko"):
                    self.lang.select_option(code)
                    expect(self.body).to_contain_text("alpha/" + code)
                    expect(self.body).to_contain_text("alpha 发言")
                    expect(self.body.locator("b")).to_have_count(0)
                    self.assertEqual(self.requests[-1], ("GET", {
                        "file": ["A & B.md"], "lang": [code], "meeting_id": ["alpha"]}))
                    self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
                page.get_by_role("button", name="复制纪要全文").click()
                expect(page.locator("#copyToast")).to_contain_text("已复制双语全文")
                with page.expect_download() as dl:
                    self.save.click()
                text = dl.value.path().read_text(encoding="utf-8-sig")
                self.assertIn("alpha/ko", text)
                self.assertIn(source("alpha"), text)
                self.assertNotIn("alpha/ja", text)
                page.emulate_media(media="print")
                expect(self.body).to_be_visible()
                expect(self.lang).to_be_hidden()
                page.emulate_media(media="screen")
                self.lang.select_option("")
                expect(self.body).not_to_contain_text("alpha/ko")
                expect(self.save).to_be_hidden()
                page.get_by_role("tab", name="文字记录").click()
                expect(page.locator("#paperBody")).to_contain_text("alpha 发言")
                self.assertEqual(len(self.requests), 3)
                self.assertEqual(self.errors, [])

    def test_unavailable_partial_and_retry_with_default_source_headers(self):
        page = self.open(latest=True)
        self.mode = "unavailable"
        self.lang.select_option("en")
        retry = page.get_by_role("button", name="重试翻译")
        for mode in ("reject", "offline", "wrong", "unchanged", "partial"):
            expect(self.status).to_contain_text("译文暂不可用")
            expect(self.body).to_contain_text("alpha 发言")
            expect(self.save).to_be_hidden()
            self.mode = mode
            retry.click()
        expect(self.status).to_contain_text("部分译文")
        self.assertEqual(self.requests[0][1]["file"], ["A & B.md"])
        with page.expect_download() as dl:
            self.save.click()
        self.assertIn("partial", dl.value.suggested_filename)
        self.assertIn("部分译文", dl.value.path().read_text(encoding="utf-8-sig"))
        self.mode = "ok"
        retry.click()
        expect(self.status).not_to_contain_text("部分译文")
        expect(self.body).to_contain_text("alpha/en")
        self.mode = "cap"
        self.lang.select_option("ja")
        expect(self.status).to_contain_text("部分译文")
        expect(retry).to_be_hidden()
        self.assertEqual(self.errors, [])

    def test_slow_request_cannot_cross_languages_or_meetings(self):
        page = self.open()
        for next_step in ("language", "meeting"):
            self.mode = "slow"
            with page.expect_request("**/minutes?*lang=en*"):
                self.lang.select_option("en")
            expect(self.status).to_contain_text("正在翻译")
            expect(self.body).to_contain_text("alpha 发言")
            expect(self.save).to_be_hidden()
            self.mode = "ok"
            if next_step == "language":
                self.lang.select_option("ja")
                expect(self.body).to_contain_text("alpha/ja")
            else:
                page.locator('[data-file="second.md"]').click()
                expect(self.body).to_contain_text("beta 发言")
                expect(self.lang).to_have_value("")
                expect(self.save).to_be_hidden()
            route, data = self.held
            route.fulfill(json={"code": 0, "data": data})
            expect(self.body).not_to_contain_text("alpha/en")
        expect(self.body).not_to_contain_text("alpha")
        self.assertEqual(len(self.requests), 3)
        self.assertEqual(self.errors, [])
