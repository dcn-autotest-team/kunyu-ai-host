"""Local Chromium checks of the real rehearsal component and runner. No real meeting or uploads."""
import os
import unittest
from pathlib import Path
from urllib.parse import urlsplit
from playwright.sync_api import sync_playwright, expect


WEB = Path(__file__).resolve().parents[1] / "web"
A, B = "a" * 32, "b" * 32


class CueDocumentRehearsal(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        exe = os.environ.get("CHROMIUM_BIN")
        cls.browser = pw.chromium.launch(**({"executable_path": exe} if exe else {}))
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.p = self.browser.new_page(has_touch=True)
        self.addCleanup(self.p.close)
        self.reads, self.unexpected = [], []
        self.fail_once = None
        self.p.route("**/*", self.serve)
        self.p.goto("http://127.0.0.1/kunyu/rehearsal-fixture.html")
        self.p.evaluate("""([a,b]) => {
          const cue = (id, deck) => ({id, title:'同名节目',minutes:1,kind:'human',owner:'',content:'',backup:'',...(deck?{deck}:{})});
          window.desk=KunyuMeetingAgendaDesk.mount(document.querySelector('main'),{
            initialCues:[cue('A',{id:a,title:'文稿甲',pages:3,startPage:2}),cue('B',{id:b,title:'文稿乙',pages:2,startPage:1}),cue('C')],
            createController:(_,onState)=>KunyuMeetingAgenda.createRunner({guard:()=>true,
              speak:async({commandId})=>({commandId,completed:true}), stop:async()=>({confirmed:true}), onState})
          });
        }""", [A, B])
        self.status = self.p.locator('[data-v=deckStatus]')
        self.image = self.p.locator('[data-v=deckPage] img')
        self.addCleanup(lambda: self.assertEqual(self.unexpected, []))

    def serve(self, route):
        req = route.request
        url = urlsplit(req.url)
        path = url.path
        if url.hostname != "127.0.0.1" or req.method != "GET" or not path.startswith("/kunyu/"):
            self.unexpected.append((req.method, req.url))
            return route.abort()
        part = path[len("/kunyu/"):]
        if part == "rehearsal-fixture.html":
            body = '<meta charset="utf-8"><main></main>' + ''.join('<script src="./assets/js/' + n + '.js"></script>'
                for n in ("kickoff-core","meeting-agenda-runner","meeting-agenda-desk"))
            return route.fulfill(body=body,content_type="text/html")
        if part in {"assets/js/" + n + ".js" for n in ("kickoff-core","meeting-agenda-runner","meeting-agenda-desk")}:
            return route.fulfill(path=str(WEB / part), content_type="text/javascript")
        if part.startswith("api/show/decks/"):
            self.reads.append(part)
            if self.fail_once == part:
                self.fail_once = None
                return route.fulfill(status=404)
            return route.fulfill(content_type="image/svg+xml",body='<svg xmlns="http://www.w3.org/2000/svg" width="16" height="9"><rect width="16" height="9" fill="red"/></svg>')
        self.unexpected.append((req.method,req.url))
        return route.abort()

    def test_selected_cue_and_local_pages_never_touch_live_output(self):
        expect(self.status).to_have_text("第 2 / 3 页")
        expect(self.image).to_be_visible()
        self.p.get_by_role("button", name="文稿下一页").click()
        expect(self.status).to_have_text("第 3 / 3 页")
        before = list(self.reads)
        self.p.evaluate("desk.refresh();desk.refresh()")
        self.assertEqual(before,self.reads)
        self.p.locator("[data-cue=B]").click()
        expect(self.status).to_have_text("第 1 / 2 页")
        expect(self.image).to_have_attribute("alt","文稿乙 · 第 1 页")
        self.p.locator("[data-cue=C]").click()
        expect(self.p.locator("[data-v=deck]")).to_be_hidden()
        self.assertEqual(self.reads,["api/show/decks/"+A+"/2.jpg","api/show/decks/"+A+"/3.jpg","api/show/decks/"+B+"/1.jpg"])

    def test_handed_off_deck_is_visible_and_returns_to_its_row_on_mobile(self):
        p = self.p
        for css in ("meeting-agenda-desk", "meeting-agenda-page"):
            p.add_style_tag(path=str(WEB / "assets" / (css + ".css")))
        p.evaluate("""id => {
          desk.destroy();
          const root = document.querySelector('main');
          root.id = 'meetingAgendaDesk';
          const cues = KunyuKickoffCore.defaultProgramme.cues.slice();
          cues[cues.length - 1] = {...cues.at(-1), kind:'human', title:'已定文稿',
            content:'彩排串词。'.repeat(100), deck:{id,title:'财务报告',pages:3,startPage:2}};
          window.desk = KunyuMeetingAgendaDesk.mount(root,{initialCues:cues});
        }""", B)
        row = p.locator('button[data-cue]').last
        title = p.locator('.ma-title')
        back = p.get_by_role('button', name='环节列表', exact=True)
        for width, height in ((320, 640), (390, 844)):
            with self.subTest(width=width):
                p.set_viewport_size({"width": width, "height": height})
                p.evaluate("window.scrollTo(0,document.body.scrollHeight)")
                row.tap()
                expect(title).to_be_focused()
                expect(self.image).to_be_visible()
                sticky = p.locator('main > .ma-top').bounding_box()
                self.assertGreaterEqual(title.bounding_box()['y'], sticky['y'] + sticky['height'])
                self.assertLessEqual(p.locator('[data-a=deckNext]').evaluate(
                    'n => n.getBoundingClientRect().bottom'), height)
                if width == 320:
                    p.get_by_role("button", name="文稿下一页").tap()
                expect(self.status).to_have_text("第 3 / 3 页")
                back.tap()
                p.evaluate("desk.refresh()")
                expect(row).to_be_focused()
                expect(row).to_have_attribute("aria-pressed", "true")
                expect(row).to_be_in_viewport(ratio=1)
        p.set_viewport_size({"width": 1366, "height": 768})
        expect(back).to_be_hidden()
        row.click()
        expect(row).to_be_focused()
        self.assertEqual(self.reads[-2:], [f"api/show/decks/{B}/2.jpg", f"api/show/decks/{B}/3.jpg"])

    def test_running_cue_owns_preview_not_previous_editor_selection(self):
        self.p.locator("[data-cue=B]").click()
        expect(self.image).to_have_attribute("alt","文稿乙 · 第 1 页")
        self.p.get_by_role("button",name="开始本机彩排").click()
        expect(self.image).to_have_attribute("alt","文稿甲 · 第 2 页")
        self.p.get_by_role("button",name="本环节结束，继续").click()
        expect(self.image).to_have_attribute("alt","文稿乙 · 第 1 页")

    def test_missing_page_never_shows_last_cue_and_can_retry_without_upload(self):
        expect(self.status).to_have_text("第 2 / 3 页")
        self.fail_once = "api/show/decks/"+B+"/1.jpg"
        self.p.locator("[data-cue=B]").click()
        expect(self.status).to_contain_text("未能加载")
        expect(self.image).to_be_hidden()
        self.p.get_by_role("button",name="重试本页").click()
        expect(self.status).to_have_text("第 1 / 2 页")
        expect(self.image).to_be_visible()
        self.assertEqual(self.reads.count("api/show/decks/"+B+"/1.jpg"),2)


if __name__ == "__main__":
    unittest.main()
