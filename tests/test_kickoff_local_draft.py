"""Standalone local draft recovery across real page reloads, with no live service."""
import os
import unittest
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

WEB = Path(__file__).resolve().parents[1] / "web"
BASE = "http://127.0.0.1/kunyu/kickoff.html"
DRAFT = "kunyu.kickoff.local-draft.v1"


class LocalDraft(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        exe = os.getenv("KUNYU_TEST_CHROMIUM") or os.getenv("CHROMIUM_BIN")
        cls.browser = pw.chromium.launch(**({"executable_path": exe} if exe else {}))
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.p = self.browser.new_page(viewport={"width": 390, "height": 844})
        self.addCleanup(self.p.close)
        self.errors, self.writes = [], []
        self.p.on("pageerror", lambda err: self.errors.append(str(err)))
        self.p.route("**/*", self.serve)
        self.addCleanup(lambda: self.assertEqual(self.errors, []))
        self.addCleanup(lambda: self.assertEqual(self.writes, []))
        self.p.set_default_timeout(3000)
        self.p.goto(BASE + "?edit=1")

    def serve(self, route):
        req = route.request
        path = urlsplit(req.url).path
        if req.method != "GET":
            self.writes.append((req.method, path))
            if path == "/kunyu/api/show/decks":
                return route.fulfill(status=201,json={"id":"a"*32, "title":"年度成果", "pages":3})
        elif path.startswith("/kunyu/api/show/decks/"):
            return route.fulfill(content_type="image/svg+xml", body='<svg xmlns="http://www.w3.org/2000/svg" width="8" height="8"/>')
        elif path.startswith("/kunyu/"):
            f = WEB / path[len("/kunyu/"):]
            if f.is_file():
                return route.fulfill(path=str(f))
        route.fulfill(status=404)

    def save_title(self, title):
        self.p.locator("#edit-title").fill(title)
        self.p.locator("#edit-form button[type=submit]").click()

    def test_save_reorder_and_slide_page_survive_reload_without_handoff(self):
        p = self.p
        self.save_title("年度回顾")
        p.locator("#cue-down").click()
        p.locator("#cue-deck-file").set_input_files(
            {"name":"年度成果.pdf","mimeType":"application/pdf","buffer":b"fixture-file-bytes"})
        expect(p.locator("#cue-deck-name")).to_contain_text("年度成果")
        p.locator("#cue-deck-page").select_option("2")
        self.assertEqual(self.writes.pop(), ("POST","/kunyu/api/show/decks"))
        p.reload()
        self.assertEqual(p.locator("#cue-list .cue-name").nth(1).text_content(), "年度回顾")
        expect(p.locator("#edit-title")).to_have_value("年度回顾")
        expect(p.locator("#cue-deck-page")).to_have_value("2")
        expect(p.locator("#notice")).to_contain_text("本机草稿")
        self.assertNotIn("fixture-file-bytes", p.evaluate("JSON.stringify(sessionStorage)"))
        for key in ("kunyu.console.agenda", "kunyu.meeting-agenda.incoming", "kunyu.meeting-agenda.last-handoff"):
            self.assertIsNone(p.evaluate("key=>sessionStorage.getItem(key)", key))

    def test_reload_preserves_uncommitted_rows_and_invalid_minutes_as_drafts(self):
        p = self.p
        p.locator("#edit-content").fill("未提交的开场白")
        p.locator('[data-cue-id="02"]').click()
        p.locator("#edit-minutes").fill("")
        p.reload()
        self.assertEqual(p.locator("#edit-title").input_value(), "领导致辞")
        expect(p.locator("#edit-minutes")).to_have_value("")
        expect(p.locator("#cue-list .cue-status").filter(has_text="未保存")).to_have_count(2)
        p.locator("#plan-to-agenda").click()
        expect(p.locator("#edit-minutes")).to_be_focused()
        p.locator('[data-cue-id="01"]').click()
        expect(p.locator("#edit-content")).to_have_value("未提交的开场白")
        p.locator("#mode-play").click()
        p.locator("dialog.ma-confirm[open] [data-a=yes]").click()
        p.reload()
        p.locator("#mode-edit").click()
        p.locator('[data-cue-id="01"]').click()
        self.assertNotIn("未提交", p.locator("#edit-content").input_value())

    def test_plain_entry_never_restores_staged_or_approved_answer(self):
        p = self.p
        p.goto(BASE)
        p.locator("#mode-edit").click()
        self.save_title("本机新版")
        p.locator("#mode-play").click()
        p.locator('[data-cue-id="07"]').click()
        p.locator("#take-button").click()
        p.locator("#qa-answer").fill("现场保密问答")
        p.locator("#qa-draft").click()
        p.locator("#qa-approve").click()
        expect(p.locator("#qa-release")).to_be_enabled()
        p.reload()
        self.assertEqual(p.locator("#cue-list .cue-name").first.text_content(), "本机新版")
        self.assertNotIn("现场保密问答", p.evaluate("JSON.stringify(sessionStorage)"))
        p.locator("#mode-play").click()
        expect(p.locator("#take-button")).to_be_disabled()
        expect(p.locator("#qa-release")).to_be_disabled()
        expect(p.locator("#qa-answer")).to_have_value("")

    def test_workspace_change_new_navigation_and_return_from_agenda_are_isolated(self):
        p = self.p
        self.save_title("上一场")
        p.evaluate("sessionStorage.setItem('kunyu.demo.workspace', JSON.stringify({rundownId:'other'}))")
        p.reload()
        expect(p.locator("#edit-title")).to_have_value("正式开场")
        self.save_title("第二场")
        p.goto(BASE + "?edit=1&rundown=third")
        expect(p.locator("#edit-title")).to_have_value("正式开场")
        p.evaluate("""() => sessionStorage.setItem('kunyu.meeting-agenda.last-handoff',
            KunyuKickoffCore.exportPlan([{...KunyuKickoffCore.template[0],title:'新交接'}]))""")
        p.goto(BASE + "?from=agenda")
        expect(p.locator("#edit-title")).to_have_value("新交接")

    def test_pending_input_cannot_cross_into_another_workspace_on_reload(self):
        p = self.p
        self.save_title("第一场")
        p.locator("#edit-content").fill("只在上一场保留")
        p.evaluate("sessionStorage.setItem('kunyu.demo.workspace', JSON.stringify({rundownId:'next-meeting'}))")
        p.reload()
        self.assertEqual(p.locator("#edit-title").input_value(), "正式开场")
        self.assertNotIn("只在上一场", p.locator("#edit-content").input_value())

    def test_reload_during_replace_retains_accepted_deck_and_does_not_retry_upload(self):
        p = self.p
        upload = p.locator("#cue-deck-file")
        upload.set_input_files({"name":"原文稿.pdf","mimeType":"application/pdf","buffer":b"first"})
        expect(p.locator("#cue-deck-name")).to_contain_text("年度成果")
        self.assertEqual(self.writes.pop(), ("POST","/kunyu/api/show/decks"))
        held = []
        p.route("**/api/show/decks", lambda route: held.append(route))
        with p.expect_request(lambda r: r.method=="POST"):
            upload.set_input_files({"name":"替换.pdf","mimeType":"application/pdf","buffer":b"replacement"})
        expect(p.locator("#cue-deck-note")).to_contain_text("正在上传")
        p.reload()
        self.assertEqual(len(held), 1)
        held[0].abort()
        self.assertIn("年度成果", p.locator("#cue-deck-name").inner_text())
        expect(p.locator("#cue-deck-note")).to_contain_text("未确认")
        expect(p.locator("#cue-deck-pick")).to_be_enabled()
        self.assertNotIn("replacement", p.evaluate("JSON.stringify(sessionStorage)"))
        p.goto(BASE)
        p.goto(BASE + "?edit=1")
        self.assertNotIn("年度成果", p.locator("#cue-deck-name").inner_text())

    def test_corrupt_or_unwritable_cache_does_not_claim_recovery_or_block_editing(self):
        p = self.p
        self.save_title("初稿")
        p.evaluate("key=>sessionStorage.setItem(key,'{bad')", DRAFT)
        p.reload()
        expect(p.locator("#edit-title")).to_have_value("正式开场")
        p.evaluate("""key=>{const write=Storage.prototype.setItem;
          Storage.prototype.setItem=function(k,v){if(k===key)throw new DOMException('quota','QuotaExceededError');
              return write.call(this,k,v);};}""", DRAFT)
        self.save_title("未持久化的新稿")
        self.assertEqual(p.locator("#cue-list .cue-name").first.text_content(), "未持久化的新稿")
        self.assertIn("导出", p.locator("#plan-tools .tag").first.inner_text())
        self.assertIn("导出", p.locator("#notice").inner_text())
        self.assertIsNone(p.evaluate("key=>sessionStorage.getItem(key)", DRAFT))


if __name__ == "__main__":
    unittest.main()
