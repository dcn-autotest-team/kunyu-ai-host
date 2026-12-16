"""Real browser + ShowState; only director-private session REST is substituted by a contract fixture."""
import unittest
import uuid
from playwright.async_api import expect
from tests import test_console_rehearsal as base


class MeetingReturn(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = base.RehearsalAgainstRealState.asyncSetUp
    start_stage = base.RehearsalAgainstRealState.start_stage
    _stop_stage = base.RehearsalAgainstRealState._stop_stage

    async def state(self):
        return (await (await self.page.request.get(self.base+'/api/show/state')).json())['data']

    async def cmd(self, act, args):
        state = await self.state()
        payload = {'command_id':uuid.uuid4().hex, 'actor':'other-operator','action':act,'args':args,
                   'lease_id':self.lease,'expected_revision':state['revision']}
        r = await self.http.post(self.base+'/api/show/command',json=payload)
        self.assertEqual(r.status,200,await r.text())
        body=(await r.json())['data']
        if act=='lease_acquire': self.lease=body['lease_id']
        return body

    async def setup_data(self):
        await self.start_stage()
        self.addAsyncCleanup(self.stage_ws.close)
        await self.cmd('lease_acquire',{})
        rid='rundown-A'
        await self.cmd('graphic_preview',dict(id=self.deck_id,kind='deck',source='slides',layout='full',page=2,pages=2,
                        title='地区经营报告',text='地区经营报告',rundown_id=rid,cue_id='speaker'))
        await self.cmd('graphic_take',{})
        self.url=self.base+'/console-next.html?rehearsal=1&remote=1&workspace=full'
        await self.page.goto(self.base+'/console-next.html')
        plan=await self.page.evaluate("""id=>JSON.parse(KunyuKickoffCore.exportPlan([
         {...KunyuKickoffCore.template[0],id:'opening',title:'甲场主持',content:'甲场待审台本'},
         {...KunyuKickoffCore.template[1],id:'speaker',title:'甲场讲者',deck:{id,title:'地区经营报告',pages:2,startPage:1}}
        ]))""",self.deck_id)
        self.record={'meeting_key':'meeting-A','version':3,'rundown_id':rid,'plan':plan,'status':'active',
                     'program':{'scene':'avatar_live','rundown_id':rid,'cue_id':'speaker','deck_id':self.deck_id,'page':2}}
        self.writes=[]
        self.reads=0
        async def session(route):
            if route.request.method=='GET':
                self.reads+=1
                return await route.fulfill(json={'code':0,'data':self.record})
            self.writes.append((route.request.method,route.request.post_data_json))
            return await route.fulfill(status=409,json={'code':'conflict','message':'版本已变化'})
        await self.context.route('**/api/show/meeting-session',session)
        self.show_writes=[]
        self.context.on('request',lambda r:self.show_writes.append(r.url) if r.method!='GET' and '/api/show/command' in r.url else None)

    async def assert_restored(self, page):
        await expect(page.locator("#list")).to_contain_text("甲场讲者",timeout=2500)
        await expect(page.locator("[data-rundown-cue=speaker] .rundown-cue-mark")).to_have_attribute("data-mode","program",timeout=2500)
        self.assertEqual(await page.evaluate('rundownId'),'rundown-A')
        self.assertEqual(await page.evaluate("cues.find(c=>c.id==='speaker').deck.id"),self.deck_id)
        self.assertEqual(await page.evaluate("KunyuRehearsal.state.graphic.program.page"),2)
        self.assertIn('2',await page.locator('#pgNum').inner_text())
        self.assertFalse(await page.evaluate('KunyuRehearsal.status().writable'))

    async def test_force_reload_then_close_reopen(self):
        await self.setup_data()
        # Original tab already has the exact handoff; a refresh cannot verify reopening.
        workspace={'rundownId':'rundown-A','drafts':[],'selected':'cue:speaker','plan':__import__('json').dumps(self.record['plan'])}
        await self.page.evaluate("value=>sessionStorage.setItem('kunyu.demo.workspace',JSON.stringify(value))",workspace)
        await self.page.goto(self.url)
        await self.assert_restored(self.page)
        cdp=await self.context.new_cdp_session(self.page)
        await cdp.send('Page.reload',{'ignoreCache':True})
        await self.page.wait_for_load_state('load')
        await self.assert_restored(self.page)
        await self.page.close()
        self.page=await self.context.new_page()
        await self.page.goto(self.url)
        await self.assert_restored(self.page)
        self.assertGreaterEqual(self.reads,2)
        self.assertEqual(self.writes+self.show_writes,[])
        self.assertEqual((await self.state())['lease']['id'],self.lease)

    async def test_stale_other_show_cache_must_not_supply_same_cue(self):
        await self.setup_data()
        stale=__import__('copy').deepcopy(self.record['plan'])
        stale['cues'][1]['title']='乙场讲者：严禁混入'
        await self.page.evaluate("""plan=>sessionStorage.setItem('kunyu.demo.workspace',JSON.stringify(
         {rundownId:'rundown-B',drafts:[],selected:'cue:speaker',plan:JSON.stringify(plan)}))""",stale)
        await self.page.goto(self.url)
        await self.assert_restored(self.page)
        self.assertNotIn('乙场讲者',await self.page.locator('#list').inner_text())
        self.assertEqual(self.writes+self.show_writes,[])

    async def test_null_session_no_new_meeting_or_media(self):
        await self.setup_data()
        self.record=None
        await self.page.goto(self.url)
        await expect(self.page.locator("#rbLease")).to_contain_text("别人在控制")
        self.assertIn('示例节目单',await self.page.locator('#rundownSummary').inner_text())
        self.assertEqual(self.writes+self.show_writes,[])
        self.assertEqual((await self.state())['lease']['id'],self.lease)
