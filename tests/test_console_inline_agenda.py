"""Exercise the actual director console DOM and handlers with a local, synthetic show.
No production endpoint, live broadcast, model or venue is used.
"""
import functools
import json
import os
import threading
import time
import unittest
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote, urlsplit

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

WEB = Path(os.getenv("KUNYU_WEB_ROOT", str(Path(__file__).resolve().parents[1] / "web")))


class SilentHTTP(SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


@unittest.skipUnless(sync_playwright, "Playwright required")
class InlineAgenda(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(SilentHTTP, directory=WEB))
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.origin = "http://127.0.0.1:%s" % cls.server.server_port
        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch(executable_path=os.getenv("KUNYU_CHROMIUM") or None,
                                             headless=True)
    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        self.meeting_idx = 1
        self.session = None
        self.standby = False
        self.swap = False
        self.confirm = True
        self.stale_show_reads = []
        self.writes = []
        self.errors = []
        self.state = {"revision":1, "lease":None, "program":{"scene":"lower_third","data":{"name":"播出未变"}},
                      "preview":{"scene":"lower_third","data":{"name":"待播未变"}}, "graphic":{}, "stage":{},
                      "audio":{"muted":False}, "captions":{"visible":True}, "avatar":{}}
        self.context = self.browser.new_context(viewport={"width":1366,"height":768})
        self.addCleanup(self.context.close)
        self.page = self.context.new_page()
        self.page.set_default_timeout(3500)
        self.page.on("pageerror", lambda err:self.errors.append(str(err)))
        self.page.route("**/api/**", self.stub)
        self.page.goto(self.origin+"/console-next.html?rehearsal=1&remote=1&workspace=full", wait_until="domcontentloaded")
        self.page.locator(".da-editor #speech").wait_for()
        if self.page.locator("#directorConsentSkip").is_visible():
            self.page.locator("#directorConsentSkip").click()
        self.rows = self.page.locator(".director-agenda button[data-cue]")

    def stub(self, route):
        p=urlsplit(route.request.url).path
        m=route.request.method
        body=route.request.post_data_json if m!="GET" and route.request.post_data else {}
        if m not in ("GET","HEAD"): self.writes.append((p,body))
        data={}
        if p=="/api/host/status":
            ids=self.session["plan"]["cues"] if self.session else [{"id":"demo-"+str(i)} for i in range(12)]
            if self.swap:
                ids=list(ids)
                ids[2],ids[3]=ids[3],ids[2]
            data={"running":True,"sessionid":"synthetic","brain":{"state":"discussing","current":self.meeting_idx,
                  "meeting_key":"test-meeting","standby":self.standby,"agenda":ids}}
        elif p=="/api/show/meeting-session":
            data=self.session
        elif p=="/api/show/rehearsal-plan":
            return route.fulfill(json={"plan":None,"version":int((body or {}).get("version",0))+int(m=="PUT")})
        elif p=="/api/show/state":
            data={**self.state,**self.stale_show_reads.pop(0)} if self.stale_show_reads else self.state
        elif p=="/api/show/command" and body.get("action")=="lease_acquire":
            self.state["lease"]={"id":"demo-lease","actor":body["actor"],"control_run":"test-only",
                                 "expires_at":int(time.time()*1000)+300000}
            data={"lease_id":"demo-lease","state":self.state}
        elif p.startswith("/api/show/decks/") and p.endswith(".jpg"):
            color="red" if p.endswith("/1.jpg") else "blue"
            return route.fulfill(content_type="image/svg+xml",body='<svg xmlns="http://www.w3.org/2000/svg" width="160" height="90"><rect width="160" height="90" fill="%s"/></svg>' % color)
        elif p=="/api/show/command":
            action=body["action"]
            args=body["args"]
            if action=="preview_set":
                self.state["preview"]={"scene":args["scene"],"data":args["data"]}
            if action=="graphic_preview": self.state["graphic"]["preview"]=dict(args)
            if action=="graphic_take": self.state["graphic"]["program"]=dict(self.state["graphic"]["preview"])
            if action=="graphic_page": self.state["graphic"]["program"]["page"]=args["page"]
            if action=="take": self.state["program"]=self.state["preview"]
            self.state["revision"]+=1
            data={"state":self.state}
        elif p=="/api/show/rundown/advance":
            if self.confirm:
                self.meeting_idx+=1
                self.state["revision"]+=1
            data={**body,"advanced":self.confirm,"stage_confirmed":self.confirm,"revision":self.state["revision"]}
        elif p=="/api/programme/copy-assist":
            return route.fulfill(json={"text":"问：今年的重点是什么？\n答：请嘉宾介绍。"})
        elif p=="/api/avatar":
            data={"avatars":[]}
        elif p.endswith("/frame"):
            return route.fulfill(status=204)
        route.fulfill(json={"code":0,"data":data})

    def handoff_materials(self, run):
        page=self.page
        cues=[dict(id="qa-"+str(i),title="发布",minutes=5,kind=kind,owner="负责人甲",content="",backup="")
              for i,kind in enumerate(("human","human","fixed"))]
        cues[1]["deck"]={"id":"a"*32,"title":"彩排文稿","pages":3,"startPage":2}
        cues[1]["content"]="请看第 2 页。"
        cues[2]["content"]="原定主持词。"
        plan=json.dumps({"schema":"kunyu-kickoff-plan/1","cues":cues},ensure_ascii=False)
        page.goto(self.origin+"/meeting-agenda.html?rundown="+run+"#plan="+quote(plan,safe=""))
        desk=page.locator("#meetingAgendaDesk")
        desk.locator("[data-a=editor]").click()
        desk.locator("[data-v=name]").fill("年度战略发布")
        desk.locator("[data-v=content]").fill("接下来，有请主讲人。")
        desk.locator("[data-a=save]").click()
        desk.locator("[data-a=close]").click()
        page.locator("nav[data-meeting-flow] .kt-flow-next").click()
        page.get_by_role("dialog").get_by_role("button",name="载入节目单").click()
        page.wait_for_url("**/console-next.html**")
        page.locator("#guideDetails summary").click()
        page.locator("#guideAdvanced").click()
        page.locator("[data-cue=qa-0]").wait_for()
        if page.locator("#directorConsentSkip").is_visible():
            page.locator("#directorConsentSkip").click()
        page.evaluate("KunyuRehearsalPlan.flush()")
        self.assertTrue(all(path=="/api/show/rehearsal-plan" for path,_ in self.writes),self.writes)
        self.writes.clear()

    def test_formal_handoff_modify_cancel_and_only_explicit_preview(self):
        page=self.page
        page.set_viewport_size({"width":390,"height":844})
        self.handoff_materials("test-run-a")
        speech=page.locator("#speech")
        self.assertFalse(speech.is_editable())
        self.assertEqual(speech.input_value(),"接下来，有请主讲人。")
        self.assertIn("标题卡",page.locator("#cueMaterialType").inner_text())
        self.assertIn("负责人甲",page.locator("#cueMaterialDetail").inner_text())
        self.assertTrue(page.locator("#cuePictureSettings").is_hidden())
        self.assertTrue(page.locator("[data-ai-action=polish]").is_hidden())
        self.assertTrue(page.locator("#apply").is_disabled())
        self.assertTrue(page.locator("#say").is_disabled())
        for width in (320,390,1366):
            page.set_viewport_size({"width":width,"height":844})
            self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth"),width)
            self.assertGreaterEqual(page.locator("#cueModify").bounding_box()["height"],44)
        page.get_by_role("button",name="修改本环节").click()
        self.assertTrue(page.locator("[data-ai-action=polish]").is_visible())
        # A cue without a deck may preview a replacement; returning to its card restores preview controls.
        page.locator("#kind").select_option("deck")
        self.assertTrue(page.locator("#apply").is_hidden())
        page.locator("#kind").select_option("card")
        self.assertTrue(page.locator("#apply").is_visible())
        speech.fill("编导临时稿")
        page.locator("#copy").fill("临时标题")
        self.assertTrue(page.locator("#apply").is_disabled())
        self.rows.nth(2).click()
        self.assertIn("数字人",page.locator("#cueMaterialType").inner_text())
        self.assertEqual(speech.input_value(),"原定主持词。")
        self.rows.first.click()
        self.assertEqual(speech.input_value(),"接下来，有请主讲人。")
        page.get_by_role("button",name="继续修改").click()
        self.assertEqual(speech.input_value(),"编导临时稿")
        page.get_by_role("button",name="取消修改").click()
        self.assertFalse(speech.is_editable())
        self.assertEqual(speech.input_value(),"接下来，有请主讲人。")
        self.assertEqual(page.locator("#copy").input_value(),"年度战略发布")
        page.evaluate("KunyuRehearsalPlan.flush()")
        self.assertEqual(self.writes,[])
        page.evaluate("() => KunyuRehearsal.acquire()")
        self.writes.clear()
        page.get_by_role("button",name="修改本环节").click()
        page.locator("#copy").fill("仅待播")
        page.locator("#apply").click()
        page.wait_for_function("() => KunyuRehearsal.state.preview.data.name==='仅待播'")
        page.get_by_role("button",name="取消修改").click()
        page.evaluate("KunyuRehearsalPlan.flush()")
        self.assertEqual([(p,b.get("action")) for p,b in self.writes],[("/api/show/command","preview_set")])
        target=self.state["preview"]["data"]
        self.assertEqual((target["name"],target["rundown_id"],target["cue_id"]),("仅待播","test-run-a","qa-0"))
        self.assertEqual(self.state["program"]["data"]["name"],"播出未变")
        self.assertEqual(page.evaluate("cues[0].title"),"年度战略发布")
        self.assertEqual(self.errors,[])

    def test_speech_limit_4000_code_points_counter_and_clamping(self):
        """#914: 播报台词与节目单一致 4000 字（码点），不静默截断且显示计数/超限提示。"""
        page=self.page
        self.prepare_saved_show(first_content="讲"*4000)
        page.locator("button[data-cue=cue-0]").click()
        speech=page.locator("#speech")
        count=page.locator("#speechCount")
        error=page.locator("#speechError")
        self.assertIsNone(speech.get_attribute("maxlength"))
        self.assertEqual(speech.input_value(),"讲"*4000)
        self.assertEqual(count.inner_text(),"4000 / 4000")
        page.get_by_role("button",name="修改本环节").click()
        speech.click()
        page.keyboard.press("Control+End")
        page.keyboard.type("X")
        page.wait_for_function("() => document.querySelector('#speechError').textContent.includes('最多 4000')")
        self.assertEqual(speech.input_value(),"讲"*4000)
        self.assertEqual(count.inner_text(),"4000 / 4000")
        self.assertEqual(count.get_attribute("data-over"),"true")
        self.assertIn("最多 4000",error.inner_text())
        # Replacing all with 1002 characters must keep the whole text and clear the limit warning.
        page.keyboard.press("Control+a")
        page.keyboard.insert_text("新台词"*334)
        page.wait_for_function("() => document.querySelector('#speechCount').textContent === '1002 / 4000'")
        self.assertEqual(speech.input_value(),"新台词"*334)
        self.assertEqual(count.inner_text(),"1002 / 4000")
        self.assertEqual(error.inner_text(),"")
        self.assertEqual(count.get_attribute("data-over"),"false")
        # 4001 emoji is clamped by Unicode code points without splitting surrogate pairs.
        speech.fill("😀"*4001)
        self.assertEqual(speech.input_value(),"😀"*4000)
        self.assertEqual(speech.evaluate("e=>e.value.length"),8000)
        self.assertTrue(speech.evaluate("e=>e.value.isWellFormed()"))
        self.assertEqual(count.inner_text(),"4000 / 4000")
        self.assertEqual(count.get_attribute("data-over"),"true")
        self.assertIn("最多 4000",error.inner_text())
        # 4000 emoji is valid and untouched; 4001 Chinese clamps to 4000.
        speech.fill("😀"*4000)
        self.assertEqual(speech.input_value(),"😀"*4000)
        self.assertEqual(count.inner_text(),"4000 / 4000")
        speech.fill("字"*4001)
        self.assertEqual(speech.input_value(),"字"*4000)
        self.assertEqual(count.inner_text(),"4000 / 4000")
        # A shorter valid edit clears the error and updates the counter.
        speech.fill("短台词")
        self.assertEqual(error.inner_text(),"")
        self.assertEqual(count.inner_text(),"3 / 4000")
        self.assertEqual(self.errors,[])

    def test_speech_inline_ai_allows_long_suggestions_up_to_4000(self):
        """#914: 台词 AI 改写/问答与 #speech 同为 4000 字，不再停在旧 400 上限。"""
        page=self.page
        self.prepare_saved_show()
        page.locator("button[data-cue=cue-0]").click()
        page.get_by_role("button",name="修改本环节").click()
        speech=page.locator("#speech")
        speech.fill("本机原稿。")
        reply={"text":"润"*4000}
        page.route("**/api/programme/copy-assist",lambda route: route.fulfill(json=reply))
        draft=page.locator("[data-ai-suggestion]")
        adopt=page.locator("[data-ai-action=adopt]")
        status=page.locator("[data-ai-status]")
        page.locator("[data-ai-action=polish]").click()
        draft.wait_for()
        self.assertEqual(len(draft.input_value()),4000)
        self.assertTrue(adopt.is_enabled())
        adopt.click()
        self.assertEqual(speech.input_value(),"润"*4000)
        self.assertEqual(page.locator("#speechCount").inner_text(),"4000 / 4000")
        # A 4001-character model reply is rejected without replacing the current draft.
        reply["text"]="润"*4001
        page.locator("[data-ai-action=polish]").click()
        page.wait_for_function("() => document.querySelector('[data-ai-status]').textContent.includes('过长')")
        self.assertTrue(adopt.is_hidden())
        self.assertEqual(speech.input_value(),"润"*4000)
        page.locator("[data-ai-panel] [data-ai-action=cancel]").click()
        # A 1002-character legacy-length reply adopts normally.
        reply["text"]="新台词"*334
        page.locator("[data-ai-action=polish]").click()
        page.wait_for_function("() => !document.querySelector('[data-ai-action=adopt]').hidden && !document.querySelector('[data-ai-action=adopt]').disabled")
        adopt.click()
        self.assertEqual(speech.input_value(),"新台词"*334)
        self.assertEqual(page.locator("#speechCount").inner_text(),"1002 / 4000")
        self.assertEqual(self.errors,[])

    def test_locked_deck_cancel_and_same_template_different_meeting(self):
        page=self.page
        self.handoff_materials("test-run-a")
        self.rows.nth(1).click()
        preview=page.locator('[aria-label="预览页码"]')
        self.assertEqual(preview.input_value(),"2")
        self.assertIn("彩排文稿",page.locator(".deck-library").inner_text())
        self.assertTrue(page.get_by_role("button",name="上传替换稿").is_hidden())
        page.get_by_role("button",name="修改本环节").click()
        page.locator(".deck-library summary").click()
        self.assertTrue(page.get_by_role("button",name="上传替换稿").is_visible())
        page.locator('[aria-label="草稿下一页"]').click()
        self.assertEqual(preview.input_value(),"3")
        page.get_by_role("button",name="取消修改").click()
        self.assertEqual(preview.input_value(),"2")
        self.rows.first.click()
        page.get_by_role("button",name="修改本环节").click()
        page.locator("#speech").fill("只属于 A 场")
        page.evaluate("KunyuRehearsalPlan.flush()")
        self.assertEqual(self.writes,[])
        page.reload()
        page.locator("#guideDetails summary").click()
        page.locator("#guideAdvanced").click()
        self.assertEqual(page.locator("#speech").input_value(),"接下来，有请主讲人。")
        if page.locator("#directorConsentSkip").is_visible():
            page.locator("#directorConsentSkip").click()
        page.get_by_role("button",name="继续修改").click()
        self.assertEqual(page.locator("#speech").input_value(),"只属于 A 场")
        self.handoff_materials("test-run-b")
        self.assertEqual(page.evaluate("rundownId"),"test-run-b")
        page.get_by_role("button",name="修改本环节").click()
        self.assertEqual(page.locator("#speech").input_value(),"接下来，有请主讲人。")
        self.assertEqual(self.errors,[])

    def test_edit_preserves_cue_identity_focus_and_air(self):
        page=self.page
        self.rows.nth(1).click()  # Explicitly select the speaker instead of relying on a demo cursor.
        page.locator("#speech").fill("领导致辞：这是一条未播出的草稿。")
        page.locator("#speech").press("End")
        old=page.locator("#speech").element_handle()
        self.rows.nth(2).click()
        self.assertIn("年度战略发布",page.locator("#agendaCueTitle").inner_text())
        self.assertNotIn("未播出的草稿",page.locator("#speech").input_value())
        page.locator("#speech").fill("年度战略：只改本环节。")
        page.locator("#speech").focus()
        page.evaluate("() => agendaBoard.refresh()")
        self.assertTrue(old.evaluate("el => el === document.activeElement && el === document.querySelector('.da-editor #speech')"))
        self.assertEqual(page.locator("#speech").input_value(),"年度战略：只改本环节。")
        self.assertTrue(page.locator("[data-a=advance]").is_disabled())
        self.assertEqual(page.locator("#speech").count(),1)
        self.assertFalse(page.locator("#editorHome").is_visible())
        self.assertTrue(page.locator("#standby").is_visible())
        page.locator("[data-a=aside]").click()
        self.assertIn("领导致辞",page.locator("#agendaCueTitle").inner_text())
        self.assertIn("未播出的草稿",page.locator("#speech").input_value())
        self.assertFalse(self.writes,self.writes)
        self.assertEqual(self.errors,[])

    def test_ai_and_explicit_send_target_selected_cue(self):
        page=self.page
        self.rows.nth(2).click()
        page.locator("#speech").fill("年度战略草稿")
        root=page.locator("#previewAi")
        for name in ["qa","generate"]:
            root.locator("[data-ai-action="+name+"]").click()
        root.locator("[data-ai-suggestion]").wait_for()
        self.assertEqual(page.locator("#speech").input_value(),"年度战略草稿")
        root.locator("[data-ai-action=adopt]").click()
        self.assertIn("问：",page.locator("#speech").input_value())
        self.assertEqual([p for p,_ in self.writes],["/api/programme/copy-assist"])
        page.evaluate("() => KunyuRehearsal.acquire()")
        page.locator("#say").click()
        page.wait_for_function("() => document.querySelector('#message').textContent.includes('发送播报')")
        spoken=[d for p,d in self.writes if p=="/api/host/speak"]
        self.assertEqual([d["text"] for d in spoken],[page.locator("#speech").input_value()])
        self.assertFalse(any(d.get("action") in ("take","graphic_take","preview_set") for p,d in self.writes))
        self.assertEqual(self.errors,[])

    def test_ai_review_keeps_overlong_edits_without_adopting_a_partial_script(self):
        page=self.page
        page.set_viewport_size({"width":390,"height":844})
        self.handoff_materials("test-ai-review")
        page.locator("#cueModify").click()
        speech=page.locator("#speech")
        speech.fill("本机原稿。")
        page.locator("[data-ai-action=polish]").click()
        draft=page.locator("[data-ai-suggestion]")
        adopt=page.locator("[data-ai-action=adopt]")
        status=page.locator("[data-ai-status]")
        # A single browser edit can cross the limit. Do not silently keep just the prefix.
        long_text="甲"*3998+"提醒：请勿提前离场。"
        draft.select_text()
        page.keyboard.insert_text(long_text)
        self.assertEqual(draft.input_value(),long_text)
        self.assertIn("4000",status.inner_text())
        self.assertTrue(adopt.is_disabled())
        self.assertEqual(speech.input_value(),"本机原稿。")
        shortened="乙"*3998+"完成"
        draft.fill(shortened)
        self.assertEqual(status.inner_text(),"")
        adopt.click()
        self.assertEqual(speech.input_value(),shortened)
        page.locator("[data-ai-action=undo]").click()
        self.assertEqual(speech.input_value(),"本机原稿。")
        self.assertEqual([p for p,_ in self.writes],["/api/programme/copy-assist"])
        self.assertEqual(self.errors,[])

    def test_ai_retry_undo_and_cancel_cannot_write_to_another_cue(self):
        page=self.page
        speech=page.locator("#speech")
        question=page.locator("[data-ai-question]")
        draft=page.locator("[data-ai-suggestion]")
        act=lambda key:page.locator("[data-ai-action="+key+"]")
        # The server may ignore cancellation; deliberately deliver its reply late.
        page.evaluate("""() => {
            const raw=window.fetch; window.fetch=(url,opts)=>{
                if (String(url).endsWith('/copy-assist')) delete opts.signal;
                return raw(url,opts);
            };
        }""")
        requests=[]
        page.route("**/api/programme/copy-assist",lambda route: requests.append(route))
        speech.fill("这是我的原稿")
        act("qa").click()
        question.fill("如何介绍新产品？")
        with page.expect_request("**/api/programme/copy-assist"):
            act("generate").click()
        self.assertTrue(act("stop").is_visible())
        requests[-1].fulfill(status=503,json={})
        act("generate").wait_for()
        self.assertEqual(act("generate").inner_text(),"重试")
        self.assertEqual(question.input_value(),"如何介绍新产品？")
        with page.expect_request("**/api/programme/copy-assist"):
            act("generate").click()
        self.assertEqual(requests[0].request.post_data_json, requests[1].request.post_data_json)
        requests[-1].fulfill(json={"text":"问：如何介绍新产品？\n答：请嘉宾介绍。"})
        draft.wait_for()
        self.assertEqual(speech.input_value(),"这是我的原稿")
        act("adopt").click()
        self.assertIn("请嘉宾介绍",speech.input_value())
        act("undo").click()
        self.assertEqual(speech.input_value(),"这是我的原稿")
        for switch in (False,True):
            with page.expect_request("**/api/programme/copy-assist"):
                act("polish").click()
            self.assertTrue(act("stop").is_visible())
            if switch:
                self.rows.nth(2).click()
            else:
                act("stop").click()
            target=speech.input_value()
            with page.expect_response("**/api/programme/copy-assist"):
                requests[-1].fulfill(json={"text":"不应显示的旧答复"})
            page.evaluate("new Promise(done=>requestAnimationFrame(()=>requestAnimationFrame(done)))")
            self.assertFalse(draft.is_visible())
            self.assertEqual(speech.input_value(),target)
            self.assertTrue(act("qa").is_visible())
        # Editing another control while waiting must not be interrupted by the result.
        with page.expect_request("**/api/programme/copy-assist"):
            act("polish").click()
        speech.focus()
        requests[-1].fulfill(json={"text":"字"*4000})
        draft.wait_for()
        self.assertTrue(speech.evaluate("el=>el===document.activeElement"))
        self.assertEqual(len(draft.input_value()),4000)
        draft.fill("")
        self.assertTrue(act("adopt").is_disabled())
        draft.fill("可修改的润色结果")
        act("adopt").click()
        self.assertTrue(act("undo").is_visible())
        speech.fill("采用之后的手工修改")
        self.assertFalse(act("undo").is_visible())
        act("undo").evaluate("el=>el.click()")
        self.assertEqual(speech.input_value(),"采用之后的手工修改")
        self.assertEqual(len(requests),5)
        self.assertEqual(self.writes,[])
        self.assertEqual(self.errors,[])

    def test_deck_preview_and_live_pages_do_not_cross(self):
        page=self.page
        page.evaluate("""() => {
          const all=core.defaultProgramme.cues.map((c,i)=>({...c,id:'item-'+i}));
          all[2].deck={id:'a'.repeat(32),title:'年度工作简报',pages:2,startPage:1};
          receivePlan(core.exportPlan(all),{selected:'item-2',identity:'inline-test'});
        }""")
        page.locator(".da-editor .deck-page-image").wait_for()
        self.assertEqual(page.locator(".da-editor #speech").count(),1)
        page.locator('[aria-label="草稿下一页"]').click()
        page.wait_for_function("() => document.querySelector('.da-editor .deck-page-image')?.naturalWidth>0")
        self.assertFalse(page.locator("#inlineLivePages").is_visible())
        self.assertFalse(any(p=="/api/show/command" for p,_ in self.writes))
        page.evaluate("() => KunyuRehearsal.acquire()")
        page.locator(".da-editor #apply").click()
        self.assertEqual(self.state["graphic"]["preview"]["page"],2)
        self.assertFalse(self.state["graphic"].get("program"))
        page.locator("#take").click()
        page.locator("#inlineLivePages").wait_for()
        self.assertEqual(self.state["graphic"]["program"]["page"],2)
        page.locator("#inlineLivePrev").click()
        page.wait_for_function("() => document.querySelector('#inlineLivePageLabel').textContent.includes('1 / 2')")
        self.assertEqual(self.state["graphic"]["program"]["page"],1)
        self.assertEqual(page.locator('[aria-label="预览页码"]').input_value(),"2")
        self.rows.nth(3).click()
        self.assertEqual(page.locator("#inlineLivePages").count(),0)
        self.assertFalse(page.locator("#pgPages").is_hidden())
        self.assertEqual(self.errors,[])

    def test_layout_navigation_and_advance(self):
        page=self.page
        for w in (1366, 390):
            page.set_viewport_size({"width":w,"height":768})
            self.assertTrue(page.locator(".ma-main #speech").is_visible())
            self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth"),w)
        self.rows.nth(2).click()
        page.locator("#cuePictureSettings summary").click()
        self.assertTrue(page.locator("#copy").is_visible())
        self.assertEqual(page.locator("#apply").count(),1)
        page.locator("[data-source=guest]").click()
        self.assertTrue(page.locator("#editorHome").is_visible())
        self.rows.nth(1).click()
        self.assertFalse(page.locator("#editorHome").is_visible())
        self.assertTrue(page.locator(".da-editor #speech").is_visible())
        self.assertFalse(self.writes)
        page.evaluate("() => KunyuRehearsal.acquire()")
        page.evaluate("() => agendaBoard.refresh()")
        # A live host plus a local example is not proof they share a programme.
        self.assertTrue(page.locator("[data-a=advance]").is_disabled())
        self.assertFalse(any(p.endswith("/advance") for p,_ in self.writes))
        self.assertEqual(self.errors,[])


    def prepare_saved_show(self, deck_title="战略计划", first_content=None):
        plan=self.page.evaluate("""({deckTitle, firstContent}) => {
          const list=core.defaultProgramme.cues.map((c,i)=>({...c,id:'cue-'+i}));
          list[2].deck={id:'a'.repeat(32),title:deckTitle,pages:4,startPage:2};
          if(firstContent != null) list[0].content=firstContent;
          return JSON.parse(core.exportPlan(list));
        }""", {"deckTitle":deck_title,"firstContent":first_content})
        self.state["stage"]={"online":True,"stale":False,"page":"index.html","viewport":{"visible":True}}
        self.session={"status":"live","meeting_key":"test-meeting","rundown_id":"show-plan",
                      "version":3,"plan":plan}
        self.page.reload(wait_until="domcontentloaded")
        self.page.locator("button[data-cue=cue-1]").wait_for()
        if self.page.locator("#directorConsentSkip").is_visible():
            self.page.locator("#directorConsentSkip").click()
        self.page.evaluate("() => KunyuRehearsal.acquire()")
        self.page.locator("button[data-cue=cue-1]").click()
        self.page.evaluate("() => agendaBoard.refresh()")
        return self.page.locator("[data-a=advance]")

    def test_next_deck_page_is_visible_for_long_titles(self):
        self.prepare_saved_show("年度启动会" * 32)
        deck = self.page.locator("[data-v=nextDeck]")
        deck.wait_for()
        self.assertIn("第 2 / 4 页", deck.inner_text())
        for width in (320, 390, 880, 881, 1366):
            with self.subTest(width=width):
                self.page.set_viewport_size({"width": width, "height": 844})
                self.assertTrue(deck.evaluate(
                    "e => e.scrollWidth <= e.clientWidth + 1 && e.scrollHeight <= e.clientHeight + 1"))
                self.assertLessEqual(self.page.evaluate("document.documentElement.scrollWidth"), width)
        self.assertFalse(any(path.endswith("/advance") for path, _ in self.writes))
        self.assertEqual(self.errors, [])

    def test_off_air_steps_use_local_selection_and_keep_drafts(self):
        p=self.page
        p.set_viewport_size({"width":390,"height":844})
        p.route("**/api/host/status",lambda r:r.fulfill(json={"code":0,"data":{"brain":{"state":"idle"}}}))
        self.handoff_materials("preview-only")
        p.evaluate("() => agendaBoard.refresh()")
        self.assertEqual(p.locator(".ma-main a[data-v=hostlink]").count(),0)
        self.assertTrue(p.locator(".ma-top [data-v=hostlink]").is_visible())
        for row in ("qa-1","qa-0"):
            p.locator('[data-cue='+row+']').click()
            p.wait_for_function("""() => {
              const title=document.querySelector('#agendaCueTitle'), r=title.getBoundingClientRect();
              return r.top>=0 && r.bottom<=innerHeight && document.elementFromPoint(r.left+r.width/2,r.top+r.height/2)===title;
            }""")
        self.assertIn("第 2 / 3 页",p.locator("[data-v=next]").inner_text())
        p.locator("#cueModify").click()
        p.locator("#speech").fill("未决定是否采用")
        for to in ("qa-1","qa-2","qa-0"):
            button=p.locator("[data-a=preview]")
            self.assertEqual(button.get_attribute("data-to"),to)
            button.click()
            self.assertEqual(p.locator(".director-agenda [data-cue][aria-pressed=true]").get_attribute("data-cue"),to)
            if to=="qa-1": self.assertEqual(p.get_by_label("预览页码").input_value(),"2")
        self.assertEqual(p.locator("#speech").input_value(),"接下来，有请主讲人。")
        p.get_by_role("button",name="继续修改").click()
        self.assertEqual(p.locator("#speech").input_value(),"未决定是否采用")
        self.assertEqual(self.writes,[])
        self.assertEqual(self.errors,[])

    def test_blocked_output_and_diagnostics_do_not_bypass_the_board(self):
        p=self.page
        p.locator('[data-open=check]').click()
        p.locator('#diagView').get_by_role("button",name="回到会议议程").click()
        self.assertTrue(p.locator(".director-agenda").is_visible())
        self.assertFalse(self.writes)
        advance=self.prepare_saved_show()
        self.writes.clear()
        self.swap=True
        p.evaluate("() => agendaBoard.refresh()")
        self.assertTrue(advance.is_hidden())
        self.assertIn("不匹配",p.locator("[data-v=notice]").inner_text())
        self.assertNotIn("下一项",p.locator(".director-agenda [data-v=list]").inner_text())
        self.swap=False
        for path,key,value,hint in (("audio","muted",True,"静音"),("program","scene","blackout","恢复画面")):
            original=self.state[path][key]
            self.state[path][key]=value
            p.evaluate("() => KunyuRehearsal.refresh()")
            p.evaluate("() => agendaBoard.refresh()")
            self.assertTrue(advance.is_hidden())
            self.assertIn(hint,p.locator("[data-v=notice]").inner_text())
            self.state[path][key]=original
        for stage in ({"online":False},{"stale":True},{"page":"host.html"},{"viewport":{"visible":False}}):
            self.state["stage"]={"online":True,"stale":False,"page":"index",**stage}
            p.evaluate("() => KunyuRehearsal.refresh()")
            p.evaluate("() => agendaBoard.refresh()")
            self.assertTrue(advance.is_hidden())
            self.assertIn("大屏",p.locator("[data-v=notice]").inner_text())
        p.locator("[data-a=locate]").click()
        self.assertTrue(p.evaluate("document.activeElement.id==='rbStageOpen'"))
        self.assertEqual(len(p.context.pages),1)
        self.assertEqual(self.writes,[])
        self.assertEqual(self.errors,[])

    def test_final_item_requires_explicit_confirmation_and_same_meeting(self):
        p=self.page
        self.prepare_saved_show()
        self.writes.clear()
        self.meeting_idx=10
        p.locator('[data-cue=cue-10]').click()
        p.evaluate("() => agendaBoard.refresh()")
        self.assertIn("自动播报转场",p.locator("[data-v=next]").inner_text())
        def status(r):
            r.fulfill(json={"code":0,"data":{"started_at":120,"brain":{"state":"discussing",
              "meeting_key":key,"current":11,"agenda":self.session["plan"]["cues"]}}})
        key="test-meeting"
        p.route("**/api/host/status",status)
        p.evaluate("() => agendaBoard.refresh()")
        self.rows.last.click()
        finish=p.locator("[data-a=finish]")
        dialog=p.get_by_role("dialog")
        finish.click()
        dialog.get_by_role("button",name="取消").click()
        self.assertFalse(self.writes)
        finish.click()
        dialog.get_by_role("button",name="结束会议",exact=True).wait_for()
        key="different-meeting"
        dialog.get_by_role("button",name="结束会议",exact=True).click()
        p.wait_for_function("() => document.querySelector('#message').textContent.includes('已变化')")
        self.assertEqual(self.writes,[])
        self.assertEqual(self.errors,[])

    def test_closed_minutes_only_open_this_meetings_file(self):
        p=self.page
        self.prepare_saved_show()
        self.writes.clear()
        info={"state":"closed","meeting_key":"test-meeting"}
        p.route("**/api/host/status",lambda r:r.fulfill(json={"code":0,"data":{
            "brain":info,"last_minutes_path":"/meeting/另一场.md"}}))
        link=p.locator(".da-run [data-v=minutes]")
        for path in ("","/meeting/other.txt","/meeting/"):
            info["minutes_path"]=path
            p.evaluate("() => agendaBoard.refresh()")
            self.assertTrue(link.is_hidden())
            self.assertIsNone(link.get_attribute("href"))
        info["minutes_path"]="/meeting/本场 & #1.md"
        p.evaluate("() => agendaBoard.refresh()")
        self.assertTrue(link.is_visible())
        self.assertEqual(link.evaluate("a=>new URL(a.href).searchParams.get('file')"),"本场 & #1.md")
        info["meeting_key"]="another-meeting"
        p.evaluate("() => agendaBoard.refresh()")
        self.assertTrue(link.is_hidden())
        self.assertIsNone(link.get_attribute("href"))
        self.assertEqual(self.writes,[])
        self.assertEqual(self.errors,[])

    def test_saved_show_next_click_has_stage_proof_and_stable_ids(self):
        button=self.prepare_saved_show()
        self.assertIn("第 2 / 4 页",self.page.locator("[data-v=next]").inner_text())
        self.assertIn("将播报：接下来，请主讲人",self.page.locator("[data-v=next]").inner_text())
        self.assertEqual(button.inner_text(),"进入：年度战略发布")
        # Reproduce both a duplicate tap in flight and a second tap after a very fast ACK.
        self.page.evaluate("""() => {
          const b=document.querySelector('[data-a=advance]');
          const observer=new MutationObserver(()=>{
            if(!b.textContent.startsWith('进入：业务重点分享'))return;
            observer.disconnect();
            b.click();
          });
          observer.observe(b,{childList:true});
          b.click();b.click();
        }""")
        self.page.wait_for_function("() => document.querySelector('#agendaCueTitle').textContent.includes('年度战略发布')")
        requests=[b for path,b in self.writes if path.endswith('/advance')]
        self.assertEqual(requests,[{"meeting_key":"test-meeting","rundown_id":"show-plan","plan_version":3,
          "from_cue_id":"cue-1","to_cue_id":"cue-2","expected_revision":1,"lease_id":"demo-lease"}])
        self.assertFalse(any(p=="/api/host/speak" for p,_ in self.writes))
        self.assertEqual(self.errors,[])

    def test_inflight_advance_survives_tab_change_without_resending(self):
        button=self.prepare_saved_show()
        p=self.page
        p.evaluate("""() => {
          const raw=window.fetch;
          window.fetch=(url,opts)=>String(url).endsWith('/api/show/rundown/advance')
            ? new Promise(resolve=>window.releaseTake=()=>resolve(raw(url,opts))) : raw(url,opts);
        }""")
        button.click()
        p.wait_for_function("!!window.releaseTake")
        p.locator('[data-tab=materials]').click()
        p.locator('[data-tab=agenda]').click()
        p.evaluate("() => agendaBoard.refresh()")
        self.assertTrue(button.is_disabled())
        self.assertIn("等待大屏确认",button.inner_text())
        p.evaluate("() => releaseTake()")
        p.wait_for_function("() => document.querySelector('[data-cue=cue-2]').getAttribute('aria-current')==='step'")
        self.assertEqual(sum(path.endswith("/advance") for path,_ in self.writes),1)
        self.assertEqual(self.errors,[])

    def test_consecutive_next_waits_for_complete_snapshot(self):
        button=self.prepare_saved_show()
        # GET already in flight from before the take; a receipt is not a show snapshot.
        self.stale_show_reads=[{"revision":1}]
        button.click()
        self.page.wait_for_function("() => document.querySelector('#agendaCueTitle').textContent.includes('年度战略发布')")
        button.click()
        self.page.wait_for_function("() => document.querySelector('#agendaCueTitle').textContent.includes('业务重点分享')")
        advances=[b for p,b in self.writes if p.endswith('/advance')]
        self.assertEqual([b['expected_revision'] for b in advances],[1,2])
        self.assertEqual([b['to_cue_id'] for b in advances],["cue-2","cue-3"])
        self.assertEqual(self.errors,[])

    def test_slow_read_cannot_undo_manual_emergency_snapshot(self):
        self.prepare_saved_show()
        self.state["revision"]=9
        self.state["audio"]={"muted":True}
        self.page.evaluate("() => KunyuRehearsal.refresh()")
        self.stale_show_reads=[{"revision":2,"audio":{"muted":False}}]
        snapshot=self.page.evaluate("() => KunyuRehearsal.refresh()")
        self.assertEqual((snapshot["revision"],snapshot["audio"]["muted"]),(9,True))
        self.assertFalse(any(p.endswith("/advance") for p,_ in self.writes))

    def test_bound_host_link_tracks_program_identity_without_start(self):
        self.prepare_saved_show()
        self.page.wait_for_function("() => document.querySelector('[data-v=hostlink]').href.includes('plan_sha256=')")
        href=self.page.locator("[data-v=hostlink]").get_attribute("href")
        self.assertRegex(href,r"^host\.html\?rundown_id=show-plan&plan_sha256=[0-9a-f]{64}&meeting_key=test-meeting$")
        self.page.evaluate("() => {rundownProblem='invalid';agendaBoard.render()}")
        self.assertIsNone(self.page.locator("[data-v=hostlink]").get_attribute("href"))
        self.assertFalse(any(path in ("/api/meeting/start","/api/host/start","/api/host/speak") for path,_ in self.writes))

    def test_unconfirmed_output_and_paused_or_invalid_host_never_advance(self):
        button=self.prepare_saved_show()
        self.confirm=False
        button.click()
        self.page.wait_for_function("() => document.querySelector('[data-v=notice]').textContent.includes('串场未确认')")
        self.page.evaluate("() => agendaBoard.refresh()")
        self.assertIn("领导致辞",self.page.locator("#agendaCueTitle").inner_text())
        self.assertIn("未确认",self.page.locator("[data-v=notice]").inner_text())
        # An ambiguous receipt offers a read-only check, not a second advance.
        self.assertEqual(button.inner_text(), "核对状态")
        button.click()
        self.page.wait_for_function("() => document.querySelector('[data-v=notice]').textContent.includes('已核对主持进度')")
        self.assertEqual(sum(path.endswith("/advance") for path, _ in self.writes), 1)
        for current,standby in [(1,True),(11,False),(99,False)]:
            self.meeting_idx=current
            self.standby=standby
            self.page.evaluate("() => agendaBoard.refresh()")
            self.assertTrue(button.is_disabled())
        self.assertEqual(sum(p.endswith("/advance") for p,_ in self.writes),1)
        self.assertEqual(self.errors,[])


    def test_cue_actions_match_meeting_state_and_fit_on_phone(self):
        page=self.page
        page.route("**/api/host/status",lambda r:r.fulfill(json={"code":0,"data":{"brain":{"state":"idle"}}}))
        page.evaluate("() => agendaBoard.refresh()")
        advance=page.locator("[data-a=advance]")
        self.assertTrue(advance.is_hidden())
        self.assertTrue(page.locator("#say").is_disabled())
        self.assertTrue(page.locator("[data-v=hostlink][href]").is_visible())
        self.assertTrue(page.locator("#copy").is_hidden())
        for width in (320,390,1366):
            page.set_viewport_size({"width":width,"height":844})
            for selector in ("#say","#standby","[data-ai-action=polish]","[data-ai-action=qa]",".cue-audio-more summary",
                             "#cuePictureSettings summary","[data-v=hostlink]","[data-cue=demo-0]"):
                box=page.locator(selector).bounding_box()
                # 桌面档环节行紧凑为 36px（2026-12-24），窄屏仍保留 44px 触控高度；横向始终 ≥44。
                minimum = 36 if selector == "[data-cue=demo-0]" and width >= 881 else 44
                self.assertGreaterEqual(box['height'], minimum, (selector,box))
                self.assertGreaterEqual(box['width'], 44, (selector,box))
            self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth"),width)
        self.assertEqual(page.locator("[data-ai-action=polish]").inner_text(),"润色台词")
        ai=page.locator("[data-ai-action=qa]")
        self.assertEqual(ai.inner_text(),"问问题")
        ai.click()
        question=page.locator("[data-ai-question]")
        self.assertTrue(question.evaluate("el=>el===document.activeElement"))
        question.press("Escape")
        self.assertTrue(ai.evaluate("el=>el===document.activeElement"))
        self.assertFalse(page.locator("[data-ai-panel]").is_visible())
        self.assertEqual(self.writes,[])
        page.unroute("**/api/host/status")
        self.prepare_saved_show()
        self.assertTrue(advance.is_visible())
        self.rows.nth(2).click()
        self.assertTrue(advance.is_hidden())
        self.assertTrue(page.locator("#standby").is_enabled())
        page.locator("[data-a=aside]").click()
        self.assertTrue(advance.is_visible())
        self.assertFalse(any(p.endswith(("/speak","/advance")) for p,_ in self.writes))
        self.assertEqual(self.errors,[])

    def test_pending_speech_is_visible_before_status_and_only_sent_once(self):
        self.prepare_saved_show()
        page=self.page
        say=page.locator("#say")
        page.get_by_role("button",name="修改本环节").click()
        page.locator("#speech").fill("只播这一遍。")
        # Stall the status read, not the audio engine. No timer or real output.
        page.evaluate("""() => {
          const real=window.fetch;
          const wait=new Promise(resolve=>window.releaseStatus=resolve);
          window.fetch=(url,opts)=>String(url).endsWith('/api/host/status') ?
              wait.then(()=>real(url,opts)) : real(url,opts);
          const b=document.querySelector('#say'); b.click(); b.click();
        }""")
        self.assertEqual(say.get_attribute("aria-busy"),"true")
        self.assertTrue(say.is_disabled())
        self.assertIn("发送中",say.inner_text())
        self.assertTrue(page.locator("#standby").is_enabled())
        page.evaluate("() => KunyuRehearsal.refresh()")
        self.assertTrue(say.is_disabled())
        page.locator("#speech").press("Control+Enter")
        self.assertFalse(any(p.endswith("/speak") for p,_ in self.writes))
        page.evaluate("() => releaseStatus()")
        page.wait_for_function("() => !document.querySelector('#say').disabled")
        self.assertEqual([b["text"] for p,b in self.writes if p.endswith("/speak")],["只播这一遍。"])
        self.assertEqual(page.locator("#speech").input_value(),"只播这一遍。")
        self.assertEqual(self.errors,[])

    def test_slow_send_does_not_restore_control_after_handback(self):
        self.prepare_saved_show()
        page=self.page
        held=[]
        page.route("**/api/host/status",lambda route: held.append(route))
        with page.expect_request("**/api/host/status"):
            page.locator("#say").click()
        self.assertTrue(page.locator("#say").is_disabled())
        page.evaluate("() => KunyuRehearsal.forgetControl()")
        for route in held:
            route.fulfill(json={"code":0,"data":{"brain":{"state":"discussing"}}})
        page.wait_for_function("() => document.querySelector('#message').textContent.includes('未发送')")
        self.assertTrue(page.locator("#say").is_disabled())
        self.assertTrue(page.locator("#standby").is_disabled())
        self.assertFalse(any(p.endswith("/speak") for p,_ in self.writes))
        self.assertEqual(self.errors,[])

    def test_stop_cancels_unsent_narration_despite_late_status(self):
        self.prepare_saved_show()
        page=self.page
        # Resolve the initial status *after* the stop endpoint has responded.
        page.evaluate("""() => {
          const real=window.fetch;
          window.fetch=(url,opts)=>{
            if(!String(url).endsWith('/api/host/status'))return real(url,opts);
            window.fetch=real;
            return new Promise(done=>window.releaseStatus=()=>done(
              new Response(JSON.stringify({data:{brain:{state:'discussing'}}}))));
          };
          document.querySelector('#say').click();
        }""")
        page.locator("#standby").click()
        page.wait_for_function("() => document.querySelector('#message').textContent.includes('已打断')")
        page.evaluate("() => releaseStatus()")
        page.wait_for_function("() => !document.querySelector('#say').disabled")
        self.assertEqual([p for p,_ in self.writes if '/host/' in p],["/api/host/interrupt"])
        self.assertEqual(self.errors,[])


    def test_ownership_updates_without_waiting_for_host_poll(self):
        self.prepare_saved_show()
        result=self.page.evaluate("""async () => {
          const button=document.querySelector('[data-a=advance]');
          const mode=document.querySelector('[data-v=mode]');
          KunyuRehearsal.forgetControl();
          const released=[button.hidden,button.disabled,mode.textContent];
          await KunyuRehearsal.acquire();
          return [released,[button.hidden,button.disabled,mode.textContent]];
        }""")
        self.assertEqual(result,[[True,True,'正式会议 · 进行中 · 未接管'],
                                 [False,False,'正式会议 · 进行中 · 已接管']])
        self.assertFalse(any(p.endswith(("/speak","/advance")) for p,_ in self.writes))
        self.assertEqual(self.errors,[])


if __name__=="__main__":
    unittest.main()
