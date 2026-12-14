"""#333 pre-meeting brief: real host.html in Chromium, APIs only intercepted.

Runs the actual host page (with its inline script and minutes-doc parser), not a
mock DOM. Serves web/ files from disk and fulfills only the HTTP endpoints the
brief card needs. Screenshots are kept in test-artifacts/host-brief/.
"""
import os
import json
import time
import unittest
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

WEB = Path(__file__).resolve().parents[1] / "web"
ORIGIN = "https://brief.test"
ARTIFACTS = Path(__file__).resolve().parents[1] / "test-artifacts" / "host-brief"

PRIOR_MD = """# 项目周会 2026-12-14 10:00

## 结论（decision）
- 联调验收定在周三｜负责人：张伟
- 预算按两期支付｜负责人：李四
- 上线范围先做制造场景｜负责人：王五

## 待办（action）
- 补齐验收材料｜负责人：张伟｜截止：2026-12-18
- 确认预算审批人｜负责人：李四｜截止：2026-12-20
- 输出权限联调记录｜负责人：王五

## 对话记录
- 10:00:01 开始周会
"""

BRIEF_MD = """# 会议资料简报

## 项目A
- 评审时间：2026-12-28 上午 9:30。
- 项目负责人：张伟。
- 维保比例是 12%。
- 预算 320 万元，分两期支付。
- 版本 V2.3 已冻结。

## 未覆盖问题
- 预算审批人未提供。
"""

ITEMS = [
    {"file": "A.md", "meeting_id": "meet-prior", "time": "12-14 10:00",
     "date": "2026-12-14", "mtime": 1765764000, "title": "项目周会", "latest": True},
]

ACTIONS = [
    {"index": 0, "item_id": "it_a", "text": "补齐验收材料", "owner": "张伟",
     "due": "2026-12-18", "status": "open"},
    {"index": 1, "item_id": "it_b", "text": "确认预算审批人", "owner": "李四",
     "due": "2026-12-20", "status": "blocked"},
    {"index": 2, "item_id": "it_c", "text": "输出权限联调记录", "owner": "王五",
     "due": "", "status": "open"},
    {"index": 3, "item_id": "it_d", "text": "已完成的旧待办", "owner": "赵六",
     "due": "", "status": "done"},
]

AGENDA = [
    {"title": "开场与议程说明", "minutes": 2, "goal": "介绍来宾并确认议程"},
    {"title": "项目进展同步", "minutes": 5, "goal": "同步联调进度"},
    {"title": "风险确认", "minutes": 5, "goal": "确认预算与权限风险"},
    {"title": "下一步排期", "minutes": 3, "goal": "确认验收时间"},
    {"title": "客户反馈", "minutes": 4, "goal": "记录客户问题"},
    {"title": "资料核对", "minutes": 2, "goal": "核对评审材料"},
    {"title": "收尾", "minutes": 2, "goal": "确认待办责任人"},
]

BRIEF_EMPTY = {"meeting_id": "meet-current", "brief_ready": False,
               "brief_md": "", "docs": [], "updated_at": None}
BRIEF_FULL = {"meeting_id": "meet-current", "brief_ready": True,
              "brief_md": BRIEF_MD,
              "docs": [{"doc_id": "d1", "title": "项目A", "filename": "a.md",
                        "status": "ready", "chunks": 1}],
              "updated_at": 1}


class Harness:
    def __init__(self, test, width, height, running=False, hold=None,
                 items=None, actions=None, brief=None, fail=False):
        self.test = test
        self.width = width
        self.height = height
        self.running = running
        self.hold = set(hold or [])
        self.items = ITEMS if items is None else items
        self.actions = ACTIONS if actions is None else actions
        self.brief = dict(BRIEF_FULL) if brief is None else brief
        self.fail = fail
        self.pending = []
        self.context = test.browser.new_context(
            viewport={"width": width, "height": height},
            is_mobile=width < 600, has_touch=width < 600,
        )
        self.context.add_init_script("""window.writes = [];
            Object.defineProperty(navigator, 'clipboard', {value: {
                writeText: async text => {window.writes.push(text)}
            }});
        """)
        self.context.add_init_script(
            "localStorage.setItem('kunyu_host_agenda_v1', %s);" % json.dumps(
                json.dumps([{"title": x["title"], "minutes": x["minutes"]} for x in AGENDA]))
        )
        self.context.expose_function("pendingCount", lambda: len(self.pending))
        self.context.route("**/*", self.serve)
        self.page = self.context.new_page()
        self.page.on("pageerror", lambda error: test.errors.append(str(error)))
        self.page.set_default_timeout(6000)

    def status_payload(self):
        data = {"running": self.running, "capture": "none", "sessionid": None,
                "brain": None}
        if self.running:
            data["brain"] = {
                "state": "discussing", "meeting_id": "meet-current", "current": 0,
                "sessionid": "sid-brief", "transcript": [], "host_log": [],
                "agenda": [dict(x, status="active" if i == 0 else "pending")
                           for i, x in enumerate(AGENDA)],
            }
        return {"code": 0, "data": data}

    def serve(self, route):
        url = urlsplit(route.request.url)
        if url.netloc != "brief.test":
            return route.abort()
        path = url.path
        if path == "/api/host/status":
            return route.fulfill(json=self.status_payload())
        if path == "/api/host/minutes/list":
            if self.fail:
                return route.fulfill(status=500, json={"code": "internal", "message": "x"})
            return self.hold_or_fulfill(route, "list", json={
                "code": 0, "data": {"items": self.items}})
        if path == "/api/host/minutes/actions":
            if self.fail:
                return route.fulfill(status=500, json={"code": "internal", "message": "x"})
            return self.hold_or_fulfill(route, "actions", json={
                "code": 0, "data": {"actions": self.actions,
                                    "meeting_id": "meet-prior", "meeting_key": "k"}})
        if path == "/api/host/minutes":
            if self.fail:
                return route.fulfill(status=500, body="x", content_type="text/plain")
            return self.hold_or_fulfill(route, "minutes", body=PRIOR_MD,
                                        content_type="text/markdown")
        if path == "/api/kb/brief":
            if self.fail:
                return route.fulfill(status=500, json={"code": "internal", "message": "x"})
            return self.hold_or_fulfill(route, "brief", json={"code": 0, "data": self.brief})
        if path == "/api/kb/status":
            return route.fulfill(json={"code": 0, "data": {
                "ready": False, "building": False, "docs": [], "brief_ready": False,
                "chunk_count": 0}})
        if path == "/api/programme":
            return route.fulfill(json={"code": 0, "data": {"voice": "zh_meet_m01",
                                                           "default_voice": ""}})
        if path == "/api/host/devices":
            return route.fulfill(json={"code": 0, "server_capture": True, "devices": []})
        if path.startswith("/api/"):
            return route.fulfill(json={"code": 0, "data": {}})
        mime = {".js": "application/javascript", ".css": "text/css", ".html": "text/html",
                ".svg": "image/svg+xml", ".png": "image/png", ".webp": "image/webp",
                ".jpg": "image/jpeg", ".ico": "image/x-icon", ".woff2": "font/woff2"}
        file = WEB / path[1:]
        if file.suffix not in mime or not file.is_file():
            return route.fulfill(status=404)
        return route.fulfill(body=file.read_bytes(), content_type=mime[file.suffix])

    def hold_or_fulfill(self, route, kind, **payload):
        if kind in self.hold:
            self.pending.append((kind, route))
            return None
        return route.fulfill(**payload)

    def deliver(self, kind, **payload):
        for _ in range(100):
            for index, (pending_kind, route) in enumerate(self.pending):
                if pending_kind == kind:
                    self.pending.pop(index)
                    route.fulfill(**payload)
                    return
            self.page.wait_for_timeout(20)
        self.test.fail("request did not arrive: " + kind)

    def open(self, wait=True, visible=True):
        self.test.errors = []
        start = time.monotonic()
        self.page.goto(ORIGIN + "/host.html", wait_until="domcontentloaded")
        self.page.wait_for_selector("#hostBrief", state="visible" if visible else "attached",
                                    timeout=2000)
        self.first_paint = time.monotonic() - start
        if wait:
            self.page.wait_for_function(
                "() => document.querySelector('#briefStatus').textContent.includes('更新于')")
        return self

    def close(self):
        self.context.close()


class HostBriefBrowser(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        cls.browser = pw.chromium.launch(executable_path=os.getenv("CHROMIUM_BIN"))
        cls.addClassCleanup(cls.browser.close)
        ARTIFACTS.mkdir(parents=True, exist_ok=True)

    def open(self, width=1440, height=900, **kwargs):
        harness = Harness(self, width, height, **kwargs)
        self.addCleanup(harness.close)
        return harness.open()

    def screenshot(self, harness, name):
        harness.page.screenshot(path=str(ARTIFACTS / name), full_page=False)
        return str(ARTIFACTS / name)

    def test_first_paint_skeleton_and_four_blocks(self):
        h = Harness(self, 1440, 900, hold={"list", "brief", "minutes", "actions"})
        self.addCleanup(h.close)
        h.open(wait=False)
        self.assertLess(h.first_paint, 2.0, "brief card skeleton must paint within 2s")
        expect(h.page.locator("#briefConclusions .kt-brief-skel").first).to_be_visible()
        expect(h.page.locator("#briefStatus")).to_contain_text("更新中")
        before = self.screenshot(h, "1440-skeleton.png")

        h.deliver("list", json={"code": 0, "data": {"items": ITEMS}})
        h.page.wait_for_function("() => document.querySelectorAll('#briefAgendaList .kt-brief-agenda-row').length > 0")
        h.deliver("brief", json={"code": 0, "data": {
            "meeting_id": "meet-current", "brief_ready": True,
            "brief_md": BRIEF_MD, "docs": [{"doc_id": "d1", "title": "项目A"}],
            "updated_at": 1}})
        h.page.wait_for_function("() => document.querySelectorAll('#briefFactsList .kt-brief-item').length >= 3")
        # Markdown/actions are requested after the directory returns.
        h.deliver("minutes", body=PRIOR_MD, content_type="text/markdown")
        h.deliver("actions", json={"code": 0, "data": {
            "meeting_id": "meet-prior", "meeting_key": "k", "actions": ACTIONS}})
        h.page.wait_for_function("() => document.querySelectorAll('#briefActions .kt-brief-item').length >= 1")

        expect(h.page.locator("#briefConclusions .kt-brief-item")).to_have_count(3)
        expect(h.page.locator("#briefActions .kt-brief-item")).to_have_count(3)
        expect(h.page.locator("#briefConclusions")).to_contain_text("联调验收定在周三")
        expect(h.page.locator("#briefActions")).to_contain_text("补齐验收材料")
        expect(h.page.locator("#briefPriorSource")).to_contain_text("2026-12-14")
        expect(h.page.locator("#briefAgendaList .kt-brief-agenda-row")).to_have_count(6)
        expect(h.page.locator("#briefAgendaMore")).to_be_visible()
        h.page.locator("#briefAgendaMore").click()
        expect(h.page.locator("#briefAgendaList .kt-brief-agenda-row")).to_have_count(7)
        expect(h.page.locator("#briefFactsList .kt-brief-item")).to_have_count(5)
        expect(h.page.locator("#briefFactsList")).to_contain_text("320 万元")
        expect(h.page.locator("#briefFactsList .kt-brief-source").first).to_contain_text("项目A")
        expect(h.page.locator("#briefOpeningText")).to_contain_text("联调验收定在周三")
        h.page.locator("#briefCopyOpening").click()
        h.page.wait_for_function("() => window.writes.length === 1")
        self.assertIn("联调验收定在周三", h.page.evaluate("window.writes[0]"))
        self.assertEqual(h.page.evaluate("document.querySelectorAll('#briefFactsList .kt-brief-skel').length"), 0)
        after = self.screenshot(h, "1440-after.png")
        h.page.locator("#hostBrief").screenshot(
            path=str(ARTIFACTS / "1440-card.png"))
        self.assertFalse(self.errors, "\n".join(self.errors))
        print("BRIEF_EVIDENCE_1440", before, after, "first_paint=%.3fs" % h.first_paint)

    def test_esc_collapse_reopen_and_open_action_count(self):
        h = self.open(390, 844)
        h.page.wait_for_function("() => document.querySelectorAll('#briefActions .kt-brief-item').length >= 3")
        expect(h.page.locator("#briefReopen")).to_be_hidden()
        h.page.keyboard.press("Escape")
        expect(h.page.locator("#hostBrief")).to_be_hidden()
        expect(h.page.locator("#briefReopen")).to_be_visible()
        expect(h.page.locator("#briefReopenText")).to_contain_text("3 条待办")
        shot = self.screenshot(h, "390-collapsed.png")
        h.page.locator("#briefReopen").click()
        expect(h.page.locator("#hostBrief")).to_be_visible()
        self.assertFalse(self.errors, "\n".join(self.errors))
        print("BRIEF_EVIDENCE_390_COLLAPSED", shot)

    def test_running_auto_collapses_once_and_user_reopen_sticks(self):
        self.errors = []
        h = Harness(self, 390, 844, running=True)
        self.addCleanup(h.close)
        h.open(wait=False, visible=False)
        h.page.wait_for_function("() => document.querySelector('#hostBrief').hidden === true")
        expect(h.page.locator("#hostBrief")).to_be_hidden()
        expect(h.page.locator("#briefReopen")).to_be_visible()
        h.page.locator("#briefReopen").click()
        expect(h.page.locator("#hostBrief")).to_be_visible()
        h.page.wait_for_timeout(1400)
        expect(h.page.locator("#hostBrief")).to_be_visible()
        self.assertFalse(self.errors, "\n".join(self.errors))

    def test_mobile_single_column_and_one_and_a_half_screens(self):
        h = self.open(375, 812)
        h.page.wait_for_function("() => document.querySelectorAll('#briefAgendaList .kt-brief-agenda-row').length > 0")
        box = h.page.locator("#hostBrief").bounding_box()
        self.assertIsNotNone(box)
        self.assertLessEqual(box["height"], 812 * 1.5, "card must fit within 1.5 screens at 375")
        prior_box = h.page.locator("#briefPrior").bounding_box()
        agenda_box = h.page.locator("#briefAgenda").bounding_box()
        facts_box = h.page.locator("#briefFacts").bounding_box()
        self.assertAlmostEqual(prior_box["x"], agenda_box["x"], delta=1)
        self.assertAlmostEqual(prior_box["x"], facts_box["x"], delta=1)
        self.assertLess(prior_box["y"], agenda_box["y"])
        overflow = h.page.evaluate(
            "() => document.querySelector('#hostBrief').scrollWidth - "
            "document.querySelector('#hostBrief').clientWidth")
        self.assertLessEqual(overflow, 1)
        shot = self.screenshot(h, "375-after.png")
        h.page.locator("#hostBrief").screenshot(
            path=str(ARTIFACTS / "375-card.png"))
        self.assertFalse(self.errors, "\n".join(self.errors))
        print("BRIEF_EVIDENCE_375", shot, "height=%.1f" % box["height"])

    def test_empty_prior_and_brief_states(self):
        h = self.open(390, 844, items=[], actions=[], brief=dict(BRIEF_EMPTY))
        expect(h.page.locator("#briefConclusions")).to_contain_text("这是第一场会")
        expect(h.page.locator("#briefFactsList")).to_contain_text("还没有资料简报")
        h.page.evaluate("""() => { agendaItems.length = 0; renderAgendaEditor();
            window.KunyuHostBrief.refreshAgenda(); }""")
        expect(h.page.locator("#briefAgendaList")).to_contain_text("本场还没有议程")
        expect(h.page.locator("#briefOpeningText")).to_contain_text("先确认本场目标")
        shot = self.screenshot(h, "390-empty.png")
        self.assertFalse(self.errors, "\n".join(self.errors))
        print("BRIEF_EVIDENCE_EMPTY", shot)

    def test_api_failures_do_not_throw_or_fake_data(self):
        h = Harness(self, 390, 844, fail=True)
        self.addCleanup(h.close)
        h.open(wait=False)
        h.page.wait_for_function(
            "() => document.querySelector('#briefConclusions').textContent.includes('上场纪要暂时读不到')")
        expect(h.page.locator("#briefFactsList")).to_contain_text("资料简报暂时读不到")
        expect(h.page.locator("#hostBrief")).to_be_visible()
        self.assertFalse(self.errors, "\n".join(self.errors))
        expect(h.page.locator("#briefOpeningText")).not_to_contain_text("联调验收")
