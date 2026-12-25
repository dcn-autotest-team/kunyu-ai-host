"""Local-only: production director + /kunyu/ audience markup. Synthetic lease, stage
transport and media source; this does not exercise a real projector, RTC or TTS."""
import asyncio, os, re, tempfile, unittest
from pathlib import Path
from playwright.async_api import async_playwright, expect
from tests.test_director_guide import Show, WEB, START, DEFAULT_ENTRY

STAGE = """<script>
const a=document.querySelector('#audio'),v=document.querySelector('#video');
const sheet=document.createElement('canvas');sheet.width=48;sheet.height=32;
const g=sheet.getContext('2d');let frame=0;setInterval(()=>{g.fillStyle='rgb('+((frame++*7)%255)+',0,0)';g.fillRect(0,0,48,32)},50);
v.muted=true;v.srcObject=sheet.captureStream(20);v.play().catch(()=>{});
const ctx=new AudioContext(),osc=ctx.createOscillator(),volume=ctx.createGain(),out=ctx.createMediaStreamDestination();
volume.gain.value=.025;osc.connect(volume).connect(out);osc.start();a.srcObject=out.stream;
const block=localStorage.getItem('qa-pause')==='1';
if(!block){ctx.resume();a.play().catch(()=>{});}
const btn=document.querySelector('#btnAudio');btn.style.display='block';btn.hidden=false;
btn.onclick=async()=>{await ctx.resume();await a.play();};
window.name='kunyu-flow-stage';
window.ShowAgent={status:()=>({page:'index.html',role:'stage',viewer:false,accepted:true,transport:'ws',
 viewport:{visible:!document.hidden,width:innerWidth,height:innerHeight},applied_revision:17,conn:'connected',sessionid:'qa-stage',
 video:{presented:!v.paused&&v.videoWidth>2,width:v.videoWidth,height:v.videoHeight,last_frame_age_ms:100},
 server_muted:false,output_local_muted:false,muted:a.muted})};
</script>"""

STALE_SESSION = STAGE.replace(
 "window.ShowAgent={status:()=>({page:'index.html'",
 "const stale=localStorage.getItem('qa-stale-reloaded')!=='1';if(stale)localStorage.setItem('qa-stale-reloaded','1');\n"
 "window.ShowAgent={status:()=>({page:'index.html'"
).replace("sessionid:'qa-stage',", "sessionid:stale?'qa-old':'qa-stage',")

BACKGROUND = """<script>
window.name='kunyu-flow-stage';
const mode=localStorage.getItem('qa-background')||'fresh';
let hidden=true;
Object.defineProperty(document,'hidden',{configurable:true,get:()=>hidden});
Object.defineProperty(document,'visibilityState',{configurable:true,get:()=>hidden?'hidden':'visible'});
const a=document.querySelector('#audio'),v=document.querySelector('#video');
const sheet=document.createElement('canvas');sheet.width=48;sheet.height=32;
const g=sheet.getContext('2d');let frame=0;setInterval(()=>{g.fillStyle='rgb('+((frame++*7)%255)+',0,0)';g.fillRect(0,0,48,32)},50);
v.muted=true;v.srcObject=sheet.captureStream(20);v.play().catch(()=>{});
const ctx=new AudioContext(),osc=ctx.createOscillator(),volume=ctx.createGain(),out=ctx.createMediaStreamDestination();
volume.gain.value=.025;osc.connect(volume).connect(out);osc.start();a.srcObject=out.stream;
const block=localStorage.getItem('qa-pause')==='1';
if(!block){ctx.resume();a.play().catch(()=>{});}
if(localStorage.getItem('qa-freeze')==='1')
  Object.defineProperty(a,'currentTime',{configurable:true,get:()=>0});
window.__focusCalls=0;
window.focus=()=>{
  window.__focusCalls++;
  if(mode==='focus'){hidden=false;document.dispatchEvent(new Event('visibilitychange'));}
};
window.ShowAgent={status:()=>({
 page:'index.html',role:'stage',viewer:false,accepted:true,transport:'ws',
 viewport:{visible:!hidden,width:innerWidth,height:innerHeight},
 applied_revision:17,conn:'connected',sessionid:'qa-stage',
 video:{presented:!hidden&&!v.paused&&v.videoWidth>2,width:v.videoWidth,height:v.videoHeight,
        frames:hidden?0:12,last_frame_age_ms:100},
 opening_background:hidden&&mode==='fresh'?{receiver:'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa',
        width:v.videoWidth,height:v.videoHeight,frames:10,frame_age_ms:50,audio_age_ms:50}:null,
 server_muted:false,output_local_muted:false,muted:a.muted})};
</script>"""

STALE_OVERLAY = """<script>
window.name='kunyu-flow-stage';
let hidden=true;
Object.defineProperty(document,'hidden',{configurable:true,get:()=>hidden});
Object.defineProperty(document,'visibilityState',{configurable:true,get:()=>hidden?'hidden':'visible'});
const a=document.querySelector('#audio'),v=document.querySelector('#video');
const sheet=document.createElement('canvas');sheet.width=48;sheet.height=32;
const g=sheet.getContext('2d');let frame=0;setInterval(()=>{g.fillStyle='rgb('+((frame++*7)%255)+',0,0)';g.fillRect(0,0,48,32)},50);
v.muted=true;v.srcObject=sheet.captureStream(20);v.play().catch(()=>{});
const ctx=new AudioContext(),osc=ctx.createOscillator(),volume=ctx.createGain(),out=ctx.createMediaStreamDestination();
volume.gain.value=.025;osc.connect(volume).connect(out);osc.start();a.srcObject=out.stream;
const block=localStorage.getItem('qa-pause')==='1';
if(!block){ctx.resume();a.play().catch(()=>{});}
if(localStorage.getItem('qa-freeze')==='1')
  Object.defineProperty(a,'currentTime',{configurable:true,get:()=>0});
const card=document.getElementById('showLowerThird');
if(card){card.hidden=false;card.classList.add('is-title-card');}
const stalled=localStorage.getItem('qa-frames')==='stalled';
let liveFrames=0;setInterval(()=>{liveFrames+=3;},50);
window.__focusCalls=0;window.focus=()=>{window.__focusCalls++;};
window.ShowAgent={status:()=>({
 page:'index.html',role:'stage',viewer:false,accepted:true,transport:'ws',
 viewport:{visible:!hidden,width:innerWidth,height:innerHeight},
 applied_revision:17,conn:'connected',sessionid:'qa-stage',
 video:{presented:false,width:v.videoWidth,height:v.videoHeight,
        frames:stalled?10:10+liveFrames,last_frame_age_ms:50},
 opening_background:null,program_scene:'lower_third',
 server_muted:false,output_local_muted:false,muted:a.muted})};
</script>"""

LOWBAND = """<script>
window.name='kunyu-flow-stage';
const test=JSON.parse(localStorage.getItem('qa-lowband'));
// Headless Chromium may report both tabs visible. Model the visibility signal
// separately from the real AudioContext and injected relay timestamps.
Object.defineProperty(document,'hidden',{value:test.background});
const ctx=new AudioContext();
(test.paused?ctx.suspend():ctx.resume()).then(()=>{
window.ShowAgent={status:()=>({
 page:'index.html',role:'stage',viewer:false,accepted:true,transport:'ws',
 viewport:{visible:!document.hidden,width:innerWidth,height:innerHeight},
 applied_revision:17,conn:'connected',sessionid:'qa-stage',
 server_muted:false,output_local_muted:false,muted:false,
 lowband:{active:true,frame_at:Date.now()-test.frameAge,frame_source:'render',
          audio_at:Date.now()-test.audioAge,audio_packets:10,audio_connected:true,
          audio_running:ctx.state==='running'}
})};
});
</script>"""

VIEWER = """<script>
window.ShowAgent={status:()=>({page:'index.html',role:'viewer',viewer:true,accepted:true,transport:'ws',
 viewport:{visible:true,width:innerWidth,height:innerHeight},applied_revision:17,conn:'connected',sessionid:'qa-stage',
 video:{presented:true,width:1280,height:720,last_frame_age_ms:100},
 server_muted:false,output_local_muted:false,muted:false})};
</script>"""

FALLBACK = """<title>旧版回退页</title><script>
window.name='kunyu-flow-stage';window.StageControl={};
window.__kunyuShowAgentLoad={state:'legacy',src:'/assets/js/show-agent.js',at:Date.now(),attempt:1,reason:'show_agent_load_failed'};
</script>"""

REJECTED = """<title>播控被拒页</title><script>
window.name='kunyu-flow-stage';
window.__kunyuShowAgentLoad={state:'loaded',src:'/assets/js/show-agent.js',at:Date.now(),attempt:0,reason:''};
window.ShowAgent={status:()=>({page:'index.html',role:'stage',viewer:false,accepted:false,transport:'poll',
 control_error:'stage role requires a same-origin Origin or X-Kunyu-Stage: 1',control_error_code:0,
 viewport:{visible:true,width:innerWidth,height:innerHeight},applied_revision:17})};
</script>"""

DELAYED = """<script>
const a=document.querySelector('#audio'),v=document.querySelector('#video');
const sheet=document.createElement('canvas');sheet.width=48;sheet.height=32;
const g=sheet.getContext('2d');let frame=0;setInterval(()=>{g.fillStyle='rgb('+((frame++*7)%255)+',0,0)';g.fillRect(0,0,48,32)},50);
v.muted=true;v.srcObject=sheet.captureStream(20);v.play().catch(()=>{});
const ctx=new AudioContext(),osc=ctx.createOscillator(),volume=ctx.createGain(),out=ctx.createMediaStreamDestination();
volume.gain.value=.025;osc.connect(volume).connect(out);osc.start();a.srcObject=out.stream;
ctx.resume();a.play().catch(()=>{});
window.name='kunyu-flow-stage';
window.__kunyuShowAgentLoad={state:'loading',src:'/assets/js/show-agent.js',at:Date.now(),attempt:0,reason:''};
setTimeout(()=>{
 window.__kunyuShowAgentLoad={state:'loaded',src:'/assets/js/show-agent.js',at:Date.now(),attempt:0,reason:''};
 window.ShowAgent={status:()=>({page:'index.html',role:'stage',viewer:false,accepted:true,transport:'ws',
  viewport:{visible:!document.hidden,width:innerWidth,height:innerHeight},applied_revision:17,conn:'connected',sessionid:'qa-stage',
  video:{presented:!v.paused&&v.videoWidth>2,width:v.videoWidth,height:v.videoHeight,last_frame_age_ms:100},
  server_muted:false,output_local_muted:false,muted:a.muted})};
},2500);
</script>"""

class TwoTab(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        p=await async_playwright().start();self.addAsyncCleanup(p.stop)
        self.browser=await p.chromium.launch(executable_path=os.getenv('KUNYU_TEST_CHROMIUM') or None,
            args=['--no-sandbox','--disable-dev-shm-usage','--autoplay-policy=no-user-gesture-required'])
        self.addAsyncCleanup(self.browser.close)
        self.show=Show(owner='me',saved=True,fault='start');self.addAsyncCleanup(self.cleanup)
        self.page=await self.show.open(self.browser,(1366,768),entry=DEFAULT_ENTRY)
        await expect(self.page.locator('#guideNext')).to_have_text('开始会议')
        async def stage(route):
            # Keep actual audience media elements; replace its remote sources, not
            # the director code. No socket, audio hardware or outside URL is used.
            source=(WEB/'index.html').read_text()
            source=re.sub(r'<script\b[^>]*>[\s\S]*?</script>', '', source,flags=re.I)
            source=re.sub(r'<link\b[^>]*>','',source,flags=re.I)
            source=source.rsplit('</body>',1)[0]+getattr(self,'stage_script',STAGE)+'</body></html>'
            await route.fulfill(content_type='text/html',body=source)
        self.stage_route=stage
        await self.show.context.route('**/kunyu/index.html*',stage)
    async def cleanup(self):
        self.show.release.set();self.show.allow_opening.set()
        if hasattr(self.show,'context'): await self.show.context.close()
    async def open(self):
        async with self.show.context.expect_page() as new:
            await self.show.click('#guideNext','开始会议')
        p=await new.value;await p.bring_to_front();await p.wait_for_load_state('domcontentloaded');return p
    async def test_independent_connected_stage_starts_without_opening_window(self):
        # #968: an already-online big screen (server reports connected=true)
        # starts through server verification with no popup / focus steal.
        original=self.show.state
        def state():
            s=original()
            s['stage']['connected']=True
            return s
        self.show.state=state
        await self.page.evaluate('KunyuRehearsal.freshState()')
        before=len(self.show.context.pages)
        await self.show.click('#guideNext','开始会议')
        await asyncio.wait_for(self.show.opening.wait(),10)
        self.assertEqual(self.show.writes,[('POST',START,'')])
        self.assertEqual(len(self.show.context.pages),before)
        self.show.allow_opening.set()
        await expect(self.page.locator('#guideMode')).to_have_text('会议进行中',timeout=10000)

    async def test_independent_background_lowband_stage_starts_without_opening_window(self):
        # Independent stage tab in background: WS connected, mode=lowband,
        # viewport.visible=False, avatar.video.presented=False (frames arrive
        # but Chrome drops presentation). Clicking start must still probe
        # GET /api/show/rundown/start and proceed instead of failing silently
        # in proof() with an empty availabilityReason.
        original=self.show.state
        def state():
            s=original()
            s['stage']['connected']=True
            s['stage']['mode']='lowband'
            s['stage']['viewport']['visible']=False
            s['avatar']['video']['presented']=False
            s['avatar']['video']['last_frame_age_ms']=41
            return s
        self.show.state=state
        await self.page.evaluate('KunyuRehearsal.freshState()')
        before=len(self.show.context.pages)
        await self.show.click('#guideNext','开始会议')
        await asyncio.wait_for(self.show.opening.wait(),10)
        self.assertEqual(self.show.writes,[('POST',START,'')])
        self.assertEqual(len(self.show.context.pages),before)
        self.show.allow_opening.set()
        await expect(self.page.locator('#guideMode')).to_have_text('会议进行中',timeout=10000)

    async def test_start_when_stage_not_ready_opens_modal_and_does_not_auto_start(self):
        original = self.show.state
        ready = {'value': False}
        def state():
            s = original()
            s['stage']['online'] = ready['value']
            s['stage']['connected'] = ready['value']
            return s
        self.show.state = state
        await self.page.evaluate('KunyuRehearsal.freshState()')
        page = self.page
        dialog = page.locator('#guideStageDialog')
        await expect(page.locator('#guideStageLink')).to_be_visible()
        await expect(page.locator('#guideStageLink')).to_have_text('直播大屏')
        await expect(page.locator('#guideStageLink')).to_be_in_viewport()
        self.assertTrue(await page.locator('#guideStageLink').evaluate("b => !!b.closest('.dg-head-tools')"))
        self.assertEqual(await page.locator('.dg-main #guideStageLink, .dg-main .dg-stage-link').count(), 0)
        await expect(page.locator('#guideInterrupt')).to_be_hidden()
        await expect(page.locator('#guideCaptions')).to_be_hidden()
        self.assertNotIn('请先点', await page.locator('#guideStatus').inner_text())

        # 取消与 Esc 都只关闭弹窗：不打开窗口、不发命令。
        await self.show.click('#guideNext', '开始会议')
        await expect(dialog).to_be_visible()
        await expect(dialog.locator('h2')).to_have_text('直播大屏还没打开')
        await expect(page.locator('#guideStageOpen')).to_have_text('打开直播大屏')
        await expect(page.locator('#guideStageCancel')).to_have_text('取消')
        self.assertGreaterEqual(await page.locator('#guideStageOpen').evaluate('b => b.getBoundingClientRect().height'), 44)
        self.assertGreaterEqual(await page.locator('#guideStageCancel').evaluate('b => b.getBoundingClientRect().height'), 44)
        await page.locator('#guideStageCancel').click()
        await expect(dialog).to_be_hidden()
        self.assertEqual(self.show.writes, [])
        self.assertEqual(len(self.show.context.pages), 1)
        await self.show.click('#guideNext', '开始会议')
        await expect(dialog).to_be_visible()
        await page.keyboard.press('Escape')
        await expect(dialog).to_be_hidden()
        self.assertEqual(self.show.writes, [])
        self.assertEqual(len(self.show.context.pages), 1)

        # 打开直播大屏只触发既有打开流程，不自动开始会议。
        await self.show.click('#guideNext', '开始会议')
        await expect(dialog).to_be_visible()
        async with self.show.context.expect_page() as opened:
            await page.locator('#guideStageOpen').click()
        stage = await opened.value
        await stage.wait_for_load_state('domcontentloaded')
        await expect(dialog).to_be_hidden()
        await asyncio.sleep(.4)
        self.assertEqual(self.show.writes, [])
        self.assertEqual(len(self.show.context.pages), 2)

        # 大屏就绪后用户再点开始会议，按原流程开始。
        ready['value'] = True
        await page.bring_to_front()
        await page.evaluate('KunyuRehearsal.freshState()')
        await self.show.click('#guideNext', '开始会议')
        await asyncio.wait_for(self.show.opening.wait(), 10)
        self.assertEqual(self.show.writes, [('POST', START, '')])
        self.show.allow_opening.set()
        await expect(page.locator('#guideMode')).to_have_text('会议进行中', timeout=10000)

    async def test_tts_unavailable_blocks_audience_start_with_dependency_copy(self):
        # #922：全栈 TTS 不可达时开始会议不能误报「检查主持设置」。
        self.show.voice_reason = 'voice_service_unavailable'
        await self.page.evaluate('KunyuRehearsal.freshState()')
        async with self.show.context.expect_page() as opened:
            await self.show.click('#guideNext', '开始会议')
        stage = await opened.value
        await stage.wait_for_load_state('domcontentloaded')
        await self.page.bring_to_front()
        status = self.page.locator('#guideStatus')
        await expect(status).to_contain_text('语音合成（TTS）服务不可用')
        await expect(status).to_contain_text('8002')
        await expect(status).to_contain_text('服务监控')
        await expect(status).to_contain_text('本次未开会')
        await expect(status).not_to_contain_text('检查主持设置')
        await expect(self.page.locator('#guideNext')).to_have_text('开始会议')
        await expect(self.page.locator('#guideNext')).to_be_enabled()
        self.assertEqual([w for w in self.show.writes if w[1] == START], [])

    async def test_success_and_duplicate(self):
        p=await self.open()
        await asyncio.wait_for(self.show.opening.wait(),10)
        self.assertEqual(self.show.writes,[('POST',START,'')])
        self.assertTrue(await self.page.locator('#guideNext').is_disabled())
        self.show.allow_opening.set()
        await expect(self.page.locator('#guideMode')).to_have_text('会议进行中')
        self.assertEqual(len(self.show.context.pages),2)
        self.assertEqual(await self.page.locator('#localStage').count(),0)
        self.assertTrue(await p.locator('#audio').evaluate('a=>!a.paused&&a.currentTime>0&&!a.muted'))
    async def test_stale_stage_session_reloads_once_and_then_starts(self):
        self.stage_script=STALE_SESSION
        await self.page.evaluate("localStorage.removeItem('qa-stale-reloaded')")
        p=await self.open()
        await asyncio.wait_for(self.show.opening.wait(),10)
        self.assertEqual(self.show.writes,[('POST',START,'')])
        self.assertEqual(await p.evaluate("localStorage.getItem('qa-stale-reloaded')"),'1')
        self.show.allow_opening.set()
        await expect(self.page.locator('#guideMode')).to_have_text('会议进行中',timeout=10000)
    async def lowband(self, *, background=True, frame_age=80, audio_age=80, paused=False):
        self.stage_script=LOWBAND
        await self.page.evaluate("test=>localStorage.setItem('qa-lowband',JSON.stringify(test))",
            dict(background=background,frameAge=frame_age,audioAge=audio_age,paused=paused))
        original=self.show.state
        def state():
            s=original()
            s['stage']['mode']='lowband'
            s['stage']['viewport']['visible']=not background
            s['avatar']['video']['presented']=False
            return s
        self.show.state=state
        await self.page.evaluate('KunyuRehearsal.freshState()')
        async with self.show.context.expect_page() as opened:
            await self.show.click('#guideNext','开始会议')
        p=await opened.value
        await p.wait_for_url('**/kunyu/index.html?show_control=1&*',wait_until='domcontentloaded')
        if background:await self.page.bring_to_front()
        self.assertEqual(await p.evaluate('document.hidden'),background)
        self.show.allow_opening.set()
        if paused or max(frame_age,audio_age)>1800:
            reason='声音尚未播放' if paused else '没有新画面' if frame_age>1800 else '音频断流'
            await expect(self.page.locator('#guideStatus')).to_contain_text(reason)
            await expect(self.page.locator('#guideStatus')).to_contain_text('本次未开会',timeout=19000)
            await expect(self.page.locator('#guideNext')).to_be_enabled()
            self.assertEqual([w for w in self.show.writes if w[1]==START],[])
        else:
            await expect(self.page.locator('#guideMode')).to_have_text('会议进行中',timeout=10000)
            self.assertEqual(self.show.writes,[('POST',START,'')])

    async def test_viewer_stage_window_is_replaced_by_fresh_stage(self):
        original_route=self.stage_route
        async def routed(route):
            if 'qa_viewer=1' in route.request.url:
                source=(WEB/'index.html').read_text()
                source=re.sub(r'<script\b[^>]*>[\s\S]*?</script>','',source,flags=re.I)
                source=re.sub(r'<link\b[^>]*>','',source,flags=re.I)
                await route.fulfill(content_type='text/html',body=source.rsplit('</body>',1)[0]+VIEWER+'</body></html>')
                return
            await original_route(route)
        await self.show.context.unroute('**/kunyu/index.html*')
        await self.show.context.route('**/kunyu/index.html*',routed)
        await self.page.evaluate("""()=>{
          const b=document.createElement('button');b.id='qaViewer';b.textContent='测试：旁观屏';
          b.style='position:fixed;top:0;left:0;z-index:999999';document.body.append(b);
          b.onclick=()=>window.open('./index.html?show_control=1&qa_viewer=1','kunyu-flow-stage');
        }""")
        async with self.show.context.expect_page() as obj:
            await self.page.locator('#qaViewer').click()
        viewer=await obj.value
        await viewer.wait_for_load_state('domcontentloaded')
        await self.page.bring_to_front()
        self.assertTrue(await viewer.evaluate("() => ShowAgent.status().viewer"))
        async with self.show.context.expect_page() as opened:
            await self.show.click('#guideNext','开始会议')
        fresh=await opened.value
        await fresh.bring_to_front()
        await fresh.wait_for_load_state('domcontentloaded')
        await asyncio.wait_for(self.show.opening.wait(),10)
        self.assertEqual(self.show.writes,[('POST',START,'')])
        self.assertNotIn('qa_viewer=1',fresh.url)
        self.assertTrue(viewer.is_closed())
        self.show.allow_opening.set()
        await expect(self.page.locator('#guideMode')).to_have_text('会议进行中',timeout=10000)

    async def test_lowband_background(self):
        await self.lowband()

    async def test_lowband_foreground(self):
        await self.lowband(background=False)

    async def test_lowband_stale_frame(self):
        await self.lowband(frame_age=4000)

    async def test_lowband_stale_audio(self):
        await self.lowband(audio_age=4000)

    async def test_lowband_suspended_audio(self):
        await self.lowband(paused=True)

    async def test_foreground_stage_survives_stale_server_viewport(self):
        # The audience page is visible and proves live frames+audio, but the
        # server snapshot still says viewport.visible=false from an earlier
        # hidden beat. Live page truth must win; background proof is impossible
        # for a visible document and used to dead-end the ready desk forever.
        original=self.show.state
        def state():
            s=original()
            s['stage']['viewport']['visible']=False
            return s
        self.show.state=state
        p=await self.open()
        await asyncio.wait_for(self.show.opening.wait(),10)
        self.assertEqual(self.show.writes,[('POST',START,'')])
        self.show.allow_opening.set()
        await expect(self.page.locator('#guideMode')).to_have_text('会议进行中',timeout=10000)

    def track_start_headers(self):
        seen=[]
        self.show.context.on('request', lambda req: seen.append(
            req.headers.get('x-show-opening-receiver'))
            if req.method=='GET' and '/api/show/rundown/start?' in req.url else None)
        return seen

    async def test_background_fresh_receipt_starts_with_receiver(self):
        self.stage_script=BACKGROUND
        await self.page.evaluate("localStorage.setItem('qa-background','fresh')")
        original=self.show.state
        def state():
            s=original();s['stage']['viewport']['visible']=False;return s
        self.show.state=state
        seen=self.track_start_headers()
        p=await self.open()
        await asyncio.wait_for(self.show.opening.wait(),10)
        self.assertEqual(self.show.writes,[('POST',START,'')])
        self.assertIn('a'*32,seen)
        self.assertEqual(await p.evaluate('window.__focusCalls'),0)
        self.show.allow_opening.set()
        await expect(self.page.locator('#guideMode')).to_have_text('会议进行中',timeout=10000)

    async def test_background_proof_stall_focuses_stage_once_and_starts_foreground(self):
        self.stage_script=BACKGROUND
        await self.page.evaluate("localStorage.setItem('qa-background','focus')")
        original=self.show.state
        def state():
            s=original();s['stage']['viewport']['visible']=False;return s
        self.show.state=state
        seen=self.track_start_headers()
        p=await self.open()
        await asyncio.wait_for(self.show.opening.wait(),10)
        self.assertEqual(self.show.writes,[('POST',START,'')])
        self.assertEqual(await p.evaluate('window.__focusCalls'),1)
        self.assertFalse(await p.evaluate('document.hidden'))
        self.assertTrue(seen)
        self.assertTrue(all(header is None for header in seen))
        self.show.allow_opening.set()
        await expect(self.page.locator('#guideMode')).to_have_text('会议进行中',timeout=10000)

    async def test_background_fresh_rejects_paused_audio(self):
        self.stage_script=BACKGROUND
        await self.page.evaluate("""() => {
            localStorage.setItem('qa-background','fresh');
            localStorage.setItem('qa-pause','1');
        }""")
        original=self.show.state
        def state():
            s=original();s['stage']['viewport']['visible']=False;return s
        self.show.state=state
        await self.open()
        await expect(self.page.locator('#guideStatus')).to_contain_text('大屏声音尚未播放',timeout=6000)
        await expect(self.page.locator('#guideStatus')).to_contain_text('本次未开会',timeout=19000)
        self.assertEqual([w for w in self.show.writes if w[1]==START],[])

    async def test_background_fresh_rejects_stalled_audio_clock(self):
        self.stage_script=BACKGROUND
        await self.page.evaluate("""() => {
            localStorage.setItem('qa-background','fresh');
            localStorage.setItem('qa-freeze','1');
        }""")
        original=self.show.state
        def state():
            s=original();s['stage']['viewport']['visible']=False;return s
        self.show.state=state
        await self.open()
        await expect(self.page.locator('#guideStatus')).to_contain_text('正在等待大屏声音恢复',timeout=8000)
        await expect(self.page.locator('#guideStatus')).to_contain_text('本次未开会',timeout=17000)
        self.assertEqual([w for w in self.show.writes if w[1]==START],[])


    def stale_background_state(self):
        original=self.show.state
        def state():
            s=original()
            s['stage']['viewport']['visible']=False
            s['program']={'scene':'lower_third','data':{
                'name':'领导致辞','note':'kunyu:title-card','cue_id':'02'}}
            s['graphic']={'program':{
                'id':'b'*32,'kind':'material','layout':'side','text':'正式开场'},
                'preview':None}
            return s
        self.show.state=state

    async def test_stale_title_card_background_starts_by_media_progress(self):
        # A hidden stage left on a title-card scene from an earlier run still
        # decodes fresh frames and advances its audio clock. Opening must use
        # that real media progress instead of demanding a visible stage.
        self.stage_script=STALE_OVERLAY
        self.stale_background_state()
        await self.open()
        await asyncio.wait_for(self.show.opening.wait(),10)
        self.assertEqual(self.show.writes,[('POST',START,'')])
        status=await self.page.locator('#guideStatus').inner_text()
        self.assertNotIn('请切到大屏',status)
        self.show.allow_opening.set()
        await expect(self.page.locator('#guideMode')).to_have_text('会议进行中',timeout=10000)

    async def test_stale_title_card_background_rejects_paused_audio(self):
        self.stage_script=STALE_OVERLAY
        self.stale_background_state()
        await self.page.evaluate("localStorage.setItem('qa-pause','1')")
        await self.open()
        await expect(self.page.locator('#guideStatus')).to_contain_text('大屏声音尚未播放',timeout=8000)
        await expect(self.page.locator('#guideStatus')).to_contain_text('本次未开会',timeout=19000)
        self.assertEqual([w for w in self.show.writes if w[1]==START],[])

    async def test_stale_title_card_background_rejects_stalled_frames(self):
        self.stage_script=STALE_OVERLAY
        self.stale_background_state()
        await self.page.evaluate("localStorage.setItem('qa-frames','stalled')")
        await self.open()
        await expect(self.page.locator('#guideStatus')).to_contain_text(
            '浏览器未确认大屏继续出画或发声',timeout=8000)
        await expect(self.page.locator('#guideStatus')).to_contain_text('本次未开会',timeout=19000)
        self.assertEqual([w for w in self.show.writes if w[1]==START],[])
    async def test_webrtc_waits_for_first_frame_without_reposting(self):
        reads=[]
        async def late_frame(route):
            if route.request.method=='GET':
                reads.append(route.request.url)
                if len(reads)==1:
                    return await route.fulfill(json=dict(code=0,data=dict(
                        supported=True,ready=False,reason='no_frame_source')))
            await route.fallback()
        await self.page.route('**/'+START+'?*',late_frame)
        self.show.allow_opening.set()
        await self.open()
        await expect(self.page.locator('#guideMode')).to_have_text('会议进行中',timeout=14000)
        self.assertEqual(len(reads),2)
        self.assertEqual(reads[0],reads[1])
        self.assertEqual(self.show.writes,[('POST',START,'')])

    async def test_blocked_popup(self):
        await self.page.evaluate('window.open=()=>null')
        await self.show.click('#guideNext')
        await expect(self.page.locator('#guideStatus')).to_contain_text('允许本站弹窗')
        self.assertEqual(self.show.writes,[])
    async def test_paused_then_gesture(self):
        await self.page.evaluate("localStorage.setItem('qa-pause','1')")
        p=await self.open()
        await expect(self.page.locator('#guideStatus')).to_contain_text('开启声音',timeout=7500)
        self.assertEqual(self.show.writes,[])
        await p.locator('#btnAudio').evaluate("e=>{e.style.cssText='position:fixed!important;display:block!important;left:0;top:0;z-index:2147483647';document.body.append(e)}")
        await p.locator('#btnAudio').click()
        await asyncio.wait_for(self.show.opening.wait(),7)
        self.assertEqual(self.show.writes,[('POST',START,'')])
    async def test_timeout_then_late_permission(self):
        await self.page.evaluate("localStorage.setItem('qa-pause','1')")
        p=await self.open()
        await expect(self.page.locator('#guideStatus')).to_contain_text('本次未开会',timeout=19000)
        await p.locator('#btnAudio').evaluate("e=>{e.style.cssText='position:fixed!important;display:block!important;left:0;top:0;z-index:2147483647';document.body.append(e)}")
        await p.locator('#btnAudio').click()
        await asyncio.sleep(.8);self.assertEqual([w for w in self.show.writes if w[1]==START],[])
    async def test_reuse_open_audience(self):
        await self.page.evaluate("""()=>{
            const b=document.createElement('button');b.textContent='专用测试：提前打开';b.id='qaOpen';
            b.style='position:fixed;top:0;left:0;z-index:999999';document.body.append(b);
            b.onclick=()=>window.open('./index.html?show_control=1','kunyu-flow-stage');
        }""")
        async with self.show.context.expect_page() as obj:await self.page.locator('#qaOpen').click()
        stage=await obj.value;await stage.wait_for_load_state()
        await self.page.bring_to_front();await self.show.click('#guideNext')
        await asyncio.wait_for(self.show.opening.wait(),10)
        self.assertEqual(len(self.show.context.pages),2)
        self.assertEqual(self.show.writes,[('POST',START,'')])
    async def test_closed_or_lost_lease(self):
        await self.page.evaluate("localStorage.setItem('qa-pause','1')")
        p=await self.open();self.show.owner='other';await self.page.evaluate('KunyuRehearsal.freshState()')
        await expect(self.page.locator('#guideNext')).to_be_enabled(timeout=4000)
        await p.close();self.assertEqual(self.show.writes,[])
    async def test_only_explicit_local_rehearsal_plays_in_director(self):
        import io,wave,struct,math
        buf=io.BytesIO()
        with wave.open(buf,'wb') as w:
            w.setparams((1,2,16000,16000,'NONE','not compressed'))
            w.writeframes(b''.join(struct.pack('<h',int(2500*math.sin(t*2*math.pi*220/16000))) for t in range(16000)))
        calls=[]
        async def preview(r):
            calls.append(r.request.post_data_json.get('text'));await r.fulfill(content_type='audio/wav',body=buf.getvalue())
        await self.page.route('**/kunyu/api/tts/preview',preview)
        await self.show.click('#guideDetailTitle')
        await self.show.click('#guideRehearse','返回本机彩排')
        await expect(self.page.locator('#guideMode')).to_have_text('演练中')
        await self.show.click('#guideNext','试听本段台词')
        await expect(self.page.locator('#guideVoiceState')).to_have_text('本机已播完')
        await self.show.click('#guideNext','预览：季度回顾')
        await expect(self.page.locator('#guideTitle')).to_have_text('季度回顾')
        self.assertEqual(calls,['开场致辞串词']);self.assertEqual(self.show.writes,[]);self.assertEqual(len(self.show.context.pages),1)
    async def test_named_other_plan_window_not_navigated_and_new_plan_opens(self):
        await self.page.evaluate("""()=>{
          const b=document.createElement('button');b.id='qaOther';b.textContent='测试：他场';
          b.style='position:fixed;top:0;left:0;z-index:999999';document.body.append(b);
          b.onclick=()=>window.open('./index.html?show_control=1&rundown_id=other','kunyu-flow-stage');
        }""")
        async with self.show.context.expect_page() as obj:await self.page.locator('#qaOther').click()
        old=await obj.value;await old.wait_for_load_state();old_url=old.url
        await self.page.bring_to_front()
        async with self.show.context.expect_page() as fresh:
            await self.show.click('#guideNext')
        p=await fresh.value;await p.wait_for_load_state()
        await asyncio.wait_for(self.show.opening.wait(),10)
        self.assertEqual(old.url,old_url)
        self.assertNotEqual(p.url,old_url)
        self.assertIn('show_control=1',p.url)
        self.assertEqual(self.show.writes,[('POST',START,'')])
        self.show.allow_opening.set()
    async def test_legacy_receiver_can_reopen_without_overwriting(self):
        async def legacy(route):
            await route.fulfill(content_type='text/html', body='<title>旧版大屏（隔离测试）</title>')
        await self.show.context.route('**/kunyu/index.html?show_control=0', legacy)
        await self.page.evaluate('''() => {
          const button=document.createElement('button');button.id='qaLegacy';
          button.textContent='测试：提前打开旧版大屏';
          button.style='position:fixed;top:0;left:0;z-index:999999';document.body.append(button);
          button.onclick=()=>window.open('./index.html?show_control=0','kunyu-flow-stage');
        }''')
        async with self.show.context.expect_page() as found:
            await self.page.locator('#qaLegacy').click()
        old=await found.value
        await old.wait_for_load_state()
        original=old.url
        await self.page.bring_to_front()
        await self.show.click('#guideNext','开始会议')
        await expect(self.page.locator('#guideStatus')).to_contain_text('旧版播控，本次未开会',timeout=4000)
        await expect(self.page.locator('#guideNext')).to_have_text('开始会议')
        self.assertEqual(old.url,original)
        self.assertEqual(len(self.show.context.pages),2)
        self.assertEqual(self.show.writes,[])
        await expect(self.page.locator('#rbStageOpen')).to_have_attribute('href','./index.html?show_control=1')

        await old.close()
        async with self.show.context.expect_page() as found:
            await self.show.click('#guideNext','开始会议')
        stage=await found.value
        await stage.bring_to_front()
        await stage.wait_for_load_state()
        await stage.wait_for_url('**/kunyu/index.html?show_control=1&*')
        self.assertIn('show_control=1',stage.url)
        await asyncio.wait_for(self.show.opening.wait(),10)
        self.assertEqual(self.show.writes,[('POST',START,'')])

    async def test_untagged_audience_tab_is_upgraded_once(self):
        await self.show.context.unroute('**/kunyu/index.html*', self.stage_route)
        async def old_then_stage(route):
            if 'show_control' in route.request.url: return await self.stage_route(route)
            await route.fulfill(content_type='text/html', body='<title>旧的大屏标签</title>')
        await self.show.context.route('**/kunyu/index.html*', old_then_stage)
        await self.page.evaluate("""()=>{
            const b=document.createElement('button');b.textContent='专用测试：提前打开无参大屏';b.id='qaOpenPlain';
            b.style='position:fixed;top:0;left:0;z-index:999999';document.body.append(b);
            b.onclick=()=>window.open('./index.html','kunyu-flow-stage');
        }""")
        async with self.show.context.expect_page() as obj:await self.page.locator('#qaOpenPlain').click()
        stage=await obj.value;await stage.wait_for_load_state()
        self.assertNotIn('show_control',stage.url)
        await self.page.bring_to_front();await self.show.click('#guideNext','开始会议')
        await stage.wait_for_url('**/kunyu/index.html?show_control=1*',timeout=8000)
        self.assertIn('rundown_id=',stage.url)
        await asyncio.wait_for(self.show.opening.wait(),10)
        self.assertEqual(self.show.writes,[('POST',START,'')])
        self.assertEqual(len(self.show.context.pages),2)
        self.assertTrue(await stage.locator('#audio').evaluate('a=>!a.paused&&a.currentTime>0&&!a.muted'))

    async def test_script_failure_fallback_is_narrated(self):
        async def fallback(route):
            await route.fulfill(content_type='text/html', body=FALLBACK)
        await self.show.context.route('**/kunyu/index.html?show_control=1&qa_fallback=1', fallback)
        await self.page.evaluate("""()=>{
            const b=document.createElement('button');b.textContent='专用测试：回退大屏';b.id='qaFallback';
            b.style='position:fixed;top:0;left:0;z-index:999999';document.body.append(b);
            b.onclick=()=>window.open('./index.html?show_control=1&qa_fallback=1','kunyu-flow-stage');
        }""")
        async with self.show.context.expect_page() as obj:await self.page.locator('#qaFallback').click()
        old=await obj.value;await old.wait_for_load_state();original=old.url
        await self.page.bring_to_front();await self.show.click('#guideNext','开始会议')
        await expect(self.page.locator('#guideStatus')).to_contain_text('新版脚本加载失败后已回退',timeout=5000)
        await expect(self.page.locator('#guideNext')).to_have_text('开始会议')
        self.assertEqual(old.url,original)
        self.assertEqual(self.show.writes,[])
        self.assertEqual(len(self.show.context.pages),2)

    async def test_control_rejection_is_named(self):
        async def rejected(route):
            await route.fulfill(content_type='text/html', body=REJECTED)
        await self.show.context.route('**/kunyu/index.html?show_control=1&qa_reject=1', rejected)
        await self.page.evaluate("""()=>{
            const b=document.createElement('button');b.textContent='专用测试：拒绝大屏';b.id='qaReject';
            b.style='position:fixed;top:0;left:0;z-index:999999';document.body.append(b);
            b.onclick=()=>window.open('./index.html?show_control=1&qa_reject=1','kunyu-flow-stage');
        }""")
        async with self.show.context.expect_page() as obj:await self.page.locator('#qaReject').click()
        old=await obj.value;await old.wait_for_load_state()
        await self.page.bring_to_front();await self.show.click('#guideNext','开始会议')
        await expect(self.page.locator('#guideStatus')).to_contain_text('服务器的来源校验拒绝了播控连接（4403）',timeout=5000)
        self.assertEqual(self.show.writes,[])

    async def test_loading_audience_still_starts(self):
        async def delayed(route):
            source=(WEB/'index.html').read_text()
            source=re.sub(r'<script\b[^>]*>[\s\S]*?</script>', '', source,flags=re.I)
            source=re.sub(r'<link\b[^>]*>','',source,flags=re.I)
            await route.fulfill(content_type='text/html',body=source.rsplit('</body>',1)[0]+DELAYED+'</body></html>')
        await self.show.context.route('**/kunyu/index.html?show_control=1&qa_delay=1', delayed)
        await self.page.evaluate("""()=>{
            const b=document.createElement('button');b.textContent='专用测试：慢加载大屏';b.id='qaDelay';
            b.style='position:fixed;top:0;left:0;z-index:999999';document.body.append(b);
            b.onclick=()=>window.open('./index.html?show_control=1&qa_delay=1','kunyu-flow-stage');
        }""")
        async with self.show.context.expect_page() as obj:await self.page.locator('#qaDelay').click()
        stage=await obj.value;await stage.wait_for_load_state('domcontentloaded')
        await self.page.bring_to_front();await self.show.click('#guideNext','开始会议')
        await expect(self.page.locator('#guideStatus')).to_contain_text('正在加载新版播控',timeout=4000)
        await asyncio.wait_for(self.show.opening.wait(),10)
        self.assertEqual(self.show.writes,[('POST',START,'')])
        self.assertTrue(await stage.locator('#audio').evaluate('a=>!a.paused&&a.currentTime>0&&!a.muted'))

    async def test_window_closed_during_readiness(self):
        await self.page.evaluate("localStorage.setItem('qa-pause','1')")
        p=await self.open();await p.close()
        await expect(self.page.locator('#guideStatus')).to_contain_text('已关闭',timeout=5000)
        self.assertEqual(self.show.writes,[])


class StageWindowTestBase(unittest.IsolatedAsyncioTestCase):
    """Opening the stage link again must focus an already-playing stage, not reload it."""

    STAGE_ROUTE = '**/kunyu/index.html*'

    async def asyncSetUp(self):
        p = await async_playwright().start()
        self.addAsyncCleanup(p.stop)
        self.browser = await p.chromium.launch(
            executable_path=os.getenv('KUNYU_TEST_CHROMIUM') or None,
            args=['--no-sandbox', '--disable-dev-shm-usage', '--autoplay-policy=no-user-gesture-required'])
        self.addAsyncCleanup(self.browser.close)
        self.show = Show(owner='me', saved=True, fault='start')
        self.addAsyncCleanup(self.cleanup)
        self.hits = []

    async def cleanup(self):
        self.show.release.set()
        self.show.allow_opening.set()
        if hasattr(self.show, 'context'):
            await self.show.context.close()

    async def serve_stage(self, route):
        self.hits.append(route.request.url)
        source = (WEB / 'index.html').read_text()
        source = re.sub(r'<script\b[^>]*>[\s\S]*?</script>', '', source, flags=re.I)
        source = re.sub(r'<link\b[^>]*>', '', source, flags=re.I)
        source = source.rsplit('</body>', 1)[0] + STAGE + '</body></html>'
        await route.fulfill(content_type='text/html', body=source)

    async def open_stage_link(self):
        async with self.show.context.expect_page() as found:
            await self.show.page.locator('#guideStageLink').click()
        page = await found.value
        await page.wait_for_url('**/kunyu/index.html*')
        await page.wait_for_load_state()
        return page

class StageWindowLinkReuse(StageWindowTestBase):
    async def test_fullscreen_link_reuses_playing_stage_without_reload(self):
        self.page = await self.show.open(self.browser, (1440, 900), entry=DEFAULT_ENTRY)
        await self.show.context.route(self.STAGE_ROUTE, self.serve_stage)
        stage = await self.open_stage_link()
        await stage.evaluate("window.__stageDoc='still-playing'")
        self.assertEqual(len(self.hits), 1)
        await self.show.page.bring_to_front()
        await self.show.page.locator('#guideStageLink').click()
        await asyncio.sleep(.5)
        self.assertEqual(len(self.show.context.pages), 2)
        self.assertEqual(len(self.hits), 1, 're-clicking 全屏打开观众大屏 reloaded the stage')
        self.assertEqual(await stage.evaluate("window.__stageDoc||''"), 'still-playing')
        self.assertIn('show_control=1', stage.url)

        self.show.allow_opening.set()
        await self.show.click('#guideNext', '开始会议')
        await asyncio.wait_for(self.show.opening.wait(), 12)
        self.assertEqual(self.show.writes, [('POST', START, '')])
        self.assertEqual(len(self.hits), 1, 'starting the meeting reloaded the stage')
        self.assertEqual(await stage.evaluate("window.__stageDoc||''"), 'still-playing')

    async def test_console_inheriting_stage_window_name_still_opens_new_stage_window(self):
        self.page = await self.show.open(self.browser, (1440, 900), entry=DEFAULT_ENTRY)
        await self.show.context.route(self.STAGE_ROUTE, self.serve_stage)
        # 首页同标签跳转编导台会残留 window.name=kunyu-flow-stage；直播大屏不能命中编导台窗口自己。
        await self.page.evaluate("window.name='kunyu-flow-stage'")
        stage = await self.open_stage_link()
        self.assertEqual(len(self.show.context.pages), 2)
        self.assertIn('show_control=1', stage.url)
        self.assertEqual(await self.page.evaluate("window.name||''"), '')
        await stage.evaluate("window.__stageDoc='still-playing'")
        await self.show.page.bring_to_front()
        await self.show.page.locator('#guideStageLink').click()
        await asyncio.sleep(.4)
        self.assertEqual(len(self.show.context.pages), 2)
        self.assertEqual(len(self.hits), 1)
        self.assertEqual(await stage.evaluate("window.__stageDoc||''"), 'still-playing')


class FullConsoleStageReuse(StageWindowTestBase):
    """The full console's 打开大屏 anchor must reuse the playing stage too."""

    async def test_stage_open_link_reuses_playing_stage(self):
        self.page = await self.show.open(self.browser, (1440, 900), entry=DEFAULT_ENTRY, full=True)
        await self.show.context.route(self.STAGE_ROUTE, self.serve_stage)
        async with self.show.context.expect_page() as found:
            await self.page.evaluate("""window.open('./index.html?show_control=1&rundown_id=qa-program',
                'kunyu-flow-stage','popup=yes,width=1200,height=800')""")
        stage = await found.value
        await stage.wait_for_url('**/kunyu/index.html*')
        await stage.wait_for_load_state()
        await stage.evaluate("window.__stageDoc='still-playing'")
        self.assertEqual(len(self.hits), 1)

        self.show.fault = None
        self.show.disconnected = True
        await self.page.bring_to_front()
        for _ in range(20):
            await self.page.evaluate('KunyuRehearsal.freshState()')
            await asyncio.sleep(.25)
            if await self.page.locator('#rbStageOpen').is_visible():
                break
        self.assertTrue(await self.page.locator('#rbStageOpen').is_visible())
        await self.page.locator('#rbStageOpen').click()
        await asyncio.sleep(.6)
        self.assertEqual(len(self.show.context.pages), 2)
        self.assertEqual(len(self.hits), 1, '打开大屏 reloaded the playing stage')
        self.assertEqual(await stage.evaluate("window.__stageDoc||''"), 'still-playing')
        self.assertIn('rundown_id=qa-program', stage.url)
