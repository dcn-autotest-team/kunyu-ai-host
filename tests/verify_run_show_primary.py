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

    async def test_reply_lost_after_commit_only_reads_back(self):
        await self.exercise(False, 'reply_lost')

    async def test_reply_lost_while_host_status_unavailable_stays_read_only(self):
        await self.exercise(False, 'read_unavailable')

    async def test_stage_replaced_during_decode_needs_manual_retry(self):
        await self.exercise(False, 'stage_refresh')

    async def test_reply_wrong_plan_version_is_not_a_receipt(self):
        await self.exercise(False, 'wrong_plan')

    async def test_late_ack_on_replaced_stage_needs_manual_retry(self):
        await self.exercise(False, 'late_ack')

    async def test_first_bad_slide_retries_only_on_explicit_take(self):
        await self.exercise(False, 'broken_once')

    async def test_desk_refresh_during_decode_never_reposts(self):
        await self.exercise(False, 'desk_refresh')

    async def test_desk_refresh_after_commit_never_reposts(self):
        await self.exercise(False, 'after_commit')

    async def exercise(self, broken_deck, fault=''):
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

            slides=[];held_acks=[];completed=asyncio.Event();deliver=asyncio.Event()
            confirm=show_routes.StageBridge.confirm_output

            def ack(bridge,ws,revision):
                if fault=='late_ack' and not replies:
                    held_acks.append((bridge,ws,revision))
                else:
                    confirm(bridge,ws,revision)

            @web.middleware
            async def observe(req,handler):
                if req.path=='/api/show/rundown/advance':
                    try:
                        resp=await handler(req)
                        replies.append((resp.status,json.loads(resp.text)))
                    finally:
                        completed.set()  # TestServer can cancel a handler on reload.
                    if fault=='after_commit':
                        await deliver.wait()
                    if fault=='wrong_plan':
                        response=json.loads(resp.text)
                        response['data']['plan_version']+=1
                        return web.json_response(response)
                    return resp
                return await handler(req)

            async def host_status(req):
                if fault=='read_unavailable' and completed.is_set() and not deliver.is_set():
                    return web.Response(status=503)
                return web.json_response({'code':0,'data':{'brain':{
                   'state':brain.state,'current':brain.current,'standby':brain._standby,
                   'meeting_key':key,'agenda':brain.agenda}}})

            with patch.object(show_routes.StageBridge,'confirm_output',ack), \
                 patch.object(meeting_session,'live_context',return_value=(brain,db,key)), \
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
                                slides.append(route.request.url)
                                entered.set(); await release.wait()
                                if broken_deck or (fault=='broken_once' and len(slides)==1):
                                    await route.fulfill(status=200,content_type='image/jpeg',body=b'not-a-decodable-image')
                                    return
                            if route.request.url.startswith(base): await route.continue_()
                            else: await route.abort()
                        desk.on('request',lambda r: sent.append(r.post_data_json) if r.url.endswith('/api/show/rundown/advance') else None)
                        await stage.route('**/*',image_gate)
                        if fault in ('reply_lost','read_unavailable'):
                            async def lose_response(route):
                                response=await route.fetch()
                                self.assertEqual(response.status,200)
                                await route.abort('failed')
                            await desk.route('**/api/show/rundown/advance',lose_response)
                        await stage.goto(base+'index.html?show_control=1')
                        await desk.goto(base+'console-next.html?rehearsal=1&remote=1&workspace=full')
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
                        note=desk.locator('.director-agenda [data-v=notice]')
                        mark=desk.locator('[data-rundown-cue=cue-02] .rundown-cue-mark')
                        if fault=='stage_refresh':
                            old_primary=app[show_routes.SHOW_STAGE].stage_ws
                            await stage.reload(wait_until='domcontentloaded')
                        if fault=='desk_refresh':
                            await desk.reload(wait_until='domcontentloaded')
                        release.set()
                        if fault:
                            await asyncio.wait_for(completed.wait(),7)
                        if fault=='after_commit':
                            await desk.reload(wait_until='domcontentloaded')
                            deliver.set()
                        if fault in ('desk_refresh','after_commit'):
                            await expect(note).to_contain_text('核对',timeout=9000)
                            await expect(current).to_contain_text(cues[brain.current]['title'])
                            self.assertEqual(len(sent),1)
                            self.assertEqual(brain._say_queue.qsize(),brain.current)
                            if fault=='after_commit':
                                self.assertEqual(brain.current,1)
                            return
                        if broken_deck or fault in ('broken_once','late_ack','stage_refresh'):
                            await expect(desk.locator('.director-agenda [data-v=notice]')).to_contain_text('未确认',timeout=7000)
                            self.assertEqual(len(replies),1)
                            self.assertGreaterEqual(replies[0][0],400)
                            self.assertFalse(replies[0][1]['data']['stage_confirmed'])
                            self.assertFalse(replies[0][1]['data']['advanced'])
                            self.assertEqual(brain.current,0);self.assertTrue(brain._say_queue.empty())
                            await expect(mark).to_have_text('大屏未确认')
                            if broken_deck:
                                self.assertFalse(held_acks)
                                return
                            if fault=='late_ack':
                                self.assertEqual(len(held_acks),1)
                                bridge,old_ws,revision=held_acks[0]
                                await stage.reload()
                                await stage.wait_for_function("document.querySelector('#stageDeckPage')?.naturalWidth===160")
                                self.assertIsNot(bridge.stage_ws,old_ws)
                                confirm(bridge,old_ws,revision)
                                self.assertEqual(brain.current,0);self.assertTrue(brain._say_queue.empty())
                            elif fault=='stage_refresh':
                                await stage.wait_for_function("document.querySelector('#stageDeckPage')?.naturalWidth===160")
                                self.assertIsNot(app[show_routes.SHOW_STAGE].stage_ws,old_primary)
                                self.assertEqual(brain.current,0);self.assertTrue(brain._say_queue.empty())
                            else:
                                self.assertEqual(len(slides),1)
                                self.assertEqual(await stage.locator('#stageDeckPage').evaluate('s=>s.naturalWidth'),0)
                            self.assertEqual(len(sent),1)
                            await expect(nxt).to_be_enabled(timeout=8000)
                            await nxt.click()
                        img=stage.locator('#stageDeckPage')
                        async def check_slide():
                            await expect(img).to_be_visible()
                            await stage.wait_for_function("document.querySelector('#stageDeckPage')?.naturalWidth===160")
                            rgb=await img.evaluate("""img=>{const cv=document.createElement('canvas');cv.width=cv.height=1;
                              const ctx=cv.getContext('2d');ctx.drawImage(img,0,0,1,1);return [...ctx.getImageData(0,0,1,1).data]}""")
                            self.assertLess(rgb[0],20); self.assertGreater(rgb[2],220)
                        await check_slide()
                        if fault=='read_unavailable':
                            await expect(note).to_contain_text('主持进度未知',timeout=8000)
                            await expect(nxt).to_have_text('核对状态')
                            await nxt.click()
                            await expect(nxt).to_have_text('核对状态')
                            self.assertEqual(len(sent),1)
                            deliver.set()
                        await expect(current).to_contain_text(cues[1]['title'],timeout=10000)
                        self.assertEqual((brain.current,brain._say_queue.get_nowait()[0]),(1,cues[1]['content']))
                        self.assertTrue(brain._say_queue.empty())
                        if fault:
                            if fault in ('reply_lost','wrong_plan','read_unavailable'):
                                await expect(note).to_contain_text('不要重播')
                                await expect(note).to_contain_text('环节 02')
                                await expect(nxt).to_have_text('核对状态')
                                await nxt.click()
                                await expect(nxt).to_have_text('下一环节')
                                self.assertEqual(len(sent),1)
                                self.assertEqual(len(replies),1)
                            else:
                                self.assertEqual([r[0] for r in replies],[409,200])
                                self.assertEqual(len(sent),2)
                                await expect(mark).to_have_text('播出')
                                if fault=='broken_once':
                                    self.assertEqual(len(slides),2)
                                    self.assertNotEqual(slides[0],slides[1])
                            self.assertEqual(brain.current,1);self.assertTrue(brain._say_queue.empty())
                            return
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
                        release.set();deliver.set()
                        await browser.close()

if __name__=='__main__':
    unittest.main()
