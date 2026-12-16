"""Two real browser pages, isolated ShowState and converted slide assets; no venue access."""
import asyncio
import io
import json
import os
import shutil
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

# 文稿转换走 bwrap + LibreOffice + Poppler 的 Linux 沙箱；桌面没有 bwrap 时
# 上传按设计返回 422（不是崩），用例只在具备沙箱的机器上验真实转换。
CONVERTER_ONLY = unittest.skipUnless(shutil.which("bwrap"), "本机没有 bwrap：文稿转换只在 Linux/150 运行")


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
        rehearsal = patch.dict(os.environ, KUNYU_REHEARSAL_ROOT=str(path/'rehearsal'))
        rehearsal.start()
        self.addCleanup(rehearsal.stop)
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

    @CONVERTER_ONLY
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
        # 主持人名称已移到监视器标题栏，不能再压到画面和字幕上。
        await expect(p.locator('#programSource')).to_have_text('主持人开场')
        await expect(p.locator('#program b')).to_be_empty()
        await p.get_by_role('button',name='交给正式编导台').click()
        await p.locator("dialog.ma-confirm[open] [data-a=yes]").click()
        # console.html 现在跳转到新版编导台，文稿库随会话存储带过去。
        await p.wait_for_url('**/console-next.html?*remote=1*')
        # 首次交接必须在正式入口授权，不抢在异步弹窗前点被它遮住的按钮。
        await p.locator('#directorConsentAllow').click()
        await expect(p.locator('#rbLease')).to_contain_text('已接管')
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

    @CONVERTER_ONLY
    async def test_screen_type_deck_goes_to_stage_and_pages_from_console(self):
        p = await self.browser.new_page(viewport={'width': 1600, 'height': 1000})
        stage = await self.browser.new_page()
        await stage.goto(self.base + 'index.html?show_control=1')
        await p.goto(self.base + 'console-next.html?rehearsal=1')
        await p.locator('#rbAcquire').click()
        await expect(p.locator('#rbLease')).to_contain_text('已接管')
        # 画面类型直接选 PPT：在环节里上传 → 选页 → 应用待播 → 确认上屏。
        if await p.locator('#cuePictureSettings:not([open])').count():
            await p.locator('#cuePictureSettings > summary').click()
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

    async def test_prepared_slides_hide_template_role_but_keep_speaker(self):
        # 只测已备文稿，不替代上面两条经过真实 PDF 转换的链路。
        deck = dict(id='c'*32, title='年度战略发布', pages=2)
        root = deck_routes.ROOT / deck['id']
        root.mkdir(parents=True)
        (root/'meta.json').write_text(json.dumps(deck), encoding='utf-8')
        for page, color in enumerate(('red', 'blue'), 1):
            Image.new('RGB', (420, 260), color).save(root/f'{page}.jpg')

        def cue(key, owner, page):
            return dict(id=key, title='发言'+key, owner=owner, kind='human', minutes=5,
                        content='欢迎。', backup='', topic='', question='', backupQuestion='',
                        deck={**deck, 'startPage':page})

        plan = dict(schema='kunyu-kickoff-plan/1', cues=[
            cue('A', '致辞嘉宾（待填）', 1), cue('B', '李明（主讲）', 2)])
        stage = await self.browser.new_page()
        p = await self.browser.new_page(viewport={'width':390, 'height':844})
        await p.add_init_script(f"""if (window === top)
            sessionStorage.setItem('kunyu.demo.plan', JSON.stringify({json.dumps(plan)}))""")
        await stage.goto(self.base+'index.html?show_control=1')
        await p.goto(self.base+'console-next.html?rehearsal=1&remote=1&workspace=full')
        await p.locator('#directorConsentAllow').click()
        await expect(p.locator('#rbLease')).to_contain_text('已接管')
        slide = stage.locator('#stageDeckPage')
        for page, title in [(1, '年度战略发布'), (2, '李明（主讲） · 年度战略发布')]:
            if page == 2:
                await p.locator('[data-rundown-cue="B"] button').click()
            await expect(p.locator('#ops .deck-page-image')).to_have_attribute(
                'alt', f'年度战略发布 · 第 {page} 页')
            await p.locator('#apply').click()
            await p.wait_for_function("s=>document.querySelector('#preview.slides')?.style.backgroundImage.includes(s)",
                                      arg=f"{deck['id']}/{page}.jpg")
            if page == 1:
                await expect(slide).to_be_hidden()
            else:
                await expect(slide).to_have_attribute('alt','年度战略发布 · 第 1 页')
            await p.locator('#take').click()
            await expect(slide).to_be_visible()
            await expect(slide).to_have_attribute('alt', f'{title} · 第 {page} 页')
            await stage.wait_for_function("""s=>{const i=document.querySelector('#stageDeckPage');
                return i.src.endsWith(s)&&i.complete&&i.naturalWidth>0}""", arg=f"{deck['id']}/{page}.jpg")

    @CONVERTER_ONLY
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


    async def test_delete_library_deck_from_console(self):
        from aiohttp import ClientSession
        deck='a'*32;folder=deck_routes.ROOT/deck;folder.mkdir(parents=True)
        Image.new('RGB',(320,180),'red').save(folder/'1.jpg')
        (folder/'meta.json').write_text(json.dumps({
            'title':'报告','pages':1,'created_at':'2026-12-14T00:00:00Z'}),encoding='utf-8')
        p = await self.browser.new_page(viewport={'width':1280,'height':900})
        await p.add_init_script("""sessionStorage.setItem('kunyu.console.agenda',JSON.stringify({
          cues:[{id:'first',title:'开场'}]
        })); window.confirm=()=>true""")
        await p.goto(self.base+'console-next.html')
        await p.locator('[data-tab=materials]').click()
        await expect(p.locator('#list .deck-file')).to_have_count(1)
        await p.locator('#list .doc-delete').click()
        await expect(p.locator('#list .deck-file')).to_have_count(0)
        await expect(p.get_by_text('已删除《报告》')).to_be_visible()
        async with ClientSession() as client:
            async with client.get(self.base+'api/show/decks') as res:
                self.assertEqual((await res.json())['decks'], [])

    async def test_reject_bad_file(self):
        from aiohttp import ClientSession, FormData
        async with ClientSession() as client:
            form=FormData()
            form.add_field('file', b'not a pdf',filename='bad.pdf')
            async with client.post(self.base+'api/show/decks',data=form) as res:
                self.assertEqual(res.status,422)
        self.assertFalse(list(deck_routes.ROOT.glob('*/meta.json')))


class SandboxArchTest(unittest.TestCase):
    """#440: 桌面根本没有 os.uname；沙箱多架构串必须在 Windows 上也能算出来。"""

    def test_linux_arch_never_depends_on_os_uname(self):
        with patch.object(deck_routes.platform, "machine", return_value="x86_64"):
            self.assertEqual(deck_routes._linux_arch(), "x86_64-linux-gnu")
        with patch.object(deck_routes.platform, "machine", return_value=""):
            self.assertEqual(deck_routes._linux_arch(), "unknown-linux-gnu")
        real = deck_routes._linux_arch()
        self.assertIsInstance(real, str)
        self.assertTrue(real.endswith("-linux-gnu") and len(real) > len("-linux-gnu"))
