"""Import an agenda and optional decks through the operator's /kunyu/ entry; no live meeting."""
import io
import os
import unittest
import zipfile
from pathlib import Path
from urllib.parse import urlsplit
from playwright.sync_api import expect, sync_playwright

WEB = Path(__file__).resolve().parents[1] / "web"
ROWS = "环节\t时长\t负责人\t台词\n开场\t3\t小张\t欢迎大家\n技术分享\t10\t李工\t请看投影\n回顾\t5\t李工\t谢谢"
A, B = "a"*32, "b"*32


def docx():
    """A real zipped OOXML table, parsed by the existing in-browser extractor."""
    b = io.BytesIO()
    rows = "".join("<w:tr>"+"".join("<w:tc><w:p><w:r><w:t>"+s+"</w:t></w:r></w:p></w:tc>"
        for s in row.split("\t"))+"</w:tr>" for row in ROWS.splitlines())
    with zipfile.ZipFile(b, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>')
        z.writestr("_rels/.rels", '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/></Relationships>')
        z.writestr("word/document.xml", '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body><w:tbl>'+rows+'</w:tbl></w:body></w:document>')
    return {"name":"议程.docx", "mimeType":"application/vnd.openxmlformats-officedocument.wordprocessingml.document","buffer":b.getvalue()}


def files(*names):
    return [{"name": n, "mimeType":"application/octet-stream", "buffer":b"test input"} for n in names]


class ImportMaterials(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        exe = os.environ.get("KUNYU_TEST_CHROMIUM") or os.environ.get("CHROMIUM_BIN")
        cls.browser = pw.chromium.launch(**({"executable_path": exe} if exe else {}))
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.p = self.browser.new_page(viewport={"width":390,"height":844})
        self.addCleanup(self.p.close)
        self.writes, self.alerts, self.other = [], [], []
        self.answers, self.held = [], []
        self.allow = True
        self.p.route("**/*", self.serve)
        self.p.goto("http://127.0.0.1/kunyu/kickoff.html?edit=1")
        self.p.locator(".tool-drawer").filter(has=self.p.locator("#source-lines")).locator("summary").click()
        self.orig = self.names()
        self.addCleanup(lambda: self.assertEqual(self.other, []))

    def answer_dialog(self):
        dialog = self.p.locator("dialog.ma-confirm[open]")
        self.alerts.append(dialog.inner_text())
        dialog.locator("[data-a=yes]" if self.allow else "[data-a=no]").click()
        expect(dialog).to_have_count(0)

    def serve(self, route):
        r, path = route.request, urlsplit(route.request.url).path
        # Baseline theme/navigation make these read-only requests even on an untouched editor.
        if r.method == "GET" and path in {"/assets/kutai-logo.png", "/assets/kutai-logo-white.png",
                "/assets/noise-texture.svg", "/api/show/state", "/api/host/status"}:
            return route.fulfill(status=404)
        if path.startswith("/kunyu/") and r.method == "GET":
            f = WEB / path[len("/kunyu/"):]
            if f.is_file(): return route.fulfill(path=str(f))
            if path.startswith("/kunyu/api/show/decks/"):
                return route.fulfill(content_type="image/svg+xml",body='<svg xmlns="http://www.w3.org/2000/svg" width="4" height="4"/>')
            return route.fulfill(status=404)
        if r.method=="POST" and path in ("/kunyu/api/show/decks", "/kunyu/api/programme/rundown-draft"):
            self.writes.append(path)
            if path.endswith("rundown-draft"):
                return route.fulfill(json={"rows":[{"title":"技术分享","time":"10","owner":"李工","script":"演示开始"}]})
            self.assertEqual(r.headers.get("x-control-token"), "fixture-only")
            self.assertIn("multipart/form-data", r.headers.get("content-type",""))
            item=self.answers.pop(0) if self.answers else (200,{"id":A,"title":"分享文稿","pages":3})
            if item is None:
                self.held.append(route)
                return  # Release in the test after invalidation.
            return route.fulfill(status=item[0], json=item[1])
        self.other.append((r.method,r.url))
        return route.abort()

    def names(self):
        return self.p.locator("#cue-list .cue-name").all_text_contents()

    def draft(self, materials, *, raw=ROWS, word=False):
        self.p.evaluate("localStorage.setItem('kunyu_control_token_v1','fixture-only')")
        if word:
            self.p.locator("#source-file").set_input_files(docx())
            expect(self.p.locator("#source-lines")).to_have_value(ROWS)
        else: self.p.locator("#source-lines").fill(raw)
        self.p.locator("#source-decks").set_input_files(files(*materials))
        self.p.locator("#source-build").click()
        expect(self.p.locator("#material-review")).to_be_visible()
        return self.p.locator("#material-assignments select")

    def test_word_review_and_atomic_apply_without_live_writes(self):
        choices=self.draft(["技术分享.pptx","另一个名字.pdf","不采用.ppt"], word=True)
        self.assertEqual(self.names(),self.orig)
        self.assertEqual(self.writes,[])
        self.assertEqual(choices.nth(0).input_value(),"1")
        self.assertEqual(choices.nth(1).input_value(),"")
        choices.nth(1).select_option("0")
        choices.nth(2).select_option("skip")
        self.allow=False
        self.p.locator("#material-apply").click()
        self.answer_dialog()
        self.assertEqual(self.names(),self.orig)
        self.assertEqual(self.writes,[])
        self.allow=True
        self.answers=[(200,{"id":A,"title":"技术分享","pages":3}),(200,{"id":B,"title":"开场材料","pages":2})]
        self.p.locator("#material-apply").click()
        self.answer_dialog()
        expect(self.p.locator("#cue-list .cue-name")).to_have_count(3)
        self.assertEqual(self.names(),["开场","技术分享","回顾"])
        self.assertEqual(self.writes,["/kunyu/api/show/decks"]*2)
        self.assertEqual(len(self.alerts),2)
        for i, deck, duration, owner, script in [(0,B,"3","小张","欢迎大家"),(1,A,"10","李工","请看投影")]:
            self.p.locator("#cue-list button").nth(i).click()
            expect(self.p.locator("#cue-deck-thumb")).to_have_attribute("src",f"http://127.0.0.1/kunyu/api/show/decks/{deck}/1.jpg")
            expect(self.p.locator("#edit-minutes")).to_have_value(duration)
            expect(self.p.locator("#edit-owner")).to_have_value(owner)
            expect(self.p.locator("#edit-content")).to_have_value(script)
        self.p.locator("#cue-deck-page").select_option("2")
        expect(self.p.locator("#cue-deck-thumb")).to_have_attribute("src",f"http://127.0.0.1/kunyu/api/show/decks/{A}/2.jpg")

    def test_duplicate_titles_and_filenames_require_manual_resolution(self):
        choices=self.draft(["会议.pptx","会议.pdf","分享版.pdf","技术分享 V2.pdf"],raw="会议（5分钟）\n会议（4分钟）\n分享版（3分钟）\n技术分享（3分钟）")
        self.assertEqual(choices.evaluate_all("(els)=>els.map(e=>e.value)"),["","","2",""])
        self.assertTrue(self.p.locator("#material-apply").is_disabled())
        for idx in (0,1): choices.nth(idx).select_option("0")
        choices.nth(3).select_option("skip")
        self.assertTrue(self.p.locator("#material-apply").is_disabled())
        self.assertEqual(self.writes,[])
        choices.nth(1).select_option("1")
        self.assertTrue(self.p.locator("#material-apply").is_enabled())
        self.p.locator("#material-cancel").click()
        self.assertEqual(self.names(),self.orig)
        self.assertEqual(self.writes,[])

    def test_failed_conversion_keeps_draft_and_retries_only_unfinished(self):
        self.draft(["开场.pdf","技术分享.ppt"])
        self.answers=[(200,{"id":A,"title":"开场","pages":2}),(200,{"id":"invalid","pages":1})]
        self.p.locator("#material-apply").click()
        self.answer_dialog()
        expect(self.p.locator("#source-status")).to_contain_text("原节目单")
        self.assertEqual(self.names(),self.orig)
        self.assertEqual(len(self.writes),2)
        self.answers=[(200,{"id":B,"title":"分享","pages":3})]
        self.p.locator("#material-apply").click()
        self.answer_dialog()
        expect(self.p.locator("#cue-list .cue-name")).to_have_count(3)
        self.assertEqual(len(self.writes),3)

    def test_editing_source_during_conversion_aborts_no_second_post(self):
        self.draft(["开场.pdf","技术分享.pptx"])
        self.answers=[None]
        with self.p.expect_request(lambda r:r.method=="POST"):
            self.p.locator("#material-apply").click()
            self.answer_dialog()
        self.p.locator("#source-lines").fill("另外一个节目")
        expect(self.p.locator("#material-review")).to_be_hidden()
        self.held.pop().fulfill(json={"id":A,"title":"迟到的结果","pages":3})
        expect(self.p.locator("#source-status")).to_contain_text("重新核对")
        self.assertEqual(self.names(),self.orig)
        self.assertEqual(len(self.writes),1)

    def test_pagehide_and_late_response_leave_original_untouched(self):
        self.draft(["开场.pptx","技术分享.pdf"])
        self.answers=[None]
        with self.p.expect_request(lambda r:r.method=="POST"):
            self.p.locator("#material-apply").click()
            self.answer_dialog()
        self.p.evaluate("dispatchEvent(new PageTransitionEvent('pagehide'))")
        self.held.pop().fulfill(json={"id":A,"title":"原文件","pages":3})
        expect(self.p.locator("#material-review")).to_be_hidden()
        self.assertEqual(self.names(),self.orig)
        self.assertEqual(len(self.writes),1)

    def test_invalid_or_excess_files_do_not_touch_plan_or_network(self):
        self.p.locator("#source-lines").fill(ROWS)
        for names, message in [(["文稿.exe"],"请选择 PPT"),(["x%d.pdf"%n for n in range(9)],"最多 8 份")]:
            self.p.locator("#source-decks").set_input_files(files(*names))
            self.p.locator("#source-build").click()
            expect(self.p.locator("#source-status")).to_contain_text(message)
            expect(self.p.locator("#material-review")).to_be_hidden()
        self.assertFalse(self.writes)
        self.assertFalse(self.alerts)
        self.assertEqual(self.names(),self.orig)

    def test_ai_draft_stays_private_until_review_then_skip_all(self):
        self.p.locator("#source-lines").fill("让李工演示")
        self.p.locator("#source-decks").set_input_files(files("技术分享.pdf"))
        self.p.locator("#source-ai").click()
        expect(self.p.locator("#source-review")).to_contain_text("技术分享")
        self.p.locator("#source-build").click()
        self.assertEqual(self.writes,["/kunyu/api/programme/rundown-draft"])
        self.assertEqual(self.names(),self.orig)
        self.p.locator("#material-assignments select").select_option("skip")
        self.p.locator("#material-apply").click()
        self.answer_dialog()
        expect(self.p.locator("#cue-list .cue-name")).to_have_count(1)
        self.assertEqual(self.writes,["/kunyu/api/programme/rundown-draft"])

    def test_playback_during_bulk_upload_preserves_pending_assignment(self):
        self.draft(["开场.pdf", "技术分享.pptx"])
        self.answers=[(201,{"id":A,"title":"开场","pages":2}), None]
        with self.p.expect_request(lambda r:r.method=="POST" and len(self.writes)==1):
            self.p.locator("#material-apply").click()
            self.answer_dialog()
        expect(self.p.locator("#source-status")).to_contain_text("技术分享.pptx")
        self.p.locator(".tool-drawer").filter(has=self.p.locator("#source-lines")).locator("summary").click()
        self.p.locator("#mode-play").click()
        self.assertEqual(self.p.locator("#mode-edit").get_attribute("aria-pressed"), "true")
        expect(self.p.locator("#material-review")).to_be_visible()
        self.assertEqual(self.names(), self.orig)
        self.held.pop().fulfill(status=201,json={"id":B,"title":"技术分享","pages":3})
        expect(self.p.locator("#cue-list .cue-name")).to_have_count(3)
        self.assertEqual(self.writes, ["/kunyu/api/show/decks"]*2)
        self.p.locator("#mode-play").click()
        expect(self.p.locator("#mode-play")).to_have_attribute("aria-pressed", "true")

    def test_failed_batch_survives_mode_click_and_can_be_cancelled(self):
        self.draft(["开场.pdf"])
        self.answers=[(422,{"message":"转换失败"})]
        self.p.locator("#material-apply").click()
        self.answer_dialog()
        expect(self.p.locator("#source-status")).to_contain_text("转换失败")
        self.p.locator("#mode-play").click()
        self.assertTrue(self.p.locator("#material-review").is_visible())
        expect(self.p.locator("#source-status")).to_contain_text("转换失败")
        self.p.locator("#material-cancel").click()
        self.p.locator("#mode-play").click()
        expect(self.p.locator("#mode-play")).to_have_attribute("aria-pressed", "true")
        self.assertEqual(self.names(), self.orig)
        self.assertEqual(len(self.writes), 1)

    def test_failed_replacement_on_another_row_warns_then_retry_clears_warning(self):
        self.p.evaluate("localStorage.setItem('kunyu_control_token_v1','fixture-only')")
        upload=self.p.locator("#cue-deck-file")
        first=self.p.locator("#cue-list button").first
        upload.set_input_files(files("旧版.pdf"))
        expect(self.p.locator("#cue-deck-name")).to_contain_text("分享文稿")
        self.answers=[None]
        with self.p.expect_request(lambda r:r.method=="POST"):
            upload.set_input_files(files("新版.pptx"))
        expect(first.locator(".cue-status")).to_contain_text("文稿转换中")
        self.p.locator("#cue-list button").nth(1).click()
        self.held.pop().fulfill(status=422,json={"message":"转换失败"})
        expect(first.locator(".cue-status")).to_contain_text("文稿未更新")
        self.allow=False
        self.p.locator("#plan-to-agenda").click()
        self.answer_dialog()
        self.assertEqual(len(self.alerts),1)
        self.assertIn(self.orig[0],self.alerts[0])
        self.assertIn("原文稿",self.alerts[0])
        self.assertIsNone(self.p.evaluate("sessionStorage.getItem('kunyu.meeting-agenda.incoming')"))
        first.click()
        expect(self.p.locator("#cue-deck-name")).to_contain_text("分享文稿")
        self.answers=[(201,{"id":B,"title":"新版","pages":4})]
        upload.set_input_files(files("新版.pptx"))
        expect(self.p.locator("#cue-deck-name")).to_contain_text("新版")
        expect(first.locator(".cue-status")).to_contain_text("文稿 4 页")
        self.p.locator("#plan-to-agenda").click()
        self.answer_dialog()
        self.assertEqual(len(self.alerts),2)
        self.assertNotIn("原文稿",self.alerts[-1])
        self.assertEqual(len(self.writes),3)

    def test_failed_first_upload_warns_on_director_handoff_without_extra_prompt(self):
        self.p.evaluate("localStorage.setItem('kunyu_control_token_v1','fixture-only')")
        self.answers=[(503,{})]
        self.p.locator("#cue-deck-file").set_input_files(files("开场.pdf"))
        expect(self.p.locator("#cue-deck-note")).to_contain_text("文稿服务暂不可用")
        self.allow=False
        self.p.locator("#plan-handoff").click()
        self.answer_dialog()
        self.assertEqual(len(self.alerts),1)
        self.assertIn(self.orig[0],self.alerts[0])
        self.assertIn("无文稿",self.alerts[0])
        self.assertIsNone(self.p.evaluate("sessionStorage.getItem('kunyu.console.agenda')"))
        self.assertEqual(len(self.writes),1)

    def test_no_decks_keeps_existing_one_confirmation(self):
        self.p.locator("#source-lines").fill(ROWS)
        self.p.locator("#source-build").click()
        self.answer_dialog()
        expect(self.p.locator("#cue-list .cue-name")).to_have_count(3)
        self.assertEqual(len(self.alerts),1)
        self.assertEqual(self.writes,[])


if __name__ == "__main__":
    unittest.main()
