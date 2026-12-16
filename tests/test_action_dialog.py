"""Frosted dialogs: run real page scripts with intercepted, disposable HTTP responses only."""
import json
import mimetypes
import os
from pathlib import Path
import re
import unittest
from urllib.parse import urlsplit

from deploy.relay.kunyu_path_proxy import rewrite_text
from playwright.sync_api import sync_playwright, expect

ROOT = Path(__file__).resolve().parents[1]
PAGES = (ROOT / "web", ROOT / "event_host/web")
BOX = "dialog.ma-confirm[open]"


class NativeDialogGuard(unittest.TestCase):
    def test_all_first_party_scripts_and_pages(self):
        native = re.compile(r"""(?<![\w$])(?:alert|confirm|prompt)(?:\s*['"]\])?(?:\s*\?\.)?\s*\(""")
        hits = []
        for root in PAGES:
            for path in root.rglob("*"):
                if path.suffix not in (".html", ".js", ".mjs", ".cjs") or "vendor" in path.parts:
                    continue
                text = path.read_text(encoding="utf-8")
                hits.extend(f"{path.relative_to(ROOT)}:{text.count(chr(10),0,m.start())+1}" for m in native.finditer(text))
        self.assertEqual(hits, [], "Use the asynchronous action dialog, not a native browser popup")


class GlassDialog(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        client = sync_playwright().start()
        cls.addClassCleanup(client.stop)
        path = os.environ.get("KUNYU_TEST_CHROMIUM")
        cls.browser = client.chromium.launch(**({"executable_path": path} if path else {}))
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.width = int(os.environ.get("KUNYU_TEST_DIALOG_WIDTH", "390"))
        self.prefix = "/kunyu" if self.width <= 480 else ""
        self.base = "http://127.0.0.1" + self.prefix
        self.ctx = self.browser.new_context(viewport={"width": self.width, "height": 844},
                                            is_mobile=bool(self.prefix), has_touch=bool(self.prefix))
        self.addCleanup(self.ctx.close)
        self.ctx.route("**/*", self.serve)
        self.ctx.route_web_socket("**/*", lambda ws: None)
        self.p = self.ctx.new_page()
        self.p.set_default_timeout(3200)
        self.writes, self.errors, self.held = [], [], []
        self.defer = False
        self.p.on("dialog", lambda d: (self.errors.append(d.message), d.dismiss()))
        self.p.on("pageerror", lambda e: self.errors.append(str(e)))
        self.pack = {"id": "sample_conference", "title": "项目例会", "agenda": [
            {"title": "开场", "minutes": 5, "script": "欢迎"},
            {"title": "项目进度", "minutes": 15, "script": "请介绍进展"}]}
        self.show = {"revision": 3, "lease": None, "stage": {"online": True, "stale": False},
                     "avatar": {"desired": "connected", "sessionid": "s1", "conn": "connected", "speaking": False},
                     "program": {"scene": "avatar_live"}, "graphic": {"preview": None, "program": None},
                     "meeting": {"running": False}, "audio": {"muted": False}}
        self.alt = {"id": "other", "title": "其他会议", "agenda": self.pack["agenda"]}
        self.live = {"available": True, "state": "discussing", "current": 0,
                     "meeting_id": "meeting-a", "agenda": self.pack["agenda"]}
        self.question = {"id": "qa1", "text": "进展如何？", "status": "approved", "answer": "正在联调。"}
        self.addCleanup(lambda: self.assertEqual(self.errors, []))

    def serve(self, route):
        req = route.request
        raw = urlsplit(req.url).path
        path = raw.removeprefix(self.prefix)
        if req.method not in ("GET", "HEAD", "OPTIONS"):
            self.writes.append((req.method, path, req.post_data))
            if self.defer:
                self.held.append(route)
                return
            if path.endswith("/qa/draft"):
                self.question.update(answer="草稿内容", citations=[])
                return route.fulfill(json={"code": 0, "text": self.question["answer"], "citations":[]})
            return route.fulfill(json={"code": 0, "data": {"pack": self.pack, "live": self.live}})
        if path.startswith("/event/"):
            file = ROOT / "event_host/web" / path.removeprefix("/event/")
        else:
            file = ROOT / "web" / path.lstrip("/")
        if file.is_file() and ROOT in file.resolve().parents:
            mime = mimetypes.guess_type(file.name)[0] or "application/octet-stream"
            data = file.read_bytes()
            if self.prefix and file.suffix in (".html", ".css", ".js"):
                data = rewrite_text(data, self.prefix, mime, self.base)
            return route.fulfill(body=data, content_type=mime)
        content = {
            "/api/show/rehearsal-plan": {"plan":None},
            "/api/show/state": {"code": 0, "data": self.show},
            "/api/event/packs": {"code": 0, "data": {"items": [self.pack, self.alt]}},
            "/api/event/pack": {"code": 0, "data": {"pack": self.alt if "other" in req.url else self.pack}},
            "/api/event/state": {"code": 0, "data": {"pack": self.pack, "live": self.live}},
            "/api/event/qa/list": {"code": 0, "questions": [self.question]},
            "/api/event/qa/status": {"code": 0, "approved": 1, "total": 1},
            "/api/avatar/tasks": {"code": 0, "data": {"tasks": [{"task_id": "safe-t1", "status": "pending",
                                                                  "name": "测试任务", "progress": 0}]}},
            "/api/avatar": {"code": 0, "data": {"avatars": [{"avatar_id": "safe-avatar", "name": "预览形象",
                                                            "status": "completed", "renderable": False}]}},
            "/api/host/status": {"code": 0, "data": {"running": False, "brain": {"state": "idle"}}},
            "/api/event/health": {"code": 0, "data": {}},
        }
        if path.endswith("/v1/audio/voices"):
            return route.fulfill(json={"voices": [], "uploaded_voices": [{"name":"voice_01", "description":"示例"}]})
        if path in content:
            return route.fulfill(json=content[path])
        return route.fulfill(status=404, json={"code": -1, "msg": "测试环境未设置此接口"})

    def visit(self, page):
        self.p.goto(self.base + "/" + page, wait_until="domcontentloaded")
        self.p.wait_for_function("() => document.querySelector('link[href*=action-dialog]').sheet")
        self.writes.clear()

    def verify_box(self, kind="no", selector=BOX):
        dialog = self.p.locator(selector)
        expect(dialog).to_have_count(1)
        expect(dialog).to_be_visible()
        if kind:
            expect(dialog.locator(f"[data-a={kind}]")).to_be_focused()
        dialog.evaluate("d=>Promise.all(d.getAnimations().filter(a=>a.effect.getTiming().iterations!==Infinity).map(a=>a.finished.catch(()=>{})))")
        metrics = dialog.evaluate("""d => {
            const rect=d.getBoundingClientRect();
            return [rect.left >= 0, rect.right <= innerWidth+1, rect.bottom <= innerHeight+1,
                d.scrollWidth <= d.clientWidth+1, getComputedStyle(d).backdropFilter.includes('blur'),
                Array.from(d.querySelectorAll('button')).every(b => b.getBoundingClientRect().height>=44)];
        }""")
        self.assertTrue(all(metrics), (selector,metrics))
        folder = os.environ.get("KUNYU_TEST_DIALOG_SHOTS")
        if folder:
            dest = Path(folder) / (str(self.width)+"-"+self._testMethodName+"-"+urlsplit(self.p.url).path.rsplit("/",1)[-1]+".png")
            if not dest.exists():
                self.p.screenshot(path=str(dest), animations="disabled")
        return dialog

    def answer(self, yes=False):
        self.p.locator(BOX + (" [data-a=yes]" if yes else " [data-a=no]")).click()

    def test_focus_escape_queue_and_late_duplicate(self):
        self.visit("kickoff.html?edit=1")
        p = self.p
        p.locator("#edit-title").focus()
        p.evaluate("""() => {
          window.answers=[];
          KunyuDialog.ask('删除环节？', '<img src=x onerror=1>'.repeat(80), '删除').then(x=>answers.push(x));
          KunyuDialog.ask('第二个命令','不会得到授权','继续').then(x=>answers.push(x));
          KunyuDialog.notice('一'); KunyuDialog.notice('一'); KunyuDialog.notice('二');
        }""")
        box = self.verify_box()
        expect(box.locator("img")).to_have_count(0)
        p.keyboard.press("Escape")
        expect(self.verify_box("yes")).to_contain_text("一")
        self.answer(True)
        expect(self.verify_box("yes")).to_contain_text("二")
        p.keyboard.press("Enter")
        expect(p.locator(BOX)).to_have_count(0)
        expect(p.locator("#edit-title")).to_be_focused()
        self.assertEqual(p.evaluate("answers"), [False, False])
        self.assertEqual(self.writes, [])

    def test_agenda_replacement_and_editor_escape(self):
        self.visit("kickoff.html?edit=1")
        p = self.p
        p.locator("#cue-delete").click()
        self.verify_box()
        p.keyboard.press("Enter")
        expect(p.locator("#cue-list button[data-cue-id]")).to_have_count(12)
        p.locator("#cue-delete").click()
        self.answer(True)
        expect(p.locator("#cue-list button[data-cue-id]")).to_have_count(11)
        p.locator(".tool-drawer").filter(has=p.locator("#source-lines")).locator("summary").click()
        p.locator("#source-lines").fill("原稿")
        for answer in (False, True):
            p.locator("#source-file").set_input_files({"name":"稿件.txt","mimeType":"text/plain","buffer":b"text"})
            self.verify_box()
            self.answer(answer)
            expect(p.locator("#source-lines")).to_have_value("text" if answer else "原稿")
        self.assertEqual(self.writes, [])

    def test_editor_cancel_without_changes_closes_then_dirty_prompts(self):
        self.visit("console-next.html")
        p=self.p
        p.get_by_role("button", name="编辑节目单", exact=True).click()
        # 无改动：取消返回直接关闭，不弹放弃确认（#533）
        p.locator("#leaveDesk").click()
        expect(p.locator("#planDesk")).to_be_hidden()
        # 有未保存改动：仍弹确认；Esc 先关确认、保留编辑弹窗
        p.get_by_role("button", name="编辑节目单", exact=True).click()
        frame = p.frame_locator("#deskFrame")
        frame.locator("#edit-title").wait_for()
        frame.locator("#edit-title").fill("改")
        p.locator("#leaveDesk").click()
        self.verify_box()
        p.keyboard.press("Escape")
        expect(p.locator("#planDesk")).to_be_visible()
        expect(p.locator("#leaveDesk")).to_be_focused()
        p.locator("#leaveDesk").click()
        self.answer(True)
        expect(p.locator("#planDesk")).to_be_hidden()
        self.assertEqual(self.writes, [])

    def test_management(self):
        self.visit("manage.html")
        p=self.p
        p.evaluate("() => { window.pendingRemoval = removeAvatar('safe-avatar'); }")
        dlg=self.verify_box(None, "#actionDialog[open]")
        expect(dlg.locator("[value=cancel]")).to_be_focused()
        p.keyboard.press("Escape")
        expect(dlg).to_be_hidden()
        p.evaluate("pendingRemoval")
        self.assertEqual(self.writes, [])
        self.defer=True
        p.evaluate("() => { window.pendingRemoval = removeAvatar('safe-avatar'); }")
        with p.expect_request(lambda req:req.method=="DELETE"):
            dlg.locator("#actionAccept").click()
        p.evaluate("() => { removeAvatar('safe-avatar'); }")
        expect(dlg).to_be_hidden()
        self.assertEqual(len(self.writes),1)
        self.held.pop().fulfill(status=503,json={"code":-1, "msg":"请稍后重试"})
        p.evaluate("pendingRemoval")

    def test_motion_demo(self):
        self.visit("motion-demo.html")
        p=self.p
        p.locator("#demoPanic").click()
        dlg=self.verify_box(None, "#demoDialog[open]")
        expect(dlg.locator("[value=cancel]")).to_be_focused()
        p.keyboard.press("Escape")
        expect(p.locator("#demoPanic")).to_be_enabled()
        p.locator("#demoPanic").click()
        dlg.locator("[value=confirm]").click()
        expect(p.locator("#demoRecover")).to_be_enabled()
        p.locator("#demoRecover").click()
        expect(self.verify_box(None, "#demoDialog[open]")).to_contain_text("恢复直播")
        dlg.locator("[value=confirm]").click()
        expect(p.locator("#demoPanic")).to_be_enabled()
        self.assertEqual(self.writes, [])

    def test_other_operator_and_readonly_consent(self):
        self.visit("console-next.html?rehearsal=1&remote=1&workspace=full")
        p=self.p
        dlg=self.verify_box(None, "#directorConsent[open]")
        expect(dlg.locator("#directorConsentSkip")).to_be_focused()
        p.keyboard.press("Escape")
        expect(dlg).to_be_hidden()
        self.assertEqual(self.writes, [])
        self.show["lease"]={"id":"other","actor":"另一位编导","expires_at":9000000000000000}
        self.visit("console-legacy.html")
        p.locator("#btnLeaseAcquire").click()
        dlg=self.verify_box(None, "#confirmDialog[open]")
        expect(dlg.locator("[value=cancel]")).to_be_focused()
        p.keyboard.press("Escape")
        expect(dlg).to_be_hidden()
        self.assertEqual(self.writes, [])
        p.locator("#btnLeaseAcquire").click()
        with p.expect_response(lambda resp:resp.request.method=="POST"):
            dlg.locator("[value=confirm]").click()
        self.assertEqual(len(self.writes),1)
        self.assertEqual(json.loads(self.writes[0][2])["action"], "lease_takeover")

    def test_two_drafts(self):
        self.visit("console-next.html")
        p=self.p
        for prefer_rehearsal in (False,True):
            p.locator("#speech").fill("编导的修改")
            p.get_by_role("button", name="编辑节目单", exact=True).click()
            f=p.frame_locator("#deskFrame")
            rehearsal="彩排的修改"+str(prefer_rehearsal)
            f.locator("#edit-content").fill(rehearsal)
            f.locator("#edit-form button[type=submit]").click()
            f.locator("#plan-handoff").click()
            expect(self.verify_box()).to_contain_text("两边都已修改")
            self.answer(prefer_rehearsal)
            expect(p.locator("#planDesk")).to_be_hidden()
            expect(p.locator("#speech")).to_have_value(rehearsal if prefer_rehearsal else "编导的修改")
        p.evaluate("window.KunyuRehearsalPlan.flush()")
        self.assertTrue(self.writes)
        self.assertTrue(all((m,path)==("PUT","/api/show/rehearsal-plan") for m,path,_ in self.writes))

    def test_host_and_landing(self):
        self.visit("host.html")
        self.p.evaluate("() => {showError('画面未连接');}")
        expect(self.verify_box("yes")).to_contain_text("画面未连接")
        self.answer(True)
        self.visit("index.html")
        self.p.evaluate("() => { _capHistory=[{t:1, speaker:'编导', text:'原稿'}]; clearCaptionHistory(); }")
        self.verify_box()
        self.answer()
        self.assertEqual(self.p.evaluate("_capHistory.length"),1)
        self.p.evaluate("() => {clearCaptionHistory(); _capHistory.push({t:2,speaker:'编导',text:'新稿'});}")
        self.answer(True)
        self.assertEqual(self.p.evaluate("_capHistory.map(e=>e.text)"),["新稿"])
        self.assertEqual(self.writes, [])

    def test_en_and_virtualcam_notices(self):
        # 英文首页已去掉上游调试台的四张写接口表单（#210），这里只断言它们不存在，
        # 交互提示回归落在仍使用玻璃对话框的 virtualcam.html。
        self.p.goto(self.base + "/index-en.html", wait_until="domcontentloaded")
        self.p.wait_for_load_state("load")
        self.assertNotRegex(self.p.locator("body").inner_text(), r"POST\s*/human")
        self.assertEqual(self.p.locator(
            'form[action$="/human"], form[action$="/humanaudio"], form[action$="/record"],'
            ' form[action$="/set_audiotype"]').count(), 0)
        self.visit("virtualcam.html")
        self.p.locator('[onclick="sendText()"]').first.click()
        expect(self.verify_box("yes")).to_contain_text("请输入文本")
        self.p.keyboard.press("Escape")
        self.assertEqual(self.writes, [])

    def test_template_preview_and_switch_show_only_user_facing_details(self):
        # Enter from a standby homepage, not the fixture's already-connected stage.
        self.show["avatar"] = {"desired": "disconnected", "conn": "disconnected"}
        self.visit("index.html")
        self.p.locator("#manageTrigger").click()
        with self.ctx.expect_page() as opened:
            self.p.locator('#manageDropdown a[href$="templates.html"]').click()
        p = self.p = opened.value
        p.on("pageerror", lambda e: self.errors.append(str(e)))
        p.wait_for_url(self.base + "/templates.html")
        trigger = p.get_by_role("button", name=re.compile("^预览 T07"))
        trigger.click()
        expect(p.locator("#tplPreviewHint")).to_contain_text("仅供预览")
        expect(p.locator('.tpl-card[data-id=""] .use-btn')).to_be_disabled()
        labels = p.locator("[title], [aria-label], [alt]").evaluate_all(
            "els => els.flatMap(e => [e.title, e.getAttribute('aria-label'), e.alt]).join(' ')")
        internal = r"MuseTalk|人脸检测|\d+\s*帧|\d+×\d+|\d+fps|01-30-|data/avatar|tpl_\w+|wave_stage_man"
        self.assertNotRegex(p.locator("body").inner_text() + labels, internal)
        p.keyboard.press("Escape")
        expect(trigger).to_be_focused()
        trigger.press("Enter")
        p.locator("#tplPreviewDismiss").click()
        expect(trigger).to_be_focused()
        self.assertFalse(self.writes)

        button = p.locator('.tpl-card[data-id="tpl_stage_man_illustrated"] .use-btn')
        button.click()
        dialog = self.verify_box()
        expect(dialog).to_contain_text("T04")
        self.assertNotRegex(dialog.inner_text(), internal)
        self.defer = True
        with p.expect_request("**/api/avatar/activate"):
            self.answer(True)
        expect(p.locator("#switchMask")).to_contain_text("T04")
        self.assertNotRegex(p.locator("#switchMask").inner_text(), internal)
        self.assertEqual(len(self.writes), 1)
        self.assertEqual(json.loads(self.writes[0][2]), {"avatar_id": "tpl_stage_man_illustrated"})
        self.held.pop().fulfill(status=500, json={"code": -1, "msg": "fixture-private-diagnostic"})
        notice = self.verify_box("yes")
        expect(notice).to_contain_text("核对当前形象")
        expect(notice).not_to_contain_text("fixture-private-diagnostic")
        self.answer(True)
        expect(button).to_be_focused()
        expect(p.locator("#switchMask")).not_to_be_visible()

    def test_template_status_failure_allows_preview_then_recovers(self):
        p = self.p
        p.route("**/api/host/status", lambda route: route.fulfill(
            status=403, json={"code": -1, "msg": "fixture-private-diagnostic"}))
        self.visit("templates.html")
        expect(p.locator("#currentLine")).to_contain_text("仅可预览")
        expect(p.locator("body")).not_to_contain_text("fixture-private-diagnostic")
        expect(p.locator(".use-btn:enabled, #restoreTemplate:enabled")).to_have_count(0)
        p.get_by_role("button", name=re.compile("^预览 T16")).click()
        p.locator("#tplPreviewClose").click()
        p.unroute("**/api/host/status")
        p.route("**/api/avatar", lambda route: route.fulfill(json={"code": 0, "data": {
            "avatars": [{"avatar_id": "fixture-private-identifier", "renderable": True}]}}))
        p.reload(wait_until="domcontentloaded")
        expect(p.locator("#currentLine")).to_contain_text("其他形象")
        expect(p.locator("body")).not_to_contain_text("fixture-private-identifier")
        expect(p.locator(".use-btn:enabled")).to_have_count(9)
        p.locator("#restoreTemplate").click()
        expect(self.verify_box()).to_contain_text("品牌舞台原版")
        self.answer()
        self.assertFalse(self.writes)

    def test_template_meeting_starts_while_confirming(self):
        p = self.p
        p.clock.install()
        status = {"running": False}
        p.route("**/api/host/status", lambda r: r.fulfill(json={"code": 0, "data": status}))
        self.visit("templates.html")
        p.locator(".use-btn").first.click()
        self.verify_box()
        status["brain"] = {"state": "discussing"}
        p.clock.fast_forward(5100)
        expect(p.locator("#meetingHint")).to_be_visible()
        self.answer(True)
        expect(self.verify_box("yes")).to_contain_text("未切换")
        self.answer(True)
        expect(p.locator(".use-btn:enabled, #restoreTemplate:enabled")).to_have_count(0)
        self.assertFalse(self.writes)

    def test_template_late_success_or_error_cannot_override_newer_status(self):
        p = self.p
        self.visit("templates.html")
        button = p.locator(".use-btn").first
        expect(button).to_be_enabled()
        # Hold the first poll while the second one completes. Release the old
        # success after a meeting/denial, then an old failure after recovery.
        stale = []

        def respond(route):
            if not stale:
                stale.append(route)
                return
            route.fulfill(status=newer, json={"code": 0, "data": {"running": busy}})

        p.route("**/api/host/status", respond)
        for newer, busy, older in [(200, True, 200), (403, False, 200), (200, False, 503)]:
            p.evaluate("() => { window.slowPoll = refreshState(); }")
            p.evaluate("refreshState()")
            stale.pop().fulfill(status=older, json={"code": 0, "data": {"running": False}})
            p.evaluate("window.slowPoll")
            self.assertEqual(button.is_enabled(), not busy and newer == 200)
            if newer == 403:
                expect(p.locator("#currentLine")).to_contain_text("仅可预览")
        self.assertFalse(self.writes)

    def test_delayed_request_and_cancel(self):
        for page,action,method,endpoint in [
            ("avatar.html","deleteTask","DELETE","/api/avatar/task/safe-t1"),
            ("avatar-en.html","deleteTask","DELETE","/api/avatar/task/safe-t1"),
            ("avatars-en.html","removeAvatar","DELETE","/api/avatar/safe-avatar"),
            ("templates.html","useTemplate","POST","/api/avatar/activate"),
            ("tts/voice.html","deleteVoice","DELETE","/v1/audio/voices/voice_01"),
            ("tts/index-en.html","deleteVoice","DELETE","/v1/audio/voices/voice_01"),
        ]:
            with self.subTest(page=page):
                self.visit(page)
                p = self.p
                if page.startswith("tts/"):
                    p.evaluate("() => {document.querySelector('#serverUrl').value=location.origin; refreshVoices()}")
                button=p.locator('[onclick^="'+action+'("]').first
                button.click()
                self.verify_box()
                p.keyboard.press("Escape")
                self.assertFalse(self.writes)
                button.click()
                self.verify_box()
                self.defer=True
                with p.expect_request(lambda req: req.method==method):
                    self.answer(True)
                button.evaluate("b=>b.click()")
                expect(p.locator(BOX)).to_have_count(0)
                self.assertEqual(len(self.writes),1)
                self.assertTrue(self.writes[0][1].endswith(endpoint), self.writes)
                self.held.pop().fulfill(status=503,json={"code":-1,"msg":"请稍后重试"})
                self.defer=False

    def test_event_editor_double_delete_and_input(self):
        self.visit("event/editor.html")
        p=self.p
        p.locator("#btnNew").click()
        box=self.verify_box()
        self.assertRegex(box.locator("input").input_value(),r"^conference-\d{8}-copy$")
        self.answer()
        p.locator("#btnDelete").click()
        self.verify_box()
        self.answer(True)
        expect(self.verify_box()).to_contain_text("永久删除")
        p.keyboard.press("Escape")
        self.assertEqual(self.writes, [])
        p.locator("#btnDelete").click()
        self.answer(True)
        self.verify_box()
        with p.expect_response(lambda resp:resp.request.method=="POST"):
            self.answer(True)
        self.assertEqual(len(self.writes),1)
        self.assertEqual(self.writes[0][1],"/api/event/pack/delete")

    def test_event_editor_dirty_actions(self):
        self.visit("event/editor.html")
        p=self.p
        p.locator('[data-act=del]').first.click()
        self.verify_box()
        self.answer()
        expect(p.locator('[data-act=del]')).to_have_count(2)
        p.locator('[data-act=del]').first.click()
        self.answer(True)
        expect(p.locator('[data-act=del]')).to_have_count(1)
        for selector in ("#btnReload","#btnImport","#openHostLink"):
            p.locator(selector).click()
            self.verify_box()
            self.answer()
        p.locator("#packSelect").select_option(index=1)
        self.verify_box()
        self.answer()
        self.assertEqual(p.locator("#packSelect").input_value(),"0")
        p.locator("#btnImport").click()
        with p.expect_file_chooser():
            self.answer(True)
        p.locator("#openHostLink").click()
        with p.expect_popup() as opened:
            self.answer(True)
        self.assertIn("host.html",opened.value.url)
        self.assertIsNone(opened.value.evaluate("window.opener"))
        self.assertEqual(self.writes, [])

    def test_event_console_jump_close(self):
        self.visit("event/console.html?pack=sample_conference")
        p=self.p
        p.locator(".agenda-row").nth(1).click()
        p.locator("#btnJump").click()
        self.verify_box()
        p.keyboard.press("Escape")
        expect(p.locator("#btnJump")).to_be_enabled()
        p.locator("#btnClose").click()
        self.verify_box()
        self.answer()
        p.locator("#packSelect").select_option("other")
        self.verify_box()
        self.answer()
        expect(p.locator("#packSelect")).to_have_value("sample_conference")
        self.assertEqual(self.writes, [])
        p.locator("#btnJump").click()
        with p.expect_response(lambda resp:resp.request.method=="POST"):
            self.answer(True)
        self.assertEqual(len(self.writes),1)

    def test_moderation_dialogs(self):
        self.visit("event/qa-console.html")
        p=self.p
        for action in ("reset","speak"):
            p.locator("[data-act="+action+"]").first.click()
            self.verify_box()
            self.answer()
        self.assertEqual(self.writes, [])
        p.locator("[data-act=draft]").first.click()
        p.locator("[data-draft-input]").fill("人工修改过的草稿")
        p.locator("[data-act=draft]").first.click()
        self.verify_box()
        self.answer()
        expect(p.locator("[data-draft-input]")).to_have_value("人工修改过的草稿")
        self.assertEqual(len(self.writes),1)
        p.locator("[data-act=speak]").first.click()
        expect(self.verify_box()).to_contain_text("人工修改过的草稿")
        with p.expect_response(lambda resp:resp.request.method=="POST"):
            self.answer(True)
        self.assertEqual(len(self.writes),2)
        self.assertEqual(self.writes[-1][1],"/api/event/qa/speak")

if __name__=="__main__":
    unittest.main()
