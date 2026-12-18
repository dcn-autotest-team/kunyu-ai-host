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

class TwoTab(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        p=await async_playwright().start();self.addAsyncCleanup(p.stop)
        self.browser=await p.chromium.launch(executable_path=os.getenv('KUNYU_TEST_CHROMIUM') or None,
            args=['--no-sandbox','--disable-dev-shm-usage','--autoplay-policy=no-user-gesture-required'])
        self.addAsyncCleanup(self.browser.close)
        self.show=Show(owner='me',saved=True,fault='start');self.addAsyncCleanup(self.cleanup)
        self.page=await self.show.open(self.browser,(1366,768),entry=DEFAULT_ENTRY)
        await expect(self.page.locator('#guideNext')).to_have_text('在大屏开始会议')
        async def stage(route):
            # Keep actual audience media elements; replace its remote sources, not
            # the director code. No socket, audio hardware or outside URL is used.
            source=(WEB/'index.html').read_text()
            source=re.sub(r'<script\b[^>]*>[\s\S]*?</script>', '', source,flags=re.I)
            source=re.sub(r'<link\b[^>]*>','',source,flags=re.I)
            source=source.rsplit('</body>',1)[0]+STAGE+'</body></html>'
            await route.fulfill(content_type='text/html',body=source)
        await self.show.context.route('**/kunyu/index.html*',stage)
    async def cleanup(self):
        self.show.release.set();self.show.allow_opening.set()
        if hasattr(self.show,'context'): await self.show.context.close()
    async def open(self):
        async with self.show.context.expect_page() as new:
            await self.show.click('#guideNext','在大屏开始会议')
        p=await new.value;await p.bring_to_front();await p.wait_for_load_state('domcontentloaded');return p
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
        await asyncio.sleep(.8);self.assertEqual(self.show.writes,[])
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
        await expect(self.page.locator('#guideMode')).to_have_text('本机彩排')
        await self.show.click('#guideNext','试听本段台词')
        await expect(self.page.locator('#guideVoiceState')).to_have_text('本机已播完')
        await self.show.click('#guideNext','预览：季度回顾')
        await expect(self.page.locator('#guideTitle')).to_have_text('季度回顾')
        self.assertEqual(calls,['开场致辞串词']);self.assertEqual(self.show.writes,[]);self.assertEqual(len(self.show.context.pages),1)
    async def test_named_other_plan_not_navigated(self):
        await self.page.evaluate("""()=>{
          const b=document.createElement('button');b.id='qaOther';b.textContent='测试：他场';
          b.style='position:fixed;top:0;left:0;z-index:999999';document.body.append(b);
          b.onclick=()=>window.open('./index.html?show_control=1&rundown_id=other','kunyu-flow-stage');
        }""")
        async with self.show.context.expect_page() as obj:await self.page.locator('#qaOther').click()
        p=await obj.value;await p.wait_for_load_state();url=p.url
        await self.page.bring_to_front();await self.show.click('#guideNext')
        await expect(self.page.locator('#guideStatus')).to_contain_text('未覆盖')
        self.assertEqual(p.url,url);self.assertEqual(self.show.writes,[])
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
        await self.show.click('#guideNext','在大屏开始会议')
        await expect(self.page.locator('#guideStatus')).to_contain_text('旧版播控，本次未开会',timeout=4000)
        await expect(self.page.locator('#guideNext')).to_have_text('重试大屏开场')
        self.assertEqual(old.url,original)
        self.assertEqual(len(self.show.context.pages),2)
        self.assertEqual(self.show.writes,[])
        await expect(self.page.locator('#rbStageOpen')).to_have_attribute('href','./index.html?show_control=1')

        await old.close()
        async with self.show.context.expect_page() as found:
            await self.show.click('#guideNext','重试大屏开场')
        stage=await found.value
        await stage.bring_to_front()
        await stage.wait_for_load_state()
        await stage.wait_for_url('**/kunyu/index.html?show_control=1&*')
        self.assertIn('show_control=1',stage.url)
        await asyncio.wait_for(self.show.opening.wait(),10)
        self.assertEqual(self.show.writes,[('POST',START,'')])

    async def test_window_closed_during_readiness(self):
        await self.page.evaluate("localStorage.setItem('qa-pause','1')")
        p=await self.open();await p.close()
        await expect(self.page.locator('#guideStatus')).to_contain_text('已关闭',timeout=5000)
        self.assertEqual(self.show.writes,[])
