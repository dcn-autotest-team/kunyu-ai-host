"""Actual stage HTML, DataChannel and Show Control handlers, with offline media fixtures."""
import os
from pathlib import Path
import unittest
from urllib.parse import urlsplit

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

WEB = Path(__file__).resolve().parents[1] / "web"

# 2026-12-11：`.bigscreen-exit` 不只是「退出大屏」的类名，#bigscreenAudio /
# #confirmNativeBigscreen（#stageOutputRecovery 的恢复提示）也挂了这个类。
# 真正的退出按钮在 .bigscreen-meta 里，用限定选择器避开 Playwright strict mode。
BIGSCREEN_EXIT = ".bigscreen-meta .bigscreen-exit"


@unittest.skipIf(sync_playwright is None, "Playwright is required")
class StageCaptionPlayout(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        opts = {"executable_path": os.environ["KUNYU_TEST_CHROMIUM"]} if os.getenv("KUNYU_TEST_CHROMIUM") else {}
        cls.browser = pw.chromium.launch(**opts)
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        sizes = {"test_projection_phone_320": (320,720), "test_projection_phone_390": (390,844),
                 "test_projection_hd": (1280,720), "test_projection_full_hd": (1920,1080)}
        width,height = sizes.get(self._testMethodName, (1280,860))
        self.p = self.browser.new_page(viewport={"width":width, "height":height})
        self.addCleanup(self.p.close)
        self.p.set_default_timeout(3500)
        def serve(r):
            u=urlsplit(r.request.url)
            if u.hostname != "stage.test":
                return r.abort()
            path=WEB / u.path.lstrip("/")
            if ".." not in path.parts and path.is_file():
                return r.fulfill(path=str(path))
            if u.path.startswith("/api/"): return r.fulfill(json={"code":0,"data":{}})
            return r.fulfill(status=204)
        self.p.route("**/*", serve)
        self.p.add_init_script("""window.WebSocket=class extends EventTarget {
            static OPEN=1; readyState=1; bufferedAmount=0;
            constructor(){super();window.controlSocket=this;window.sentToDesk=[];}
            close(){} send(msg){window.sentToDesk.push(JSON.parse(msg));} };
            window.RTCPeerConnection=class extends EventTarget {
                constructor(){super();this.connectionState='connected';}
                createDataChannel(){this.ch=new EventTarget();this.ch.close=()=>{};return this.ch;}
                close(){} addTransceiver(){} createOffer(){return new Promise(()=>{});}
            }; window.KUNYU_ICE_SERVERS=[];""")
        self.p.goto("http://stage.test/index.html?show_control=1&program_output=1")
        self.p.wait_for_function("window.controlSocket && typeof controlSocket.onmessage==='function'")
        self.p.evaluate("""() => {
            window.state=(rev,big=true,visible=true,graphic=null,mode='all')=>controlSocket.onmessage({
                data:JSON.stringify({type:'state',data:{revision:rev,program:{scene:'avatar_live'},
                display:{bigscreen:big},captions:{visible,mode},graphic:{program:graphic}}})});
            window.say=(status,text,id,more={})=>displaySubtitle({status,text,_remote_speech_id:id,...more});
        }""")

    def test_xiaotai_aliases_share_one_presenter_without_rewriting_user_words(self):
        p = self.p
        result = p.evaluate("""() => {
            const aliases = ['host', 'assistant', 'tts', '鲲语', '小泰'];
            for (const name of aliases) recordCaption('鲲语是什么？', name);
            recordCaption('小泰和鲲语是什么关系？', '张鲲语');
            return {labels: aliases.map(n => [KunyuCaption.speakerName(n),
                        captionSpeakerInitial(n), captionSpeakerColor(n)]),
                    entries: _capHistory.map(e => [e.speaker, e.text])};
        }""")
        self.assertEqual(result["labels"], [["小泰", "泰", "#E11D2E"]] * 5)
        self.assertEqual(result["entries"], [
            ["小泰", "鲲语是什么？"], ["张鲲语", "小泰和鲲语是什么关系？"]])

    def test_queued_cancel_late_and_project_do_not_commit_unplayed_tail(self):
        p=self.p
        p.evaluate("""() => {openCaptionDrawer();say('queued','尚未开始',3);
            window.initialRows=_capHistory.length; say('start','先看三个试点，第二句不能提前进入记录。',4);
            window.beforeDraft=document.querySelector('#captionDraft');}""")
        self.assertEqual(p.evaluate("initialRows"),0)
        p.evaluate("enterBigScreen()")
        self.assertEqual(p.evaluate("_capHistory.length"),0)
        self.assertNotIn("第二句",p.locator("#bigscreenCaption").inner_text())
        p.evaluate("""() => {say('end','先看三个试点，第二句不能提前进入记录。',4,{cancelled:true});
            say('end','先看三个试点，第二句不能提前进入记录。',4); }""")
        self.assertEqual(p.evaluate("_capHistory.length"),0)
        self.assertFalse(p.locator("#bigscreenCaption").evaluate("e=>e.classList.contains('show')"))
        p.evaluate("""() => {say('start','新播报',5);say('end','迟到事件',4);
                          say('end','新播报',5);say('end','新播报',5);
                          say('start','新播报',6);say('end','新播报',6);}""")
        self.assertEqual(p.evaluate("_capHistory.map(e=>e.text)"),["新播报","新播报"])

    def test_guest_draft_is_local_structured_material_is_not_spoken(self):
        p=self.p
        p.evaluate("openCaptionDrawer(); displaySubtitle({from:'user',status:'partial',text:'P50'})")
        draft=p.locator("#captionDraft")
        self.assertEqual(draft.count(),1)
        p.evaluate("window.draftNode=document.querySelector('#captionDraft');displaySubtitle({from:'user',status:'partial',text:'P95'})")
        p.wait_for_function("document.querySelector('#captionDraft')?.textContent.includes('P95')")
        self.assertTrue(p.evaluate("draftNode===document.querySelector('#captionDraft')"))
        self.assertFalse(p.locator("#bigscreenCaption").evaluate("e=>e.classList.contains('show')"))
        p.evaluate("displaySubtitle({from:'user',status:'final',text:'P95，不是平均值'});")
        self.assertEqual(p.evaluate("_capHistory.map(e=>e.text)"),["P95，不是平均值"])
        self.assertIn("会场发言人",p.locator("#bigscreenCaption").text_content())
        grid="| 方案 | 价格 |\n|---|---|\n| 甲 | 20 |"
        p.evaluate("t=>{say('start',t,7);say('end',t,7);}",grid)
        p.evaluate("say('start','讲口播摘要',8,{_display_text:'原稿不可上字幕',_display_full:true});say('end','讲口播摘要',8)")
        self.assertEqual(p.evaluate("_capHistory.map(e=>e.text)"),["P95，不是平均值","讲口播摘要"])

    def test_old_channel_disconnected_peer_and_late_end(self):
        p=self.p
        p.evaluate("""async () => {await start();window.oldPC=pc;window.oldCH=dc;
            window.emitCue=(ch,status,text,id)=>ch.dispatchEvent(new MessageEvent('message',
                {data:JSON.stringify({status,text,_remote_speech_id:id})}));
            emitCue(oldCH,'start','断线前一段',10); oldPC.connectionState='disconnected';
            oldPC.dispatchEvent(new Event('connectionstatechange'));
            emitCue(oldCH,'end','断线前一段',10);}""")
        self.assertEqual(p.evaluate("_capHistory.length"),0)
        self.assertFalse(p.locator("#bigscreenCaption").evaluate("e=>e.classList.contains('show')"))
        p.evaluate("""async () => {await start();emitCue(oldCH,'start','旧线',12);emitCue(oldCH,'end','旧线',12);
            emitCue(dc,'start','新线',13);emitCue(dc,'end','新线',13);}""")
        self.assertEqual(p.evaluate("_capHistory.map(e=>e.text)"),["新线"])

    def test_cancelled_segment_and_timer_alone_never_finalize(self):
        p=self.p
        p.clock.install()
        p.evaluate("say('start','短句',22)")
        p.clock.fast_forward(3000)
        self.assertEqual(p.evaluate("_capHistory.length"),0)
        p.evaluate("say('end','短句',22,{cancelled:true}); say('end','短句',22)")
        self.assertEqual(p.evaluate("_capHistory.length"),0)
        self.assertFalse(p.locator("#bigscreenCaption").evaluate("e=>e.classList.contains('show')"))

    def test_opening_projection_is_not_a_completion_event(self):
        self.p.evaluate("say('start','开始部分，未抵达的尾句',23);enterBigScreen()")
        self.assertEqual(self.p.evaluate("_capHistory.length"),0)
        self.assertNotIn("未抵达",self.p.locator('#bigscreenCaption').text_content())

    def test_long_without_punctuation_starts_small_without_inventing_progress(self):
        p=self.p
        line="先看同一台设备的指标随后才介绍缓存和实时播放两种方式"*5
        p.clock.install()
        p.evaluate("s=>say('start',s,24)",line)
        first=p.locator('#bigscreenCaption .bc-text').text_content()
        self.assertTrue(first and line.startswith(first))
        self.assertLessEqual(len(first),24)
        p.clock.fast_forward(3000)
        self.assertEqual(p.locator('#bigscreenCaption .bc-text').text_content(),first)
        self.assertEqual(p.evaluate("_capHistory.length"),0)
        p.evaluate("s=>say('end',s,24)",line)
        self.assertEqual(p.evaluate("_capHistory[0].text"),line)

    def test_punctuated_line_advances_with_playout_before_end(self):
        p=self.p
        line="同时在多个城市布局了区域生产基地；应用场景；主要服务于关键行业的国产化替代需求，包括：；政府电子政务"
        p.clock.install()
        p.evaluate("""() => {
            const audio = document.getElementById('audio');
            audio.srcObject = new MediaStream();
            window.playedTo = 10;
            Object.defineProperties(audio, {
                currentTime: {get: () => window.playedTo}, paused: {get: () => false},
                readyState: {get: () => HTMLMediaElement.HAVE_FUTURE_DATA}
            });
        }""")
        p.evaluate("s=>say('start',s,25)",line)
        first=p.evaluate("_subVisible")
        self.assertGreater(first,0)
        p.clock.fast_forward(3000)
        self.assertEqual(p.evaluate("_subVisible"), first, "stalled audio must not reveal the next phrase")
        # The opener is now brief; advance enough audio to reach the second clause.
        p.evaluate("window.playedTo += 5")
        p.clock.fast_forward(5000)
        shown=p.locator('#bigscreenCaption').text_content()
        self.assertIn("应用场景",shown)
        self.assertGreater(p.evaluate("_subVisible"),first)
        self.assertEqual(p.evaluate("_capHistory.length"),0)
        p.evaluate("s=>say('end',s,25)",line)
        self.assertEqual(p.evaluate("_capHistory[0].text"),line)

    def test_real_media_pause_and_resume_gates_phrase_reveal(self):
        p = self.p
        p.evaluate("""async () => {
            const audio = document.getElementById('audio');
            const ctx = new AudioContext(), out = ctx.createMediaStreamDestination();
            const source = ctx.createOscillator();
            source.connect(out); source.start();
            audio.srcObject = out.stream; audio.muted = true;
            window.closeCaptionFixture = async () => { source.stop(); await ctx.close(); };
            await ctx.resume(); await audio.play();
        }""")
        try:
            p.wait_for_function("document.getElementById('audio').currentTime > 0")
            p.evaluate("""() => {
                document.getElementById('audio').pause();
                say('start', '开场，预算另议，下午确认。', 26);
            }""")
            p.wait_for_timeout(1600)  # long enough for the former wall clock to reveal the next phrase
            words = p.locator("#vcLine .vc-text")
            self.assertEqual(words.text_content(), "开场，")
            p.evaluate("document.getElementById('audio').play()")
            p.wait_for_function("document.querySelector('#vcLine .vc-text').textContent.includes('预算另议')", timeout=6000)
            self.assertEqual(p.evaluate("_capHistory.length"), 0)
            p.evaluate("say('end', '开场，预算另议，下午确认。', 26, {cancelled:true})")
            self.assertEqual(p.locator("#vcLine").text_content(), "")
            self.assertEqual(p.evaluate("_capHistory.length"), 0)
        finally:
            p.evaluate("closeCaptionFixture()")

    def test_local_switch_hides_picture_not_history_and_never_controls_program(self):
        p = self.p
        p.goto("http://stage.test/index.html?show_control=0")
        # 待机只显示「开始连接」，字幕开关属于连接后的播放控制条
        p.evaluate("updateStatus(true); setVideoEmpty('')")
        switch = p.get_by_role("switch", name="字幕", exact=True)
        switch.press("Space")
        self.assertEqual(switch.get_attribute("aria-checked"), "false")
        p.evaluate("""displaySubtitle({status:'start',text:'供回看',_remote_speech_id:8});
                      displaySubtitle({status:'end',text:'供回看',_remote_speech_id:8});""")
        self.assertFalse(p.locator("#videoCaption").is_visible())
        p.get_by_role("button", name="发言记录", exact=True).click()
        self.assertIn("供回看", p.locator("#captionList").inner_text())
        p.keyboard.press("Escape")
        switch.press("Space")
        self.assertFalse(p.locator("#videoCaption").evaluate("e=>e.classList.contains('show')"))
        p.goto("http://stage.test/index.html?show_control=1")
        p.wait_for_function("window.controlSocket && typeof controlSocket.onmessage === 'function'")
        self.assertEqual(switch.count(), 0)
        p.evaluate("""controlSocket.onmessage({data:JSON.stringify({type:'state',data:{
            revision:90,program:{scene:'avatar_live'},captions:{visible:true,mode:'host_only'}}})})""")
        self.assertIn("仅主持人", p.locator("#stageCaptionStatus").inner_text())
        self.assertEqual(switch.count(), 0)

    def test_projection_closes_private_panels_and_preserves_current_phrase(self):
        p = self.p
        p.set_viewport_size({"width": 320, "height": 720})
        p.evaluate("updateStatus(true); setVideoEmpty('')")
        p.evaluate("state(12,false,true);say('start','先核对本次验收的范围，后面的决定不能抢先出现。',51)")
        p.get_by_role("button", name="发言记录", exact=True).click()
        p.wait_for_function("document.activeElement.id === 'captionSearch'")
        p.evaluate("enterBigScreen()")
        self.assertEqual(p.locator("#captionDrawer").get_attribute("aria-hidden"), "true")
        self.assertTrue(p.locator("#captionSettings").is_hidden())
        # .bc-text 现在同时出现在 #bigscreenCaption 和 #programOverlayCaption
        # （节目叠字幕层），这里只比大屏那一份。
        self.assertEqual(p.locator(".vc-text").text_content(),
                         p.locator("#bigscreenCaption .bc-text").text_content())
        self.assertNotIn("后面的", p.locator("#bigscreenCaption .bc-text").text_content())
        self.assertEqual(p.evaluate("_capHistory.length"), 0)
        p.evaluate("exitBigScreen()")
        lines = p.locator(".vc-text").evaluate("e=>e.clientHeight / parseFloat(getComputedStyle(e).lineHeight)")
        self.assertLessEqual(lines, 2.1)

    def test_remote_hide_resume_recovers_only_an_active_segment(self):
        p=self.p
        p.evaluate("state(40,false,true);say('start','仍在说',30)")
        p.evaluate("state(41,false,false)")
        p.evaluate("state(42,false,true)")
        self.assertIn("仍在说",p.locator("#bigscreenCaption").text_content())
        p.evaluate("state(43,false,false);say('end','仍在说',30)")
        p.evaluate("state(44,false,true)")
        p.wait_for_function("!document.querySelector('#bigscreenCaption').classList.contains('show')")
        self.assertEqual(p.evaluate("_capHistory.map(e=>e.text)"),["仍在说"])
        self.assertFalse(p.evaluate("pageAudioMuted"))

    def test_director_tally_stops_without_publishing_interrupted_or_unheard_text(self):
        p=self.p
        p.clock.install()
        p.clock.fast_forward(6000)  # would install the legacy DOM observer on older pages
        p.evaluate("say('start','被打断的半句话',40)")
        self.assertTrue(p.evaluate("ShowAgent.status().speaking"))
        p.clock.fast_forward(2000)
        self.assertEqual(p.evaluate("sentToDesk.filter(m=>m.type==='caption').length"),0)
        p.evaluate("say('end','被打断的半句话',40,{cancelled:true})")
        self.assertFalse(p.evaluate("ShowAgent.status().speaking"))
        self.assertFalse(p.evaluate("sentToDesk.filter(m=>m.type==='status').at(-1).data.speaking"))
        p.evaluate("say('start','新确认内容',41);say('end','新确认内容',41);say('end','新确认内容',41)")
        p.evaluate("say('start','新确认内容',42);say('end','新确认内容',42)")
        self.assertEqual(p.evaluate("sentToDesk.filter(m=>m.type==='caption').map(m=>m.data.text)"),
                         ["新确认内容","新确认内容"])
        p.evaluate("""async () => {await start();
            dc.dispatchEvent(new MessageEvent('message',{data:JSON.stringify({status:'start',text:'断线',_remote_speech_id:43})}));
            pc.connectionState='disconnected';pc.dispatchEvent(new Event('connectionstatechange'));}""")
        self.assertFalse(p.evaluate("ShowAgent.status().speaking"))
        self.assertFalse(p.evaluate("sentToDesk.some(m=>m.type==='caption'&&m.data.text==='断线')"))

    def test_speaking_status_edges_are_reported_without_waiting_for_tick(self):
        p = self.p
        p.clock.install()
        p.evaluate("window.sentToDesk.length=0")
        p.evaluate("say('start','即时播报',60)")
        self.assertTrue(p.evaluate("ShowAgent.status().speaking"))
        self.assertTrue(p.evaluate(
            "sentToDesk.filter(m=>m.type==='status').at(-1)?.data.speaking"))
        p.evaluate("say('end','即时播报',60)")
        self.assertFalse(p.evaluate("ShowAgent.status().speaking"))
        p.clock.fast_forward(150)  # #872 合并窗口 100ms，仍远小于 2s 心跳
        self.assertFalse(p.evaluate(
            "sentToDesk.filter(m=>m.type==='status').at(-1)?.data.speaking"))

    def test_projection_phone_320(self): self.check_projection(320)
    def test_projection_phone_390(self): self.check_projection(390)
    def test_projection_hd(self): self.check_projection(1280)
    def test_projection_full_hd(self): self.check_projection(1920)

    def check_projection(self, w):
        p=self.p
        p.evaluate("start()")  # remote projection requires an actual local media connection attempt
        rev=100
        p.evaluate("r=>state(r,true,true)",rev)
        p.evaluate("r=>{say('start','第一组指标 P95 是 99.9%，第二组在侧栏。',r);}",rev)
        p.wait_for_function("!!document.fullscreenElement && document.body.classList.contains('directed-projection')")
        report=p.locator("#bigscreenCaption").evaluate("""el=>{const text=el.querySelector('.bc-text');
            return {speaker:el.querySelector('.bc-speaker')?.textContent,visible:getComputedStyle(el).display!=='none',
            lines:text?Math.round(text.getBoundingClientRect().height/parseFloat(getComputedStyle(text).lineHeight)):0,
            width:document.documentElement.scrollWidth};}""")
        self.assertEqual(report["speaker"],"小泰")
        self.assertTrue(report["visible"])
        self.assertIn(report["lines"],(1,2))
        self.assertLessEqual(report["width"],w)
        self.assertFalse(p.locator(BIGSCREEN_EXIT).is_visible())
        p.evaluate("r=>state(r+1,true,true,{id:'g',text:'原文资料',layout:'side',page:1,pages:1})",rev)
        self.assertTrue(p.locator("#bigscreenSidebar").is_visible())
        self.assertFalse(p.locator("#bigscreenSidebar .ss-close").is_visible())
        if w > 900:
            p.wait_for_function("""() => {
                const c=document.querySelector('#bigscreenCaption').getBoundingClientRect();
                const g=document.querySelector('#bigscreenSidebar').getBoundingClientRect();
                const f=document.querySelector('.bigscreen-video-wrap').getBoundingClientRect();
                return c.width>0 && g.width>0 && c.right<=g.left && c.top>f.top+f.height/2;
            }""")
        else:
            self.assertFalse(p.locator("#bigscreenCaption").is_visible()) # full-screen material sheet
        p.evaluate("r=>state(r+2,true,false,{id:'g',text:'原文资料',layout:'side',page:1,pages:1})",rev)
        self.assertFalse(p.locator("#bigscreenCaption").is_visible())
        self.assertFalse(p.evaluate("pageAudioMuted"))
        p.keyboard.press("Tab")
        self.assertFalse(p.evaluate("!!document.activeElement.closest('button,a,[data-ss-body]')"))
        p.keyboard.press("Escape")
        self.assertTrue(p.locator("#bigscreen").is_hidden())
        self.assertTrue(p.evaluate("_sidebarSource==='show'"))
        p.evaluate("r=>state(r+3,false,true,null,'host_only')",rev)
        p.evaluate("displaySubtitle({from:'user',status:'final',text:'仅会场历史可见'})")
        self.assertFalse(p.locator('#videoCaption').is_visible())
        self.assertEqual(p.evaluate("_capHistory.at(-1).text"), "仅会场历史可见")
        p.locator("#stageSidebar").wait_for(state="hidden")  # allow its existing exit transition
        p.evaluate("r=>say('end','第一组指标 P95 是 99.9%，第二组在侧栏。',r)",rev)

    def test_normal_remote_preview_keeps_clickable_exit(self):
        p=self.p
        p.goto("http://stage.test/index.html?show_control=1")
        p.wait_for_function("window.controlSocket && typeof controlSocket.onmessage==='function'")
        p.evaluate("""async () => {await start();controlSocket.onmessage({data:JSON.stringify({type:'state',
            data:{revision:1,program:{scene:'avatar_live'},display:{bigscreen:true},captions:{visible:true}}})});}""")
        p.wait_for_function("!!document.fullscreenElement && !document.getElementById('bigscreen').hidden")
        p.locator(BIGSCREEN_EXIT).click()
        p.wait_for_function("!document.fullscreenElement && document.getElementById('bigscreen').hidden")

    def test_legacy_named_finals_enter_program_history_but_never_replace_real_cue(self):
        p=self.p
        p.evaluate("""() => {say('start','仍在说',40);
            displaySubtitle({speaker:'说话人 2',text:'老协议的定稿'});
            displaySubtitle({speaker:'host',text:'同样应该进历史'});
            displaySubtitle({speaker:'host',text:'还没播放',queued:true});
            displaySubtitle({speaker:'host',text:'刚生成',generated:true});
            displaySubtitle({speaker:'host',text:'取消',cancelled:true});
            displaySubtitle({speaker:'host',text:'仅供资料',_display_full:true});
            displaySubtitle({speaker:'host',text:'无起点的新版稿',_remote_speech_id:41});}""")
        self.assertEqual(p.evaluate("_capHistory.map(e=>[e.speaker,e.text])"),
                         [["说话人 2","老协议的定稿"],["小泰","同样应该进历史"]])
        self.assertEqual(p.locator("#bigscreenCaption .bc-text").text_content(),"仍在说")
        self.assertTrue(p.evaluate("ShowAgent.status().speaking"))

    def test_legacy_keeps_local_projection_exit(self):
        p=self.p
        p.goto("http://stage.test/index.html?show_control=0")
        p.evaluate("enterBigScreen()")
        self.assertTrue(p.locator(BIGSCREEN_EXIT).is_visible())

