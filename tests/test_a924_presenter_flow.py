"""Isolated actual template → console → primary stage. Real page JS and ShowState;
synthetic video, stage transport and identity (no live venue, logged-in server or GPU)."""
import asyncio, json, mimetypes, os, tempfile, unittest
from pathlib import Path
from urllib.parse import urlsplit
from server.show_state import ShowCommandError, ShowState
try:
    from playwright.async_api import async_playwright
except ImportError:
    async_playwright = None

ROOT=Path(__file__).resolve().parents[1]

@unittest.skipUnless(async_playwright,'Playwright not installed')
class PresenterFlow(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        # Browser downloads may run outside page.route. Serve ONLY this test manifest on loopback.
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        from threading import Thread
        class PackHandler(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path!='/kunyu/assets/presenters/a924-glide-b.kunyu-presenter.json':
                    return self.send_error(404)
                data=(ROOT/'web/assets/presenters/a924-glide-b.kunyu-presenter.json').read_bytes()
                self.send_response(200);self.send_header('Content-Type','application/json')
                self.send_header('Content-Length',str(len(data)));self.end_headers();self.wfile.write(data)
            def log_message(self,*_):pass
        http=ThreadingHTTPServer(('127.0.0.1',0),PackHandler)
        Thread(target=http.serve_forever,daemon=True).start();self.addCleanup(http.server_close);self.addCleanup(http.shutdown)
        self.origin='http://127.0.0.1:'+str(http.server_port)
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.static=Path(os.getenv('A924_STATIC_ROOT') or ROOT/'web')
        self.state=ShowState(state_path='',audit_path='')
        self.ws=None;self.future=None;self.output={};self.sockets=[];self.commands=[];self.acks=[];self.posts=[];self.urls=[];self.stage_events=[]
        self.pw=await async_playwright().start();self.addAsyncCleanup(self.pw.stop)
        self.b=await self.pw.chromium.launch(executable_path=os.getenv('KUNYU_CHROMIUM') or None,args=['--no-sandbox','--autoplay-policy=no-user-gesture-required'])
        self.addAsyncCleanup(self.b.close)
        self.stage=await self.b.new_page(viewport={'width':1366,'height':768})
        self.console=await self.b.new_page(viewport={'width':1366,'height':900},accept_downloads=True)
        for page in [self.console,self.stage]:
            page.on('pageerror',lambda e:self.stage_events.append(str(e)))
            await page.add_init_script('''window.__counts={mic:0};
                if(navigator.mediaDevices?.getUserMedia){const fn=navigator.mediaDevices.getUserMedia.bind(navigator.mediaDevices);
                navigator.mediaDevices.getUserMedia=(...args)=>{__counts.mic++;return fn(...args)}}''')
            await page.route('**/*',self.route)
            page.set_default_timeout(6000)
        await self.stage.route_web_socket('**/*',self.socket)
    def socket(self,ws):
        self.sockets.append(ws.url)
        if urlsplit(ws.url).path!='/api/show/ws':ws.close();return
        self.ws=ws; self.state.set_stage_online(True)
        def incoming(text):
            msg=json.loads(text);kind=msg['type']
            if kind=='hello':
                ws.send(json.dumps({'type':'hello','data':{'state':self.state.snapshot()}}))
            elif kind=='status':self.state.update_stage_status(msg.get('data') or {})
            elif kind=='output_applied' and msg.get('revision') in self.output:
                f=self.output[msg['revision']]
                if not f.done():f.set_result(True)
            elif kind=='ack':
                self.acks.append(msg)
                if self.future and not self.future.done():self.future.set_result(msg)
        ws.on_message(incoming)
    @property
    def stage_ws(self):return self.ws
    def online(self):return self.ws is not None
    async def push_state(self,s):
        if self.ws:self.ws.send(json.dumps(dict(type='state',data=s)))
        return self.online()
    async def push_confirmed_output(self,s):
        revision=s['revision']; f=asyncio.get_running_loop().create_future();self.output[revision]=f
        self.ws.send(json.dumps(dict(type='state',data=s,confirm_output=True)))
        try:await asyncio.wait_for(f,2.5);return dict(stage_online=True,delivered=True,acked=True,error=None)
        except asyncio.TimeoutError:return dict(stage_online=True,delivered=True,acked=False,error='no visible output')
    async def send_command(self,action,args,revision):
        self.commands.append(action)
        self.future=asyncio.get_running_loop().create_future()
        self.ws.send(json.dumps(dict(type='command',id='cmd'+str(revision),action=action,args=args,revision=revision)))
        a=await asyncio.wait_for(self.future,3)
        return dict(stage_online=True,delivered=True,acked=a['ok'],result=a['result'],error=a['error'])
    async def route(self,r):
        u=urlsplit(r.request.url);path=u.path.removeprefix('/kunyu').lstrip('/');self.urls.append(path)
        if u.netloc!=urlsplit(self.origin).netloc:return await r.abort()
        if path.endswith('.kunyu-presenter.json'):return await r.continue_()
        if path=='api/avatar':return await r.fulfill(json={'code':0,'data':{'avatars':[dict(avatar_id='tpl_t16',name='原真人',status='completed',in_use=True)],'procedural_presenters':[dict(id='a924-glide-b',name='鲲泰双翼',kind='procedural-stage')]}})
        if path=='api/show/state':return await r.fulfill(json={'code':0,'data':self.state.snapshot()})
        if path=='api/show/command':
            msg=r.request.post_data_json;self.posts.append(msg['action'])
            try:d=await self.state.execute(msg,deliver=self)
            except ShowCommandError as exc:return await r.fulfill(status=exc.status,json=dict(code=exc.code,msg=str(exc)))
            return await r.fulfill(json={'code':0,'data':d})
        if path.startswith('api/show/decks/') and path.endswith('.jpg'):
            from io import BytesIO
            from PIL import Image
            stream=BytesIO();Image.new('RGB',(640,360),'#aa5522').save(stream,format='JPEG')
            return await r.fulfill(body=stream.getvalue(),content_type='image/jpeg')
        if r.request.method=='POST':self.posts.append(path)
        for base in (ROOT/'web',self.static):
            full=base/path
            if full.is_file():
                typ=mimetypes.guess_type(full)[0] or 'application/octet-stream'
                if typ.startswith('text/') or typ.endswith('javascript'):typ+='; charset=utf-8'
                return await r.fulfill(path=full,content_type=typ)
        return await r.fulfill(status=404,json={'code':404})
    async def wait(self,page,expr,timeout=6):
        # Browser's CSP stays enabled. Poll via DevTools; no in-page eval or unsafe-eval.
        for _ in range(timeout*20):
            if await page.evaluate(expr): return
            await asyncio.sleep(.05)
        self.fail('Timed out: '+expr+'; commands='+repr(self.posts)+'; ACKs='+repr(self.acks)+'; page errors='+repr(self.stage_events))
    async def evidence(self,page,label):
        out=os.getenv('A924_EVIDENCE_DIR')
        if out:
            Path(out).mkdir(parents=True,exist_ok=True)
            await page.screenshot(path=str(Path(out)/(label+'.png')))
    async def boot_stage(self):
        stage=self.stage
        await stage.goto(self.origin+'/kunyu/index.html?show_control=1&operator=1&program_output=1')
        await self.wait(stage,'window.ShowAgent && window.KunyuStagePresenter')
        await stage.evaluate("""async()=>{ const c=document.createElement('canvas'); c.width=640;c.height=360;
        const g=c.getContext('2d');window.fixtureFeed=c.captureStream(25);let n=0;
        setInterval(()=>{g.fillStyle='#186629';g.fillRect(0,0,640,360);g.fillStyle='#fff';g.fillText('真人占位：'+(++n),15,45)},38);
        const v=document.querySelector('#video');v.srcObject=fixtureFeed;document.querySelector('#bigscreenVideo').srcObject=fixtureFeed;
        connState='connected';sessionid='synthetic-sid';_remoteVideoStream=fixtureFeed;drivingState='live';
        document.querySelector('#videoFrame').classList.add('is-live');setVideoEmpty('');document.querySelector('#bigscreenEmpty').style.display='none';
        await v.play();setInterval(visibleStageVideoStalled,80);}""")
        await self.wait(stage,'stagePresentedFrameAgeMs()!==null')
        original=await stage.evaluate('fixtureFeed.getVideoTracks()[0].id')
        self.state._avatar['desired']='connected'  # start test with an already established host media session
        await stage.wait_for_timeout(2100)
        self.assertEqual(self.state.snapshot()['avatar']['conn'],'connected')
        return original
    async def test_actual_nav_import_take_and_restore(self):
        stage,desk=self.stage,self.console
        original=await self.boot_stage()
        await desk.goto(self.origin+'/kunyu/templates.html')
        async with desk.expect_download() as finding:await desk.get_by_role('link',name='下载形象包').click()
        download=await finding.value; package=Path(self.tmp.name)/download.suggested_filename
        await download.save_as(package);self.assertEqual(json.loads(package.read_text())['presenter'],'a924-glide-b')
        await desk.get_by_role('link',name='在编导台选择').click()
        await desk.wait_for_url('**/console-next.html?**')
        self.assertIn('remote=1',desk.url)
        await desk.locator('#stagePresenterChoice').wait_for()
        skip=desk.locator('#directorConsentSkip')
        if await skip.is_visible():await skip.click()
        await desk.locator('#hostLibrary input[type=file]').set_input_files(str(package))
        await self.wait(desk,"document.querySelector('#stagePresenterChoice').value==='a924-glide-b'")
        self.assertFalse(await desk.evaluate('KunyuRehearsal.status().writable'))
        confirm=desk.get_by_role('button',name='确认切换',exact=True)
        self.assertTrue(await confirm.is_disabled());self.assertNotIn('presenter_set',self.posts)
        await desk.locator('#stagePresenterChoice').scroll_into_view_if_needed();await self.evidence(desk,'01-draft-import')
        counts=await stage.evaluate('({...__counts})')
        # Explicit acquisition on the real console. No media permission/connection is obtained by importing.
        await desk.locator('#rbAcquire').click()
        await self.wait(desk,'KunyuRehearsal.status().writable')
        await confirm.click()
        await self.wait(stage,"KunyuStagePresenter.ready('a924-glide-b')")
        await self.wait(desk,"KunyuRehearsal.state.display.presenter==='a924-glide-b'")
        self.assertEqual(self.acks[-1]['result'],{'applied':True,'presenter':'a924-glide-b'})
        await stage.evaluate("displaySubtitle({status:'start',text:'主持开始说话',source:'tts',_remote_speech_id:7})")
        await self.wait(stage,"document.querySelector('.a924-programme-plane')?.dataset.motion==='speaking'")
        await self.evidence(stage,'02-stage-speaking')
        await stage.evaluate("displaySubtitle({status:'end',text:'主持开始说话',source:'tts',_remote_speech_id:7})")
        await self.wait(stage,"document.querySelector('.a924-programme-plane')?.dataset.motion==='still'")
        self.assertIn('主持开始说话',await stage.locator('#captionAnnounce').text_content())
        # Use the real console command client, state machine, stage renderer and decoded-image ACK.
        await desk.evaluate("KunyuRehearsal.command('graphic_preview',{id:'a'.repeat(32),kind:'deck',layout:'full',title:'彩排资料',text:'资料',page:1,pages:1})")
        shown=await desk.evaluate("KunyuRehearsal.command('graphic_take',{})")
        self.assertFalse(shown['degraded'])
        await self.wait(stage,"!document.querySelector('#stageDeckPage').hidden && document.querySelector('#stageDeckPage').naturalWidth===640 && !document.querySelector('.a924-programme-plane')")
        await self.evidence(stage,'03-stage-slide')
        cleared=await desk.evaluate("KunyuRehearsal.command('graphic_clear',{target:'program'})")
        self.assertFalse(cleared['degraded'])
        await self.wait(stage,"KunyuStagePresenter.ready('a924-glide-b')")
        await desk.locator('#stagePresenterChoice').select_option('native');await confirm.click()
        await self.wait(desk,"!KunyuRehearsal.state.display.presenter")
        await self.wait(stage,"KunyuStagePresenter.ready('native')")
        self.assertEqual(self.acks[-1]['result'],{'applied':True,'presenter':'native'})
        self.assertEqual(await stage.evaluate('fixtureFeed.getVideoTracks()[0].id'),original)
        self.assertTrue(await stage.evaluate("video.srcObject===fixtureFeed && fixtureFeed.getVideoTracks()[0].readyState==='live' && sessionid==='synthetic-sid'"))
        await self.evidence(stage,'04-restored-track')
        self.assertEqual(await stage.evaluate('({...__counts})'),counts)
        self.assertEqual(counts,dict(mic=0))
        self.assertEqual(len(self.sockets),1)
        self.assertFalse(self.stage_events)
        self.assertEqual(self.posts.count('presenter_set'),2)
        for excluded in ['api/avatar/activate','avatar_start','avatar_stop','avatar_reconnect','offer']: self.assertNotIn(excluded,self.posts)

    async def fixture_lease(self):
        state=self.state
        lease=await state.execute(dict(action='lease_acquire',args={'ttl_sec':40},actor='fixture',command_id='lease'),deliver=self)
        await self.push_state(state.snapshot())
        return lease['lease_id']
    async def test_primary_orphaned_audition_expires_without_any_authoritative_write(self):
        await self.boot_stage();lease=await self.fixture_lease()
        # Simulate loss of all server frames after the primary completed its two-sided audition.
        # The server never commits the proposal. The local surface has its own finite expiry.
        message=dict(type='command',id='orphan',action='presenter_set',args=dict(lease_id=lease,presenter='a924-glide-b',attempt=1),revision=self.state.snapshot()['revision'])
        self.ws.send(json.dumps(message))
        await self.wait(self.stage,"KunyuStagePresenter.ready('a924-glide-b')")
        self.assertNotIn('presenter',self.state.snapshot()['display'])
        await self.wait(self.stage,"KunyuStagePresenter.ready('native')")
        self.assertTrue(any(a['id']=='orphan' and a['ok'] for a in self.acks))
        self.ws.send(json.dumps(dict(message,id='replay')))
        await asyncio.sleep(.2)
        self.assertTrue(any(a['id']=='replay' and not a['ok'] for a in self.acks))
        self.assertTrue(await self.stage.evaluate("KunyuStagePresenter.ready('native')"))
    async def test_reconnect_after_lost_receipt_rejects_old_command_and_never_replays_candidate(self):
        original_track=await self.boot_stage();lease=await self.fixture_lease()
        got=asyncio.Event();release=asyncio.Event();saved=[];lane=self.send_command
        async def drop_after_display(action,args,rev):
            real=await lane(action,args,rev);self.assertTrue(real['acked'])
            saved.append(dict(type='command',id='late',action=action,args=args,revision=rev))
            got.set();await release.wait()
            return dict(stage_online=False,delivered=True,acked=False,error='lost ACK')
        self.send_command=drop_after_display
        r=asyncio.create_task(self.state.execute(dict(action='presenter_set',args={'presenter':'a924-glide-b','confirm':True},
            command_id='try',lease_id=lease,expected_revision=self.state.snapshot()['revision']),deliver=self))
        await asyncio.wait_for(got.wait(),3)
        self.assertNotIn('presenter',self.state.snapshot()['display'])
        self.assertTrue(await self.stage.evaluate("KunyuStagePresenter.ready('a924-glide-b')"))
        old=self.ws;self.ws=None;self.state.set_stage_online(False);await old.close(code=1000,reason='fixture disconnect');release.set()
        self.assertTrue((await r)['degraded'])
        await self.wait(self.stage,"KunyuStagePresenter.ready('native')")
        for _ in range(100):
            if self.ws is not None and self.ws is not old:break
            await asyncio.sleep(.05)
        self.assertIsNotNone(self.ws);await asyncio.sleep(.15)
        self.ws.send(json.dumps(saved[0]));await asyncio.sleep(.2)
        self.assertTrue(any(a['id']=='late' and not a['ok'] for a in self.acks))
        self.assertNotIn('presenter',self.state.snapshot()['display'])
        self.assertTrue(await self.stage.evaluate("KunyuStagePresenter.ready('native')"))
        self.assertEqual(await self.stage.evaluate("fixtureFeed.getVideoTracks()[0].id"),original_track)

    async def test_select_retry_after_stage_receipt_loss_on_mobile(self):
        """A provisional native preview isn't proof the director succeeded in leaving wings."""
        track=await self.boot_stage()
        desk,stage=self.console,self.stage
        self.state.update_meeting({'running':True,'instance_id':'fixture-instance'})
        await desk.set_viewport_size(dict(width=390,height=844))
        await desk.goto(self.origin+'/kunyu/console-next.html?rehearsal=1&remote=1')
        await desk.locator('#directorConsentAllow').click()
        await self.wait(desk,'KunyuRehearsal.status().writable')
        await desk.locator('[data-source="avatar"]').click()
        await desk.locator('.host-choices button').first.click()
        choice=desk.locator('#stagePresenterChoice')
        apply=desk.get_by_role('button',name='确认切换',exact=True)
        upload=desk.get_by_role('button',name='导入形象包',exact=True)
        status=desk.locator('.host-surface-choice [role=status]')
        await choice.select_option('a924-glide-b')
        await apply.click()
        await self.wait(desk,"KunyuRehearsal.state.display.presenter==='a924-glide-b'")
        await self.wait(stage,"KunyuStagePresenter.ready('a924-glide-b')")
        sent,release=asyncio.Event(),asyncio.Event()
        lane=self.send_command
        async def lose_return_receipt(action,args,revision):
            actual=await lane(action,args,revision)
            self.assertEqual(actual['result'],dict(applied=True,presenter='native'))
            sent.set()
            await release.wait()
            return dict(stage_online=True,delivered=True,acked=False,error='lost ACK')
        self.send_command=lose_return_receipt
        await choice.select_option('native')
        await apply.click()
        try:
            await asyncio.wait_for(sent.wait(),3)
            self.assertTrue(await choice.is_disabled())
            self.assertTrue(await upload.is_disabled())
            self.assertTrue(await apply.is_disabled())
            self.assertTrue(await stage.evaluate("KunyuStagePresenter.ready('native')"))
        finally:
            self.send_command=lane
            release.set()
        await self.wait(stage,"KunyuStagePresenter.ready('a924-glide-b')")
        await self.wait(desk,"!document.querySelector('.host-surface-choice button').disabled")
        self.assertEqual(await status.inner_text(),'切换未确认 · 播控仍选鲲泰双翼')
        self.assertNotIn('填写完整后可送入待播',await desk.locator('#applyHint').inner_text())
        self.assertEqual(await choice.locator('option:checked').inner_text(),'真人')
        self.assertTrue(await upload.is_enabled())
        self.assertNotIn('可上屏',await desk.locator('#hostLibrary').inner_text())
        self.assertEqual(self.posts.count('presenter_set'),2)
        await self.evidence(desk,'mobile-failed-return')
        await apply.click()
        await self.wait(desk,'!KunyuRehearsal.state.display.presenter')
        await self.wait(stage,"KunyuStagePresenter.ready('native')")
        self.assertEqual(await status.inner_text(),'播控已选：真人')
        self.assertEqual(await stage.evaluate('fixtureFeed.getVideoTracks()[0].id'),track)
        self.assertEqual(self.posts.count('presenter_set'),3)
        self.assertEqual(len(self.sockets),1)
        # A connection loss is not a negative ACK. Do not assert either outcome or leak the browser error.
        async def lose_http(route):
            if route.request.post_data_json['action']=='presenter_set':
                return await route.abort('connectionreset')
            await route.fallback()
        await desk.route('**/api/show/command',lose_http)
        await choice.select_option('a924-glide-b')
        await apply.click()
        await self.wait(desk,"document.querySelector('.host-surface-choice [role=status]').textContent.includes('请先核对大屏')")
        self.assertEqual(await desk.locator('#message').text_content(),'切换未确认，请先核对大屏')
        self.assertTrue(await stage.evaluate("KunyuStagePresenter.ready('native')"))
        self.assertTrue(await apply.is_enabled())
        self.assertEqual(self.posts.count('presenter_set'),3)
        for forbidden in ('api/avatar/activate','avatar_start','avatar_stop','avatar_reconnect','offer'):
            self.assertNotIn(forbidden,self.posts)
        self.assertFalse(self.stage_events)


    async def test_late_import_cannot_replace_a_later_manual_choice(self):
        desk=self.console
        await desk.goto(self.origin+'/kunyu/console-next.html?rehearsal=1&remote=1')
        await desk.locator('#directorConsentSkip').click()
        await desk.locator('[data-source="avatar"]').click()
        await desk.locator('.host-choices button').first.click()
        choice=desk.locator('#stagePresenterChoice')
        await choice.wait_for()
        await desk.evaluate('''() => {
            const read=File.prototype.text;
            File.prototype.text=async function(){
                const text=await read.call(this);
                await new Promise(resolve=>{window.allowFileRead=resolve});
                return text;
            };
        }''')
        manifest=ROOT/'web/assets/presenters/a924-glide-b.kunyu-presenter.json'
        await desk.locator('#hostLibrary input[type=file]').set_input_files(str(manifest))
        await self.wait(desk,"typeof allowFileRead==='function'")
        await choice.select_option('a924-glide-b')
        await choice.select_option('native')
        await desk.evaluate("async()=>{allowFileRead();await new Promise(r=>setTimeout(r,0))}")
        self.assertEqual(await choice.input_value(),'native')
        self.assertNotIn('presenter_set',self.posts)
        self.assertFalse(self.stage_events)
