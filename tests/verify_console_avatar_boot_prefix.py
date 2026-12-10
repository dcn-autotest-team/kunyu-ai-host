"""All requests target loopback. Real director UI, show HTTP and stage WebSocket; stage ACK is synthetic, not rendered media.
Run with PYTHONPATH=. python tests/verify_console_avatar_boot_prefix.py [CHROMIUM_BIN optional].
"""
import asyncio, contextlib, os, pathlib, threading
from urllib.parse import urlsplit
from aiohttp import web, ClientSession, WSMsgType
from aiohttp.test_utils import TestServer
from playwright.async_api import async_playwright, expect
from server.show_routes import setup_show_routes
from deploy.relay.kunyu_path_proxy import Handler, ProxyConfig, ThreadingHTTPServer
import re
from unittest.mock import patch
from deploy.relay import kunyu_path_proxy as relaymod
ROOT=pathlib.Path(__file__).resolve().parents[1]
async def run(pw, flavor):
    with contextlib.ExitStack() as stack:
        app=web.Application(); state=setup_show_routes(app,state_path='',audit_path='')
        async def idle(req): return web.json_response({'code':0,'data':{'running':False}})
        app.router.add_get('/api/host/status',idle)
        app.router.add_static('/',ROOT/'web')
        async with TestServer(app) as up, ClientSession() as cs:
            endpoint=f'http://127.0.0.1:{up.port}'
            ws=await cs.ws_connect(endpoint+'/api/show/ws?role=stage&owner=synthetic&page=index.html&visible=1')
            await ws.send_json({'type':'hello','data':{'viewport':{'width':1280,'height':720,'visible':True}}})
            received=[]
            async def readstage():
                async for m in ws:
                    if m.type!=WSMsgType.TEXT: continue
                    j=m.json()
                    if j.get('type')=='command':
                        received.append(j.get('action'))
                        await ws.send_json({'type':'ack','id':j['id'],'ok':True,'effect_ms':1})
            read=asyncio.create_task(readstage())
            origin=endpoint;prefix=''
            if flavor!='direct':
                if flavor == 'legacy':
                    # Pre-#44 relay: the only change under test is relative path handling.
                    pattern = relaymod._PATH_RE.pattern
                    legacy = pattern.replace(rb'(?<!\.)', b'')
                    assert legacy != pattern
                    stack.enter_context(patch.object(relaymod, '_PATH_RE', re.compile(legacy,relaymod._PATH_RE.flags)))
                class Relay(relaymod.Handler):
                    config=relaymod.ProxyConfig('/kunyu',('127.0.0.1',up.port),('127.0.0.1',1),'fixture','local','http')
                    def log_message(self,fmt,*args): pass
                relay=stack.enter_context(relaymod.ThreadingHTTPServer(('127.0.0.1',0),Relay));relay.daemon_threads=True
                th=threading.Thread(target=relay.serve_forever,daemon=True);th.start()
                origin=f'http://127.0.0.1:{relay.server_port}';prefix='/kunyu'
            errors=[];assets=[];actions=[]
            async with await pw.chromium.launch(executable_path=os.environ.get('CHROMIUM_BIN'),args=['--disable-background-networking']) as browser:
                ctx=await browser.new_context(http_credentials={'username':'fixture','password':'local'},accept_downloads=False)
                page=await ctx.new_page(); page.set_default_timeout(4700)
                page.on('pageerror',lambda e:errors.append(str(e)))
                page.on('response',lambda r:assets.append((urlsplit(r.url).path,r.status)))
                page.on('request',lambda r:actions.append(r.post_data_json.get('action')) if r.method=='POST' and urlsplit(r.url).path.endswith('/api/show/command') else None)
                await page.goto(origin+prefix+'/console-next.html?rehearsal=1&remote=1')
                boot=await page.locator('body').evaluate("e=>typeof stageCoverAsset")
                await expect(page.locator('#takeoverConfirm')).to_be_visible()
                await page.locator('#takeoverConfirm').click()
                await expect(page.locator('#rbLease')).to_have_text('已接管')
                if await page.locator('#avatarLater').is_visible(): await page.locator('#avatarLater').click()
                await page.locator('[data-tab="sources"]').click()
                await page.locator('[data-source="avatar"]').click()
                link=page.locator('.avatar-link');await expect(link).to_be_visible()
                await link.get_by_role('button',name='连接画面',exact=True).click()
                await expect(link).to_contain_text('等待舞台')
                await expect(page.locator('#message')).to_contain_text('正在连接数字人画面')
                assert received==['avatar_start'],received
                assert actions.count('avatar_start')==1 and not any(x in actions for x in ['graphic_take','audio_set','say_text']),actions
                assert not errors,errors
                assert (prefix+'/assets/js/stage-cover-url.js',200) in assets and (prefix+'/assets/js/copy-assist.js',200) in assets
                print(flavor,boot,errors,actions,received,flush=True)
                await ctx.close()
            await ws.close();await read
            if flavor!='direct': await asyncio.to_thread(relay.shutdown);th.join()
async def main():
    async with async_playwright() as pw:
        for flavor in ('direct','legacy','current'):
            await run(pw,flavor)
if __name__=='__main__':asyncio.run(main())
