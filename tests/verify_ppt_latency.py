"""Two isolated Chromium pages, actual Show commands/WS and synthetic prepared slides. Does not test conversion."""
import asyncio,io,os,tempfile,time
from pathlib import Path
from unittest.mock import patch
from aiohttp import web
from aiohttp.test_utils import TestServer
from PIL import Image, ImageDraw
from playwright.async_api import async_playwright, expect
from server import deck_routes
from server.show_routes import setup_show_routes
from server.show_state import ShowState

def pdf():
    out=io.BytesIO()
    pages=[Image.new('RGB',(420,260),c) for c in ('red','blue','lime','purple','orange','brown')]
    for i,p in enumerate(pages,1): ImageDraw.Draw(p).text((20,20),str(i),fill='white')
    pages[0].save(out,format='PDF',save_all=True,append_images=pages[1:])
    return out.getvalue()

async def preconverted(job, extension):
    # Only isolate the upload converter, not slide serving or control transport.
    files=[]
    for n,c in enumerate(('red','blue','lime','purple','orange','brown'),1):
        image=Image.new('RGB',(420,260),c)
        file=job/('synthetic-%d.jpg'%n)
        image.save(file)
        files.append(file)
    return files

async def main():
    with tempfile.TemporaryDirectory() as temp, patch.object(deck_routes,'ROOT',Path(temp)/'decks'), patch.object(deck_routes,'convert',preconverted):
      @web.middleware
      async def latency(request, handler):
        if request.path=='/api/show/command' and lag:
            data=await request.json()
            if data.get('action') in ('graphic_page','graphic_take','deck_back'):
                requests.append(data)
                await asyncio.sleep(.22)
        return await handler(request)
      lag=False
      requests=[]
      app=web.Application(client_max_size=40*1024**2,middlewares=[latency])
      setup_show_routes(app,state=ShowState(state_path='',audit_path=''))
      app.router.add_static('/',Path(__file__).resolve().parents[1]/'web')
      async with TestServer(app) as srv, async_playwright() as pw:
        base=str(srv.make_url('/'))
        browser=await pw.chromium.launch(executable_path=os.getenv('CHROMIUM_BIN'),args=['--no-sandbox'])
        try:
          stage=await browser.new_page(); desk=await browser.new_page(viewport={'width':1600,'height':1000})
          errors=[]; desk.on('pageerror', lambda e: errors.append(str(e)))
          await stage.goto(base+'index.html?show_control=1')
          await desk.goto(base+'console-next.html?rehearsal=1&remote=1&workspace=full')
          lease=desk.locator('#rbLease')
          try:
             await desk.locator('#takeoverPrompt').wait_for(state='visible',timeout=2200)
             await desk.locator('#takeoverCancel').click()
          except Exception: pass
          if not await lease.get_by_text('已接管').is_visible(): await desk.locator('#rbAcquire').click()
          await expect(lease).to_contain_text('已接管',timeout=5000)
          if await desk.locator('#avatarPrompt').is_visible(): await desk.locator('#avatarLater').click()
          await desk.locator('#kind').select_option('deck')
          await desk.locator('.deck-card input[type=file]').set_input_files({'name':'翻页验收.pdf','mimeType':'application/pdf','buffer':pdf()})
          await expect(desk.locator('.deck-card .deck-file')).to_have_count(1,timeout=30000)
          await desk.locator('.deck-card .deck-file').first.click()
          await expect(desk.locator('#apply')).to_be_enabled()
          await desk.locator('#apply').click()
          deck=stage.locator('#stageDeckPage')
          assert not await deck.is_visible(),'preview leaked to stage'
          await desk.locator('#take').click()
          async def check(page):
            alt=f'翻页验收 · 第 {page} 页'
            await expect(deck).to_have_attribute('alt',alt,timeout=4000)
            await stage.wait_for_function("""(alt)=>{const e=document.querySelector('#stageDeckPage');return e?.alt===alt&&e.complete&&e.naturalWidth>0&&e.getClientRects().length>0}""",arg=alt,timeout=4000)
            return await deck.evaluate("""el=>{const c=document.createElement('canvas');c.width=c.height=1;const x=c.getContext('2d');x.drawImage(el,0,0,1,1);return Array.from(x.getImageData(0,0,1,1).data).slice(0,3)}""")
          expected=[(254,0,0),(0,0,254),(0,255,1),(129,0,127),(255,165,0),(165,42,42)]
          def assert_pixels(page, pixel):
              assert all(abs(actual-target)<6 for actual,target in zip(pixel,expected[page-1])),(page,pixel)
          assert_pixels(1,await check(1))
          durations=[]
          for button,page in [('pgNext',2),('pgNext',3),('pgPrev',2),('pgPrev',1),('pgNext',2),('pgPrev',1)]:
            t=time.perf_counter_ns(); await desk.locator('#'+button).click(); px=await check(page)
            assert_pixels(page,px); durations.append(round((time.perf_counter_ns()-t)/1e6)); print('STEP',page,px,durations[-1],flush=True)
          lag=True
          await desk.evaluate("""async()=>{ for(let i=0;i<3;i++){document.querySelector('#pgNext').click();if(i<2)await new Promise(r=>setTimeout(r,45));}}""")
          await expect(deck).to_have_attribute('alt','翻页验收 · 第 4 页',timeout=5000)
          print('BURST FINAL',await deck.get_attribute('alt'),'REQUESTS',[(q.get('args'),q.get('expected_revision')) for q in requests], 'JS',errors,flush=True)
          alt=await deck.get_attribute('alt')
          await stage.reload()
          await expect(deck).to_have_attribute('alt',alt,timeout=8000)
          print('RELOAD RESTORED',await deck.get_attribute('alt'),'SEQUENTIAL MS',durations,flush=True)
          assert alt=='翻页验收 · 第 4 页',f'three next clicks landed on {alt}'
          assert_pixels(4,await check(4))
          # Same queue for side panel and monitor, including a reversal off an edge.
          await desk.locator('[data-tab=materials]').click()
          prev=desk.locator('.deck-card').get_by_role('button',name='上一页',exact=True)
          await prev.wait_for()
          for _ in range(3): await prev.click()
          await check(1)
          await desk.evaluate("()=>{document.querySelector('#pgNext').click();document.querySelector('#pgPrev').click()}")
          # Await settlement through a query, not a new show command.
          await desk.wait_for_function("()=>document.querySelector('#message')?.textContent.includes('第 1 页')")
          await asyncio.sleep(.5)
          assert_pixels(1,await check(1))
          # Upload a 2nd controlled deck via the normal operator workflow.
          await desk.locator('#list input[type=file]').set_input_files({'name':'接棒文稿.pdf','mimeType':'application/pdf','buffer':pdf()})
          await desk.get_by_role('button',name='接棒文稿 · 6 页').click()
          await desk.locator('#apply').click()
          await desk.wait_for_function("()=>window.KunyuRehearsal.state.graphic.preview?.title==='接棒文稿'")
          await check(1)
          # A stale press already queued behind B's TAKE must not move B.
          take=desk.locator('.deck-card').get_by_role('button',name='文稿上屏',exact=True)
          await take.click()
          await desk.locator('#pgNext').click()
          await expect(deck).to_have_attribute('alt','接棒文稿 · 第 1 页')
          await asyncio.sleep(.55)
          await expect(deck).to_have_attribute('alt','接棒文稿 · 第 1 页')
          # Even B→A→B restores the original B's taken_at; old intent must be discarded.
          backs=len([q for q in requests if q['action']=='deck_back'])
          await desk.evaluate("""()=>{const c=window.KunyuRehearsal;const back=c.command('deck_back'),again=c.command('deck_back');document.querySelector('#pgNext').click();return Promise.all([back,again]).then(()=>null)}""")
          await asyncio.sleep(.4)
          assert len([q for q in requests if q['action']=='deck_back'])==backs+2
          await expect(deck).to_have_attribute('alt','接棒文稿 · 第 1 页')
          before=len([q for q in requests if q['action']=='graphic_page'])
          await desk.evaluate("""()=>{const released=window.KunyuRehearsal.release();document.querySelector('#pgNext').click();return released.then(()=>null)}""")
          await asyncio.sleep(.35)
          assert len([q for q in requests if q['action']=='graphic_page'])==before, 'late page sent after handback'
          await expect(deck).to_have_attribute('alt','接棒文稿 · 第 1 页')
          print('PASS preview isolation, decoded colours, bursts both controls, boundary reversal, restored current page, B TAKE, B-A-B fencing and handback',flush=True)
          assert not errors,errors
        finally: await browser.close()

if __name__ == "__main__":
    asyncio.run(main())
