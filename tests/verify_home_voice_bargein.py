"""Chromium regression for the private voice call. Synthetic inputs, real audio graph and HTTP/WS.

Run: CHROMIUM_EXECUTABLE=/path/to/chromium python tests/verify_home_voice_bargein.py
No connection to a meeting, live models, or the venue PA.
"""
import array
import asyncio
import io
import json
import math
import os
from pathlib import Path
import re
import unittest
import wave

from aiohttp import web
from aiohttp.test_utils import TestServer
from playwright.async_api import async_playwright

ROOT = Path(__file__).resolve().parents[1]


def tone(seconds):
    buf = io.BytesIO()
    with wave.open(buf, 'wb') as out:
        out.setparams((1, 2, 16000, 0, 'NONE', 'not compressed'))
        out.writeframes(array.array('h', (int(6500 * math.sin(i * .17))
                                          for i in range(round(16000 * seconds)))).tobytes())
    return buf.getvalue()


# Capture is synthetic at the same worklet boundary as the real mic. Network,
# decoding, scheduling, stop and close run in the actual browser.
INIT = """
window.framesOut = []; window.cancelled = []; window.tracks = [];
const orig = window.fetch;
window.fetch = (url, opts) => {
  opts?.signal?.addEventListener("abort", () => cancelled.push(new URL(url).pathname));
  return orig(url,opts);
};
navigator.mediaDevices.getUserMedia = async opts => {
  if (opts.video !== false) throw Error("camera must not be requested");
  const ctx = new AudioContext({sampleRate:16000});
  const source = ctx.createMediaStreamDestination();
  window.tracks.push(...source.stream.getTracks());
  return source.stream;
};
const Worklet = AudioWorkletNode;
window.AudioWorkletNode = class extends Worklet {
  constructor(...args) {
    super(...args);
    window.mic = this.port;
    this.port.addEventListener('message', e => e.stopImmediatePropagation());
  }
};
const start = AudioBufferSourceNode.prototype.start;
const stop = AudioBufferSourceNode.prototype.stop;
AudioBufferSourceNode.prototype.start = function(...args) {
  framesOut.push({source:this,started:performance.now(),ended:this.onended});
  return start.apply(this,args);
};
AudioBufferSourceNode.prototype.stop = function(...args) {
  const item = framesOut.find(x => x.source === this);
  if (item) item.stopped = performance.now();
  return stop.apply(this,args);
};
window.say = (frames, frequency=.09, amplitude=.15) => {
  for(let n=0;n<frames;n++) {
    const data=Float32Array.from({length:1024}, (_,i) => amplitude*Math.sin(i*frequency));
    mic.onmessage({data});
  }
};
window.quiet = () => say(11,0);
"""


class VoiceCall(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.release = asyncio.Event()
        self.deferred_tts = asyncio.Event()
        self.deferred_tts.set()
        self.prompts, self.synth, self.packets = [], [], []
        self.meeting = False
        self.fail_turn = False
        html = (ROOT / "web/index.html").read_text(encoding='utf-8')
        markup = [re.search(pattern, html, re.S)[0] for pattern in (
            r'<link rel="stylesheet" href="assets/css/home-voice-chat\.css[^"]*">',
            r'<button id="homeVoiceStart".*?</button>',
            r'<dialog id="homeVoiceChat".*?</dialog>',
            r'<script src="assets/js/home-voice-chat\.js[^"]*" defer></script>')]

        async def index(request):
            return web.Response(content_type='text/html', text=(
                '<!doctype html><meta name="viewport" content="width=device-width,initial-scale=1">' +
                markup[0] + '<nav>' + markup[1] + '</nav>' + markup[2] +
                '<div id="meetingPhaseOverlay" hidden></div>' + markup[3]))

        async def meeting(request):
            return web.json_response({'data': {'running': self.meeting}})

        async def access(request):
            return web.json_response({'available': True})

        async def asr(request):
            ws = web.WebSocketResponse()
            await ws.prepare(request)
            self.ws = ws
            async for msg in ws:
                if msg.type == web.WSMsgType.BINARY:
                    self.packets[-1].append(msg.data)
                elif json.loads(msg.data)['is_speaking']:
                    self.packets.append([])
                else:
                    await ws.send_json({'text': '第%d个问题' % len(self.packets), 'is_final': True})
            return ws

        async def turn(request):
            self.prompts.append((request.headers.get('Accept'), await request.json()))
            if len(self.prompts) > 1:
                return web.json_response({'text': '新回答。'})
            stream = web.StreamResponse(headers={'Content-Type': 'text/event-stream; charset=utf-8'})
            await stream.prepare(request)
            if self.fail_turn:
                await stream.write(b'event: error\ndata: {}\n\n')
                return stream
            first = ': beat\r\n\r\nevent: sentence\r\ndata: {"text":"第一句。"}\r\n\r\n'.encode()
            split = first.index('第'.encode()) + 1
            await stream.write(first[:split])
            await asyncio.sleep(.015)
            await stream.write(first[split:])
            await self.release.wait()
            try:
                await stream.write(('event: sentence\ndata: {"text":"第二句。"}\n\n' +
                                    'event: done\ndata: {}\n\n').encode())
            except ConnectionResetError:
                pass
            return stream

        async def tts(request):
            text = (await request.json())['text']
            self.synth.append(text)
            if text == '第二句。':
                await self.deferred_tts.wait()
            return web.Response(body=tone(1.4 if text == '第一句。' else .23), content_type='audio/wav')

        app = web.Application()
        app.router.add_get('/kunyu/index.html', index)
        app.router.add_get('/kunyu/api/asr', asr)
        app.router.add_get('/kunyu/api/host/status', meeting)
        app.router.add_get('/kunyu/api/home-chat/access', access)
        app.router.add_post('/kunyu/api/home-chat/turn', turn)
        app.router.add_post('/kunyu/api/tts/preview', tts)
        app.router.add_static('/kunyu/assets', ROOT / 'web/assets')
        self.server = TestServer(app)
        await self.server.start_server()
        self.pw = await async_playwright().start()
        self.browser = await self.pw.chromium.launch(
            executable_path=os.getenv('CHROMIUM_EXECUTABLE'), args=['--no-sandbox'])
        self.page = await self.browser.new_page(viewport={'width': 390, 'height': 844})
        self.page.set_default_timeout(6500)
        self.errors = []
        self.page.on('pageerror', lambda error: self.errors.append(str(error)))
        await self.page.add_init_script(INIT)
        await self.page.goto(str(self.server.make_url('/kunyu/index.html')))
        await self.page.locator('#homeVoiceStart').click()
        await self.phase('listen')

    async def asyncTearDown(self):
        self.release.set()
        self.deferred_tts.set()
        await self.browser.close()
        await self.pw.stop()
        await self.server.close()
        self.assertFalse(self.errors)

    async def phase(self, key):
        await self.page.locator('[data-call-phase="%s"]' % key).wait_for()

    async def question(self):
        await self.page.evaluate('say(4); quiet()')

    async def test_recognizer_restart_preserves_audio_subtitles_and_history(self):
        await self.question()
        await self.phase('reply')
        caption = self.page.locator('[data-caption]')
        self.assertIn('第一句。', await caption.inner_text())
        old = self.ws
        await old.close(code=1001)
        self.release.set()
        await self.phase('listen')
        self.assertIsNot(self.ws, old)
        self.assertEqual(self.synth, ['第一句。', '第二句。'])
        self.assertIn('第二句。', await caption.inner_text())
        self.assertTrue(await self.page.evaluate('tracks.length===1 && framesOut.every(x=>!x.stopped)'))
        await self.question()
        await self.phase('reply')
        self.assertEqual(self.prompts[-1][1]['messages'][1]['content'], '第一句。第二句。')

    async def test_close_cancels_recognition_retry(self):
        old = self.ws
        await old.close(code=1001)
        await self.phase('reconnect')
        await self.page.locator('[data-stop]').click()
        await self.page.wait_for_timeout(900)
        self.assertIs(self.ws, old)
        self.assertTrue(await self.page.evaluate("tracks.every(t=>t.readyState==='ended')"))

    async def test_first_wave_before_eof_and_ordered_completion(self):
        await self.question()
        await self.phase('reply')  # second sentence and EOF are gated here
        self.assertFalse(self.release.is_set())
        self.assertEqual(self.prompts[0][0], 'text/event-stream')
        self.assertEqual(self.synth, ['第一句。'])
        await self.page.wait_for_timeout(180)
        await self.page.evaluate('say(4, .17); say(1,.05);say(1,0)')  # echo and a short burst
        self.assertTrue(await self.page.evaluate('framesOut.length===1 && !framesOut[0].stopped'))
        self.assertTrue(await self.page.evaluate(
            "parseFloat(document.querySelector('dialog').style.getPropertyValue('--voice-level'))>0"))
        await self.page.emulate_media(reduced_motion='reduce')
        self.assertEqual(await self.page.locator('.home-voice-wing').first.evaluate(
            'el=>getComputedStyle(el).transform'), 'none')
        self.release.set()
        await self.phase('listen')
        self.assertEqual(self.synth, ['第一句。', '第二句。'])
        self.assertEqual(await self.page.evaluate('framesOut.length'), 2)
        self.assertIn('第一句。第二句。', await self.page.locator('[role=log]').text_content())

    async def test_out_loud_short_sound_and_uncorrelated_leak_do_not_cut_reply(self):
        await self.question()
        await self.phase('reply')
        await self.page.wait_for_timeout(220)
        await self.page.evaluate('say(4,.05); say(1,0)')  # 256ms unrelated noise
        self.assertFalse(await self.page.evaluate('!!framesOut[0].stopped'))
        await self.page.evaluate('say(10,.075,.04); say(1,0)')  # quiet, nonmatching residual
        self.assertFalse(await self.page.evaluate('!!framesOut[0].stopped'))
        self.release.set()
        await self.phase('listen')
        self.assertIn('第一句。第二句。', await self.page.locator('[role=log]').text_content())
        self.assertEqual(len(self.packets), 1)

    async def test_sustained_low_residual_alone_does_not_stop_loud_playback(self):
        await self.question()
        await self.phase('reply')
        await self.page.wait_for_timeout(220)
        await self.page.evaluate('say(10,.075,.04); say(1,0)')
        self.assertFalse(await self.page.evaluate('!!framesOut[0].stopped'))
        self.release.set()
        await self.phase('listen')
        self.assertEqual(len(self.packets), 1)

    async def test_voice_cancels_late_tts_keeps_first_phoneme_and_next_turn(self):
        self.deferred_tts.clear()
        self.release.set()
        await self.question()
        await self.phase('reply')
        await self.page.wait_for_timeout(180)
        self.assertEqual(self.synth, ['第一句。', '第二句。'])
        await self.page.evaluate('say(1,.05);say(3,.09)')
        self.assertFalse(await self.page.evaluate('!!framesOut[0].stopped'))
        await self.page.evaluate('say(1,.09)')
        await self.phase('listen')
        self.assertTrue(await self.page.evaluate('!!framesOut[0].stopped'))
        self.assertIn('/kunyu/api/tts/preview', await self.page.evaluate('cancelled'))
        await self.page.evaluate('quiet()')
        await self.page.wait_for_function('framesOut.length === 2')
        self.deferred_tts.set()
        await self.page.evaluate('framesOut[0].ended()')
        await self.phase('listen')
        self.assertEqual(await self.page.evaluate('framesOut.length'), 2)
        self.assertEqual(self.synth[-1], '新回答。')
        self.assertEqual(len(self.packets), 2)
        self.assertEqual(sum(map(len, self.packets[1])), 16 * 1024 * 2)
        self.assertTrue(all(len(packet) == 1600 for packet in self.packets[1][:-1]))
        self.assertNotIn('第二句', str(self.prompts[1]))
        self.assertIn('已打断', str(self.prompts[1]))

    async def test_tap_aborts_live_model_without_closing_mic_and_meeting_stops_capture(self):
        await self.question()
        await self.phase('reply')
        await self.page.locator('[data-interrupt]').click()
        await self.phase('listen')
        self.assertIn('/kunyu/api/home-chat/turn', await self.page.evaluate('cancelled'))
        self.assertTrue(await self.page.evaluate('tracks.every(t=>t.readyState==="live")'))
        self.release.set()
        await self.page.wait_for_timeout(120)
        self.assertEqual(self.synth, ['第一句。'])
        self.meeting = True
        await self.page.evaluate("dispatchEvent(new Event('kunyu-stage-media-granted'))")
        await self.page.locator('#homeVoiceChat').wait_for(state='hidden')
        self.assertTrue(await self.page.evaluate('tracks.every(t=>t.readyState==="ended")'))

    async def test_sse_error_does_not_play_or_leave_mic_open(self):
        self.fail_turn = True
        await self.question()
        await self.phase('error')
        self.assertFalse(self.synth)
        self.assertTrue(await self.page.evaluate('tracks.every(t=>t.readyState==="ended")'))
        self.assertTrue(await self.page.locator('[data-retry]').is_visible())

    async def test_previous_sentence_tail_does_not_open_a_new_turn(self):
        # Earlier output reaches the mic 380 ms after playback, with no user speech.
        self.release.set()
        await self.question()
        await self.phase('reply')
        # Locator polling can add a half-second before the timer starts,
        # accidentally injecting *outside* the 768ms legacy echo window.
        # Schedule from the actual handoff in the page on the render clock.
        await self.page.evaluate("""() => {
          const dialog = document.querySelector('#homeVoiceChat');
          const listener = new MutationObserver(() => {
            if (dialog.dataset.callPhase !== 'listen') return;
            listener.disconnect();
            const ctx = framesOut.at(-1).source.context, end = ctx.currentTime;
            function injectTail() {
              const elapsed = ctx.currentTime - end;
              if (elapsed < .380) return setTimeout(injectTail, 4);
              window.echoLagMs = elapsed * 1000;
              say(4,.17,.16); quiet();
            }
            injectTail();
          });
          listener.observe(dialog, {attributes:true, attributeFilter:['data-call-phase']});
        }""")
        await self.page.wait_for_function('Number.isFinite(window.echoLagMs)')
        lag = await self.page.evaluate('echoLagMs')
        self.assertTrue(380 <= lag <= 480, f"invalid echo injection time: {lag:.1f} ms")
        await self.page.wait_for_timeout(100)
        self.assertEqual(len(self.packets), 1)
        self.assertEqual(len(self.prompts), 1)

    async def test_echo_from_previous_sentence_during_the_next_one(self):
        # The first sentence keeps ringing after the Web Audio source has changed.
        async def reply(route):
            if route.request.post_data_json['text'] == '第一句。':
                body = tone(.45)
            else:
                buf = io.BytesIO()
                with wave.open(buf, 'wb') as out:
                    out.setparams((1, 2, 16000, 0, 'NONE', 'not compressed'))
                    out.writeframes(array.array('h', (int(6500 * math.sin(i * .30))
                                                      for i in range(16000))).tobytes())
                body = buf.getvalue()
            await route.fulfill(body=body, content_type='audio/wav')
        await self.page.route('**/api/tts/preview', reply)
        self.release.set()
        await self.question()
        await self.page.wait_for_function('framesOut.length === 2')
        await self.page.wait_for_timeout(130)
        await self.page.evaluate('say(6,.17,.13); quiet()')
        self.assertFalse(await self.page.evaluate('!!framesOut[1].stopped'))
        await self.phase('listen')
        self.assertEqual(len(self.packets), 1)

    async def test_stereo_right_only_echo_never_becomes_a_turn(self):
        async def stereo(route):
            buf = io.BytesIO()
            with wave.open(buf, 'wb') as out:
                out.setparams((2, 2, 16000, 0, 'NONE', 'not compressed'))
                pcm = array.array('h')
                for i in range(16000):
                    pcm.extend((0, int(7300 * math.sin(i * .17))))
                out.writeframes(pcm.tobytes())
            await route.fulfill(body=buf.getvalue(), content_type='audio/wav')
        await self.page.route('**/api/tts/preview', stereo)
        await self.question()
        await self.phase('reply')
        await self.page.wait_for_timeout(150)
        await self.page.evaluate('say(7,.17,.13); quiet()')
        self.assertFalse(await self.page.evaluate('!!framesOut[0].stopped'))
        self.assertEqual(len(self.packets), 1)

    async def test_aec_off_keeps_visible_tap_interrupt_and_next_user_turn(self):
        await self.page.add_init_script("""
          MediaStreamTrack.prototype.getSettings = () => ({echoCancellation: false});
        """)
        await self.page.reload()
        await self.page.locator('#homeVoiceStart').click()
        await self.phase('listen')
        await self.question()
        await self.phase('reply')
        await self.page.wait_for_timeout(170)
        await self.page.evaluate('say(8,.12,.16)')
        self.assertFalse(await self.page.evaluate('!!framesOut[0].stopped'))
        self.assertIn('点按', await self.page.locator('[role=status]').text_content())
        await self.page.locator('[data-interrupt]').click()
        await self.phase('listen')
        self.assertTrue(await self.page.evaluate('!!framesOut[0].stopped'))
        await self.page.evaluate('say(3,.17,.14); say(4,.07,.17); quiet()')
        await self.page.wait_for_function('framesOut.length === 2')
        self.assertEqual(len(self.packets), 2)
        self.assertEqual(sum(map(len, self.packets[1])), 15 * 1024 * 2)

    async def test_failed_prefetch_does_not_cut_the_current_sentence(self):
        async def second_fails(route):
            if route.request.post_data_json['text'] == '第二句。':
                await route.fulfill(status=503)
            else:
                await route.continue_()
        await self.page.route('**/api/tts/preview', second_fails)
        await self.question()
        await self.phase('reply')
        self.release.set()
        await self.phase('error')
        self.assertFalse(await self.page.evaluate('!!framesOut[0].stopped'))
        self.assertEqual(await self.page.evaluate('framesOut.length'), 1)
        self.assertTrue(await self.page.evaluate('tracks.every(t=>t.readyState==="ended")'))
        self.assertNotIn('已打断', await self.page.locator('[role=log]').text_content())

    async def test_alternating_echo_and_speech_keep_only_bounded_onset(self):
        await self.question()
        await self.phase('reply')
        await self.page.wait_for_timeout(160)
        await self.page.evaluate("""() => {
          say(2,.09);
          for (let i=0; i<60; i++) { say(1,.17); say(1,.09); }
        }""")
        self.assertFalse(await self.page.evaluate('!!framesOut[0].stopped'))
        self.assertEqual(len(self.packets), 1)
        await self.page.evaluate('say(3,.09); quiet()')
        await self.page.wait_for_function('framesOut.length === 2')
        self.assertEqual(len(self.packets), 2)
        # 8 local onset frames at most + 11 quiet frames, not the old echoes.
        self.assertLessEqual(sum(map(len, self.packets[1])), 19 * 1024 * 2)


if __name__ == '__main__':
    unittest.main()
