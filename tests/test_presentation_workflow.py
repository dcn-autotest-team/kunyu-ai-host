"""Two real browser pages, isolated ShowState and converted slide assets; no venue access."""
import asyncio
import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import TestServer
from PIL import Image
from playwright.async_api import async_playwright, expect
from server import deck_routes
from server.show_routes import setup_show_routes
from server.show_state import ShowState


def pdf():
    out = io.BytesIO()
    first, second = (Image.new('RGB',(420,260),c) for c in ('red','blue'))
    first.save(out,format='PDF',save_all=True,append_images=[second])
    return out.getvalue()


class PresentationTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name)
        patcher = patch.object(deck_routes, 'ROOT',path/'decks')
        patcher.start()
        self.addCleanup(patcher.stop)
        app = web.Application(client_max_size=40*1024**2)
        self.state = ShowState(state_path='',audit_path='')
        setup_show_routes(app,state=self.state)
        app.router.add_static('/',Path(__file__).resolve().parents[1]/'web')
        srv = TestServer(app)
        await srv.start_server()
        self.addAsyncCleanup(srv.close)
        self.base = str(srv.make_url('/'))
        pw = await async_playwright().start()
        self.addAsyncCleanup(pw.stop)
        self.browser = await pw.chromium.launch(args=['--no-sandbox'])
        self.addAsyncCleanup(self.browser.close)

    async def test_prepare_present_and_switch(self):
        ctx = await self.browser.new_context(viewport={'width':1440,'height':1000})
        p = await ctx.new_page()
        stage = await self.browser.new_page()
        await stage.goto(self.base+'index.html?show_control=1')
        await p.goto(self.base+'console-next.html')
        await p.locator('[data-tab=materials]').click()
        who = p.get_by_label('讲者姓名')
        await who.fill('甲')
        packet=lambda name: dict(name=name+'.pdf',mimeType='application/pdf',buffer=pdf())
        await p.locator('#list input[type=file]').set_input_files([packet('回顾'),packet('计划')])
        await expect(p.locator('.deck-file')).to_have_count(2,timeout=30000)
        await who.fill('乙')
        await p.locator('#list input[type=file]').set_input_files(packet('问答'))
        await expect(p.locator('.deck-file')).to_have_count(3,timeout=30000)
        await p.get_by_role('button',name='回顾 · 2 页').click()
        await p.get_by_label('预览页码').select_option('2')
        await p.locator('#apply').click()
        await expect(p.locator('#preview')).to_have_attribute('aria-label','回顾')
        await expect(p.locator('#program b')).to_have_text('主持人开场')
        p.on('dialog',lambda d:d.accept())
        await p.get_by_role('button',name='交给正式编导台').click()
        # console.html 现在跳转到新版编导台，文稿库随会话存储带过去。
        await p.wait_for_url(lambda url: 'console-next.html' in url)
        # 新版编导台进页时若播控空闲，会主动弹「接管并占用」询问。
        await p.locator('#takeoverConfirm').click()
        await expect(p.locator('#rbLease')).to_contain_text('已接管')
        # 接管后进页第二步会问数字人画面；这个用例只验证文稿，先选「先不连接」。
        if await p.locator('#avatarPrompt').is_visible():
            await p.locator('#avatarLater').click()
        await p.locator('[data-tab=materials]').click()
        await expect(p.locator('.deck-file')).to_have_count(3)
        await p.get_by_role('button',name='回顾 · 2 页').click()
        await p.get_by_label('预览页码').select_option('2')
        await p.locator('#apply').click()
        await p.locator('.deck-card button',has_text='文稿上屏').click()
        slide=stage.locator('#stageDeckPage')
        await expect(slide).to_be_visible()
        await expect(slide).to_have_attribute('alt','甲 · 回顾 · 第 2 页')
        await stage.wait_for_function('document.querySelector("#stageDeckPage").naturalWidth>0')
        await p.locator('.deck-card button',has_text='上一页').click()
        await expect(slide).to_have_attribute('alt','甲 · 回顾 · 第 1 页')
        await p.locator('.deck-card button',has_text='回切上份').click()
        await p.get_by_role('button',name='问答 · 2 页').click()
        await p.locator('#apply').click()
        await p.locator('.deck-card button',has_text='文稿上屏').click()
        await expect(slide).to_have_attribute('alt','乙 · 问答 · 第 1 页')
        await stage.reload()
        await expect(slide).to_be_visible(timeout=10000)
        await expect(slide).to_have_attribute('alt','乙 · 问答 · 第 1 页')

    async def test_screen_type_deck_goes_to_stage_and_pages_from_console(self):
        p = await self.browser.new_page(viewport={'width': 1600, 'height': 1000})
        stage = await self.browser.new_page()
        await stage.goto(self.base + 'index.html?show_control=1')
        await p.goto(self.base + 'console-next.html?rehearsal=1')
        await p.locator('#takeoverPrompt').wait_for(state='visible')
        await p.locator('#takeoverCancel').click()
        await p.locator('#rbAcquire').click()
        await expect(p.locator('#rbLease')).to_contain_text('已接管')
        # 接管后进页第二步会问数字人画面；这个用例只验证文稿，先选「先不连接」。
        if await p.locator('#avatarPrompt').is_visible():
            await p.locator('#avatarLater').click()
        # 画面类型直接选 PPT：在环节里上传 → 选页 → 应用待播 → 确认上屏。
        await p.locator('#kind').select_option('deck')
        await p.locator('.deck-card input[type=file]').set_input_files(
            dict(name='年度战略发布.pdf', mimeType='application/pdf', buffer=pdf()))
        await expect(p.locator('.deck-card .deck-file')).to_have_count(1, timeout=30000)
        await p.locator('.deck-card .deck-file').first.click()
        await expect(p.locator('#apply')).to_be_enabled()
        await p.locator('#apply').click()
        await p.locator('#take').click()
        slide = stage.locator('#stageDeckPage')
        await expect(slide).to_be_visible()
        await expect(slide).to_have_attribute('alt', '年度战略发布 · 第 1 页')
        await stage.wait_for_function('document.querySelector("#stageDeckPage").naturalWidth>0')
        # 后台翻页：编导台播出条改 program page，大屏跟随同一页。
        await p.locator('#pgNext').click()
        await expect(slide).to_have_attribute('alt', '年度战略发布 · 第 2 页')

    async def test_upload_from_empty_cue(self):
        p = await self.browser.new_page(viewport={'width':390,'height':844})
        await p.add_init_script("""sessionStorage.setItem('kunyu.console.agenda',JSON.stringify({
          cues:[{id:'first',title:'开场'},{id:'second',title:'对谈'}]
        }))""")
        await p.goto(self.base+'console-legacy.html')
        first = p.locator('.deck-cue',has_text='开场')
        second = p.locator('.deck-cue',has_text='对谈')
        await first.click()
        await p.locator('#liveDeckLibrary input[type=file]').set_input_files(
            dict(name='报告.pdf',mimeType='application/pdf',buffer=pdf()))
        await expect(p.get_by_role('button',name='预览第 2 页')).to_be_visible()
        await second.click()
        await expect(p.locator('#deckDraft')).to_be_hidden()
        await expect(p.locator('#liveDeckLibrary .deck-file')).to_have_count(0)
        await first.click()
        await expect(p.locator('#liveDeckTitle')).to_have_text('报告')
        await expect(p.locator('#takeDeck')).to_be_disabled()

    async def test_reject_bad_file(self):
        from aiohttp import ClientSession, FormData
        async with ClientSession() as client:
            form=FormData()
            form.add_field('file', b'not a pdf',filename='bad.pdf')
            async with client.post(self.base+'api/show/decks',data=form) as res:
                self.assertEqual(res.status,422)
        self.assertFalse(list(deck_routes.ROOT.glob('*/meta.json')))
