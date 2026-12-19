"""#732: restore the template trigger on Cancel and Escape without loading a template."""
import argparse
import asyncio
import json
import os
from mimetypes import guess_type
from pathlib import Path
from urllib.parse import urlsplit
from playwright.async_api import async_playwright, expect

parser=argparse.ArgumentParser()
parser.add_argument('--observe',action='store_true',help='Print baseline focus without requiring the fix')
observe=parser.parse_args().observe
root=Path(os.getenv('KUNYU_TEST_WEB_ROOT',Path(__file__).resolve().parents[1]/'web'))
origin='http://127.0.0.1:7320'
tid='12345678-90ab-4cde-8f01-23456789abcd'
name='隔离测试模板'
cue='隔离模板环节'

async def run():
    async with async_playwright() as pw:
        exe=os.getenv('KUNYU_TEST_CHROMIUM')
        browser=await pw.chromium.launch(**({'executable_path':exe} if exe else {}))
        for w,h in ((320,640),(390,844),(1440,900)):
            page=await browser.new_page(viewport={'width':w,'height':h},has_touch=w<600)
            writes=[]
            gate=arrived=None
            async def reply(route):
                req=route.request
                url=urlsplit(req.url)
                if f'{url.scheme}://{url.netloc}'!=origin:
                    return await route.abort()
                path=url.path.removeprefix('/kunyu').lstrip('/')
                if req.method!='GET':
                    if (req.method,path)!=('POST','api/show/prewarm-agenda'):
                        writes.append((req.method,path))
                    return await route.fulfill(status=405)
                if path=='api/templates':
                    return await route.fulfill(json={'templates':[{'id':tid,'name':name,'item_count':1,'duration_minutes':5}]})
                if path=='api/templates/'+tid:
                    if arrived:
                        arrived.set()
                    if gate:
                        await gate.wait()
                    return await route.fulfill(json={'id':tid,'name':name,'agenda':[{'title':cue,'minutes':5,'goal':''}]})
                if path.startswith('api/'):
                    return await route.fulfill(json={'code':0,'data':{}})
                f=root/path
                if f.is_file():
                    return await route.fulfill(path=f,content_type=guess_type(f)[0] or 'application/octet-stream')
                return await route.fulfill(status=404)
            await page.route('**/*',reply)
            await page.goto(origin+'/kunyu/console-next.html?rehearsal=1&remote=1')
            await page.locator('#guideAdvanced').click()
            block=page.locator('#reuseMore')
            button=page.locator('#applyTemplate')
            dialog=page.locator('dialog.ma-confirm[open]')
            status=page.locator('#templateStatus')
            if not await block.evaluate('e=>e.open'):
                await block.locator('summary').click()
            await expect(button).to_be_enabled()

            async def open_with_unfocused_request():
                nonlocal gate,arrived
                gate=asyncio.Event()
                arrived=asyncio.Event()
                await button.click()
                await asyncio.wait_for(arrived.wait(),5)
                # Exercise the real dialog after the trigger loses focus while the GET is pending.
                await page.evaluate('document.activeElement.blur()')
                gate.set()
                await expect(dialog).to_contain_text(name)
                await expect(dialog.locator('[data-a=no]')).to_be_focused()
                gate=arrived=None

            for how in ('escape','cancel'):
                await open_with_unfocused_request()
                if how=='escape':
                    await page.keyboard.press('Escape')
                else:
                    await dialog.locator('[data-a=no]').click()
                await expect(dialog).to_have_count(0)
                active=await page.evaluate('document.activeElement.id || document.activeElement.tagName')
                await page.keyboard.press('Tab')
                next_id=await page.evaluate('document.activeElement.id || document.activeElement.tagName')
                print(json.dumps({'width':w,'dismiss':how,'focus':active,'tab':next_id},ensure_ascii=False))
                if not observe:
                    assert (active,next_id)==('applyTemplate','templateName'),(w,how,active,next_id)
                await expect(status).to_have_text('')
                await expect(page.locator('#list')).not_to_contain_text(cue)
            if await block.locator('summary').is_visible():
                await open_with_unfocused_request()
                await block.evaluate('e=>{e.open=false}')
                await page.keyboard.press('Escape')
                await expect(dialog).to_have_count(0)
                assert not await button.evaluate('e=>e===document.activeElement')
                assert not await block.evaluate('e=>e.open')
                await block.locator('summary').click()
            await open_with_unfocused_request()
            await dialog.locator('[data-a=yes]').click()
            await expect(status).to_contain_text('已载入模板')
            await expect(page.locator('#list')).to_contain_text(cue)
            assert not writes,writes
            await page.close()
        await browser.close()

asyncio.run(run())
