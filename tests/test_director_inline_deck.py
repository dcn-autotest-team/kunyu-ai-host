"""Actual Chromium render of the cue-scoped private deck editor, using synthetic assets only."""
import asyncio
import io
import os
import unittest
from pathlib import Path

from PIL import Image
from playwright.async_api import async_playwright, expect

SOURCE = Path(__file__).resolve().parents[1] / "web/assets/js/presentation-desk.js"
A, B = "a" * 32, "b" * 32
HTML = """
<meta charset="utf-8"><div id="list"></div><div id="editor"></div><p id="title"></p><button id="apply"></button><p id="hint"></p>
<script src="assets/js/presentation-desk.js"></script>
<script>
window.log=[];window.write=true;
window.mount=(run,cue)=>{
 const el=id=>document.getElementById(id);
 const cues=[{id:'one',title:'战略发布',deck:{id:'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa',title:'原稿',pages:3,startPage:2}},
             {id:'two',title:'问答'}];
 window.KunyuDecks.mount({list:el('list'),editor:el('editor'),title:el('title'),apply:el('apply'),hint:el('hint'),
   rundownId:run,cueId:cue,cues,inline:true,compact:true,preparedOnly:cue==='one',
   canStage:()=>window.write,isStaged:()=>false,stage:d=>log.push({run,cue,id:d.id,page:d.page})});
};
mount('run-A','one');
</script>
"""


class InlineDeckTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        pw = await async_playwright().start()
        self.addAsyncCleanup(pw.stop)
        browser = await pw.chromium.launch(
            executable_path=os.getenv('KUNYU_TEST_CHROMIUM') or None,
            args=['--no-sandbox'])
        self.addAsyncCleanup(browser.close)
        self.ctx = await browser.new_context(viewport={'width':390, 'height':844})
        self.page = await self.ctx.new_page()
        self.page.set_default_timeout(5500)
        self.upload_started, self.upload_finish = asyncio.Event(), asyncio.Event()
        self.upload_finish.set()
        self.fail_slide = False
        self.fail_upload = False

        async def route(r):
            path = r.request.url.split('preview.test',1)[-1]
            if path == '/kunyu/console.html':
                return await r.fulfill(content_type='text/html', body=HTML)
            if path.endswith('/presentation-desk.js'):
                return await r.fulfill(content_type='application/javascript',body=SOURCE.read_bytes())
            if path == '/kunyu/api/show/decks' and r.request.method=='GET':
                return await r.fulfill(json={'decks':[]})
            if path == '/kunyu/api/show/decks' and r.request.method=='POST':
                self.upload_started.set()
                await self.upload_finish.wait()
                if self.fail_upload:
                    return await r.fulfill(status=422,json={'message':'转换失败'})
                return await r.fulfill(status=201,json={'id':B,'pages':2,'title':'替换稿'})
            if path.startswith('/kunyu/api/show/decks/') and path.endswith('.jpg'):
                if self.fail_slide:
                    return await r.fulfill(status=404,body='')
                jpg = io.BytesIO()
                color = {1:'red',2:'blue',3:'green'}[int(path.split('/')[-1][0])]
                Image.new('RGB',(64,36),color=color).save(jpg,format='JPEG')
                return await r.fulfill(content_type='image/jpeg',body=jpg.getvalue())
            return await r.abort()
        await self.ctx.route('http://preview.test/**',route)
        await self.page.goto('http://preview.test/kunyu/console.html')

    async def pixels(self):
        return await self.page.locator('#editor img').evaluate("""n=>{
          let c=document.createElement('canvas');c.width=c.height=1;
          let ctx=c.getContext('2d');ctx.drawImage(n,0,0,1,1);return [...ctx.getImageData(0,0,1,1).data].slice(0,3);}""")

    async def test_private_flip_jump_then_explicit_stage(self):
        p=self.page; add=p.get_by_text('上传替换稿')
        await expect(add).to_be_hidden()
        await expect(p.locator('#apply')).to_be_enabled()
        self.assertGreater((await self.pixels())[2],235)
        await p.get_by_label('草稿下一页').click()
        await expect(p.locator('#apply')).to_be_enabled()
        self.assertGreater((await self.pixels())[1],110)
        await p.get_by_label('预览页码').select_option('1')
        await expect(p.get_by_label('草稿上一页')).to_be_disabled()
        await expect(p.locator('#apply')).to_be_enabled()
        self.assertGreater((await self.pixels())[0],235)
        self.assertEqual(await p.evaluate('window.log'),[])
        await p.locator('#apply').click()
        self.assertEqual(await p.evaluate('window.log'),[{'id':A,'cue':'one','run':'run-A','page':1}])

    async def test_replacing_file_preserves_programme_and_broken_upload(self):
        p=self.page;await p.locator('summary').click()
        await p.locator('[type=file]').set_input_files({'name':'新稿.pdf','mimeType':'application/pdf','buffer':b'fixture'})
        await expect(p.locator('summary')).to_contain_text('替换稿')
        await p.locator('summary').click()
        self.fail_upload=True
        await p.locator('[type=file]').set_input_files({'name':'坏稿.pdf','mimeType':'application/pdf','buffer':b'fixture'})
        await expect(p.get_by_role('status')).to_contain_text('转换失败')
        await expect(p.locator('summary')).to_contain_text('替换稿')
        await p.locator('summary').click()
        await p.get_by_label('本环节文稿').select_option('run-A:one:'+A)
        await expect(p.get_by_label('预览页码')).to_have_value('2')
        self.assertEqual(await p.evaluate('window.log'),[])

    async def test_late_upload_does_not_steal_same_cue_in_next_meeting(self):
        p=self.page
        self.upload_finish.clear()
        await p.locator('summary').click()
        await p.locator('[type=file]').set_input_files({'name':'原场.pdf','mimeType':'application/pdf','buffer':b'fixture'})
        await asyncio.wait_for(self.upload_started.wait(),5)
        await p.evaluate("mount('run-B','one')")
        self.upload_finish.set()
        await expect(p.locator('summary')).to_contain_text('原稿')
        await p.wait_for_function("JSON.parse(sessionStorage.getItem('kunyu.presentation-library.v1')||'[]').some(d=>d.rundownId==='run-A')")
        await expect(p.locator('summary')).to_contain_text('原稿')
        await p.locator('summary').click()
        await expect(p.get_by_label('本环节文稿')).to_have_count(0)
        self.assertEqual(await p.evaluate('window.log'),[])

    async def test_failed_page_and_lost_authority_cannot_stage(self):
        p=self.page;await expect(p.locator('#apply')).to_be_enabled()
        self.fail_slide=True
        await p.get_by_label('草稿下一页').click()
        await expect(p.get_by_role('status')).to_contain_text('未能加载')
        await expect(p.locator('#apply')).to_be_disabled()
        self.fail_slide=False
        await p.get_by_role('button',name='重试').click()
        await expect(p.locator('#apply')).to_be_enabled()
        # A stale button rendered just before loss of permission is fenced on click.
        await p.evaluate('window.write=false;document.querySelector("#apply").click()')
        await expect(p.locator('#apply')).to_be_disabled()
        self.assertEqual(await p.evaluate('window.log'),[])


if __name__ == '__main__':
    unittest.main()
