"""隔离 Chromium：环节内的画面、口播、待播与观众大屏。无外网、无 PA。"""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import TestServer
from PIL import Image
from playwright.async_api import async_playwright, expect

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from server import deck_routes, show_routes
from server.show_state import ShowState


class UnifiedDirector(unittest.IsolatedAsyncioTestCase):
    async def test_direct_one_cue_without_switching_modes(self):
        commands, spoken, errors = [], [], []
        deck_id = 'd' * 32
        doc = dict(id=deck_id, title='讲者演示', pages=2, startPage=2)

        @web.middleware
        async def capture(request, handler):
            if request.path == '/api/show/command':
                commands.append((await request.json())['action'])
            return await handler(request)

        async def host_status(request):
            return web.json_response({'code':0, 'data':{'brain':{'state':'discussing'}}})

        async def host_speak(request):
            spoken.append((await request.json())['text'])
            return web.json_response({'code':0,'data':{}})

        def cue(id_, title, text, **extra):
            return dict(id=id_, title=title, owner='编导', kind='human', minutes=3,
                        content=text, backup='', topic='', question='', backupQuestion='', **extra)
        plan = json.dumps(dict(schema='kunyu-kickoff-plan/1', cues=[
            cue('cue-card','嘉宾介绍','欢迎来到会场。'), cue('cue-deck','项目演示','还有两分钟。',deck=doc)]))

        with tempfile.TemporaryDirectory() as temp, patch.object(deck_routes, 'ROOT', Path(temp)), \
             patch.object(show_routes, 'MEETING_WATCH_SEC', 3600):
            asset = Path(temp) / deck_id
            asset.mkdir()
            (asset/'meta.json').write_text(json.dumps({'title':doc['title'],'pages':2}))
            for i, color in enumerate(('red','blue'), 1):
                Image.new('RGB',(100,56),color).save(asset/f'{i}.jpg')
            app = web.Application(middlewares=[capture])
            show_routes.setup_show_routes(app,state=ShowState(state_path='',audit_path=''))
            app.router.add_get('/api/host/status',host_status)
            app.router.add_post('/api/host/speak',host_speak)
            app.router.add_static('/', ROOT/'web')
            async with TestServer(app) as srv, async_playwright() as pw:
                browser = await pw.chromium.launch(executable_path=os.environ.get('KUNYU_TEST_CHROMIUM'))
                stage = await browser.new_page()
                desk = await browser.new_page(viewport={'width':1440,'height':900})
                desk.on('pageerror',lambda e: errors.append(str(e)))
                await desk.add_init_script('if(window.top===window)sessionStorage.setItem("kunyu.demo.plan",'+json.dumps(plan)+')')
                await stage.goto(str(srv.make_url('/index.html?show_control=1')))
                await desk.goto(str(srv.make_url('/console-next.html?rehearsal=1&remote=1&workspace=full')))
                # 正式入口先明确选择仅查看，再检验独立的手动接管和上屏链路。
                await desk.locator('#directorConsentSkip').click()
                await expect(desk.locator('#say')).to_be_disabled()
                # 正式运行单先展示定稿；只有显式修改才打开同屏编辑器。
                await expect(desk.locator('#cueMaterials')).to_contain_text('已定物料 · 标题卡')
                await expect(desk.locator('#copy')).to_be_hidden()
                await expect(desk.locator('#speech')).not_to_be_editable()
                await desk.get_by_role('button', name='修改本环节').click()
                await expect(desk.locator('#copy')).to_be_visible()
                await expect(desk.locator('#speech')).to_be_editable()
                await expect(desk.locator('#say')).to_be_disabled()
                await expect(desk.locator('#apply')).to_be_disabled()
                await expect(desk.locator('#speech')).to_be_visible(timeout=1500)
                await desk.locator('#rbAcquire').click()
                await expect(desk.locator('#rbLease')).to_contain_text('已接管')
                if await desk.locator('#avatarPrompt').is_visible():
                    await desk.locator('#avatarLater').click()
                await desk.locator('#copy').fill('嘉宾登场')
                await desk.locator('#speech').fill('欢迎嘉宾。')
                await expect(desk.locator('#visual #apply')).to_be_enabled()
                await expect(desk.locator('#voice #say')).to_be_enabled()
                visual, voice = [await desk.locator(x).bounding_box() for x in ('#visual','#voice')]
                # 同一预览卡内先台词、后画面；PPT 环节则演示稿在前，均不可互相覆盖。
                self.assertEqual(await desk.locator('.da-editor #edit > :is(#visual,#voice)').count(),2)
                self.assertAlmostEqual(voice['x'],visual['x'],delta=1)
                self.assertGreaterEqual(visual['y'],voice['y']+voice['height'])
                self.assertFalse({'take','preview_set','say_text','graphic_take','graphic_preview'} & set(commands))
                self.assertEqual(spoken,[])
                await desk.locator('#apply').click()
                await expect(desk.locator('#preview')).to_contain_text('嘉宾登场')
                await expect(stage.locator('#showLowerThird')).to_be_hidden()
                self.assertIn('preview_set', commands)
                await desk.locator('#take').click()
                await expect(stage.locator('#showLowerThird')).to_be_visible()
                await expect(stage.locator('#showLowerThird')).to_contain_text('嘉宾登场')
                self.assertEqual(spoken,[])
                await desk.locator('[data-rundown-cue="cue-deck"] button').click()
                await expect(desk.locator('#ops .deck-page-image')).to_have_attribute('alt','讲者演示 · 第 2 页')
                await expect(desk.locator('#speech')).to_have_value('还有两分钟。')
                await expect(desk.locator('#speech')).to_be_visible()
                await desk.locator('#apply').click()
                await desk.wait_for_function("id=>document.querySelector('#preview.slides')?.style.backgroundImage.includes(id+'/2.jpg')",arg=deck_id)
                await expect(stage.locator('#stageDeckPage')).to_be_hidden()
                await desk.locator('#take').click()
                slide=stage.locator('#stageDeckPage')
                await expect(slide).to_have_attribute('alt','编导 · 讲者演示 · 第 2 页')
                await stage.wait_for_function("(()=>{const i=document.querySelector('#stageDeckPage');return !i.hidden&&i.complete&&i.naturalWidth>0})()")
                await desk.locator('#say').click()
                await expect(desk.locator('#message')).to_contain_text('已通过会议主持通道发送播报')
                self.assertEqual(spoken,['还有两分钟。'])
                await expect(slide).to_be_visible()
                await expect(slide).to_have_attribute('alt','编导 · 讲者演示 · 第 2 页')

                await desk.set_viewport_size({'width':390,'height':844})
                # 手机档默认折叠「全部环节」。从真实入口展开后，仍应是刚才的 PPT 和台词。
                await expect(desk.locator('#rundownFold')).not_to_have_attribute('open', '')
                await desk.locator('#rundownFoldTitle').click()
                await expect(desk.locator('#speech')).to_be_visible()
                await expect(desk.locator('#speech')).to_have_value('还有两分钟。')
                # 展开后的自动滚动可能落在两次 Playwright 读取之间，须在同一帧比较位置。
                visual,voice=await desk.evaluate("""() => ['visual','voice'].map(id=>{
                    const {y,height}=document.getElementById(id).getBoundingClientRect();
                    return {y,height};
                })""")
                self.assertGreaterEqual(voice['y']+1,visual['y']+visual['height'])
                self.assertTrue(await desk.evaluate('document.documentElement.scrollWidth<=innerWidth'))
                await desk.locator('[data-source="avatar"]').click()
                await expect(desk.locator('#edit')).to_be_hidden()
                await expect(desk.locator('#draftActions')).to_be_visible()
                await desk.locator('[data-tab="agenda"]').click()
                await expect(desk.locator('#speech')).to_be_visible()
                self.assertEqual(await desk.locator('#apply').count(),1)
                self.assertEqual(errors,[])
                await browser.close()

if __name__ == '__main__':
    unittest.main()
