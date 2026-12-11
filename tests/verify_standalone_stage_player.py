"""Loopback Chromium: real index/PPT overlay and decoded WAV, simulated control peer (no venue or RTC).
Run: CHROMIUM_BIN=... [KUNYU_WEB_ROOT=.../web] python tests/verify_standalone_stage_player.py
"""
import asyncio
import io
import json
import math
import os
import time
import unittest
import uuid
import wave
import struct
from pathlib import Path

if not hasattr(asyncio, 'timeout'):  # Python 3.10 compat shim (asyncio.timeout is 3.11+)
    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def _timeout(delay):
        task = asyncio.current_task()
        handle = asyncio.get_running_loop().call_later(delay, task.cancel)
        try:
            yield
        except asyncio.CancelledError:
            raise asyncio.TimeoutError from None
        finally:
            handle.cancel()

    asyncio.timeout = _timeout

from aiohttp import web
from playwright.async_api import async_playwright

BASE = Path(__file__).resolve().parents[1] / 'web'
WEB = Path(os.getenv('KUNYU_WEB_ROOT', BASE))
DECK = 'f' * 32
KEY = 'fixture-only-audio-key'
SVG = '<svg xmlns="http://www.w3.org/2000/svg" width="1920" height="1080"><path fill="#d70421" d="M0 0h1920v1080H0z"/></svg>'
buf = io.BytesIO()
with wave.open(buf, 'wb') as w:
    w.setparams((1, 2, 16000, 0, 'NONE', 'not compressed'))
    w.writeframes(b''.join(struct.pack('<h', int(8192*math.sin(2*math.pi*330*i/16000))) for i in range(48000)))
WAV = buf.getvalue()
OBSERVE = """window.audioClips=[]; window.Audio=class extends Audio {
    constructor(...args){super(...args);window.audioClips.push(this);
        this.addEventListener('playing',()=>this.playingSeen=true);
    }
};"""


class StagePlayer(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.state = dict(revision=9, lease=dict(id='lease-fixture', expires_at=int(time.time()*1000)+60000),
                          meeting=dict(running=True), audio=dict(muted=False), program=dict(scene='avatar_live'),
                          graphic=dict(program=dict(kind='deck',id=DECK,title='主讲人',page=3,pages=8)),
                          avatar=dict(desired='unchanged'), captions={}, stage={})
        self.acks = {}
        self.stage = None
        self.viewer = False
        self.key = KEY
        self.block = False
        self.content_type = 'audio/wav'
        self.fetching, self.release, self.slide_ready = asyncio.Event(), asyncio.Event(), asyncio.Event()
        self.gets, self.unexpected = [], []
        self.seq = 0
        self.rev = 9
        self.offer = False

        async def handle(q):
            path = q.path.removeprefix('/kunyu')
            if path == '/api/show/ws':
                ws = web.WebSocketResponse()
                await ws.prepare(q)
                self.stage = ws
                await ws.send_json(dict(type='hello',data=dict(viewer=self.viewer,stage_audio_key='' if self.viewer else self.key,state=self.state)))
                async for m in ws:
                    payload = json.loads(m.data)
                    if payload['type'] == 'ack':
                        self.acks[payload['id']] = payload
                return ws
            if path.startswith('/api/show/stage-audio/'):
                self.gets.append((q.path, q.headers.get('X-Kunyu-Stage')))
                self.fetching.set()
                if q.headers.get('X-Kunyu-Stage') != KEY:
                    return web.Response(status=403)
                if self.block:
                    await self.release.wait()
                return web.Response(body=WAV, content_type=self.content_type)
            if path == '/api/show/state':
                return web.json_response({'state':self.state})
            if '/api/show/decks/' in path:
                self.slide_ready.set()
                return web.Response(text=SVG, content_type='image/svg+xml')
            if path == '/api/host/status':
                # No RTC or host generator; ShowState meeting still running and slide is live.
                return web.json_response({'data':{}})
            if path in ('/offer','/api/show/media-ticket','/api/show/command','/api/host/speak','/api/host/start'):
                self.unexpected.append(path)
            if path.startswith('/api/'):
                return web.json_response({})
            if path.startswith('/assets/js/') or path in ('/index.html', '/console-next.html'):
                f = BASE/path[1:] if path == '/assets/js/show-agent.js' else WEB/path[1:]
                if f.is_file():
                    return web.FileResponse(f)
            return web.Response(status=404)

        app = web.Application()
        app.router.add_route('*','/{tail:.*}',handle)
        self.runner = web.AppRunner(app)
        await self.runner.setup()
        site = web.TCPSite(self.runner,'127.0.0.1',0)
        await site.start()
        self.url = f'http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}'
        self.pw = await async_playwright().start()
        self.browser = None

    async def open(self, *, strict=False, prefix='', kiosk=False, setup=None):
        # Unlike a global autoplay bypass, normal tests grant user activation with a deliberate click.
        self.browser = await self.pw.chromium.launch(executable_path=os.getenv('CHROMIUM_BIN'),
            args=['--no-sandbox','--autoplay-policy='+('no-user-gesture-required' if kiosk else 'document-user-activation-required')])
        self.page = await self.browser.new_page()
        await self.page.add_init_script(OBSERVE)
        if setup: await self.page.add_init_script(setup)
        await self.page.goto(self.url+prefix+'/index.html?show_control=1')
        await asyncio.wait_for(self.slide_ready.wait(), 4)
        # Playwright page.evaluate/wait_for_function may inject userGesture=true.
        # In the rejection case wait on the real slide GET without executing page JS.
        if not strict and not kiosk:
            await self.page.wait_for_function("document.querySelector('#stageDeckPage')?.naturalWidth > 0")
            self.assertTrue(await self.page.locator('#stageDeckPage').is_visible())
            await self.page.mouse.click(10,10)

    async def asyncTearDown(self):
        self.release.set()
        if self.browser:
            await self.browser.close()
        await self.pw.stop()
        await self.runner.cleanup()

    async def command(self, action='stage_audio_play', *, generation=None, wait=True, **extra):
        self.seq += 1
        msg = str(self.seq)
        args = dict(generation=generation if generation is not None else self.seq, lease_id='lease-fixture',
                    clip_id=uuid.uuid4().hex)
        args.update(extra)
        await self.stage.send_json(dict(type='command',id=msg,action=action,args=args,revision=self.rev))
        return await self.ack(msg) if wait else msg

    async def ack(self,msg):
        async with asyncio.timeout(8):
            while msg not in self.acks:
                await asyncio.sleep(.01)
        return self.acks[msg]

    async def push(self, *, bump=True):
        if bump: self.rev += 1
        self.state['revision'] = self.rev
        await self.stage.send_json({'type':'state','data':self.state})

    async def assert_silent(self):
        await self.page.wait_for_function("window.audioClips.every(a=>a.paused && !a.getAttribute('src'))")

    # Attach a real local MediaStream without activating the page. This tests the
    # Chromium media element; it does not assert that an auditorium PA is audible.
    tone = """document.addEventListener('DOMContentLoaded',()=>{
        const ctx=window.fixtureContext=new AudioContext(), dest=ctx.createMediaStreamDestination();
        const osc=ctx.createOscillator();osc.connect(dest);osc.start();
        const a=document.querySelector('#audio');a.srcObject=dest.stream;
        const v=document.querySelector('#video');v.volume=.37;
        setTimeout(()=>{v.volume=0;v.muted=true},20);
    })"""

    async def test_explicit_director_restores_without_stage_gesture_and_passive_snapshot_does_not(self):
        await self.open(prefix='/kunyu',kiosk=True,setup=self.tone)
        await asyncio.sleep(.15)
        await self.push()
        old = await self.command('audio_set',muted=False)
        self.assertFalse(old['result']['audio_ready'])
        ack = await self.command('audio_set',muted=False,restore_stage_output=True)
        self.assertEqual(ack['result']['output_reason'],'playing',ack)
        self.assertTrue(ack['result']['audio_ready'])
        self.assertEqual(await self.page.locator('#audio').evaluate('a=>[a.volume,a.muted,a.paused]'),[.37,False,False])
        self.state['audio']['muted']=True
        await self.push()
        self.assertTrue((await self.command('audio_set',muted=True))['result']['muted'])
        self.assertTrue(await self.page.locator('#audio').evaluate('a=>a.muted'))

    async def test_playing_element_with_disabled_track_is_not_audible_receipt(self):
        await self.open(kiosk=True,setup=self.tone)
        await self.page.wait_for_function("document.querySelector('#audio').srcObject !== null && document.querySelector('#audio').volume === 0")
        started=await self.command('audio_set',muted=False,restore_stage_output=True)
        self.assertTrue(started['result']['audio_ready'],started)
        await self.page.evaluate("""() => {
            const a = document.querySelector('#audio');
            a.srcObject.getAudioTracks()[0].enabled = false;
        }""")
        self.assertFalse(await self.page.locator('#audio').evaluate('a=>a.paused'))
        legacy=await self.command('audio_set',muted=False)
        self.assertFalse(legacy['result']['audio_ready'],legacy)
        denied=await self.command('audio_set',muted=False,restore_stage_output=True)
        self.assertEqual(denied['result']['output_reason'],'no_track',denied)

    async def test_output_readback_follows_page_owner_without_new_program_command(self):
        await self.open(kiosk=True,setup=self.tone)
        await self.page.wait_for_function("document.querySelector('#audio').srcObject !== null && document.querySelector('#audio').volume === 0")
        started=await self.command('audio_set',muted=False,restore_stage_output=True)
        self.assertTrue(started['result']['audio_ready'],started)
        await self.page.evaluate("applyViewerState({audio_owner:false})")
        self.assertTrue(await self.page.locator('#audio').evaluate('a=>a.muted'))
        self.assertEqual(await self.page.evaluate("ShowAgent.status().server_muted"),False)
        self.assertEqual(await self.page.evaluate("ShowAgent.status().muted"),True)
        await self.page.evaluate("applyViewerState({audio_owner:true})")
        self.assertEqual(await self.page.evaluate("ShowAgent.status().muted"),False)

    async def test_browser_policy_and_stale_or_transferred_restore(self):
        await self.open(strict=True,setup=self.tone)
        await asyncio.sleep(.15)
        bad=await self.command('audio_set',muted=False,restore_stage_output=True,lease_id='different')
        self.assertFalse(bad['ok'],bad)
        await self.push(); self.rev-=1
        bad=await self.command('audio_set',muted=False,restore_stage_output=True)
        self.assertFalse(bad['ok'],bad)
        self.rev+=1
        ack=await self.command('audio_set',muted=False,restore_stage_output=True)
        self.assertEqual(ack['result']['output_reason'],'autoplay_blocked',ack)
        self.assertFalse(ack['result']['audio_ready'])

    async def test_newer_panic_during_delayed_play_cannot_ack_or_unmute(self):
        await self.open(kiosk=True,setup=self.tone)
        await asyncio.sleep(.15)
        await self.page.evaluate("""() => {
            const a=document.querySelector('#audio'), play=a.play.bind(a);
            a.play=async()=>{await play(); await new Promise(r=>window.releasePlay=r)};
        }""")
        msg=await self.command('audio_set',muted=False,restore_stage_output=True,wait=False)
        await self.page.wait_for_function("typeof window.releasePlay==='function'")
        self.state['audio']['muted']=True
        await self.push()
        await self.page.wait_for_function("document.querySelector('#audio').muted")
        await self.page.evaluate("releasePlay()")
        ack=await self.ack(msg)
        self.assertFalse(ack['ok'],ack)
        self.assertTrue(await self.page.locator('#audio').evaluate('a=>a.muted'))

    async def test_ppt_and_other_rtc_owner_never_create_echo(self):
        await self.open(kiosk=True)
        no_track=await self.command('audio_set',muted=False,restore_stage_output=True)
        self.assertEqual(no_track['result']['output_reason'],'no_track',no_track)
        await self.page.evaluate("applyViewerState({audio_owner:false})")
        other=await self.command('audio_set',muted=False,restore_stage_output=True)
        self.assertEqual(other['result']['output_reason'],'other_output',other)
        self.assertTrue(await self.page.locator('#audio').evaluate('a=>a.muted'))
        self.assertTrue((await self.command())['result']['started'])

    async def test_real_wav_plays_with_unchanged_ppt_and_avatar_disconnected_then_stop(self):
        await self.open(prefix='/kunyu')
        slide = self.page.locator('#stageDeckPage')
        before = await slide.screenshot()
        ack = await self.command()
        self.assertEqual((ack['ok'],ack['result']),(True,{'started':True}),ack)
        await self.page.wait_for_function('audioClips[0].playingSeen && !audioClips[0].paused && audioClips[0].currentTime>.1')
        # Check the decoded signal, not the button/status or audio.currentTime alone.
        peak = await self.page.evaluate("""async () => {
            const ctx = new AudioContext(), analyser = ctx.createAnalyser();
            const input = ctx.createMediaStreamSource(audioClips[0].captureStream());
            input.connect(analyser); await ctx.resume();
            const samples = new Float32Array(analyser.fftSize);
            let peak = 0;
            for (let n=0;n<16 && peak<.01;n++){
                await new Promise(r=>setTimeout(r,25)); analyser.getFloatTimeDomainData(samples);
                for(const x of samples) peak=Math.max(peak,Math.abs(x));
            }
            input.disconnect(); await ctx.close(); return peak;
        }""")
        self.assertGreater(peak,.01)
        self.assertEqual(before,await slide.screenshot())
        self.assertTrue(await slide.is_visible())
        self.assertIn('/3.jpg',await slide.get_attribute('src'))
        self.assertEqual(self.unexpected,[])
        self.assertTrue(self.gets[0][0].startswith('/kunyu/api/show/stage-audio/'))
        self.assertEqual(self.gets[0][1],KEY)
        self.assertEqual((await self.command('stage_audio_stop'))['result'],{'stopped':True})
        await self.assert_silent()
        self.assertEqual(before,await slide.screenshot())

    async def test_text_reminder_shows_matching_caption_then_clears_on_stop(self):
        """文字提醒：声音播放期间同一段文字上字幕，停止/播完立即撤下。"""
        await self.open()
        caption = '还剩两分钟，请留意时间。'
        ack = await self.command(text=caption)
        self.assertEqual((ack['ok'], ack['result']), (True, {'started': True}), ack)
        await self.page.wait_for_function('audioClips[0].playingSeen && !audioClips[0].paused')
        await self.page.wait_for_function(
            '(t) => (document.getElementById("vcLine")?.textContent || "").includes(t)',
            arg=caption)
        self.assertTrue(await self.page.locator('#videoCaption').evaluate(
            "el => el.classList.contains('show')"))
        self.assertEqual((await self.command('stage_audio_stop'))['result'], {'stopped': True})
        await self.assert_silent()
        await self.page.wait_for_function(
            '() => (document.getElementById("vcLine")?.textContent || "") === ""')
        self.assertFalse(await self.page.locator('#videoCaption').evaluate(
            "el => el.classList.contains('show')"))

    async def test_primary_reminder_independent_of_avatar_owner_on_ppt(self):
        await self.open(prefix='/kunyu')
        slide = self.page.locator('#stageDeckPage')
        before = await slide.screenshot()
        await self.page.evaluate("applyViewerState({audio_owner:false})")
        self.assertTrue(await self.page.locator('#audio').evaluate('a => a.muted && !a.srcObject'))
        ack = await self.command()
        self.assertEqual((ack['ok'], ack['result']), (True, {'started': True}), ack)
        await self.push()  # Reapplying the same RTC mix must not cancel this WAV.
        await self.page.wait_for_function(
            'audioClips.length===1 && audioClips[0].playingSeen && !audioClips[0].paused && audioClips[0].currentTime>.1')
        self.assertEqual(before, await slide.screenshot())
        self.assertEqual(self.unexpected, [])
        self.assertTrue(await self.page.locator('#audio').evaluate('a => a.muted'))
        # Native mute while RTC is already muted: no #audio.muted edge to observe.
        await self.page.evaluate("const v=document.querySelector('#video');v.muted=true;v.volume=.75;")
        await self.assert_silent()
        refused = await self.command()
        self.assertFalse(refused['ok'])
        self.assertIn('本页已静音', refused['error'])

    async def test_reminder_preserves_local_zero_and_unknown_programme_state(self):
        await self.open()
        await self.page.evaluate("applyViewerState({audio_owner:false});document.querySelector('#audio').volume=0")
        refused = await self.command()
        self.assertFalse(refused['ok'])
        self.assertIn('音量为零', refused['error'])
        self.assertEqual(self.gets, [])
        await self.page.evaluate("document.querySelector('#audio').volume=.5")
        self.state['audio'] = {}
        await self.push()
        refused = await self.command()
        self.assertFalse(refused['ok'])
        self.assertIn('尚未同步', refused['error'])
        self.assertEqual(self.gets, [])

    async def test_browser_policy_denial_is_not_an_ack_of_playback(self):
        await self.open(strict=True)
        ack = await self.command()
        self.assertFalse(ack['ok'],ack)
        self.assertIn('浏览器阻止播放',ack['error'])
        await self.assert_silent()
        await self.page.mouse.click(10,10)
        self.assertEqual((await self.command())['result'],{'started':True})

    async def test_stop_invalidates_inflight_download_and_old_generations(self):
        await self.open()
        self.block=True
        old=await self.command(wait=False)
        await asyncio.wait_for(self.fetching.wait(),2)
        self.assertTrue((await self.command('stage_audio_stop'))['ok'])
        self.release.set()
        self.assertFalse((await self.ack(old))['ok'])
        self.assertFalse((await self.command(generation=1))['ok'])
        await self.page.wait_for_timeout(120)
        self.assertEqual(await self.page.evaluate('audioClips.length'),0)

    async def test_panic_then_recover_and_meeting_end(self):
        await self.open()
        self.assertTrue((await self.command())['ok'])
        self.state['audio']['muted']=True
        await self.push()
        await self.assert_silent()
        self.assertFalse((await self.command())['ok'])
        self.state['audio']['muted']=False
        await self.push()
        await self.page.wait_for_timeout(80)
        await self.assert_silent()  # unmute does not replay.
        self.assertTrue((await self.command())['ok'])
        self.state['meeting']['running']=False
        await self.push(bump=False)
        await self.assert_silent()

    async def test_lease_transfer_and_expiry(self):
        await self.open()
        self.assertTrue((await self.command())['ok'])
        self.state['lease']['id']='new'
        await self.push()
        await self.assert_silent()
        self.assertFalse((await self.command())['ok'])
        self.state['lease']['id']='lease-fixture'
        self.state['lease']['expires_at']=int(time.time()*1000)+650
        await self.push()
        self.assertTrue((await self.command())['ok'])
        await self.assert_silent()

    async def test_stage_opens_before_lease_and_renew_without_programme_change(self):
        lease=self.state['lease']
        self.state['lease']=None
        await self.open()
        self.assertFalse((await self.command())['ok'])
        lease['expires_at']=int(time.time()*1000)+650
        self.state['lease']=lease
        await self.push(bump=False)
        self.assertTrue((await self.command())['ok'])
        self.state['lease']['expires_at']=int(time.time()*1000)+10000
        await self.push(bump=False)
        await self.page.wait_for_timeout(800)
        self.assertTrue(await self.page.evaluate("!audioClips.at(-1).paused"))
        self.state['lease']=None
        await self.push(bump=False)
        await self.assert_silent()

    async def test_viewer_hello_cannot_fetch_even_if_command_arrives(self):
        self.viewer=True
        await self.open()
        self.assertFalse((await self.command())['ok'])
        self.assertEqual(self.gets,[])
        await self.page.evaluate("document.querySelector('#audio').volume=0")
        denied=await self.command('audio_set',muted=False,restore_stage_output=True)
        self.assertFalse(denied['ok'],denied)
        self.assertEqual(await self.page.locator('#audio').evaluate('a=>a.volume'),0)

    async def test_bad_id_wrong_type_and_old_build_are_fail_closed(self):
        await self.open()
        self.assertFalse((await self.command(clip_id='https://elsewhere.invalid/one'))['ok'])
        self.assertEqual(self.gets,[])
        self.content_type='text/html'
        self.assertFalse((await self.command())['ok'])
        await self.stage.send_json({'type':'hello','data':{'state':self.state}})
        self.assertFalse((await self.command())['ok'])
        self.assertEqual(len(self.gets),1)

    async def test_ws_close_aborts_queued_download_without_replaying_after_reconnect(self):
        self.block=True
        await self.open()
        ws=self.stage
        old=await self.command(wait=False)
        await asyncio.wait_for(self.fetching.wait(),2)
        await ws.close()
        self.release.set()
        async with asyncio.timeout(4):
            while self.stage is ws:
                await asyncio.sleep(.02)
        await self.page.wait_for_timeout(100)
        self.assertEqual(await self.page.evaluate('audioClips.length'),0)
        self.assertNotIn(old,self.acks)
        self.assertTrue((await self.command(generation=1))['ok'])

    async def test_local_mute_stops_clip(self):
        await self.open()
        self.assertTrue((await self.command())['ok'])
        await self.page.evaluate("document.querySelector('#audio').muted=true")
        await self.assert_silent()

if __name__=='__main__':
    unittest.main(verbosity=2)
