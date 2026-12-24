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
        self.state._display['presenter']='native'
        self.ws=None;self.future=None;self.output={};self.sockets=[];self.commands=[];self.acks=[];self.posts=[];self.urls=[];self.stage_events=[]
        self.pw=await async_playwright().start();self.addAsyncCleanup(self.pw.stop)
        self.b=await self.pw.chromium.launch(executable_path=os.getenv('KUNYU_CHROMIUM') or None,args=['--no-sandbox','--autoplay-policy=no-user-gesture-required'])
        self.addAsyncCleanup(self.b.close)
        self.stage=await self.b.new_page(viewport={'width':1366,'height':768})
        self.console=await self.b.new_page(viewport={'width':1366,'height':900},accept_downloads=True)
        for page in [self.console,self.stage]:
            page.on('pageerror',lambda e:self.stage_events.append(str(e)))
            await page.context.add_init_script('''window.__counts={mic:0};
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
    async def test_fixed_cue_ack_uses_current_programme_video_with_theme_plane(self):
        self.state._display['presenter']='a924-glide-b'
        track=await self.boot_stage()
        lease=await self.fixture_lease()

        async def take(cue):
            return await self.state.execute(dict(
                action='rundown_take', actor='fixture', command_id='take-'+cue, lease_id=lease,
                expected_revision=self.state.snapshot()['revision'],
                args=dict(scene='avatar_live', data=dict(rundown_id='run-1', cue_id=cue))),
                deliver=self, internal=True)

        result=await take('progress')
        self.assertTrue(result['ack']['acked'],result['ack'])
        self.assertFalse(result['degraded'])
        self.assertEqual(await self.stage.locator('.a924-programme-plane').count(),1)
        self.assertEqual(await self.stage.evaluate("fixtureFeed.getVideoTracks()[0].id"),track)
        await self.stage.locator('#video').evaluate('v=>v.pause()')
        blocked=await take('summary')
        self.assertFalse(blocked['ack']['acked'])
        self.assertTrue(blocked['degraded'])
        self.assertFalse(self.stage_events)

    async def test_actual_nav_select_take_and_restore(self):
        stage,desk=self.stage,self.console
        original=await self.boot_stage()
        await desk.goto(self.origin+'/kunyu/templates.html')
        self.assertEqual(await desk.get_by_role('link',name='下载形象包').count(),0)
        await desk.get_by_role('link',name='打开编导台').click()
        await desk.wait_for_url('**/console-next.html?**')
        self.assertIn('remote=1',desk.url)
        await desk.locator('#stagePresenterChoice').wait_for()
        skip=desk.locator('#directorConsentSkip')
        if await skip.is_visible():await skip.click()
        await desk.locator('#stagePresenterChoice').select_option('a924-glide-b')
        await self.wait(desk,"document.querySelector('#stagePresenterChoice').value==='a924-glide-b'")
        self.assertFalse(await desk.evaluate('KunyuRehearsal.status().writable'))
        confirm=desk.get_by_role('button',name='确认切换',exact=True)
        self.assertTrue(await confirm.is_disabled());self.assertNotIn('presenter_set',self.posts)
        await desk.locator('#stagePresenterChoice').scroll_into_view_if_needed();await self.evidence(desk,'01-draft-choice')
        counts=await stage.evaluate('({...__counts})')
        # Explicit acquisition on the real console.
        await desk.locator('#rbAcquire').click()
        if await desk.locator('#directorConsentAllow').is_visible(): await desk.locator('#directorConsentAllow').click()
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
        await self.wait(desk,"KunyuRehearsal.state.display.presenter===`native`")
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
    async def test_same_revision_media_refresh_does_not_cancel_presenter_audition(self):
        self.state._display['presenter']='a924-glide-b'
        await self.boot_stage()
        lease=await self.fixture_lease()
        stage=self.stage
        await self.wait(stage,"KunyuStagePresenter.ready('a924-glide-b')")
        # Delay only the real GET's parsed payload until the wings canvas
        # detaches, before the browser paints the native trial. No fake ACK.
        await stage.evaluate("""() => {
            const fetchState=window.fetch;
            window.fetch=async function(...args){
                // The index also polls this URL for the closing card.
                if(!new Error().stack.includes('show-agent.js'))return fetchState.apply(this,args);
                const res=await fetchState.apply(this,args);
                if(!res.url.split('?')[0].endsWith('/api/show/state'))return res;
                window.fetch=fetchState;
                const snapshot=await res.json();
                res.json=()=>new Promise(resolve=>{
                    const observer=new MutationObserver(()=>{
                        if(document.querySelector('.a924-programme-plane'))return;
                        observer.disconnect();
                        window.addEventListener('kunyu-show-meeting-state',()=>window.refreshed=true,{once:true});
                        resolve(snapshot);
                    });
                    observer.observe(document.body,{childList:true,subtree:true});
                    window.responseReady=true;
                });
                return res;
            };
            ShowAgent.syncNow();
        }""")
        await self.wait(stage,"window.responseReady && KunyuStagePresenter.ready('a924-glide-b')")
        # Throttle real animation frames. Two slow draws fit the 1.4s
        # audition, but not repeated 120ms cancel-and-restart windows.
        await stage.evaluate("""() => {
            const raf=requestAnimationFrame.bind(window), cancel=cancelAnimationFrame.bind(window), tasks=new Map();
            window.requestAnimationFrame=fn=>{
                const task={};
                const id=-setTimeout(()=>{task.raf=raf(t=>{tasks.delete(id);fn(t)})},80);
                tasks.set(id,task);
                return id;
            };
            window.cancelAnimationFrame=id=>{
                const task=tasks.get(id);
                if(!task)return cancel(id);
                clearTimeout(-id);if(task.raf!=null)cancel(task.raf);tasks.delete(id);
            };
            window.restoreFrames=()=>{window.requestAnimationFrame=raf;window.cancelAnimationFrame=cancel};
        }""")
        self.ws.send(json.dumps(dict(type='command',id='audition',action='presenter_set',
            args=dict(lease_id=lease,presenter='native',attempt=1),revision=self.state.snapshot()['revision'])))
        await self.wait(stage,"window.refreshed===true")
        for _ in range(60):
            if self.acks:break
            await asyncio.sleep(.04)
        await stage.evaluate("restoreFrames()")
        self.assertEqual([(r['id'],r['ok']) for r in self.acks],[('audition',True)],self.acks)
        self.assertEqual(self.state.snapshot()['display']['presenter'],'a924-glide-b')
        await self.wait(stage,"KunyuStagePresenter.ready('a924-glide-b')")
        self.assertFalse(self.stage_events)


    async def test_brand_stays_until_the_prepared_host_is_committed(self):
        self.state._display['presenter']='a924-glide-b'
        await self.boot_stage()
        lease=await self.fixture_lease()
        async def command(action, args):
            return await self.state.execute(dict(action=action,args=args,actor='fixture',command_id=action,
                lease_id=lease,expected_revision=self.state.snapshot()['revision']),deliver=self)
        brand=await command('program_set',dict(scene='holding',data={'cover_id':'builtin-1'},confirm=True))
        self.assertTrue(brand['ack']['acked'])
        stage=self.stage
        await self.wait(stage,"document.querySelector('#guestStandby:not([hidden]) .show-standby-cover')?.naturalWidth>0")
        for _ in range(60):
            state=self.state.snapshot()
            if state['stage']['applied_revision']==state['revision']:break
            await asyncio.sleep(.05)
        await stage.evaluate("""()=>{
            window.coverChanges=0;
            new MutationObserver(()=>coverChanges++).observe(document.querySelector('#guestStandby'),
                {attributes:true,attributeFilter:['hidden']});
        }""")
        # Observe the actual Chromium receipt before ShowState commits. Never inject an ACK.
        send,seen=self.send_command,[]
        async def observe(action,args,revision):
            reply=await send(action,args,revision)
            seen.append((reply.get('result'),self.state.snapshot()['program']['scene'],
                         await stage.locator('#guestStandby').is_visible(),await stage.evaluate('coverChanges')))
            return reply
        self.send_command=observe
        result=await command('presenter_set',dict(presenter='native',confirm=True,take_preview=True,
            sessionid=state['avatar']['sessionid'],control_run=state['lease']['control_run'],
            meeting_instance=self.state.meeting_instance_id()))
        self.assertEqual(seen,[({'prepared':True,'presenter':'native'},'holding',True,0)],self.acks)
        self.assertTrue(result['ack']['acked'],self.acks)
        self.assertTrue(result['stage_result']['took_preview'])
        self.assertEqual(result['revision'],brand['revision']+1)
        self.assertEqual(result['state']['program']['scene'],'avatar_live')
        self.assertFalse(await stage.locator('#guestStandby').is_visible())
        self.assertTrue(await stage.evaluate("KunyuStagePresenter.ready('native')"))
        self.assertFalse(self.stage_events)

    async def test_primary_orphaned_audition_expires_without_any_authoritative_write(self):
        await self.boot_stage();lease=await self.fixture_lease()
        # Simulate loss of all server frames after the primary completed its two-sided audition.
        # The server never commits the proposal. The local surface has its own finite expiry.
        message=dict(type='command',id='orphan',action='presenter_set',args=dict(lease_id=lease,presenter='a924-glide-b',attempt=1),revision=self.state.snapshot()['revision'])
        self.ws.send(json.dumps(message))
        await self.wait(self.stage,"KunyuStagePresenter.ready('a924-glide-b')")
        self.assertEqual(self.state.snapshot()['display']['presenter'],'native')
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
        self.assertEqual(self.state.snapshot()['display']['presenter'],'native')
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
        self.assertEqual(self.state.snapshot()['display']['presenter'],'native')
        self.assertTrue(await self.stage.evaluate("KunyuStagePresenter.ready('native')"))
        self.assertEqual(await self.stage.evaluate("fixtureFeed.getVideoTracks()[0].id"),original_track)

    async def test_select_retry_after_stage_receipt_loss_on_mobile(self):
        """A provisional native preview isn't proof the director succeeded in leaving wings."""
        track=await self.boot_stage()
        desk,stage=self.console,self.stage
        self.state.update_meeting({'running':True,'instance_id':'fixture-instance'})
        await desk.set_viewport_size(dict(width=390,height=844))
        await desk.goto(self.origin+'/kunyu/console-next.html?rehearsal=1&remote=1&workspace=full')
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
            self.assertEqual(await upload.count(),0)
            self.assertTrue(await apply.is_disabled())
            self.assertTrue(await stage.evaluate("KunyuStagePresenter.ready('native')"))
        finally:
            self.send_command=lane
            release.set()
        await self.wait(stage,"KunyuStagePresenter.ready('a924-glide-b')")
        await self.wait(desk,"!document.querySelector('.host-surface-choice button').disabled")
        self.assertEqual(await status.inner_text(),'切换未确认 · 播控仍选T·AI·小泰')
        self.assertNotIn('填写完整后可送入待播',await desk.locator('#applyHint').inner_text())
        self.assertEqual(await choice.locator('option:checked').inner_text(),'真人')
        self.assertEqual(await upload.count(),0)
        self.assertNotIn('可上屏',await desk.locator('#hostLibrary').inner_text())
        self.assertEqual(self.posts.count('presenter_set'),2)
        await self.evidence(desk,'mobile-failed-return')
        await apply.click()
        await self.wait(desk,'KunyuRehearsal.state.display.presenter===`native`')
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


    async def test_default_wings_without_import_or_lease(self):
        self.state._display.pop('presenter')
        await self.boot_stage()
        await self.wait(self.stage,"KunyuStagePresenter.ready('a924-glide-b')")
        await self.stage.locator('.a924-programme-plane[data-tai]').wait_for()
        await self.evidence(self.stage,'default-wings')
        desk=self.console
        await desk.goto(self.origin+'/kunyu/console-next.html?rehearsal=1&remote=1&workspace=full')
        await desk.locator('#directorConsentSkip').click()
        await desk.locator('[data-source="avatar"]').click()
        choice=desk.locator('#stagePresenterChoice')
        await choice.wait_for()
        self.assertEqual(await choice.input_value(),'a924-glide-b')
        self.assertTrue(await desk.locator('.host-face').is_hidden())
        for area in ('program','preview'):
            self.assertIn('T·AI·小泰',await desk.locator('#'+area+'Source').inner_text())
            self.assertIn('a924-stage-poster',await desk.locator('#'+area).evaluate('n=>n.style.backgroundImage'))
        await desk.locator('#preview canvas[data-tai]').wait_for()
        self.assertEqual(await desk.get_by_role('button',name='导入形象包').count(),0)
        await self.evidence(desk,'default-console')
        self.assertNotIn('presenter_set',self.posts)
        self.assertFalse(self.stage_events)

    async def test_standalone_host_monitors_draw_default_wings(self):
        self.state._display.pop('presenter')
        page=self.console
        await page.add_init_script("RTCPeerConnection.prototype.createOffer=()=>new Promise(()=>{})")
        for path in ('host.html','index-en.html','index.html?show_control=0'):
            await page.goto(self.origin+'/kunyu/'+path)
            button=page.locator('#btnConnect' if path=='host.html' else '#btnStart')
            await button.click()
            await page.evaluate("""async host=>{
                const c=document.createElement('canvas');c.width=640;c.height=360;
                const g=c.getContext('2d');
                setInterval(()=>{g.fillStyle='green';g.fillRect(0,0,640,360)},40);
                const v=document.querySelector('#video');
                v.srcObject=c.captureStream(25);
                await v.play();
                if(host) watchFirstVideoFrame(v,frameGen);
                else if(document.getElementById('bigscreenVideo')){
                    _remoteVideoStream=v.srcObject;connState='connected';drivingState='opening';
                    _sawRemoteFrame=true;_answerAppliedAt=Date.now();markStageLive();
                }
            }""",path=='host.html')
            await self.wait(page,"window.KunyuStagePresenter?.ready('a924-glide-b')")
            await page.locator('.a924-programme-plane[data-tai]').wait_for()
            self.assertTrue(await page.locator('.a924-programme-plane').is_visible())
            await self.evidence(page,'monitor-'+path.split('.')[0])
        self.assertNotIn('presenter_set',self.posts)

    async def rehearsal_fixture(self):
        import io, wave
        from urllib.parse import parse_qs
        from server.rehearsal_plan import RehearsalPlanStore, PlanConflict
        self.plans=RehearsalPlanStore(self.tmp.name)
        self.plan_writes=[]
        async def plan(r):
            if r.request.method=='GET':
                key=parse_qs(urlsplit(r.request.url).query)['rundown_id'][0]
                rec=await self.plans.load(key)
                return await r.fulfill(json=dict(plan=rec,version=rec['version'] if rec else 0))
            msg=r.request.post_data_json
            self.plan_writes.append(msg)
            try:
                rec=await self.plans.save(**msg)
            except PlanConflict as conflict:
                return await r.fulfill(status=409,json=dict(current_version=conflict.current_version))
            await r.fulfill(json=dict(version=rec['version'],updated_at=rec['updated_at']))
        self.plan_route=plan
        await self.console.route('**/api/show/rehearsal-plan*',plan)
        await self.console.route('**/api/programme',lambda r:r.fulfill(json={'code':0,'data':{'voice':'fixture'}}))
        buf=io.BytesIO()
        with wave.open(buf,'wb') as w:
            w.setnchannels(1);w.setsampwidth(2);w.setframerate(16000);w.writeframes(b'\0\0'*32000)
        await self.console.route('**/api/tts/preview',lambda r:r.fulfill(body=buf.getvalue(),content_type='audio/wav'))
        await self.console.add_init_script("""window.__spoken=[];
            const AudioCtor=window.Audio;
            window.Audio=class extends AudioCtor {constructor(...a){super(...a);__spoken.push(this)}};
            navigator.mediaDevices.getUserMedia=()=>{__counts.mic++;throw Error('unexpected microphone')};""")

    async def new_programme(self, *, from_home=False):
        desk=self.console
        if from_home:
            # The real index link opens a clean noopener tab. Register the first
            # request in the context; subsequent requests use the same fixtures.
            await desk.context.route('**/*',self.route)
            await desk.goto(self.origin+'/kunyu/index.html')
            await desk.locator('#manageTrigger').click()
            async with desk.context.expect_page(timeout=6000) as popup:
                await desk.locator('#manageDropdown a[href*="kickoff.html"]').click()
            desk=self.console=await popup.value
            desk.set_default_timeout(6000)
            desk.on('pageerror',lambda e:self.stage_events.append(str(e)))
            await desk.wait_for_url('**/kickoff.html?edit=1')
            await self.rehearsal_fixture()
        else:
            await desk.goto(self.origin+'/kunyu/kickoff.html?edit=1')
        await desk.locator('#edit-title').fill('新会开场')
        await desk.locator('#plan-to-agenda').click()
        await desk.locator('dialog[open] [data-a=yes]').click()
        await desk.wait_for_url('**/meeting-agenda.html#handoff')
        await self.wait(desk,"document.querySelector('#agendaProgrammeAvatar').textContent==='T·AI·小泰'")
        run=await desk.evaluate("sessionStorage.getItem('kunyu.meeting-agenda.rundown')")
        rec=await self.plans.load(run)
        self.assertEqual(rec['plan']['stage_presenter'],'a924-glide-b')
        self.assertEqual(rec['plan']['cues'][0]['title'],'新会开场')
        return run

    async def handoff_programme(self):
        desk=self.console
        await desk.locator('.kt-flow-next').click()
        await desk.get_by_role('button',name='载入节目单').click()
        await desk.wait_for_url('**/console-next.html?**')
        await desk.locator('#guideDetails summary').click()
        await desk.locator('#guideAdvanced').click()
        await desk.locator('[data-source=avatar]').click()

    async def test_fresh_tai_voice_follows_catalogue_without_overwriting_a_selection(self):
        desk=self.console
        await self.rehearsal_fixture()
        current={'voice':'','default_voice':'fixture'}
        catalogue={'voices':['fixture','zh_meet_m01'],'default':'fixture'}
        await desk.route('**/api/programme',lambda r:r.fulfill(json={'code':0,'data':current}))
        await desk.route('**/api/host/voices',lambda r:r.fulfill(json={'code':0,'data':catalogue}))
        await desk.goto(self.origin+'/kunyu/kickoff.html?edit=1')
        await desk.locator('#edit-title').fill('新会开场')
        async def check(face_id, voice_id):
            await desk.locator('#planHostEdit').click()
            await desk.locator('#planHostConfirm:enabled').wait_for()
            self.assertEqual(await desk.locator('#planHostFace').input_value(),face_id)
            self.assertEqual(await desk.locator('#planHostVoice').input_value(),voice_id)
        await check('a924-glide-b','fixture')
        self.assertEqual(await desk.locator('#planHostFace option:checked').inner_text(),'T·AI·小泰')
        await desk.keyboard.press('Escape')
        await desk.locator('#planHostChoice').wait_for(state='detached')
        current['voice']='fixture'
        await check('a924-glide-b','fixture')
        await desk.keyboard.press('Escape')
        await desk.locator('#planHostChoice').wait_for(state='detached')
        current['voice']=''
        catalogue['voices']=['fixture']
        await check('a924-glide-b','fixture')
        await desk.locator('#planHostFace').select_option('tpl_t16')
        await desk.locator('#planHostConfirm').click()
        await desk.locator('#planHostChoice').wait_for(state='detached')
        catalogue['voices'].append('zh_meet_m01')
        await check('tpl_t16','fixture')
        for path in ('api/avatar/activate','avatar_start','avatar_stop','api/host/start','offer'):
            self.assertNotIn(path,self.posts)

    async def test_fresh_tai_voice_dialog_prefers_effective_default_over_female_hardcode(self):
        desk=self.console
        await self.rehearsal_fixture()
        current={'voice':'','default_voice':'zh_meet_m01'}
        catalogue={'voices':['zh_meet_f01','zh_meet_m01'],'default':'zh_meet_m01'}
        await desk.route('**/api/programme',lambda r:r.fulfill(json={'code':0,'data':current}))
        await desk.route('**/api/host/voices',lambda r:r.fulfill(json={'code':0,'data':catalogue}))
        await desk.goto(self.origin+'/kunyu/kickoff.html?edit=1')
        await desk.locator('#edit-title').fill('新会开场')
        await desk.locator('#planHostEdit').click()
        await desk.locator('#planHostConfirm:enabled').wait_for()
        self.assertEqual(await desk.locator('#planHostVoice').input_value(),'zh_meet_m01')
        await desk.keyboard.press('Escape')
        await desk.locator('#planHostChoice').wait_for(state='detached')
        current['default_voice']='zh_meet_f01'
        await desk.locator('#planHostEdit').click()
        await desk.locator('#planHostConfirm:enabled').wait_for()
        self.assertEqual(await desk.locator('#planHostVoice').input_value(),'zh_meet_f01')
        await desk.keyboard.press('Escape')
        await desk.locator('#planHostChoice').wait_for(state='detached')

    async def test_new_rundown_defaults_to_effective_tai_voice_and_survives_handoff(self):
        desk=self.console
        await self.rehearsal_fixture()
        # Fresh programme settings: the server's effective default is m01 even
        # though the catalogue also offers f01. Saving f01 here made the first
        # meeting fail host_changed (#921).
        await desk.route('**/api/programme',lambda r:r.fulfill(json={'code':0,
            'data':{'voice':'','default_voice':'zh_meet_m01'}}))
        await desk.route('**/api/host/voices',lambda r:r.fulfill(json={'code':0,
            'data':{'voices':['fixture','zh_meet_f01','zh_meet_m01'],'default':'zh_meet_m01'}}))
        run=await self.new_programme()
        expected={'avatar_id':'a924-glide-b','voice':'zh_meet_m01'}
        self.assertEqual((await self.plans.load(run))['plan']['stage_host'],expected)
        await self.wait(desk,"document.querySelector('#agendaProgrammeVoice').textContent.includes('周明远')")
        await self.handoff_programme()
        # The effective default already equals the plan voice: the console keeps
        # the programme voice instead of offering a needless rebind.
        await self.wait(desk,"document.querySelector('#draftHostVoice').value==='__keep_programme_voice__'")
        self.assertIn('周明远',await desk.locator('#rehearsalHostSummary').inner_text())
        self.assertNotIn('presenter_set',self.posts)
        for path in ('api/avatar/activate','avatar_start','avatar_stop','api/host/start','offer'):
            self.assertNotIn(path,self.posts)
        self.assertEqual((await self.plans.load(run))['plan']['stage_host'],expected)

    async def test_slow_catalogue_survives_handoff_without_activating_the_stage(self):
        desk=self.console
        await self.rehearsal_fixture()
        await desk.route('**/api/programme',lambda r:r.fulfill(json={'code':0,
            'data':{'voice':'','default_voice':'zh_meet_f01'}}))
        async def catalogue(r):
            await asyncio.sleep(.91)
            if not self.console.is_closed():
                try: await r.fulfill(json={'code':0,'data':{'voices':['fixture','zh_meet_f01']}})
                except Exception:
                    # Source request is aborted on the normal 700ms page transition.
                    if not self.console.url.endswith('meeting-agenda.html#handoff'): raise
        await desk.route('**/api/host/voices',catalogue)
        await desk.goto(self.origin+'/kunyu/kickoff.html?edit=1')
        await desk.locator('#edit-title').fill('新会开场')
        await desk.locator('#plan-to-agenda').click()
        await desk.locator('dialog[open] [data-a=yes]').click()
        await desk.wait_for_url('**/meeting-agenda.html#handoff')
        await self.wait(desk,"!!JSON.parse(sessionStorage.getItem('kunyu.control.rehearsal-plan.'+sessionStorage.getItem('kunyu.meeting-agenda.rundown'))||'null')?.host",8)
        run=await desk.evaluate("sessionStorage.getItem('kunyu.meeting-agenda.rundown')")
        expected={'avatar_id':'a924-glide-b','voice':'zh_meet_f01'}
        self.assertEqual((await self.plans.load(run))['plan']['stage_host'],expected)
        self.assertFalse(self.posts)
        self.assertFalse(self.stage_events)

    async def test_tai_catalogue_pair_is_local_to_rehearsal_and_keeps_versioned_audition(self):
        desk=self.console
        await self.rehearsal_fixture()
        offered=['fixture','zh_meet_f01','zh_meet_m01']
        await desk.route('**/api/programme',lambda r:r.fulfill(json={'code':0,'data':{'voice':'','default_voice':'fixture'}}))
        await desk.route('**/api/host/voices',lambda r:r.fulfill(json={'code':0,'data':{'voices':offered}}))
        run=await self.new_programme()
        await desk.locator('#agendaHostEdit').click()
        await desk.locator('#planHostConfirm:enabled').wait_for()
        voice=desk.locator('#planHostVoice')
        self.assertEqual(await voice.locator('option').evaluate_all('a=>a.map(x=>x.value)'),['zh_meet_f01','zh_meet_m01','fixture'])
        self.assertEqual(await voice.input_value(),'fixture')
        self.assertIn('女声',await voice.locator('[value=zh_meet_f01]').inner_text())
        await voice.select_option('zh_meet_m01')
        await desk.locator('#planHostConfirm').click()
        await desk.locator('#planHostChoice').wait_for(state='detached')
        selected={'avatar_id':'a924-glide-b','voice':'zh_meet_m01'}
        rec=await self.plans.load(run)
        self.assertEqual(rec['plan']['stage_host'],selected)
        self.assertEqual(rec['meeting_key'],'')
        await desk.reload()
        await self.wait(desk,"document.querySelector('#agendaProgrammeVoice').textContent.includes('男声')")
        async with desk.expect_request('**/api/tts/preview') as sending:
            await desk.locator('#agendaVoiceAudition').click()
        body=(await sending.value).post_data_json
        self.assertEqual(body['rehearsal'],dict(rundown_id=run,version=rec['version']))
        self.assertNotIn('voice',body)
        await self.wait(desk,"document.querySelector('#agendaVoiceAudition').textContent==='试听音色'")
        await self.handoff_programme()
        await self.wait(desk,"document.querySelector('#draftHostVoice')?.value==='zh_meet_m01'")
        self.assertEqual(await desk.evaluate('avatarDraft.rehearsalHost'),selected)
        self.assertIn('男声',await desk.locator('#rehearsalHostSummary').inner_text())
        self.assertFalse(self.posts)
        self.assertFalse(self.stage_events)

    async def test_rehearsal_pair_prefills_formal_preview_without_activating_live_equipment(self):
        await self.console.set_viewport_size({'width':390,'height':844})
        run=await self.new_programme(from_home=True)
        desk=self.console
        await desk.set_viewport_size({'width':390,'height':844})
        for path,data in {
            'avatar':dict(avatars=[
                dict(avatar_id='tpl_t16',name='原真人',status='completed',in_use=True),
                dict(avatar_id='tpl_t13',name='暖光女主持',status='completed',in_use=False)],
                procedural_presenters=[dict(id='a924-glide-b',name='鲲泰双翼',kind='procedural-stage')]),
            'host/voices':dict(voices=['fixture','other'],display_names={'other':'沈温言'}),
        }.items():
            async def reply(r,request=None,body=data):
                await r.fulfill(json={'code':0,'data':body})
            await desk.route('**/api/'+path,reply)
        await desk.locator('#agendaHostEdit').click()
        await desk.locator('#planHostFace').select_option('tpl_t13')
        await desk.locator('#planHostVoice').select_option('other')
        await desk.locator('#planHostConfirm').click()
        await desk.locator('#planHostChoice').wait_for(state='hidden')
        pair=dict(avatar_id='tpl_t13',voice='other')
        stored=await self.plans.load(run)
        self.assertEqual(stored['plan']['stage_host'],pair)
        self.assertEqual(stored['plan']['stage_presenter'],'native')
        self.assertEqual(stored['meeting_key'],'')
        await desk.locator('.kt-flow-next').click()
        await desk.get_by_role('button',name='载入节目单').click()
        await desk.wait_for_url('**/console-next.html?**')
        await desk.locator('#guideDetails summary').click()
        await desk.locator('#guideAdvanced').click()
        summary=desk.locator('#rehearsalHostSummary')
        await summary.wait_for()
        self.assertIn('暖光女主持 · 沈温言',await summary.inner_text())
        self.assertEqual(await desk.locator('#stagePresenterChoice').input_value(),'native')
        self.assertEqual(await desk.locator('#draftHostVoice').input_value(),'other')
        self.assertEqual(await desk.evaluate('avatarDraft.rehearsalHost'),pair)
        # A refresh restores only a verified, same-entry draft, not a new live handoff.
        saved_version=(await self.plans.load(run))['version']
        writes=len(self.plan_writes)
        await desk.reload()
        await desk.locator('#guideDetails summary').click()
        await desk.locator('#guideAdvanced').click()
        await summary.wait_for(timeout=4000)
        self.assertEqual(await desk.evaluate('avatarDraft.rehearsalHost'),pair)
        self.assertEqual(await desk.locator('#stagePresenterChoice').input_value(),'native')
        self.assertEqual(await desk.locator('#draftHostVoice').input_value(),'other')
        self.assertFalse(await desk.evaluate('!!window.kunyuIncomingRun'))
        self.assertEqual((await self.plans.load(run))['version'],saved_version)
        self.assertEqual(len(self.plan_writes),writes)
        await desk.locator('.host-profile details summary').click()
        await desk.locator('#draftHostVoice').select_option('fixture')
        self.assertIsNone(await desk.evaluate('avatarDraft.rehearsalHost'))
        self.assertFalse(await desk.evaluate('!!history.state?.kunyuHostPreview'))
        self.assertIn('临时修改', await summary.inner_text())
        self.assertEqual((await self.plans.load(run))['plan']['stage_host'],pair)
        self.assertEqual(self.posts,[])
        self.assertEqual(await desk.evaluate('__counts.mic'),0)

    async def test_rehearsal_host_conflict_requires_explicit_local_choice(self):
        await self.rehearsal_fixture()
        run=await self.new_programme()
        desk=self.console
        await desk.route('**/api/host/voices',lambda r:r.fulfill(json={
            'code':0,'data':{'voices':['fixture','other']}}))
        await desk.locator('#agendaHostEdit').click()
        await desk.locator('#planHostFace').select_option('tpl_t16')
        await desk.locator('#planHostVoice').select_option('other')
        old=await self.plans.load(run)
        remote=dict(old['plan'],stage_host={'avatar_id':'a924-glide-b','voice':'fixture'})
        saved=await self.plans.save(rundown_id=run,meeting_key='',actor='B',version=old['version'],plan=remote)
        await desk.locator('#planHostConfirm').click()
        conflict=desk.locator('#kunyuPlanConflict')
        await conflict.wait_for()
        self.assertEqual(await self.plans.load(run),saved)
        await conflict.get_by_role('button',name='保留本地').click()
        await conflict.wait_for(state='hidden')
        updated=await self.plans.load(run)
        self.assertEqual(updated['version'],saved['version']+1)
        self.assertEqual(updated['plan']['stage_host'],dict(avatar_id='tpl_t16',voice='other'))
        self.assertEqual(updated['plan']['stage_presenter'],'native')
        self.assertEqual(await desk.locator('#agendaProgrammeAvatar').text_content(),'原真人')
        self.assertEqual(self.posts,[])

    async def test_host_handoff_hash_covers_preference_and_rejects_old_or_foreign_link(self):
        import hashlib
        from urllib.parse import parse_qs
        await self.rehearsal_fixture()
        desk=self.console
        run=await self.new_programme()
        await self.handoff_programme()
        await desk.context.route('**/*',self.route)
        await desk.context.route('**/api/show/rehearsal-plan*',self.plan_route)
        await desk.context.route('**/api/*/status',lambda r:r.fulfill(json={'code':0,'data':{'running':False,'brain':None}}))
        await desk.route('**/api/host/status*',lambda r:r.fulfill(json={'code':0,'data':{'running':False,'brain':{'state':'idle'}}}))
        await desk.evaluate('agendaBoard.refresh()')
        async def open_host():
            await desk.locator('.director-agenda button[data-cue]').first.click()
            await desk.evaluate('KunyuRehearsalPlan.flush()')
            rec=await self.plans.load(run)
            digest=hashlib.sha256(json.dumps(rec['plan'],ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()).hexdigest()
            async with desk.context.expect_page(timeout=6000) as opened:
                await desk.locator('[data-v=hostlink][href]').click()
            host=await opened.value
            host.on('pageerror',lambda e:self.stage_events.append(str(e)))
            await host.wait_for_url('**/host.html?**')
            self.assertEqual(parse_qs(urlsplit(host.url).query),{'rundown_id':[run],'plan_sha256':[digest]})
            await self.wait(host,"document.querySelector('#agendaSub')?.textContent.includes('已锁定')")
            self.assertIn('新会开场',await host.locator('#agendaList').text_content())
            return host
        old=await open_host()
        await desk.bring_to_front()
        await desk.locator('[data-source=avatar]').click()
        await desk.locator('#stagePresenterChoice').select_option('native')
        current=await open_host()
        self.assertNotEqual(old.url,current.url)
        await old.reload()
        await self.wait(old,"document.querySelector('#agendaSub')?.textContent.includes('已变化')")
        rec=await self.plans.load(run)
        await current.route('**/api/show/rehearsal-plan*',lambda r:r.fulfill(json={'plan':{**rec,'rundown_id':'other'}}))
        await current.reload()
        await self.wait(current,"document.querySelector('#agendaSub')?.textContent.includes('已变化')")
        for page in [old,current]:
            self.assertEqual(await page.locator('#agendaList').text_content(),'')
            self.assertEqual(await page.evaluate('__counts.mic'),0)
        self.assertEqual(self.posts,[])
        self.assertFalse(self.stage_events)

    async def test_foreign_record_cannot_seed_an_old_meeting_or_raise_its_cas_version(self):
        await self.rehearsal_fixture()
        desk=self.console
        run=await self.new_programme()
        rec=await self.plans.load(run)
        await desk.route('**/api/show/rehearsal-plan*',lambda r:r.fulfill(json={'plan':rec}))
        await desk.goto(self.origin+'/kunyu/meeting-agenda.html?rundown=old-meeting')
        await desk.get_by_role('button',name='重新加载节目单').wait_for()
        self.assertEqual(await desk.evaluate("KunyuRehearsalPlan.presenterFor('old-meeting')"),'')
        self.assertEqual(await desk.evaluate("KunyuRehearsalPlan.versionOf('old-meeting')"),0)
        self.assertFalse(await desk.evaluate("KunyuRehearsalPlan.choosePresenter('old-meeting','a924-glide-b')"))
        self.assertEqual(self.posts,[])

    async def test_plan_byte_limit_is_for_portable_cues_not_presenter_metadata(self):
        desk=self.console
        await desk.goto(self.origin+'/kunyu/host.html')
        count=await desk.evaluate("""async()=>{
          const core=KunyuKickoffCore;
          const cues=Array.from({length:20},(_,i)=>({...core.template[0],id:'c'+i,content:''}));
          const bytes=()=>new TextEncoder().encode(core.exportPlan(cues)).length;
          let need=65536-bytes();
          for(const c of cues){const k=Math.min(4000,need);c.content='x'.repeat(k);need-=k;}
          const plan={...JSON.parse(core.exportPlan(cues)),stage_presenter:'a924-glide-b'};
          const link=await KunyuHostRundown.link('full',plan);
          const opts={fetchRecord:async()=>({rundown_id:'full',version:1,meeting_key:'',plan}),importPlan:core.importPlan};
          const result=await KunyuHostRundown.read(link.substring(link.indexOf('?')),opts);
          return [bytes(),result.agenda.length];
        }""")
        self.assertEqual(count,[65536,20])
        self.assertEqual(self.posts,[])

    async def test_delayed_restore_shows_changeable_wings_not_hidden_selector(self):
        await self.rehearsal_fixture()
        desk=self.console
        run=await self.new_programme()
        await self.handoff_programme()
        await desk.evaluate("async()=>{await KunyuRehearsalPlan.flush();sessionStorage.clear()}")
        writes=len(self.plan_writes)
        ready=asyncio.Event()
        async def slow(r):
            if r.request.method=='GET':await asyncio.wait_for(ready.wait(),8)
            await r.fallback()
        await desk.route('**/api/show/rehearsal-plan*',slow)
        await desk.reload(wait_until='domcontentloaded')
        await desk.locator('#guideDetails summary').click()
        await desk.locator('#guideAdvanced').click()
        await desk.locator('[data-source=avatar]').click()
        choice=desk.locator('#stagePresenterChoice')
        await choice.wait_for(state='attached')
        self.assertEqual(await choice.input_value(),'native')
        ready.set()
        await self.wait(desk,"window.KunyuRehearsalPlan?.presenterFor('"+run+"')==='a924-glide-b'")
        await desk.evaluate('KunyuRehearsalPlan.flush()')
        self.assertEqual(len(self.plan_writes),writes)
        await choice.wait_for(state='visible')
        self.assertEqual(await choice.input_value(),'a924-glide-b')
        await self.wait(desk,"!!document.querySelector('#preview canvas[data-motion]')")
        await choice.select_option('native')
        await self.wait(desk,"!document.querySelector('#preview canvas')")
        await desk.evaluate('KunyuRehearsalPlan.flush()')
        self.assertEqual((await self.plans.load(run))['plan']['stage_presenter'],'native')
        self.assertEqual(self.posts,[])
        self.assertFalse(self.stage_events)

    async def test_read_only_presenter_restore_rejects_changed_cues_and_late_reply(self):
        await self.rehearsal_fixture()
        desk=self.console
        run=await self.new_programme()
        await self.handoff_programme()
        await desk.evaluate("async()=>{await KunyuRehearsalPlan.flush();sessionStorage.clear()}")
        writes=len(self.plan_writes)
        record=await self.plans.load(run)
        plan={k:v for k,v in record['plan'].items() if k not in ('stage_presenter','stage_host')}
        result=await desk.evaluate('''async ([id,plan])=>{
          const client=KunyuRehearsalPlan;
          const stale=structuredClone(plan);
          stale.cues[0].title='另一份节目单';
          const mismatch=await client.restorePresenter(id,stale,()=>true);
          let current=true;
          const requested=client.restorePresenter(id,plan,()=>current);
          current=false;
          const late=await requested;
          await client.flush();
          return [mismatch,late,client.presenterFor(id),client.versionOf(id)];
        }''',[run,plan])
        self.assertEqual(result,[False,False,'',0])
        self.assertEqual(len(self.plan_writes),writes)
        self.assertEqual(self.posts,[])
        self.assertFalse(self.stage_events)

    async def test_new_wings_preselection_rehearsal_and_explicit_take(self):
        desk,stage=self.console,self.stage
        await self.rehearsal_fixture()
        await desk.set_viewport_size(dict(width=390,height=844))
        original=await self.boot_stage()
        run=await self.new_programme()
        self.assertEqual(self.posts,[])
        self.assertEqual(await desk.evaluate('__counts.mic'),0)
        self.assertTrue(await desk.evaluate('!window.KunyuStagePresenter'))
        await desk.locator('[data-a=start]').click()
        await self.wait(desk,"document.querySelector('#agendaProgrammeStage canvas')?.dataset.motion==='speaking'")
        await self.wait(desk,"__spoken.some(el=>el.currentTime>0 && el.muted)")
        await desk.locator('#agendaAudio').check()
        await self.wait(desk,"__spoken.some(el=>el.currentTime>0 && !el.muted)")
        await desk.locator('#agendaProgrammeStage').evaluate("el=>el.scrollIntoView({block:'center'})")
        await self.evidence(desk,'new-wings-rehearsal')
        self.assertNotIn('api/agenda/video',self.urls)
        self.assertEqual(self.posts,[])
        await desk.reload()
        await self.wait(desk,"document.querySelector('#agendaProgrammeAvatar').textContent==='T·AI·小泰'")
        await self.handoff_programme()
        choice=desk.locator('#stagePresenterChoice')
        await choice.wait_for()
        self.assertEqual(await choice.input_value(),'a924-glide-b')
        self.assertEqual(self.state.snapshot()['display']['presenter'],'native')
        self.assertEqual(self.posts,[])
        await desk.locator('#rbAcquire').click()
        if await desk.locator('#directorConsentAllow').is_visible(): await desk.locator('#directorConsentAllow').click()
        await self.wait(desk,'KunyuRehearsal.status().writable')
        await choice.scroll_into_view_if_needed()
        await self.evidence(desk,'new-wings-pending')
        self.assertNotIn('presenter_set',self.posts)
        confirm=desk.get_by_role('button',name='确认切换',exact=True)
        await confirm.click()
        await self.wait(stage,"KunyuStagePresenter.ready('a924-glide-b')")
        await self.wait(desk,"KunyuRehearsal.state.display.presenter==='a924-glide-b'")
        await self.evidence(stage,'new-wings-confirmed')
        await choice.select_option('native')
        await confirm.click()
        await self.wait(desk,'KunyuRehearsal.state.display.presenter===`native`')
        await self.wait(stage,"KunyuStagePresenter.ready('native')")
        await desk.evaluate('KunyuRehearsalPlan.flush()')
        self.assertEqual((await self.plans.load(run))['plan']['stage_presenter'],'native')
        self.assertEqual(await stage.evaluate('fixtureFeed.getVideoTracks()[0].id'),original)
        self.assertEqual(await stage.evaluate('__counts.mic'),0)
        self.assertEqual(await desk.evaluate('__counts.mic'),0)
        self.assertEqual(self.posts.count('presenter_set'),2)
        for excluded in ['api/avatar/activate','avatar_start','avatar_stop','avatar_reconnect','api/host/start','offer']:
            self.assertNotIn(excluded,self.posts)
        self.assertFalse(self.stage_events)

    async def test_legacy_id_defaults_to_wings(self):
        self.state._display.pop('presenter')
        await self.rehearsal_fixture()
        desk=self.console
        await desk.goto(self.origin+'/kunyu/kickoff.html?edit=1&rundown=old-room')
        await desk.locator('#plan-to-agenda').click()
        await desk.locator('dialog[open] [data-a=yes]').click()
        await desk.wait_for_url('**/meeting-agenda.html#handoff')
        await self.wait(desk,"document.querySelector('#agendaProgrammeAvatar')?.textContent==='T·AI·小泰'")
        self.assertNotIn('stage_presenter',(await self.plans.load('old-room'))['plan'])
        await self.handoff_programme()
        self.assertEqual(await desk.locator('#stagePresenterChoice').input_value(),'a924-glide-b')
        self.assertEqual(self.posts,[])
        self.assertFalse(self.stage_events)

    async def test_new_choice_native_survives_server_restore_without_take(self):
        await self.rehearsal_fixture()
        desk=self.console
        run=await self.new_programme()
        await self.handoff_programme()
        await desk.locator('#stagePresenterChoice').select_option('native')
        await desk.evaluate('KunyuRehearsalPlan.flush()')
        self.assertEqual((await self.plans.load(run))['plan']['stage_presenter'],'native')
        await desk.evaluate('sessionStorage.clear()')
        await desk.goto(self.origin+'/kunyu/meeting-agenda.html?rundown='+run)
        await self.wait(desk,"window.KunyuRehearsalPlan?.presenterFor('"+run+"')==='native'")
        self.assertEqual(await desk.locator('#agendaProgrammeAvatar').text_content(),'原真人')
        self.assertEqual(await desk.locator('#agendaProgrammeStage canvas').count(),0)
        self.assertEqual(self.posts,[])
        self.assertFalse(self.stage_events)

    async def test_unavailable_wings_keeps_working_human(self):
        await self.rehearsal_fixture()
        desk=self.console
        run=await self.new_programme()
        await desk.route('**/api/avatar',lambda r:r.fulfill(json={'code':0,'data':{'avatars':[
            dict(avatar_id='tpl_t16',name='原真人',status='completed',in_use=True)]}}))
        await desk.reload()
        await self.wait(desk,"document.querySelector('#agendaProgrammeAvatar')?.textContent==='原真人'")
        self.assertEqual(await desk.locator('#agendaProgrammeStage canvas').count(),0)
        await self.handoff_programme()
        await self.wait(desk,"document.querySelector('.host-face')?.innerText.includes('原真人')")
        self.assertEqual(await desk.locator('#stagePresenterChoice').count(),0)
        self.assertNotIn('双翼',await desk.locator('[data-source=avatar]').inner_text())
        self.assertEqual((await self.plans.load(run))['plan']['stage_presenter'],'a924-glide-b')
        self.assertEqual(self.posts,[])
        self.assertFalse(self.stage_events)

    async def test_existing_live_meeting_is_not_a_preselection_target(self):
        await self.rehearsal_fixture()
        desk=self.console
        await self.new_programme()
        self.state.update_meeting({'running':True,'instance_id':'existing_live','event_id':'event'})
        self.state._display['presenter']='native'
        await self.handoff_programme()
        await self.wait(desk,'window.KunyuRehearsal?.state?.meeting?.running')
        self.assertEqual(await desk.locator('#stagePresenterChoice').input_value(),'native')
        self.assertTrue(await desk.locator('.host-face').is_visible())
        self.assertEqual(self.state.snapshot()['display']['presenter'],'native')
        self.assertEqual(self.posts,[])
        self.assertFalse(self.stage_events)

    async def test_index_menu_opens_a_fresh_unpublished_programme(self):
        run=await self.new_programme(from_home=True)
        self.assertEqual(self.plan_writes[0]['version'],0)
        self.assertEqual(self.plan_writes[0]['rundown_id'],run)
        self.assertEqual(self.plan_writes[0]['meeting_key'],'')
        await self.console.locator('#agendaProgrammeStage canvas[data-tai]').wait_for(state='visible')
        self.assertEqual(await self.console.evaluate('__counts.mic'),0)
        self.assertEqual(self.posts,[])
        self.assertFalse(self.stage_events)

    async def test_imported_backup_defaults_to_wings_after_editor_reload(self):
        self.state._display.pop('presenter')
        await self.rehearsal_fixture()
        desk=self.console
        await desk.set_viewport_size(dict(width=320,height=768))
        await desk.goto(self.origin+'/kunyu/kickoff.html?edit=1')
        backup=await desk.evaluate("KunyuKickoffCore.exportPlan(KunyuKickoffCore.create().cues)")
        await desk.locator('#plan-import').set_input_files(
            dict(name='legacy.json',mimeType='application/json',buffer=backup.encode()))
        await desk.get_by_role('button',name='替换节目单').click()
        await desk.reload()
        await desk.locator('#plan-to-agenda').click()
        await desk.locator('dialog[open] [data-a=yes]').click()
        await desk.wait_for_url('**/meeting-agenda.html#handoff')
        await self.wait(desk,"document.querySelector('#agendaProgrammeAvatar')?.textContent==='T·AI·小泰'")
        run=await desk.evaluate("sessionStorage.getItem('kunyu.meeting-agenda.rundown')")
        self.assertNotIn('stage_presenter',(await self.plans.load(run))['plan'])
        await desk.locator('#agendaProgrammeStage canvas').wait_for()
        self.assertEqual(self.posts,[])
        self.assertFalse(self.stage_events)

    async def test_new_programme_failed_native_switch_cannot_overwrite_wings(self):
        desk,stage=self.console,self.stage
        await self.rehearsal_fixture()
        original=await self.boot_stage()
        run=await self.new_programme()
        await self.handoff_programme()
        await desk.locator('#rbAcquire').click()
        if await desk.locator('#directorConsentAllow').is_visible(): await desk.locator('#directorConsentAllow').click()
        await self.wait(desk,'KunyuRehearsal.status().writable')
        confirm=desk.get_by_role('button',name='确认切换',exact=True)
        await confirm.click()
        await self.wait(desk,"KunyuRehearsal.state.display.presenter==='a924-glide-b'")
        lane=self.send_command
        async def drop_ack(action,args,rev):
            actual=await lane(action,args,rev)
            self.assertEqual(actual['result'],dict(applied=True,presenter='native'))
            return dict(stage_online=True,delivered=True,acked=False,error='lost ACK')
        self.send_command=drop_ack
        await desk.locator('#stagePresenterChoice').select_option('native')
        await confirm.click()
        await self.wait(desk,"document.querySelector('.host-surface-choice [role=status]').textContent.includes('未确认')")
        await self.wait(stage,"KunyuStagePresenter.ready('a924-glide-b')")
        await desk.evaluate('KunyuRehearsalPlan.flush()')
        self.assertEqual((await self.plans.load(run))['plan']['stage_presenter'],'a924-glide-b')
        self.assertEqual(self.state.snapshot()['display']['presenter'],'a924-glide-b')
        self.assertEqual(self.posts.count('presenter_set'),2)
        self.assertEqual(await stage.evaluate('fixtureFeed.getVideoTracks()[0].id'),original)
        self.assertNotIn('api/avatar/activate',self.posts)
        self.assertFalse(self.stage_events)

    async def shared_wings_motion(self, width):
        """Real clicks, real ShowState receipts and a local tone, never a mic or a server renderer."""
        import io, math, wave
        from array import array
        stage=self.stage
        viewport={'width':width,'height':844 if width<500 else 790}
        await stage.set_viewport_size(viewport)
        await self.console.set_viewport_size(viewport)
        # Finish the ordinary landing-page visit before simulating a separate, live receiver.
        # An intentionally open second audience screen would negotiate its own display /offer.
        home=self.console
        await self.new_programme(from_home=True)
        await home.goto('about:blank')
        self.assertEqual(self.posts,[])
        desk=self.console
        await desk.set_viewport_size(viewport)
        # Sample the themed soundwave near 74.5% height. Playback energy, not cue flags.
        crest="""c=>{
          const w=c.width,h=c.height,k=Math.min(w/1920,h/1080);
          const y=Math.round(h*.745);
          const x0=Math.floor(w/2-400*k), x1=Math.ceil(w/2+400*k);
          const py0=Math.max(0,y-Math.round(40*k)), py1=Math.min(h,y+Math.round(40*k));
          const px=c.getContext('2d').getImageData(x0,py0,x1-x0,Math.max(1,py1-py0)).data;
          let peak=0;
          for(let i=0;i<px.length;i+=4)peak=Math.max(peak,px[i+1]);
          return peak;
        }"""
        async def light(canvas, high):
            values=[]
            for _ in range(45):
                size=await canvas.evaluate(crest)
                values.append(round(size,1))
                if (high and size>160) or (not high and 30<size<140):return size
                await asyncio.sleep(.05)
            self.fail('Unexpected soundwave luma: '+repr(values))
        gate=asyncio.Event()
        buf=io.BytesIO()
        with wave.open(buf,'wb') as wav:
            wav.setparams((1,2,16000,0,'NONE','not compressed'))
            wav.writeframes(array('h',(int(11000*math.sin(i*.17)) for i in range(16000*6))).tobytes())
        async def tone(r):
            await asyncio.wait_for(gate.wait(),5)
            await r.fulfill(body=buf.getvalue(),content_type='audio/wav')
        await desk.route('**/api/tts/preview',tone)
        local=desk.locator('#agendaProgrammeStage canvas')
        await self.wait(desk,"document.querySelector('#agendaProgrammeStage canvas')?.dataset.motion==='still'")
        calm=await light(local,False)
        await desk.locator('#agendaAudio').check()
        await desk.locator('[data-a=start]').click()
        try:
            await self.wait(desk,"document.querySelector('#agendaProgrammeStage canvas')?.dataset.motion==='thinking'",3)
            await local.scroll_into_view_if_needed()
            await self.evidence(desk,f'{width}-01-preparing')
            self.assertFalse(await desk.evaluate("!!window.KunyuStagePresenter"))
        finally:gate.set()
        await self.wait(desk,"__spoken.some(el=>el.currentTime>0 && !el.muted)")
        await self.wait(desk,"document.querySelector('#agendaProgrammeStage canvas')?.dataset.motion==='speaking'")
        self.assertGreater(await light(local,True),calm*1.6)
        await self.evidence(desk,f'{width}-02-rehearsal')
        self.assertEqual(self.posts,[])
        self.assertEqual(await desk.evaluate('__counts.mic'),0)
        await desk.reload()
        await self.wait(desk,"document.querySelector('#agendaProgrammeAvatar').textContent==='T·AI·小泰'")
        original=await self.boot_stage()
        await self.handoff_programme()
        choice=desk.locator('#stagePresenterChoice')
        await choice.wait_for()
        self.assertEqual(await choice.input_value(),'a924-glide-b')
        await self.wait(desk,"!!document.querySelector('#preview canvas[data-motion]')")
        await self.wait(desk,"document.querySelector('#preview canvas')?.dataset.motion==='still'")
        await desk.locator('#preview').scroll_into_view_if_needed()
        await desk.locator('#preview canvas[data-tai]').wait_for()
        await self.evidence(desk,f'{width}-03-preview')
        self.assertFalse(await desk.evaluate('!!window.KunyuStagePresenter||!!window.KunyuRehearsalWings'))
        self.assertFalse(await stage.locator('.a924-programme-plane').count())
        self.assertEqual(self.posts,[])
        await desk.locator('#rbAcquire').click()
        if await desk.locator('#directorConsentAllow').is_visible(): await desk.locator('#directorConsentAllow').click()
        await self.wait(desk,'KunyuRehearsal.status().writable')
        self.assertNotIn('presenter_set',self.posts)
        confirm=desk.get_by_role('button',name='确认切换',exact=True)
        await confirm.click()
        await self.wait(stage,"KunyuStagePresenter.ready('a924-glide-b')")
        await self.wait(desk,"KunyuRehearsal.state.display.presenter==='a924-glide-b'")
        await self.wait(stage,"document.querySelector('.a924-programme-plane')?.dataset.motion==='still'")
        surface=stage.locator('.a924-programme-plane')
        await self.evidence(stage,f'{width}-04-stage')
        # Drive the normal programme audio element with one synthetic track, not an input device.
        await stage.evaluate("""async()=>{
            const ctx=new AudioContext(),src=ctx.createOscillator(),out=ctx.createMediaStreamDestination();
            const gain=ctx.createGain();gain.gain.value=0;src.connect(gain);gain.connect(out);src.start();
            const a=document.querySelector('#audio');a.srcObject=out.stream;
            // Use the real mute model; raw audio.muted is overwritten on every show snapshot.
            pageAudioMuted=true;applyViewerAudio();
            await ctx.resume();await a.play();
            window.tone={ctx,src,out,gain,track:out.stream.getAudioTracks()[0]};
            displaySubtitle({status:'start',text:'各位来宾，欢迎来到年度工作会议。',source:'tts',_remote_speech_id:70});
        }""")
        await self.wait(stage,"document.querySelector('.a924-programme-plane')?.dataset.motion==='speaking'")
        quiet=await light(surface,False)
        await stage.evaluate('tone.gain.gain.value=.46')
        if await stage.evaluate('!!window.MediaStreamTrackProcessor'):
            self.assertGreater(await light(surface,True),quiet*1.6)
            await self.evidence(stage,f'{width}-05-voice')
            await stage.evaluate('tone.gain.gain.value=0')
            await light(surface,False)
        await stage.evaluate("displaySubtitle({status:'end',source:'tts',_remote_speech_id:70})")
        await self.wait(stage,"document.querySelector('.a924-programme-plane')?.dataset.motion==='still'")
        await choice.select_option('native')
        await self.wait(desk,"!document.querySelector('#preview canvas')")
        self.assertTrue(await stage.evaluate("KunyuStagePresenter.ready('a924-glide-b')"))
        await confirm.click()
        await self.wait(stage,"KunyuStagePresenter.ready('native')")
        self.assertEqual(await stage.evaluate("""()=>{
          const a=document.querySelector('#audio');
          return {same:a.srcObject===tone.out.stream,audio:tone.track.readyState,enabled:tone.track.enabled,
            muted:a.muted,video:fixtureFeed.getVideoTracks()[0].readyState}
        }"""),dict(same=True,audio='live',enabled=True,muted=True,video='live'))
        await stage.evaluate('tone.src.stop();tone.ctx.close()')
        self.assertEqual(await stage.evaluate('fixtureFeed.getVideoTracks()[0].id'),original)
        self.assertEqual(await stage.evaluate('__counts.mic'),0)
        self.assertEqual(await desk.evaluate('__counts.mic'),0)
        self.assertEqual(self.posts.count('presenter_set'),2)
        for excluded in ['api/avatar/activate','avatar_start','avatar_stop','avatar_reconnect','api/host/start','offer']:
            self.assertNotIn(excluded,self.posts)
        self.assertFalse(self.stage_events)

    async def test_shared_motion_390(self):
        await self.shared_wings_motion(390)

    async def test_shared_motion_1366(self):
        await self.shared_wings_motion(1366)

