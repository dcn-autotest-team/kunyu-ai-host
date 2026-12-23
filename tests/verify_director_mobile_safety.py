
"""Regression for real /kunyu console markup with isolated writable lease."""
import asyncio, json, os, time
from pathlib import Path
from urllib.parse import urlsplit

from playwright.async_api import async_playwright, expect
from tests import test_director_guide as g
from tests.test_director_audience_opening import IsolatedShow
from deploy.relay.kunyu_path_proxy import rewrite_text

class Fixture(IsolatedShow):
    def __init__(self, before=False, **kw):
        super().__init__(**kw)
        self.before = before
        self.safe = self.black = False
    def state(self):
        s=super().state()
        if self.safe:
            s["program"]={"scene":"holding","data":{}}
            s["audio"]["muted"]=True
            s["captions"]["visible"]=False
        if self.black:
            s["program"]={"scene":"blackout","data":{}}
        return s
    async def serve(self,r):
        path=urlsplit(r.request.url)
        if self.before and path.path=='/kunyu/console-next.html':
            raw=Path(os.environ['KUNYU_643_BASELINE_HTML']).read_bytes()
            return await r.fulfill(content_type='text/html',body=rewrite_text(raw,'/kunyu','text/html',g.BASE))
        if path.path=='/kunyu/api/show/command' and r.request.method=='POST' and path.hostname=='novice.test':
            body=r.request.post_data_json
            action=body.get('action')
            if action in ('panic','recover','program_set','rollback','keep_alive','lease_renew'):
                if self.owner!='me':
                    self.errors.append(('write without test lease',action))
                    return await r.fulfill(status=403,json={'code':403})
                if action not in ('keep_alive','lease_renew'):
                    self.writes.append(action)
                    self.rev+=1
                if action=='panic': self.safe=True
                if action=='recover': self.safe=self.black=False
                if action=='program_set': self.black=True
                if action=='rollback': self.black=False
                return await r.fulfill(json={'code':0,'data':{'state':self.state(),'revision':self.rev,'stage_confirmed':True}},
                    headers={'X-Kunyu-Server-Time-Ms':str(int(time.time()*1000))})
        return await super().serve(r)

async def coords(p):
    return await p.evaluate("""()=>Object.fromEntries(['take','back','black','panic'].map(id=>{
      const e=document.getElementById(id),r=e.getBoundingClientRect();
      const hit=document.elementFromPoint(r.x+r.width/2,r.y+r.height/2);
      return [id,[Math.round(r.top),Math.round(r.bottom),Math.round(r.width),Math.round(r.height),!!hit&&e.contains(hit)]];
    }))""")
def visible(value, height):
    y, bottom, w, h, hit = value
    return y>=0 and bottom<=height and hit and w>=44 and h>=44
async def cleanup(s):
    s.release.set();s.allow_opening.set();await s.context.close()
async def demo(browser,before,view,query):
    s=Fixture(before=before,owner='')
    async def no_lease_to_settle(): pass
    s.settled=no_lease_to_settle
    try:
        page=await s.open(browser,view,entry=g.BASE+'/console-next.html'+query)
        await page.locator('.mode-badge').wait_for()
        main=await coords(page)
        assert await page.evaluate('scrollY')==0
        print(json.dumps({'engine':browser.browser_type.name,'phase':'demo','before':before,'query':query,'viewport':view,'controls':main},ensure_ascii=False),flush=True)
        if before:
            if view==(390,844):
                assert visible(main['take'],view[1]) and not visible(main['panic'],view[1]),main
                await page.evaluate('scrollBy(0,120)')
                await page.wait_for_timeout(80)
                after=await coords(page)
                assert visible(after['black'],view[1]) and visible(after['panic'],view[1]),after
        else:
            assert all(visible(v,view[1]) for v in main.values()),main
            # Actual first-screen cut / return interactions in Demo (no live leases).
            await page.locator('#take').click()
            await expect(page.locator('#message')).to_contain_text('模拟上屏')
            await page.locator('#back').click()
            await expect(page.locator('#message')).to_contain_text('已回切')
            assert await page.evaluate('scrollY')==0
        assert s.writes==[],s.writes
    finally:
        await cleanup(s)
async def pointer(page, selector):
    box=await page.locator(selector).bounding_box()
    assert box,selector
    await page.mouse.move(box['x']+box['width']/2,box['y']+box['height']/2)
async def hold(page, fixture, previous):
    await pointer(page,'#panic')
    await page.mouse.down()
    async def wait_write():
        while fixture.writes==previous:
            await asyncio.sleep(.025)
    await asyncio.wait_for(wait_write(),2)
    assert fixture.writes==previous+['panic'],fixture.writes
    await page.mouse.up()
    await page.wait_for_timeout(150)
    assert fixture.writes==previous+['panic'],fixture.writes

async def live(browser,view):
    s=Fixture(owner='me',saved=True,live=True)
    try:
        page=await s.open(browser,view,entry=g.DEFAULT_ENTRY)
        await expect(page.locator('#guideMode')).to_have_text('会议进行中')
        interrupt=page.locator('#guideInterrupt')
        await expect(interrupt).to_be_enabled()
        assert await interrupt.evaluate("p=>!!p.closest('.dg-head-tools')")
        assert await page.locator('#directorGuide #panic').count()==0
        await page.locator('#guideDetailTitle').click()
        await page.locator('#guideAdvanced').click()
        await expect(page.locator('#guideAdvanced')).to_have_text('返回会议进行中')
        panic=page.locator('#panic')
        await expect(panic).to_be_visible()
        assert await panic.evaluate("p=>p.parentElement.classList.contains('safety-actions')")
        await page.evaluate('window.__qaPanic=document.getElementById("panic");window.__qaHome=window.__qaPanic.parentElement;scrollTo(0,0)')
        m=await coords(page)
        before=list(s.writes)
        print(json.dumps({'engine':browser.browser_type.name,'phase':'owned-pro','viewport':view,'controls':m},ensure_ascii=False),flush=True)
        assert all(visible(v,view[1]) for v in m.values()),m
        await panic.click()
        await pointer(page,'#panic');await page.mouse.down();await page.wait_for_timeout(220);await page.mouse.up()
        assert s.writes==before,s.writes
        await hold(page,s,before)
        await expect(panic).to_have_text('恢复直播')
        await panic.click()
        await expect(panic).to_have_text('安全静音')
        assert s.writes==before+['panic','recover'],s.writes
        await page.locator('#guideAdvanced').click()
        await expect(interrupt).to_be_visible()
        assert await panic.evaluate("p=>p.parentElement.classList.contains('safety-actions')")
        if not await page.locator('#guideDetails').evaluate('d=>d.open'):
            await page.locator('#guideDetailTitle').click()
        await page.locator('#guideAdvanced').click()
        assert await panic.evaluate("p=>p.parentElement===window.__qaHome")
        assert await page.locator('#panic').count()==1
        assert s.writes==before+['panic','recover'],s.writes
        print(json.dumps({'engine':browser.browser_type.name,'phase':'hold-and-guide-return','viewport':view,'writes':s.writes},ensure_ascii=False),flush=True)
    finally:
        await cleanup(s)

async def main():
    async with async_playwright() as p:
        for engine in ('chromium','firefox'):
            br=await getattr(p,engine).launch(executable_path=os.environ['KUNYU_TEST_'+engine.upper()],
                                               args=['--no-sandbox'] if engine=='chromium' else [])
            for q in ('','?rehearsal=0'):
                await demo(br,True,(390,844),q)
                await demo(br,False,(390,844),q)
            for v in ((320,640),(320,568),(390,600),(430,932),(1440,900)):
                await demo(br,False,v,'')
            for v in ((320,640),(390,844)):
                await live(br,v)
            await br.close()
asyncio.run(main())
