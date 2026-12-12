"""Real two-process Chromium: director -> aiohttp -> primary stage (loopback only).
Run: PYTHONPATH=. CHROMIUM_PATH=... ALT_CHROMIUM_PATH=... python tests/verify_reminder_paging.py
Uses actual console-next.html / index.html and media element; supplies only synthetic
slide images, a held WAV synthesizer and a controllable host cursor. No real mic/PA.
"""
import asyncio
import io
import math
import os
from pathlib import Path
import struct
import sys
import threading
from types import SimpleNamespace
from unittest.mock import patch
import uuid
import wave

from aiohttp import web
from aiohttp.test_utils import TestServer
from playwright.async_api import async_playwright
from server import programme_routes, show_routes, stage_audio
from server.show_state import ShowState

WEB = Path(__file__).resolve().parents[1] / 'web'
SCENARIOS = ['mixed-direct', 'gap-speaker', 'gap-lease', 'gap-host', 'gap-panic', 'gap-stop',
             'synth-legacy', 'synth-page', 'download-page', 'download-speaker', 'download-cue',
             'download-lease', 'download-stop', 'play-page', 'play-stop', 'play-cue', 'play-speaker', 'play-lease',
             'ready-page', 'ready-speaker', 'ready-cue', 'ready-lease', 'ready-stop',
             'commit-speaker', 'commit-cue', 'commit-lease', 'commit-stop']


def tone():
    output = io.BytesIO()
    with wave.open(output, 'wb') as wav:
        wav.setparams((1, 2, 16000, 0, 'NONE', 'none'))
        wav.writeframes(b''.join(struct.pack('<h', int(math.sin(2*math.pi*440*i/16000)*8192))
                                 for i in range(48000)))
    return output.getvalue()


OBSERVE = """
window.clips=[]; window.calls=0; window.playing=0; window.mutedStarts=0; window.waitingToPlay=false;
const revoked = new Set(), revoke = URL.revokeObjectURL.bind(URL);
URL.revokeObjectURL = url => { revoked.add(url); revoke(url); };
window.released = () => clips.every(c => c.paused && !c.hasAttribute('src') &&
    c.readyState === 0 && c.networkState === 0 && revoked.has(c.initialUrl));
const wsSend = WebSocket.prototype.send;
window.readyCount = 0;
WebSocket.prototype.send = function(raw) {
    if (typeof raw === 'string') {
        const msg = JSON.parse(raw);
        if (msg.type === 'ack' && msg.result?.ready === true) {
            readyCount++;
            if (window.delayReady) {
                window.releaseReady = () => wsSend.call(this, raw);
                return;
            }
        }
    }
    return wsSend.call(this, raw);
};
window.WebSocket = class extends WebSocket {
    constructor(...args) {
        super(...args);
        let held = [], paused = false;
        this.addEventListener('message', evt => {
            if (typeof evt.data !== 'string') return;
            // Hold the last server-to-stage permission and subsequent frames
            // in actual WS order, never reorder a newer stop before that grant.
            const action = JSON.parse(evt.data)?.action;
            if (window.holdCommit && !paused && !window.delayedCommit && action === 'stage_audio_commit') {
                paused = window.delayedCommit = true;
                window.releaseCommit = (gap = 0) => {
                    // Retain WS order but delay the queued revocation behind the grant.
                    if (gap) {
                        paused = false;
                        this.dispatchEvent(new MessageEvent('message', {data: held.shift()}));
                        paused = true;
                        setTimeout(() => window.releaseCommit(), gap);
                        return;
                    }
                    paused = false;
                    for (const data of held) this.dispatchEvent(new MessageEvent('message', {data}));
                    held = [];
                };
            }
            if (paused) {
                if (action === 'stage_audio_stop') window.heldStop = true;
                held.push(evt.data);
                evt.stopImmediatePropagation();
            }
        });
    }
};
window.Audio = class extends Audio {
    constructor(...args) {
        super(...args);
        if (String(args[0]).startsWith('blob:')) {
            this.initialUrl = this.src; clips.push(this);
            this.addEventListener('playing', () => { if (!this.muted && this.volume>0) playing++; else mutedStarts++; });
        }
    }
    async play() {
        if (clips.includes(this)) calls++;
        if (window.delayNativePlay && !window.waitingToPlay && clips.includes(this)) {
            window.waitingToPlay=true;
            await new Promise(resolve => window.releasePlay=resolve);
            // Native load() aborts a pending play(). Do not start a *new*
            // play on a source-less element after production called load().
            if (!this.hasAttribute('src')) throw new DOMException('load()', 'AbortError');
        }
        return super.play();
    }
};
"""
PEAK = """async () => {
  const ctx = new AudioContext(), a=ctx.createAnalyser(), source=ctx.createMediaStreamSource(clips[0].captureStream());
  source.connect(a); await ctx.resume();
  const samples = new Float32Array(a.fftSize); let peak=0;
  for (let i=0;i<20 && peak<.01;i++) {
    await new Promise(r=>setTimeout(r,25)); a.getFloatTimeDomainData(samples);
    for(const x of samples) peak=Math.max(peak,Math.abs(x));
  }
  source.disconnect(); await ctx.close(); return peak;
}"""


async def until(page, probe):
    # Poll native browser observables without injecting eval into CSP pages.
    async def poll():
        while not await page.evaluate(probe):
            await page.wait_for_timeout(25)
    await asyncio.wait_for(poll(), 5)


async def exercise(primary, control, name):
    when, event = name.split('-')
    gap = when == 'gap'
    if gap:
        when = 'commit'
    brain = SimpleNamespace(state='discussing', current=0, item_started_at=10.,
                            run_id='lab:1', _lock=threading.Lock(),
                            agenda=[{'id': 'a', 'speaker': '甲'}, {'id': 'b', 'speaker': '乙'}])
    host = SimpleNamespace(runner=SimpleNamespace(brain=brain, started_at=10.),
                           LIVE_STATES=('discussing', 'closing'))
    state = ShowState('', '')
    bridge = show_routes.StageBridge(state)
    # A pre-upgrade server sends a single play instead of preparing and
    # rechecking the speaker. No bound full-screen clip may use that shortcut.
    if name == 'mixed-direct':
        send = bridge.send_command

        async def old_wire(action, *args, **kwargs):
            return await send('stage_audio_play' if action == 'stage_audio_prepare' else action,
                              *args, **kwargs)

        bridge.send_command = old_wire
    entered, resume, done = asyncio.Event(), asyncio.Event(), asyncio.Event()
    status = []
    downloads = []
    raw = tone()

    async def command(action, **args):
        s = state.snapshot()
        return await state.execute({'actor': 'fixture', 'action': action, 'args': args,
                                    'command_id': uuid.uuid4().hex,
                                    'expected_revision': s['revision'],
                                    'lease_id': (s.get('lease') or {}).get('id')}, deliver=bridge)

    async def deck(cue):
        binding = {} if event == 'legacy' else dict(rundown_id='annual', cue_id=cue)
        await command('graphic_preview', id=cue*32, page=3, pages=8, kind='deck', layout='full',
                      title='报告', text='报告', **binding)
        await command('graphic_take')

    async def synth(*args, **kwargs):
        if when == 'synth':
            entered.set()
            await resume.wait()
        return raw, 'fixture', 'audio/wav'

    @web.middleware
    async def hold(request, handler):
        try:
            response = await handler(request)
        except asyncio.CancelledError:
            if request.path == '/api/show/stage-audio' and request.method == 'POST':
                status.append('client-abort')
                done.set()
            raise
        if request.path == '/api/show/stage-audio' and request.method == 'POST':
            status.append(response.status)
            done.set()
        if (request.path.startswith('/api/show/stage-audio/') and request.method == 'GET'
                and response.status == 200 and response.content_type == 'audio/wav'):
            downloads.append(len(response.body))
            if when == 'download':
                # The server has authorized the complete response, not just the URL.
                entered.set()
                await resume.wait()
        return response

    async def static(request):
        path = request.path
        if path.startswith('/api/show/decks/'):
            color = '#bc1024' if path.endswith('/3.jpg') else '#e3edff'
            svg = ('<svg xmlns="http://www.w3.org/2000/svg" width="1600" height="900">'
                   f'<path fill="{color}" d="M0 0h1600v900H0z"/></svg>')
            return web.Response(text=svg, content_type='image/svg+xml')
        if path.startswith('/api/'):
            return web.json_response({'code': 0, 'data': {}})
        f = (WEB / path.lstrip('/')).resolve()
        if WEB in f.parents and f.is_file():
            return web.FileResponse(f)
        raise web.HTTPNotFound()

    app = web.Application(middlewares=[hold])
    app[show_routes.SHOW_STATE] = state
    app[show_routes.SHOW_STAGE] = bridge
    app.router.add_get('/api/show/ws', show_routes.show_ws)
    app.router.add_get('/api/show/state', show_routes.show_state_get)
    app.router.add_post('/api/show/command', show_routes.show_command_post)
    stage_audio.setup(app, bridge, show_routes._authorized)
    app.router.add_route('GET', '/{tail:.*}', static)
    await command('lease_acquire')
    state.update_meeting({'running': True, 'instance_id': 'fixture', 'program_session_id': 'lab'})
    await deck('a')
    await command('lease_release')
    server = TestServer(app)
    await server.start_server()
    stage = await primary.new_page(viewport={'width': 960, 'height': 540})
    director = await control.new_page(viewport={'width': 1440, 'height': 960})
    origin = str(server.make_url('/'))
    errors = []
    try:
        with patch.dict(sys.modules, {'host.runner': host}), patch.object(programme_routes, '_synth_wav', synth):
            for p in (stage, director):
                await p.route('**/*', lambda r: r.continue_() if r.request.url.startswith(origin) else r.abort())
                p.set_default_timeout(4800)
                p.on('pageerror', lambda error: errors.append(str(error)))
            await stage.add_init_script(OBSERVE)
            await stage.goto(origin+'index.html?show_control=1&token=lab')
            await until(stage, "document.getElementById('stageDeckPage').naturalWidth>0")
            await stage.mouse.click(10, 10)  # activate browser audio policy for this fixture only
            await director.goto(origin+'console-next.html?rehearsal=1&token=lab')
            await director.evaluate("async()=>{await KunyuRehearsal.refresh(); await KunyuRehearsal.acquire()}")
            await director.click('#stageAudioNotice')
            await director.click('#stageAudioPreset')
            if when == 'play':
                await stage.evaluate('window.delayNativePlay=true')
            if when == 'ready':
                await stage.evaluate('window.delayReady=true')
            if when == 'commit':
                await stage.evaluate('window.holdCommit=true')
            await director.click('#stageAudioSend')
            if name == 'mixed-direct':
                await asyncio.wait_for(done.wait(), 5)
                assert status == [409] and not downloads, (status, downloads)
                assert await stage.evaluate('!clips.length && !playing && !calls && !readyCount')
                assert bridge.stage_audio.clip is None and not errors, errors
                print(name, 'OK: one-shot refused before download', flush=True)
                return
            if when == 'commit':
                await until(stage, 'typeof window.releaseCommit === "function"')
            elif when == 'ready':
                await until(stage, 'typeof window.releaseReady === "function"')
            elif when == 'play':
                await until(stage, 'waitingToPlay')
            else:
                await asyncio.wait_for(entered.wait(), 3)
            if event == 'page':
                await director.click('#stageAudioClose')
                await director.click('#pgNext')
                await until(stage, """() => {
                    const img=document.getElementById('stageDeckPage');
                    return !img.hidden && img.currentSrc.endsWith('/4.jpg') && img.complete && img.naturalWidth>0;
                }""")
                await director.click('#stageAudioNotice')
            elif event == 'panic':
                await command('panic')
                await command('recover')
            elif event == 'host':
                brain.state = 'idle'
                state.update_meeting({'running': False, 'instance_id': 'fixture', 'program_session_id': 'lab'})
            elif event == 'speaker':
                brain.agenda[0]['speaker'] = '乙'
            elif event == 'cue':
                brain.current, brain.item_started_at = 1, 20.
                if when != 'commit':
                    await deck('b')  # final frame test advances only the host cursor
            elif event == 'lease':
                await command('lease_takeover', expected_lease_id=state.active_lease()['id'])
            elif event == 'stop':
                await director.click('#stageAudioStop')
                if when == 'commit':
                    await until(stage, 'window.heldStop')
                else:
                    await until(director, "document.getElementById('stageAudioStatus').textContent==='已停止语音提醒'")
            resume.set()
            if when == 'commit':
                if gap:
                    await until(stage, 'window.heldStop')
                    await stage.evaluate('releaseCommit(220)')
                else:
                    await stage.evaluate('releaseCommit()')
            elif when == 'ready':
                await stage.evaluate('releaseReady()')
            elif when == 'play':
                await stage.evaluate('releasePlay()')
            await asyncio.wait_for(done.wait(), 5)
            assert downloads == [len(raw)], downloads
            if event in ('legacy', 'page'):
                await until(stage, 'clips[0]?.currentTime>.10 && !clips[0].paused')
                peak = await stage.evaluate(PEAK)
                assert peak > .01, peak
                assert await stage.evaluate('playing===1 && clips.length===1 && calls===1')
                expected = 0 if event == 'legacy' else 1
                assert await stage.evaluate('mutedStarts') == expected
                assert status == [200], status
                assert await stage.evaluate('readyCount') == expected
                await director.click('#stageAudioStop')
                await until(director, "document.getElementById('stageAudioStatus').textContent==='已停止语音提醒'")
                await until(stage, 'released()')
                assert state.snapshot()['graphic']['program']['page'] == 3 + expected
                print(name, 'OK: page', 3 + expected, 'one play, PCM peak', round(peak, 4), 'stopped', flush=True)
            else:
                await stage.wait_for_timeout(400 if gap else 180)
                starts = await stage.evaluate('playing')
                assert starts == 0, (name, status, 'audible starts', starts)
                assert status == [409] or (event == 'stop' and status == ['client-abort']), status
                if event == 'stop':
                    await until(director, "document.getElementById('stageAudioStatus').textContent==='已停止语音提醒'")
                assert bridge.stage_audio.clip is None, 'voice lane not released'
                await until(stage, 'released()')
                print(name, 'OK: no late playback', status, flush=True)
            assert not errors, errors
    except Exception:
        print(name, 'errors:', errors, 'HTTP:', status, 'clips:', await stage.evaluate('[clips.length,playing,mutedStarts,calls]'),
              'director:', await director.locator('#stageAudioStatus').text_content(timeout=500), flush=True)
        raise
    finally:
        resume.set()
        await stage.close()
        await director.close()
        await server.close()


async def main():
    async with async_playwright() as pw:
        async def launch(binary):
            return await pw.chromium.launch(executable_path=binary,
                args=['--autoplay-policy=document-user-activation-required'])
        first = await launch(os.getenv('CHROMIUM_PATH'))
        second = await launch(os.getenv('ALT_CHROMIUM_PATH') or os.getenv('CHROMIUM_PATH'))
        failures = []
        try:
            for primary, control in [(first, second), (second, first)]:
                print('stage', primary.version, 'director', control.version, flush=True)
                for scenario in sys.argv[1:] or SCENARIOS:
                    try:
                        await exercise(primary, control, scenario)
                    except Exception as exc:
                        failures.append((primary.version, scenario, str(exc)))
                        print('FAIL', scenario, str(exc), flush=True)
        finally:
            await first.close()
            await second.close()
        if failures:
            raise AssertionError(failures)


if __name__ == '__main__':
    with patch.dict(os.environ, {'KUNYU_CONTROL_TOKEN': 'lab'}):
        asyncio.run(main())
