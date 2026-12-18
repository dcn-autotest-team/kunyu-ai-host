"""#715 localStorage 不可用时，同标签页交接仍按 rundown 带上会名；两场不串名。"""
import json
import unittest
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

WEB = Path(__file__).resolve().parents[1] / "web"
KICKOFF = "http://127.0.0.1/kunyu/kickoff.html"
AGENDA = "http://127.0.0.1/kunyu/meeting-agenda.html"
SESSION_TITLE = "kunyu.meeting-agenda.title.v1."
BLOCK_LOCAL = """
const set = Storage.prototype.setItem;
Storage.prototype.setItem = function (key, value) {
  if (this === window.localStorage) throw new DOMException('blocked', 'QuotaExceededError');
  return set.call(this, key, value);
};"""
BLOCK_BOTH = """
const set = Storage.prototype.setItem;
Storage.prototype.setItem = function (key, value) {
  throw new DOMException('blocked', 'QuotaExceededError');
};"""


class BlockedStorage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pw = sync_playwright().start()
        cls.addClassCleanup(cls.pw.stop)
        import os
        exe = os.getenv("KUNYU_TEST_CHROMIUM") or os.getenv("CHROMIUM_BIN")
        cls.browser = cls.pw.chromium.launch(**({"executable_path": exe} if exe else {}))
        cls.addClassCleanup(cls.browser.close)

    def page_at(self, width, height, init_script):
        ctx = self.browser.new_context(viewport={"width": width, "height": height})
        self.addCleanup(ctx.close)
        ctx.add_init_script(init_script)
        p = ctx.new_page()
        self.addCleanup(p.close)
        writes = []
        p.on("request", lambda r: writes.append((r.method, urlsplit(r.url).path)) if r.method != "GET" else None)
        self.addCleanup(lambda: self.assertEqual([w for w in writes if "rehearsal-plan" in w[1]], []))
        p.route("**/*", self.serve)
        p.set_default_timeout(8000)
        return p

    @staticmethod
    def serve(route):
        req = route.request
        path = urlsplit(req.url).path
        if req.method != "GET":
            return route.fulfill(status=405)
        target = None
        if path.startswith("/kunyu/"):
            target = WEB / path[len("/kunyu/"):]
        elif path.startswith("/assets/"):
            target = WEB / path[1:]
        if target and target.is_file():
            return route.fulfill(path=str(target))
        route.fulfill(status=404)

    def title(self, p):
        return p.locator("#agendaMeetingTitle")

    def open_kickoff(self, p, query=""):
        p.goto(KICKOFF + query)
        p.wait_for_selector("#plan-title", state="visible")

    def handoff_to_agenda(self, p):
        p.locator('.kt-flow-next[data-next-key="agenda"]').click()
        p.locator("dialog.ma-confirm [data-a=yes]").click()
        p.wait_for_url("**/meeting-agenda.html*", timeout=15000)
        p.wait_for_timeout(1000)

    def test_title_survives_handoff_without_local_storage(self):
        for width, height in ((390, 844), (1366, 768)):
            with self.subTest(viewport=f"{width}x{height}"):
                p = self.page_at(width, height, BLOCK_LOCAL)
                self.open_kickoff(p, "?edit=1")
                p.evaluate("() => { localStorage.clear(); sessionStorage.clear(); }")
                p.reload()
                p.wait_for_selector("#plan-title", state="visible")
                p.locator("#template-select").select_option("annual-180")
                p.locator("#template-apply").click()
                p.locator("dialog.ma-confirm [data-a=yes]").click()
                p.locator("dialog.ma-confirm").wait_for(state="detached")
                p.locator("#plan-title").fill("北区模拟会议")
                p.wait_for_timeout(400)
                p.locator("#plan-title").press("Tab")
                p.wait_for_timeout(300)
                expect(p.locator("#notice")).to_contain_text("浏览器本地存储不可用")
                self.handoff_to_agenda(p)
                expect(self.title(p)).to_have_text("本场：北区模拟会议")

                sid = p.evaluate("() => sessionStorage.getItem('kunyu.rehearsal.rundown.v1')")
                session_title = p.evaluate("k => sessionStorage.getItem(k)", SESSION_TITLE + sid)
                self.assertEqual(session_title, "北区模拟会议")
                local_titles = p.evaluate("""() => Object.fromEntries(Array.from({length: localStorage.length}, (_, i) => {
                  const k = localStorage.key(i); return [k, localStorage.getItem(k)]; }))""")
                self.assertEqual([k for k in local_titles if k.startswith("kunyu.rundown-title.v1.")], [])

                # Reload keeps the scoped tab copy; another rundown never borrows it.
                p.reload(); p.wait_for_timeout(1000)
                expect(self.title(p)).to_have_text("本场：北区模拟会议")
                p.goto(AGENDA + "?rundown=ref-b&rehearsal=1")
                p.wait_for_timeout(1000)
                expect(self.title(p)).to_be_hidden()

                # A second meeting gets its own scoped title, still without localStorage.
                self.open_kickoff(p, "?rundown=ref-b&edit=1")
                expect(p.locator("#meetingTitleLabel")).to_have_text("年度启动会")
                p.locator("#plan-title").fill("南区复盘会")
                p.wait_for_timeout(400)
                p.locator("#plan-title").press("Tab")
                p.wait_for_timeout(300)
                self.handoff_to_agenda(p)
                expect(self.title(p)).to_have_text("本场：南区复盘会")
                p.reload(); p.wait_for_timeout(1000)
                expect(self.title(p)).to_have_text("本场：南区复盘会")

                p.goto(AGENDA + f"?rundown={sid}&rehearsal=1")
                p.wait_for_timeout(1000)
                expect(self.title(p)).to_have_text("本场：北区模拟会议")
                p.reload(); p.wait_for_timeout(1000)
                expect(self.title(p)).to_have_text("本场：北区模拟会议")

                # Returning to the kickoff page of each meeting keeps its own name.
                self.open_kickoff(p, "?rundown=ref-b")
                expect(p.locator("#meetingTitleLabel")).to_have_text("南区复盘会")
                self.open_kickoff(p, f"?rundown={sid}")
                expect(p.locator("#meetingTitleLabel")).to_have_text("北区模拟会议")
                stored = p.evaluate("""() => ({
                  local: Object.keys(localStorage).filter(k => k.startsWith('kunyu.rundown-title.v1.')),
                  session: Object.fromEntries(Array.from({length: sessionStorage.length}, (_, i) => {
                    const k = sessionStorage.key(i); return [k, sessionStorage.getItem(k)]; })) })""")
                self.assertEqual(stored["local"], [])
                scoped = {k: v for k, v in stored["session"].items() if k.startswith(SESSION_TITLE)}
                self.assertEqual(sorted(scoped.values()), ["北区模拟会议", "南区复盘会"], scoped)

    def test_failed_rename(self):
        for width, height in ((390, 844), (1366, 768)):
            with self.subTest(width=width):
                p = self.page_at(width, height, """(() => {
                    const set = Storage.prototype.setItem;
                    Storage.prototype.setItem = function(key, value) {
                        if (this === localStorage && sessionStorage.getItem('title-test-block') &&
                            key.startsWith('kunyu.rundown-title.v1.')) {
                            throw new DOMException('blocked', 'QuotaExceededError');
                        }
                        return set.call(this, key, value);
                    };
                })()""")
                title_key = 'kunyu.rundown-title.v1.existing-a'
                self.open_kickoff(p, '?rundown=existing-a&edit=1')
                p.evaluate("(key) => localStorage.setItem(key, '北区旧名')", title_key)
                p.reload()
                expect(p.locator('#meetingTitleLabel')).to_have_text('北区旧名')
                p.evaluate("() => sessionStorage.setItem('title-test-block', '1')")
                p.locator('#plan-title').fill('北区新名')
                p.locator('#plan-title').press('Tab')
                p.wait_for_function("sessionStorage.getItem('kunyu.meeting-agenda.title.v1.existing-a') === '北区新名'")
                self.handoff_to_agenda(p)
                expect(self.title(p)).to_have_text('本场：北区新名')
                p.reload()
                expect(self.title(p)).to_have_text('本场：北区新名')
                self.assertEqual(p.evaluate('(key) => localStorage.getItem(key)', title_key), '北区旧名')
                p.goto(AGENDA + '?rundown=other&rehearsal=1')
                p.wait_for_function('!!window.KunyuRehearsalPlan')
                expect(self.title(p)).to_be_hidden()
                # Another tab never sees this tab's fallback.
                other = p.context.new_page()
                self.addCleanup(other.close)
                other.route('**/*', self.serve)
                other.goto(AGENDA + '?rundown=existing-a&rehearsal=1')
                expect(self.title(other)).to_have_text('本场：北区旧名')
                other.evaluate("(key) => localStorage.setItem(key, '外部已保存')", title_key)
                p.goto(AGENDA + '?rundown=existing-a&rehearsal=1')
                expect(self.title(p)).to_have_text('本场：外部已保存')
                # Recovery must publish normal local updates again.
                p.evaluate("() => sessionStorage.removeItem('title-test-block')")
                self.open_kickoff(p, '?rundown=existing-a&edit=1')
                p.locator('#plan-title').fill('本机已恢复')
                p.locator('#plan-title').press('Tab')
                self.handoff_to_agenda(p)
                expect(self.title(p)).to_have_text('本场：本机已恢复')
                other.reload()
                expect(self.title(other)).to_have_text('本场：本机已恢复')

    def test_both_storages_blocked_warn_before_handoff(self):
        p = self.page_at(390, 844, BLOCK_BOTH)
        p.goto(KICKOFF + "?edit=1")
        p.wait_for_selector("#plan-title", state="visible")
        p.locator("#plan-title").fill("北区模拟会议")
        p.wait_for_timeout(400)
        expect(p.locator("#notice")).to_contain_text("会名只保留在当前标签页")
        p.locator('.kt-flow-next[data-next-key="agenda"]').click()
        expect(p.locator("dialog.ma-confirm #ma-confirm-text")).to_contain_text("会名仅本次页面保留，交接后可能丢失。")
        p.locator("dialog.ma-confirm [data-a=no]").click()


if __name__ == "__main__":
    unittest.main()
