"""Isolated primary index + director, real WS/SQLite/host speech queue.
The schedule totals 180 min; manual transitions are accelerated (no three-hour soak).
The second page image is deliberately held: delivery alone must not advance the host.
No venue access, live ASR, generated TTS or claim of audible physical speakers.
Run: PYTHONPATH=. KUNYU_TEST_CHROMIUM=... python tests/verify_run_show_primary.py
"""
import asyncio
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import TestServer
from PIL import Image
from playwright.async_api import async_playwright, expect

from host.brain import MeetingHost
from host.minutes import director as records, store
from server import deck_routes, meeting_session, show_routes
from server.show_state import ShowState

ROOT=Path(__file__).resolve().parents[1]


class LiveCueReceipt(unittest.IsolatedAsyncioTestCase):
    async def test_take_only_after_decoded_slide_then_reload_same_and_continue(self):
        await self.exercise(False)

    async def test_broken_deck_bytes_do_not_advance_or_speak(self):
        await self.exercise(True)

    async def exercise(self, broken_deck):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);db=root/'run.db'
            key='qa-run-01';run='qa-rundown';deck='e'*32
            deckdir=root/'decks'/deck;deckdir.mkdir(parents=True)
            (deckdir/'meta.json').write_text(json.dumps({'title':'嘉宾报告','pages':2}))
            for i,color in enumerate(('red','blue'),1):
                Image.new('RGB',(160,90),color).save(deckdir/(str(i)+'.jpg'))
            duration=[5,20,15,25,10,25,15,25,15,15,4,6]
            cues=[dict(id='cue-%02d'%i,title='环节 %02d'%i,owner='编导',kind='human',minutes=m,
                       content='环节 %02d 串词'%i,backup='') for i,m in enumerate(duration,1)]
            cues[1]['deck']=dict(id=deck,title='嘉宾报告',pages=2,startPage=2)
            plan=dict(schema='kunyu-kickoff-plan/1',cues=cues)
            self.assertEqual(sum(duration),180)
            store.touch_meeting(key,'fixture-client',db_path=db)
            records.save_plan(db,key,0,run,records.clean_plan(plan),still_authorized=lambda:True)
            with patch('threading.Thread.start'),patch('host.brain.get_provider',None),patch('host.brain.MinutesEngine',None):
                brain=MeetingHost('qa-media',event={'rundown_id':run},agenda=cues)
            brain.state='discussing'
            brain._kb_prefetch_async=lambda:None
            brain._minutes_flush=lambda *args:None
            brain.snapshot_state_soon=lambda:None
            peripheral=[]
            brain._post=lambda endpoint,payload:peripheral.append((endpoint,payload))
            state=ShowState(state_path=str(root/'show.json'),audit_path=str(root/'audit.json'))
            sent=[];replies=[];entered=asyncio.Event(); release=asyncio.Event()

            @web.middleware
            async def observe(req,handler):
                if req.path=='/api/show/rundown/advance':
                    resp=await handler(req)
                    replies.append((resp.status,json.loads(resp.text)));return resp
                return await handler(req)

            async def host_status(req):
                return web.json_response({'code':0,'data':{'brain':{
                   'state':brain.state,'current':brain.current,'standby':brain._standby,
                   'meeting_key':key,'agenda':brain.agenda}}})

            with patch.object(meeting_session,'live_context',return_value=(brain,db,key)), \
                 patch.object(deck_routes,'ROOT',deckdir.parent), \
                 patch.dict(os.environ, KUNYU_REHEARSAL_ROOT=str(root/'rehearsal'),KUNYU_CONTROL_TOKEN='',EVENT_CONTROL_TOKEN=''):
                app=web.Application(middlewares=[observe])
                show_routes.setup_show_routes(app,state=state)
                app.router.add_get('/api/host/status',host_status)
                app.router.add_static('/',ROOT/'web')
                async with TestServer(app) as srv, async_playwright() as pw:
                    base=str(srv.make_url('/'))
                    browser=await pw.chromium.launch(executable_path=os.getenv('KUNYU_TEST_CHROMIUM'))
                    try:
                        stage=await browser.new_page();desk=await browser.new_page(viewport={'width':1440,'height':950})
                        async def image_gate(route):
                            if route.request.url.split('?')[0].endswith('/'+deck+'/2.jpg'):
                                entered.set(); await release.wait()
                                if broken_deck:
                                    await route.fulfill(status=200,content_type='image/jpeg',body=b'not-a-decodable-image')
                                    return
                            if route.request.url.startswith(base): await route.continue_()
                            else: await route.abort()
                        desk.on('request',lambda r: sent.append(r.post_data_json) if r.url.endswith('/api/show/rundown/advance') else None)
                        await stage.route('**/*',image_gate)
                        await stage.goto(base+'index.html?show_control=1')
                        await desk.goto(base+'console-next.html?rehearsal=1&remote=1')
                        await desk.locator('#directorConsentAllow').click(timeout=8000)
                        await expect(desk.locator('#rbLease')).to_contain_text('已接管')
                        current=desk.locator('.director-agenda [aria-current=step]')
                        nxt=desk.locator('.director-agenda [data-a=advance]')
                        await expect(current).to_contain_text(cues[0]['title'])
                        await expect(nxt).to_be_enabled(timeout=9000)
                        await nxt.click()
                        try: await asyncio.wait_for(entered.wait(),5)
                        except asyncio.TimeoutError:
                            self.fail('Primary deck request not observed: %r %r notice=%r stage=%r' %
                                (sent,replies,await desk.locator('.director-agenda [data-v=notice]').inner_text(),state.snapshot().get('stage')))
                        self.assertEqual(brain.current,0)
                        self.assertTrue(brain._say_queue.empty())
                        await expect(nxt).to_be_disabled()
                        await nxt.evaluate('(button)=>button.click()')
                        self.assertEqual(len(sent),1)
                        release.set()
                        if broken_deck:
                            await expect(desk.locator('.director-agenda [data-v=notice]')).to_contain_text('未确认',timeout=7000)
                            self.assertEqual(len(replies),1)
                            self.assertGreaterEqual(replies[0][0],400)
                            self.assertFalse(replies[0][1]['data']['stage_confirmed'])
                            self.assertFalse(replies[0][1]['data']['advanced'])
                            self.assertEqual(brain.current,0);self.assertTrue(brain._say_queue.empty())
                            return
                        img=stage.locator('#stageDeckPage')
                        async def check_slide():
                            await expect(img).to_be_visible()
                            await stage.wait_for_function("document.querySelector('#stageDeckPage')?.naturalWidth===160")
                            rgb=await img.evaluate("""img=>{const cv=document.createElement('canvas');cv.width=cv.height=1;
                              const ctx=cv.getContext('2d');ctx.drawImage(img,0,0,1,1);return [...ctx.getImageData(0,0,1,1).data]}""")
                            self.assertLess(rgb[0],20); self.assertGreater(rgb[2],220)
                        await check_slide()
                        await expect(current).to_contain_text(cues[1]['title'],timeout=10000)
                        self.assertEqual((brain.current,brain._say_queue.get_nowait()[0]),(1,cues[1]['content']))
                        self.assertTrue(brain._say_queue.empty())
                        self.assertTrue(replies[0][1]['data']['stage_confirmed'])
                        self.assertEqual(len(sent),1)
                        # A retried HTTP request may report the original receipt or demand review;
                        # neither is permission to repeat the announcement.
                        replay=await desk.request.post(base+'api/show/rundown/advance',data=sent[0])
                        self.assertIn(replay.status,(200,409));self.assertTrue(brain._say_queue.empty())
                        self.assertEqual(brain.current,1)
                        self.assertEqual(len(replies),2)
                        await stage.reload();await check_slide()
                        await desk.reload()
                        await expect(current).to_contain_text(cues[1]['title'],timeout=9000)
                        self.assertEqual(brain.current,1);self.assertTrue(brain._say_queue.empty())
                        self.assertEqual(len(sent),1)
                        # A manual standby holds the current cue and the visible slide.

                        brain.set_standby(True)
                        self.assertEqual(peripheral[-1][0],'/interrupt_talk')
                        await expect(nxt).to_be_disabled(timeout=8000)
                        await check_slide();self.assertEqual(brain.current,1)
                        brain.set_standby(False)
                        for i in range(2,len(cues)):
                            await expect(nxt).to_be_enabled(timeout=9000)
                            await nxt.click()
                            try: await expect(current).to_contain_text(cues[i]['title'],timeout=7000)
                            except AssertionError:
                                self.fail('Stalled at %s→%s; sent=%r replies=%r notice=%r, show revision=%s' %
                                    (i,i+1,sent,replies,await desk.locator('.director-agenda [data-v=notice]').inner_text(),state.snapshot()['revision']))
                            await expect(stage.locator('#showLowerThird')).to_contain_text(cues[i]['title'],timeout=5000)
                            self.assertEqual((brain.current,brain._say_queue.get_nowait()[0]),(i,cues[i]['content']))
                        self.assertEqual(len(sent),11)
                        self.assertEqual([r[0] for j,r in enumerate(replies) if j!=1],[200]*11)
                        await expect(nxt).to_be_disabled()
                        self.assertTrue(brain._say_queue.empty())
                    finally:
                        release.set()
                        await browser.close()

if __name__=='__main__':
    unittest.main()
