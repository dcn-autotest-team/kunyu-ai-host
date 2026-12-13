"""Exercise the actual stage page in Chromium; all routes are local fixtures."""
import os
import unittest
from pathlib import Path
from urllib.parse import urlsplit

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

WEB = Path(__file__).resolve().parents[1] / "web"


@unittest.skipIf(sync_playwright is None, "Playwright is required")
class StageCaptionIncrementalTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        opts = {}
        if os.getenv("KUNYU_TEST_CHROMIUM"):
            opts["executable_path"] = os.environ["KUNYU_TEST_CHROMIUM"]
        cls.browser = pw.chromium.launch(**opts)
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.page = self.browser.new_page(viewport={"width": 1280, "height": 860})
        self.addCleanup(self.page.close)

        def route(request):
            u = urlsplit(request.request.url)
            if u.hostname != "captions.test":
                return request.abort()
            if u.path.startswith("/api/"):
                return request.fulfill(json={"code": 0, "data": {}})
            path = WEB / u.path.lstrip("/")
            if ".." not in path.parts and path.is_file():
                return request.fulfill(path=str(path))
            return request.fulfill(status=204)

        self.page.route("**/*", route)
        self.page.add_init_script("window.WebSocket=class extends EventTarget {close(){} send(){}}")
        self.page.goto("http://captions.test/index.html")
        self.page.evaluate("clearInterval(_sidebarPollTimer); openCaptionDrawer()")
        self.page.wait_for_function("document.activeElement.id === 'captionSearch'")

    def test_retained_rows_and_focused_copy_survive_tail_updates_and_eviction(self):
        result = self.page.evaluate("""() => {
            const list = document.querySelector('#captionList');
            let clock = 1700000000000; Date.now = () => clock;
            _capHistory = Array.from({length:500}, (_,i) => ({
                speaker:i % 2 ? '乙' : '甲', text:'第' + i + '条', t: clock-500000+i*1000
            }));
            renderCaptionHistory(true);
            const removed = list.firstElementChild, retained = list.children[10];
            const copy = retained.querySelector('button');
            list.scrollTop = 200; _capStickBottom = false;
            const top = list.scrollTop;
            copy.focus({preventScroll:true});
            _subChunkRaw = '草稿中'; _subVisible = 2; updateCaptionDraft();
            const draft = document.getElementById('captionDraft');
            recordCaption('新句', '甲');
            return {
                history:_capHistory.length, first:_capHistory[0].text,
                removed:!removed.isConnected, retained:list.children[9] === retained,
                focused:document.activeElement === copy, scroll:list.scrollTop === top,
                unread:_capUnread, draft:list.lastElementChild === draft,
                draftText:list.lastElementChild.querySelector('.cd-draft-text').textContent,
                live:list.querySelectorAll('.is-live').length
            };
        }""")
        self.assertEqual(result, dict(history=500, first="第1条", removed=True, retained=True,
                                      focused=True, scroll=True, unread=1, draft=True,
                                      draftText="草稿", live=1))

    def test_group_boundaries_duplicate_timestamp_highlight_copy_and_clear(self):
        result = self.page.evaluate("""() => {
            const l = document.querySelector('#captionList');
            let clock=1700000000000; Date.now=()=>clock;
            let copied; copyCaptionText=text=>{copied=text;};
            const input=document.querySelector('#captionSearch');
            recordCaption('First', '甲');
            const row=l.firstElementChild, btn=row.querySelector('button');
            btn.focus({preventScroll:true});
            clock+=90000; recordCaption('NEXT', '甲');
            const joined=l.children.length===1 && document.activeElement===btn;
            btn.click(); const copy=copied;
            clock+=1000; recordCaption('NEXT', '甲');
            const dedup=_capHistory.length===2 && _capHistory[1].t===clock;
            clock+=90001; recordCaption('超时', '甲');
            clock+=500; recordCaption('NEXT & <ok>', '乙');
            const rows=l.children.length, firstText=l.firstElementChild.querySelector('.cd-text').textContent;
            input.value='NeXt'; renderCaptionHistory();
            const marks=[...l.querySelectorAll('mark')].map(x=>x.textContent);
            const noTag=l.querySelector('ok')===null;
            copyAllCaptions(); const filteredCopy=copied;
            input.value='找不到'; renderCaptionHistory();
            const noMatch=!document.querySelector('#captionEmpty').hidden && l.children.length===0;
            input.value=''; _capSpeakerFilter='甲'; renderCaptionHistory();
            const filtered=[...l.children].every(x=>x.dataset.speaker==='甲');
            _capSpeakerFilter=''; renderCaptionHistory(); clock+=12000; renderCaptionHistory();
            const staleLive=l.querySelector('.is-live')!==null;
            return {joined,copy,dedup,rows,firstText,marks,noTag,filteredCopy,noMatch,filtered,staleLive};
        }""")
        self.assertEqual((result["joined"], result["copy"], result["dedup"], result["rows"]),
                         (True, "First NEXT", True, 4))
        # Refreshing the duplicate timestamp moves the second entry past the 90s boundary.
        self.assertEqual(result["firstText"], "First")
        self.assertEqual(result["marks"], ["NEXT", "NEXT"])
        self.assertIn("乙：NEXT & <ok>", result["filteredCopy"])
        self.assertTrue(all(result[k] for k in ("noTag", "noMatch", "filtered")))
        self.assertFalse(result["staleLive"])

        # The shared asynchronous confirmation is not window.confirm().
        clear = self.page.get_by_role("button", name="清空本页记录")
        dialog = self.page.get_by_role("dialog", name="清空本页的发言记录？")
        clear.click()
        dialog.get_by_role("button", name="取消").click()
        self.assertEqual(self.page.locator("#captionList .cd-item").count(), 4)
        clear.click()
        dialog.get_by_role("button", name="清空记录").click()
        self.assertTrue(self.page.locator("#captionEmpty").is_visible())
        self.assertEqual(self.page.locator("#captionList > *").count(), 0)
        self.assertEqual(self.page.evaluate("loadCaptionHistory()"), [])

    def test_clear_does_not_delete_a_caption_received_while_confirming(self):
        self.page.evaluate("recordCaption('已读', '甲')")
        self.page.get_by_role("button", name="清空本页记录").click()
        self.page.evaluate("recordCaption('刚收到', '乙')")
        self.page.get_by_role("button", name="清空记录").click()
        self.assertEqual(self.page.locator("#captionList .cd-text").all_text_contents(), ["刚收到"])
        self.assertEqual(self.page.evaluate("loadCaptionHistory().map(e => e.text)"), ["刚收到"])

    def test_speaker_filter_keeps_keyboard_focus_through_a_new_caption(self):
        result = self.page.evaluate("""() => {
            recordCaption('第一条','甲'); recordCaption('第二条','乙');
            const box=document.querySelector('#captionChips');
            const selected=box.querySelector('[data-speaker="甲"]');
            selected.focus(); selected.click();
            recordCaption('第三条','甲');
            return {focused:document.activeElement===selected, same:box.children[1]===selected,
                    pressed:selected.getAttribute('aria-pressed'),
                    total:box.firstElementChild.textContent, count:selected.textContent,
                    shown:document.querySelectorAll('#captionList .cd-item').length};
        }""")
        self.assertEqual(result, dict(focused=True, same=True, pressed="true",
                                      total="全部3", count="甲2", shown=1))

    def test_connected_show_control_skips_poll_but_fallbacks_still_work(self):
        actual = self.page.evaluate("""async () => {
            let calls=0, starts=0, picks=0;
            const original=window.fetch;
            window.fetch=(url,...args)=>{
                if(url!=='/api/host/status') return original(url,...args);
                calls++;
                return Promise.resolve({ok:true,json:async()=>({data:{brain:{
                    state:'discussing',meeting_id:'fixture',host_log:[]}}})});
            };
            start=()=>{starts++;};
            window.KunyuStageSidebar={pickLatestAnswer:()=>{picks++;return null}};
            const step=async(connection, authority, manual=false)=>{
                pc=connection ? {connectionState:connection} : null;
                window.__kunyuShowControl=authority;
                window.__kunyuStandalone=!authority;
                manualDisconnect=manual;
                let c=calls, s=starts;
                await pollStageSidebar(); return [calls-c, starts-s];
            };
            _autoAttachTried=false; connectAbort=null;
            const connected=await step('connected',true), legacy=await step('connected',false);
            const connecting=await step('connecting',true), dropped=await step('disconnected',true);
            // A controlled display polls for status, but never infers a
            // connection command from host activity. Only standalone may.
            const controlled=await step(null,true);
            const manual=await step(null,false,true), reconnect=await step(null,false);
            const repeat=await step(null,false);
            Object.defineProperty(document,'hidden',{configurable:true,value:true});
            const hidden=await step(null,true);
            return {connected,legacy,connecting,dropped,controlled,manual,reconnect,repeat,hidden,picks};
        }""")
        self.assertEqual(actual, dict(connected=[0,0], legacy=[1,0], connecting=[1,0],
                                      dropped=[1,0], controlled=[1,0], manual=[1,0],
                                      reconnect=[1,1], repeat=[1,0], hidden=[0,0], picks=4))
