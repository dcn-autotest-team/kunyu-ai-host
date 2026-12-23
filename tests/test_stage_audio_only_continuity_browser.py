"""Real Chromium + real index.html + real RemoteMuseAvatar audio-only line.

Regression for the release-blocking stage flicker: an audio-only fixed-cache
line used to enqueue PCM without pictures, starving the WebRTC video track for
the whole line.  The stage's 10s video-stall watchdog then rebuilt the receiver,
flashing the standby cover (carousel) -> raw avatar -> Xiaotai canvas and
interrupting audio.  Assert the whole line stays on one source with audio live.
"""
import asyncio
import json
import os
import sys
import threading
import time
import types
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / 'web'

# Optional audio codecs are not exercised by audio-only playback; stub them on
# hosts where they are absent so the browser/RTC fixture can still run.
for _name in ('resampy', 'soundfile'):
    try:
        __import__(_name)
    except ImportError:
        _mod = types.ModuleType(_name)
        _mod.resample = lambda *a, **k: a[0]
        _mod.write = lambda *a, **k: None
        sys.modules[_name] = _mod
if os.name == 'nt' and 'fcntl' not in sys.modules:
    try:
        __import__('fcntl')
    except ImportError:
        _fc = types.ModuleType('fcntl')
        _fc.flock = lambda *a, **k: None
        _fc.LOCK_EX, _fc.LOCK_SH, _fc.LOCK_UN = 1, 0, 2
        sys.modules['fcntl'] = _fc

try:
    import numpy as np
    from aiohttp import web
    from aiortc import RTCPeerConnection, RTCSessionDescription
    from aiortc.contrib.media import MediaRelay
    from playwright.async_api import async_playwright
except Exception as _exc:  # pragma: no cover - optional test environment
    NP = None
    _MISSING = _exc
else:
    _MISSING = None


PROBE = r"""
(() => {
  const probe = { samples: [], transitions: [], errors: [] };
  window.addEventListener('error', e => probe.errors.push(String(e.message || e.error)));
  probe.bindAudio = () => {
    const a = document.getElementById('audio');
    if (!a || !a.srcObject || probe.ctx) return;
    try {
      probe.ctx = new AudioContext();
      probe.src = probe.ctx.createMediaStreamSource(a.srcObject);
      probe.an = probe.ctx.createAnalyser(); probe.an.fftSize = 1024;
      probe.gain = probe.ctx.createGain(); probe.gain.gain.value = 0;
      probe.src.connect(probe.an); probe.an.connect(probe.gain); probe.gain.connect(probe.ctx.destination);
      probe.ctx.resume().catch(() => {});
    } catch (e) { probe.errors.push('audio probe: ' + e); }
  };
  probe.watch = () => {
    probe.violations = [];
    probe.ticks = 0;
    probe.watching = true;
    const check = () => {
      if (!probe.watching) return;
      probe.ticks++;
      const v = document.getElementById('bigscreenVideo');
      const empty = document.getElementById('bigscreenEmpty');
      const canvas = v ? v.parentElement.querySelector('canvas.a924-programme-plane') : null;
      const cover = !!empty && getComputedStyle(empty).display !== 'none';
      const canvasShown = !!(canvas && canvas.isConnected && getComputedStyle(canvas).visibility !== 'hidden'
                             && canvas.hasAttribute('data-tai') && canvas.closest('#bigscreen'));
      if (cover && probe.violations.length < 30)
        probe.violations.push({kind: 'cover', t: Math.round(performance.now())});
      if (!canvasShown && probe.violations.length < 30)
        probe.violations.push({kind: 'canvas_missing', t: Math.round(performance.now())});
      if (typeof connState !== 'undefined' && connState !== 'connected'
          && probe.violations.length < 30)
        probe.violations.push({kind: 'conn_' + connState, t: Math.round(performance.now())});
      if (typeof drivingState !== 'undefined' && drivingState !== 'live'
          && probe.violations.length < 30)
        probe.violations.push({kind: 'driving_' + drivingState, t: Math.round(performance.now())});
      requestAnimationFrame(check);
    };
    requestAnimationFrame(check);
  };
  probe.stopWatch = () => { probe.watching = false; };
  probe.snapshot = async () => {
    const a = document.getElementById('audio');
    const v = document.getElementById('bigscreenVideo');
    const empty = document.getElementById('bigscreenEmpty');
    const canvas = v ? v.parentElement.querySelector('canvas.a924-programme-plane') : null;
    let rms = 0;
    if (probe.an) {
      const buf = new Float32Array(probe.an.fftSize);
      probe.an.getFloatTimeDomainData(buf);
      let sum = 0; for (let i = 0; i < buf.length; i++) sum += buf[i] * buf[i];
      rms = Math.sqrt(sum / buf.length);
    }
    let stats = {};
    if (typeof pc !== 'undefined' && pc) {
      try {
        const rep = await pc.getStats();
        rep.forEach(r => {
          if (r.type !== 'inbound-rtp') return;
          if ((r.kind || r.mediaType) === 'audio') stats.audio = {
            bytes: r.bytesReceived, packets: r.packetsReceived,
            energy: r.totalAudioEnergy, samples: r.totalSamplesReceived };
          if ((r.kind || r.mediaType) === 'video') stats.video = {
            bytes: r.bytesReceived, packets: r.packetsReceived, frames: r.framesDecoded };
        });
      } catch (_) {}
    }
    return {
      t: Math.round(performance.now()),
      conn: typeof connState === 'undefined' ? null : connState,
      driving: typeof drivingState === 'undefined' ? null : drivingState,
      cover: !!empty && getComputedStyle(empty).display !== 'none',
      bigscreen: !document.getElementById('bigscreen').hidden,
      canvas: !!(canvas && canvas.isConnected && getComputedStyle(canvas).visibility !== 'hidden'
                 && canvas.hasAttribute('data-tai') && !!canvas.closest('#bigscreen')),
      canvasMotion: canvas ? canvas.dataset.motion : null,
      audioPaused: a ? a.paused : null,
      audioMuted: a ? a.muted : null,
      audioTracks: a?.srcObject ? a.srcObject.getAudioTracks().map(t => ({
        state: t.readyState, muted: t.muted, enabled: t.enabled })) : [],
      videoFrames: v ? (v.getVideoPlaybackQuality?.().totalVideoFrames || 0) : 0,
      rms, stats,
      navigations: performance.getEntriesByType('navigation').length,
    };
  };
  window.__probe = probe;
})();
"""


def _make_avatar():
    """Real RemoteMuseAvatar render loop + HumanPlayer output, no TTS/GPU."""
    import avatars.remote_m150_avatar as rmod
    from server.webrtc import HumanPlayer
    from streamout.webrtc import WebRTCOutput

    opt = types.SimpleNamespace(
        fps=30, tts='edgetts', transport='webrtc', sessionid='fixture-session',
        avatar_id='', batch_size=16, customopt=[], render_url='http://render.invalid',
        REF_FILE='v1')

    def base_init(self, opt):
        self.opt = opt
        self.sample_rate = 16000
        self.chunk = 320
        self.sessionid = 'fixture-session'
        self.speaking = False
        self.recording = False
        self.custom_audiotype = 0
        self.custom_img_cycle = {}
        self.custom_audio_cycle = {}
        self.custom_audio_index = {}
        self.custom_index = {}
        self.batch_size = 16
        self.msgqueues = []

    with patch.object(rmod.BaseAvatar, '__init__', base_init), \
         patch.object(rmod.RemoteMuseAvatar, '_load_idle_frame',
                      staticmethod(lambda _aid: np.full((90, 160, 3), (40, 160, 40), np.uint8))):
        avatar = rmod.RemoteMuseAvatar(opt)
    avatar.record_audio_data = lambda _x: None
    avatar.record_video_data = lambda _x: None
    player = HumanPlayer(avatar)
    output = WebRTCOutput(opt)
    output._player = player
    avatar.output = output

    def render(quit_event):
        avatar._render_quit = quit_event
        avatar.output.start()
        avatar._render_audio_first_loop(quit_event)
        avatar.output.stop()

    avatar.render = render
    return avatar, player, rmod


class _Fixture:
    def __init__(self):
        self.avatar, self.player, self.rmod = _make_avatar()
        self.relay = MediaRelay()
        self.pcs = []
        self.requests = []
        from server.show_routes import SHOW_STAGE, setup_show_routes
        from server.show_state import ShowState
        self.setup_show_routes = setup_show_routes
        self.SHOW_STAGE = SHOW_STAGE
        self.state = ShowState(state_path='', audit_path='')
        self.state._display['bigscreen'] = True
        self.state._display['presenter'] = 'a924-glide-b'
        self.state._avatar['desired'] = 'connected'
        self.state._avatar['sessionid'] = 'fixture-session'
        self.state._avatar['conn'] = 'connected'
        self.state._meeting.update({
            'running': True, 'state': 'discussing', 'instance_id': 'inst-fixture',
            'program_session_id': 'fixture-session', 'started_at': int(time.time()) - 30})
        self.state._revision = 100
        self.viewer_instance = 0
        self.producer = None

    async def offer(self, request):
        body = await request.json()
        self.requests.append((time.perf_counter(), request.path, bool(body.get('resume'))))
        pc = RTCPeerConnection()
        self.pcs.append(pc)

        @pc.on('datachannel')
        async def on_dc(channel):
            try:
                channel.send(json.dumps({
                    'type': 'viewer_state', 'audio_owner': True,
                    'viewer_count': 1, 'role': 'stage'}))
            except Exception:
                pass

        await pc.setRemoteDescription(RTCSessionDescription(sdp=body['sdp'], type=body['type']))
        pc.addTrack(self.relay.subscribe(self.player.audio))
        pc.addTrack(self.relay.subscribe(self.player.video))
        answer = await pc.createAnswer()
        await pc.setLocalDescription(answer)
        for _ in range(100):
            if pc.iceGatheringState == 'complete':
                break
            await asyncio.sleep(0.02)
        self.viewer_instance += 1
        return web.json_response({
            'sdp': pc.localDescription.sdp, 'type': pc.localDescription.type,
            'sessionid': 'fixture-session', 'audio_owner': True,
            'viewer_instance': self.viewer_instance, 'voice': 'v1'})

    async def viewer_leave(self, request):
        try:
            await request.json()
        except Exception:
            pass
        return web.json_response({'code': 0, 'detached': 0})

    def start_audio_only_line(self, seconds, audio=None):
        """Run the real CachedClipPlayer audio-only feeder for one line."""
        from avatars.fixed_cache_player import CachedClipPlayer
        chunks = int(seconds * 50)
        if audio is None:
            audio = (np.sin(np.arange(chunks * 320) * 0.2) * 0.2).astype(np.float32)
        audio = np.asarray(audio, dtype=np.float32)
        avatar = self.avatar
        with avatar._buf_lock:
            seq = avatar._reserve_turn_locked()
            avatar._turns[seq].has_pcm = True
        meta = {'text': '长台词', '_display_text': '长台词', 'kind': 'advance',
                '_remote_speech_id': seq}
        player = CachedClipPlayer.__new__(CachedClipPlayer)
        self.producer = threading.Thread(
            target=player._run_audio_only,
            args=(avatar, audio, meta, avatar._active_generation, seq, True),
            daemon=True)
        self.producer.start()

    async def make_app(self):
        app = web.Application()
        app['rtc_manager'] = types.SimpleNamespace(
            open_stage_stream=lambda *a, **k: None,
            close_stage_stream=lambda *a, **k: None)
        self.setup_show_routes(app, state=self.state)
        app.router.add_post('/offer', self.offer)
        app.router.add_post('/api/rtc/stage-resume', self.offer)
        app.router.add_post('/api/rtc/viewer-leave', self.viewer_leave)

        async def fallback(request):
            if request.path.startswith('/api/'):
                if request.path == '/api/admin/sessions':
                    return web.json_response({'code': 0, 'data': {'sessions': [
                        {'sessionid': 'fixture-session', 'REF_FILE': 'v1'}]}})
                return web.json_response({'code': 0, 'data': {}})
            if request.path in ('/', '/index.html'):
                path = WEB / 'index.html'
            else:
                path = WEB / request.path.lstrip('/')
            if path.is_file():
                return web.FileResponse(path)
            return web.Response(
                text='',
                content_type='text/css' if request.path.endswith('.css') else 'text/javascript')

        app.router.add_route('*', '/{tail:.*}', fallback)
        return app

    async def close(self):
        for pc in self.pcs:
            try:
                await pc.close()
            except Exception:
                pass
        try:
            await self.player.close()
        except Exception:
            pass


class StageAudioOnlyContinuity(unittest.IsolatedAsyncioTestCase):
    CLIP_SEC = 13.0  # crosses the stage's 10s video-stall watchdog

    async def asyncSetUp(self):
        if _MISSING is not None:
            raise unittest.SkipTest(f'browser/RTC fixture unavailable: {_MISSING}')
        self._cleanups = []

    async def _check_viewport(self, width, height):
        fx = _Fixture()
        app = await fx.make_app()
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, '127.0.0.1', 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        base = f'http://127.0.0.1:{port}'
        pw = await async_playwright().start()
        browser = await pw.chromium.launch(
            executable_path=os.getenv('KUNYU_TEST_CHROMIUM') or os.getenv('CHROMIUM_BIN'),
            args=['--no-sandbox', '--autoplay-policy=no-user-gesture-required'])
        context = await browser.new_context(
            viewport={'width': width, 'height': height}, has_touch=width < 640, is_mobile=width < 640)
        page = await context.new_page()
        page_errors = []
        page.on('pageerror', lambda error: page_errors.append(str(error)))
        try:
            await page.add_init_script(PROBE)
            await page.goto(base + '/index.html?show_control=1&rundown_id=fixture-rundown')
            await page.mouse.click(10, 10)
            await page.wait_for_function(
                'window.ShowAgent && ShowAgent.status().transport === "ws"', timeout=8000)
            await page.evaluate('window.kunyuAllowAutoBigscreen = () => true')
            await page.wait_for_function(
                "connState === 'connected' && drivingState === 'live'", timeout=12000)
            await page.evaluate('enterBigScreen()')
            await page.wait_for_selector('#bigscreen canvas.a924-programme-plane[data-tai]', timeout=8000)
            await page.evaluate('window.__probe.bindAudio()')
            await page.wait_for_timeout(1200)
            await app[fx.SHOW_STAGE].push_state()
            await page.wait_for_timeout(300)
            before = await page.evaluate('window.__probe.snapshot()')
            self.assertFalse(before['cover'], before)
            self.assertTrue(before['canvas'], before)
            self.assertTrue(before['bigscreen'], before)
            self.assertTrue(before['audioTracks'] and before['audioTracks'][0]['state'] == 'live', before)
            await page.evaluate('window.__probe.watch()')

            fx.start_audio_only_line(self.CLIP_SEC)
            samples = []
            deadline = time.monotonic() + self.CLIP_SEC
            while time.monotonic() < deadline:
                await asyncio.sleep(0.25)
                samples.append(await page.evaluate('window.__probe.snapshot()'))
            # Give the final stats/receipt one tick without triggering an idle exit.
            await asyncio.sleep(0.5)
            after = await page.evaluate('window.__probe.snapshot()')
            samples.append(after)
            errors = await page.evaluate('window.__probe.errors')
            await page.evaluate('window.__probe.stopWatch()')
            violations = await page.evaluate('window.__probe.violations')
            ticks = await page.evaluate('window.__probe.ticks')
            requests = list(fx.requests)

            # Source must not change during the line (checked at frame rate):
            # no cover, no canvas loss, no receiver rebuild, no page reload.
            self.assertGreater(ticks, 200, 'frame-rate source monitor did not run')
            self.assertEqual(violations, [])
            self.assertEqual([p for _, p, _ in requests], ['/offer'], requests)
            self.assertEqual(requests[0][2], False)
            for sample in samples:
                self.assertIn(sample['conn'], ('connected',), sample)
                self.assertIn(sample['driving'], ('live',), sample)
                self.assertFalse(sample['cover'], sample)
                self.assertTrue(sample['canvas'], sample)
                self.assertTrue(sample['bigscreen'], sample)
                self.assertEqual(sample['navigations'], 1, sample)
                self.assertFalse(sample['audioPaused'], sample)
                self.assertFalse(sample['audioMuted'], sample)
                self.assertTrue(sample['audioTracks'], sample)
                self.assertEqual(sample['audioTracks'][0]['state'], 'live', sample)
                self.assertFalse(sample['audioTracks'][0]['muted'], sample)
            # Video frames keep arriving (hold/idle pictures) throughout the line.
            video_frames = [s['stats'].get('video', {}).get('frames') for s in samples
                            if s['stats'].get('video')]
            self.assertTrue(video_frames, samples[-1])
            self.assertGreater(video_frames[-1] - video_frames[0], 40,
                               f'video track starved: {video_frames[:4]}..{video_frames[-4:]}')
            # Audio is received and has real energy, not just a live element.
            audio = [s['stats'].get('audio', {}) for s in samples if s['stats'].get('audio')]
            self.assertTrue(audio, samples[-1])
            self.assertGreater(audio[-1].get('bytes', 0) - audio[0].get('bytes', 0), 20000, audio)
            self.assertGreater(audio[-1].get('energy', 0), audio[0].get('energy', 0) + 0.05, audio)
            peak_rms = max(s['rms'] for s in samples)
            self.assertGreater(peak_rms, 0.005, f'analyser saw no programme audio: {samples[-3:]}')
            self.assertEqual(errors, [])
            self.assertEqual(page_errors, [])
        finally:
            await context.close()
            await fx.close()
            await browser.close()
            await pw.stop()
            await runner.cleanup()

    async def test_long_audio_only_line_keeps_one_source_desktop(self):
        await self._check_viewport(1440, 900)

    async def test_long_audio_only_line_keeps_one_source_mobile(self):
        await self._check_viewport(390, 844)


if __name__ == '__main__':
    unittest.main()
