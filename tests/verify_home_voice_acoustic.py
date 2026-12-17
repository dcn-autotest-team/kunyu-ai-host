"""Self-interruption lab: production WebAudio worklet + browser-clock acoustic loopback.

CHROMIUM_EXECUTABLE=/path/to/chromium python tests/verify_home_voice_acoustic.py
Requires the same dependencies as verify_home_voice_bargein.py and ffmpeg with
the flite filter. No live ASR, LLM, TTS, meeting, device mic, hardware AEC or PA.
A deliberately synthetic residual is injected *after* nominal browser AEC.
The first/last audible PCM times are WebAudio samples, not hardware wall time.
"""
import asyncio
import io
import json
import struct
import subprocess
import unittest
import wave
from functools import lru_cache
from unittest import mock

if __package__:
    from . import verify_home_voice_bargein as harness
else:
    import verify_home_voice_bargein as harness


@lru_cache(maxsize=8)
def speech(voice, words, seconds, peak):
    """Locally synthesized, distinct near/far utterances. No fixture downloads."""
    cmd = ['ffmpeg', '-nostdin', '-loglevel', 'error', '-f', 'lavfi', '-i',
           f'flite=text={words}:voice={voice}', '-ar', '16000', '-ac', '1', '-f', 's16le', '-']
    raw = subprocess.check_output(cmd, timeout=20)
    pcm = struct.unpack('<%dh' % (len(raw) // 2), raw)
    start = next(i for i, x in enumerate(pcm) if abs(x) > 600)
    pcm = pcm[start:start + round(seconds * 16000)]
    assert len(pcm) == round(seconds * 16000)
    scale = 32767 * peak / max(map(abs, pcm))
    return tuple(round(sample * scale) for sample in pcm)


def wave_reply(seconds):
    data = speech('slt', 'Hello everyone today we are reviewing the meeting agenda together',
                  2.24 if seconds > 1 else 0.32, .87)
    return pcm_wave(data)


def male_reply(seconds):
    text = ('Today we will review the agenda and answer the questions from the floor'
            if seconds > 1 else 'Thank you for listening')
    return pcm_wave(speech('awb', text, 2.24 if seconds > 1 else .32, .72))


def opposite_reply(seconds):
    # A near-left mic hears the left speaker even when (L+R)/2 is zero.
    data = speech('slt', 'Hello everyone today we are reviewing the meeting agenda together',
                  2.24 if seconds > 1 else .32, .87)
    return pcm_wave(tuple(value for x in data for value in (x, -x)), channels=2)


def pcm_wave(data, channels=1):
    buf = io.BytesIO()
    with wave.open(buf, 'wb') as out:
        out.setparams((channels, 2, 16000, 0, 'NONE', 'not compressed'))
        out.writeframes(struct.pack('<%dh' % len(data), *data))
    return buf.getvalue()


# The production source still renders to the real WebAudio destination. Tap
# that SAME source into a one-way room simulator. Only the physical microphone
# and source adapter are replaced. The production input worklet still batches
# live samples at its actual cadence; no calls directly into JS frame logic.
ROOM = r"""
class Room extends AudioWorkletProcessor {
  constructor() {
    super();
    this.history = new Float32Array(16000);
    this.seed = 20261212;
    this.port.onmessage = e => {
      this.config = e.data;
      this.launch = currentFrame;
      this.stats = {rate: sampleRate, echoEnergy: 0, echoSamples: 0, farEnergy: 0};
    };
  }
  process(inputs, outputs) {
    const out = outputs[0][0], far = inputs[0][0];
    if (!this.config) return true;
    const c = this.config, s = this.stats;
    for (let i=0; i<out.length; i++) {
      const n = currentFrame+i, f=far?.[i] || 0;
      this.history[n % 16000] = f;
      if (Math.abs(f) > .003) {
        if (s.first == null) s.first = n;
        s.last = n;
      }
      if (Math.abs(inputs[1][0]?.[i] || 0) > .003) s.sampleEnd = n;
      const t = n - s.first;
      const question = c.question[n - this.launch] || 0;
      if (Math.abs(question) > .003) s.userEnd = n;
      if (s.first == null) { out[i] = question; continue; }
      let echo = 0;
      // Slowly changing delay is an interpolation, not a tone-frequency switch.
      const extra = c.moving ? 21*Math.sin(t / 2900) : 5*Math.sin(t / 3700);
      // A speaker / Bluetooth route change alters BOTH the gain and the
      // delay; this is still the same answer, not a new near-end voice.
      const path = c.switchAt && t < c.switchAt ? [[1152,.16]] : c.taps;
      for (const [delay, gain] of path) {
        const idx = n + 16000 - delay - extra, left = Math.floor(idx), w = idx - left;
        echo += gain * ((1-w)*this.history[left%16000] + w*this.history[(left+1)%16000]);
      }
      const volume = c.step ? (t < 13300 ? .19 : 1.15) : 1;
      const agc = volume * (1 + .16 * Math.sin(t/1100));
      const limit = c.limit || .22;
      echo = limit * Math.tanh(agc * echo / limit);
      s.echoEnergy += echo*echo;
      s.farEnergy += f*f;
      s.echoSamples++;
      const rel = t-c.onset;
      const nearby = c.talk ? c.talk[rel] || 0 : 0;
      if (Math.abs(nearby) > .003 && s.nearStart == null) s.nearStart = n;
      this.seed = (Math.imul(this.seed,1664525) + 1013904223) >>> 0;
      const background = ((this.seed/4294967296)*2-1) * (
        c.noise && rel >= 0 && rel < 2304 ? .19 : .0018);
      out[i] = Math.max(-1, Math.min(1, echo + nearby + background));
      if (t === c.observe) {
        this.port.postMessage(s);
        this.config = null;
        return true;
      }
    }
    return true;
  }
}
registerProcessor('acoustic-loopback', Room);
"""

INIT = r"""
window.addEventListener("click", e => {
  if (e.target.closest("[data-interrupt]"))
    window.interruptAt = ctx.currentTime;
}, true);
const makeSource = AudioContext.prototype.createMediaStreamSource;
const createContext = window.AudioContext;
window.AudioContext = class extends createContext {
  constructor(...args) { super(...args); window.ctx = this; }
};
navigator.mediaDevices.getUserMedia = async opts => {
  if (opts.video !== false || !opts.audio.echoCancellation) throw Error('Unexpected capture options');
  const uri = URL.createObjectURL(new Blob([ROOM_SOURCE], {type:'text/javascript'}));
  try { await ctx.audioWorklet.addModule(uri); } finally { URL.revokeObjectURL(uri); }
  window.room = new AudioWorkletNode(ctx, 'acoustic-loopback', {numberOfInputs:2, outputChannelCount:[1]});
  room.port.onmessage = e => { window.sampleReport = e.data; };
  window.fakeStream = ctx.createMediaStreamDestination().stream;
  const track = fakeStream.getAudioTracks()[0];
  const settings = track.getSettings.bind(track);
  track.getSettings = () => ({...settings(), echoCancellation:true});
  return fakeStream;
};
AudioContext.prototype.createMediaStreamSource = function(stream) {
  if (stream !== window.fakeStream) return makeSource.call(this, stream);
  const gain = this.createGain();
  room.connect(gain);
  return gain;
};
const start = AudioBufferSourceNode.prototype.start;
const stop = AudioBufferSourceNode.prototype.stop;
const scheduled = new WeakMap();
window.outputEvents = [];
AudioBufferSourceNode.prototype.start = function(...args) {
  this.connect(room);
  if (!outputEvents.length) this.connect(room, 0, 1);
  const event = {type:'start', at:Math.max(args[0] || 0, this.context.currentTime), duration:this.buffer.duration};
  scheduled.set(this, event);
  outputEvents.push(event);
  return start.apply(this,args);
};
AudioBufferSourceNode.prototype.stop = function(...args) {
  // start(when) queues a future buffer. Cancelling that buffer must not
  // count as a second audible interruption. Keep both events for inspection.
  const event = scheduled.get(this);
  const at = Math.max(args[0] || 0, this.context.currentTime);
  if (event && at < event.at) event.type = 'queued';
  outputEvents.push({type:event?.type === 'queued' ? 'cancel' : 'stop', at});
  return stop.apply(this,args);
};
""".replace('ROOM_SOURCE', json.dumps(ROOM))


def samples(data):
    return [x / 32768 for x in data]


# Delays in samples at 16 kHz, relative magnitudes after browser capture.
ROOM_TAPS = [[1440, .66], [1695, -.54], [2075, .48], [2444, .33]]
DIRECT = [[1280, .58]]
DELAYED = [[5824, .31], [6125, -.26], [6585, .23]]
LOWER_TAPS = [[delay, gain * .4] for delay, gain in ROOM_TAPS]


def onset_similarity(data, near):
    """Find first 96ms of new local voice in actual captured ASR PCM, not its later vowels."""
    pcm = struct.unpack('<%dh' % (len(data) // 2), data)
    ref = near[0:1536:24]
    energy = sum(x*x for x in ref)
    best = 0
    for offset in range(min(16384, len(pcm) - 1536 + 1)):
        chunk = pcm[offset:offset+1536:24]
        dot = sum(x*y for x, y in zip(ref, chunk))
        ratio = dot / (max(1, energy * sum(y*y for y in chunk))**.5)
        best = max(best, ratio)
    return round(best, 3)


class AudioFixture(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.question = speech('awb', 'Hello how are you doing today', .49, .82)
        cls.overlap = speech('rms', 'Wait a moment I want to change the subject', .91, .97)
        wave_reply(1.4)
        wave_reply(.23)

    async def run_case(self, name, taps, *, talk=False, noise=False, after=False, manual=False,
                       moving=False, step=False, onset=10880, near=None, reply=None, pause=False, switch_at=None, limit=None):
        question, overlap = self.question, near or self.overlap
        lab = harness.VoiceCall()
        with mock.patch.multiple(harness, INIT=INIT, tone=reply or wave_reply):
            await lab.asyncSetUp()
            try:
                lab.release.set()  # both answer sentences available; do not stall EOF
                page = lab.page
                await page.evaluate('c => room.port.postMessage(c)', {
                    'question': samples(question), 'talk': samples(overlap) if talk else None,
                    'taps': taps, 'onset': 43840 if after else onset, 'noise': noise,
                    'moving': moving, 'step': step, 'switchAt': switch_at, 'limit': limit,
                    'observe': 89600 if after else 59200,
                })
                if pause:
                    # Suspend both ends of the audio graph, not the page. A
                    # real background transition must still close the mic.
                    await lab.phase('reply')
                    await page.wait_for_timeout(340)
                    await page.evaluate('ctx.suspend()')
                    frozen = await page.evaluate('ctx.currentTime')
                    await page.wait_for_timeout(280)
                    self.assertEqual(await page.evaluate('ctx.currentTime'), frozen)
                    self.assertEqual(len(lab.packets), 1)
                    await page.evaluate('ctx.resume()')
                if manual:
                    await lab.phase('reply')
                    await page.wait_for_timeout(300)
                    await page.locator('[data-interrupt]').click()
                await page.wait_for_function('!!window.sampleReport', timeout=10000)
                stats, events, log = await page.evaluate(
                    '[sampleReport,outputEvents,document.querySelector("[role=log]").textContent]')
                self.assertEqual(stats['rate'], 16000)
                starts = [x for x in events if x['type'] == 'start']
                stops = [x for x in events if x['type'] == 'stop']
                cancelled = [x for x in events if x['type'] == 'cancel']
                self.assertEqual(len(cancelled), sum(x['type'] == 'queued' for x in events))
                if manual or (talk and not after):
                    self.assertEqual(len(cancelled), 1, events)
                else:
                    self.assertFalse(cancelled, events)
                result = {
                    'case': name, 'turn_ms': round((stats['first']-stats['userEnd']) / 16, 1),
                    'output_ms': round((stats['last']-stats['first']) / 16, 1),
                    'stop_ms': (round((stats['sampleEnd']-stats['nearStart']) / 16, 1)
                                if talk and not after and stops else None),
                    'echo_rms': round((stats['echoEnergy']/stats['echoSamples'])**.5, 4),
                    'far_rms': round((stats['farEnergy']/stats['echoSamples'])**.5, 4),
                    'first_sentence_ms': round((stats['sampleEnd']-stats['first'])/16, 1),
                    'starts': len(starts), 'stops': len(stops), 'cancelled': len(cancelled),
                    'asr_turns': len(lab.packets),
                    'prompt_count': len(lab.prompts), 'log': log,
                }
                if manual:
                    clicked = await page.evaluate('interruptAt')
                    result['tap_stop_ms'] = round(stats['sampleEnd']/16 - clicked*1000, 1)
                if talk and len(lab.packets) > 1:
                    result['onset_r'] = await asyncio.to_thread(
                        onset_similarity, b''.join(lab.packets[1]), overlap)
                print(json.dumps(result, ensure_ascii=False), flush=True)
                self.assertGreater(result['turn_ms'], 0)
                self.assertLess(result['turn_ms'], 1500)
                self.assertGreater(result['echo_rms'], .01)  # the simulator must not be silent
                if manual:
                    self.assertEqual(len(stops), 1)
                    self.assertEqual(len(starts), 1)
                    self.assertEqual(len(lab.packets), 1)
                    self.assertEqual(len(lab.prompts), 1)
                    # AudioContext.currentTime may point one render quantum ahead.
                    self.assertTrue(-32 <= result['tap_stop_ms'] <= 100)
                    self.assertIn('已打断', log)
                elif talk:
                    self.assertEqual(len(stops), 0 if after else 1)
                    self.assertEqual(len(starts), 3 if after else 2)
                    if not after:
                        self.assertGreater(result['stop_ms'], 0)
                        self.assertLessEqual(result['stop_ms'], 600)
                    self.assertGreater(result.get('onset_r', 0), .60)
                    self.assertEqual(len(lab.packets), 2)
                    self.assertEqual(len(lab.prompts), 2)
                    if not after:
                        self.assertNotIn('第二句', str(lab.prompts[1]))
                        self.assertIn('已打断', str(lab.prompts[1]))
                    else:
                        self.assertIn('第二句', str(lab.prompts[1]))
                else:
                    self.assertEqual(len(stops), 0)
                    self.assertEqual(len(starts), 2)
                    self.assertEqual(len(lab.packets), 1)
                    self.assertEqual(len(lab.prompts), 1)
                    self.assertGreater(result['output_ms'], 2420)
                    self.assertIn('第一句。第二句。', log)
                    self.assertNotIn('已打断', log)
            finally:
                await lab.asyncTearDown()


class EventTurnDemo(AudioFixture):
    """Explicit event comparison. Speech is simulated; the touch gate and graph are real."""

    async def exercise(self, case):
        lab = harness.VoiceCall()
        with mock.patch.multiple(harness, INIT=INIT, tone=wave_reply):
            await lab.asyncSetUp()
            try:
                page = lab.page
                await page.locator('[data-stop]').click()
                await page.goto(str(lab.server.make_url('/kunyu/index.html?voice_turn_demo=1')))
                entry = page.locator('#homeVoiceStart')
                await entry.evaluate('el => el.click()')
                self.assertTrue(await page.evaluate('!window.fakeStream'))
                await entry.click()
                await lab.phase('listen')
                lab.release.set()
                # A non-silent, moving, delayed reflection of the real answer.
                # Fake input bypasses the muted track, so also exercise the JS fence.
                await page.evaluate('c => room.port.postMessage(c)', {
                    'question': samples(self.question), 'talk': None,
                    'taps': [[14720, .65], [14887, -.46], [15218, .38]],
                    'onset': 10880, 'noise': False, 'moving': True, 'step': True,
                    'observe': 64000,
                })
                await lab.phase('reply')
                self.assertTrue(await page.evaluate('!fakeStream.getAudioTracks()[0].enabled'))
                if case != 'complete':
                    await page.wait_for_function('ctx.currentTime - outputEvents[0].at >= .82')
                    await page.locator('[data-interrupt]').click()
                await lab.phase('drain')
                button = page.locator('[data-next-turn]')
                self.assertTrue(await button.is_hidden())
                if case in ('suspend', 'frozen'):
                    await page.evaluate('ctx.suspend()')
                    await page.wait_for_timeout(1280)  # wall delay expired without rendering
                    self.assertTrue(await button.is_hidden())
                    self.assertTrue(await page.evaluate('!fakeStream.getAudioTracks()[0].enabled'))
                    if case == 'frozen':
                        await page.locator('[data-call-phase=error]').wait_for(timeout=9000)
                        self.assertTrue(await page.evaluate(
                            "fakeStream.getTracks().every(t => t.readyState === 'ended')"))
                        self.assertEqual(len(lab.packets), 1)
                        return
                    await page.evaluate('ctx.resume()')
                if case == 'reopen':
                    await page.locator('[data-stop]').click()
                    await entry.click()
                    await lab.phase('idle')
                    self.assertTrue(await page.evaluate(
                        "fakeStream.getTracks().every(t => t.readyState === 'ended')"))
                    self.assertTrue(await page.locator('[data-retry]').is_visible())
                    self.assertEqual(len(lab.packets), 1)
                    return
                box = await page.locator('.home-voice-avatar').bounding_box()
                await page.mouse.click(box['x'] + box['width']/2, box['y'] + box['height']/2)
                await lab.phase('ready')
                self.assertTrue(await button.is_visible())
                await button.evaluate('el => el.click()')
                self.assertTrue(await page.evaluate('!fakeStream.getAudioTracks()[0].enabled'))
                self.assertEqual(len(lab.packets), 1)
                self.assertEqual(len(lab.prompts), 1)
                if case == 'denied':
                    await page.route('**/api/home-chat/access',
                                     lambda r: r.fulfill(json={'available': False}))
                if case == 'poll':
                    # A poll can close the dialogue before a tap is possible.
                    lab.meeting = True
                    await page.locator('#homeVoiceChat').wait_for(state='hidden')
                    self.assertTrue(await page.evaluate(
                        "fakeStream.getTracks().every(t => t.readyState === 'ended')"))
                    self.assertEqual(len(lab.packets), 1)
                    return
                if case == 'meeting':
                    # Force the other ordering: the trusted tap is delivered
                    # first and the meeting starts during the access recheck.
                    async def start_meeting(route):
                        lab.meeting = True
                        await route.continue_()
                    await page.route('**/api/home-chat/access', start_meeting)
                if case == 'complete':
                    near = speech('rms', 'Yes please', .32, .89)
                    await page.evaluate("""cfg => {
                        const dlg = document.querySelector('#homeVoiceChat');
                        const obs = new MutationObserver(() => {
                          if (dlg.dataset.callPhase !== 'listen') return;
                          obs.disconnect();
                          room.port.postMessage(cfg);
                        });
                        obs.observe(dlg,{attributes:true,attributeFilter:['data-call-phase']});
                    }""", {'question': samples(near), 'talk': None, 'taps': DIRECT,
                           'onset': 99999, 'observe': 17920})
                await button.click()
                if case in ('denied', 'meeting'):
                    if case == 'denied':
                        await lab.phase('error')
                    else:
                        await page.locator('#homeVoiceChat').wait_for(state='hidden')
                        self.assertTrue(lab.meeting)
                    self.assertTrue(await page.evaluate(
                        "fakeStream.getTracks().every(t => t.readyState === 'ended')"))
                    self.assertEqual(len(lab.packets), 1)
                    return
                await lab.phase('listen')
                self.assertTrue(await page.evaluate('fakeStream.getAudioTracks()[0].enabled'))
                if case == 'complete':
                    await lab.phase('ready')
                    self.assertEqual(len(lab.packets), 2)
                    self.assertEqual(len(lab.prompts), 2)
                    self.assertGreater(onset_similarity(b''.join(lab.packets[1]), near), .90)
                    self.assertIn('第一句。第二句。', str(lab.prompts[1]))
                else:
                    await page.wait_for_function('!!window.sampleReport')
                    report = await page.evaluate('sampleReport')
                    self.assertGreater(report['echoEnergy'] / report['echoSamples'], .0001)
                    self.assertEqual(await page.evaluate(
                        "outputEvents.filter(e=>e.type==='stop').length"), 1)
                    self.assertEqual(await page.evaluate(
                        "outputEvents.filter(e=>e.type==='cancel').length"), 1)
                    self.assertEqual(len(lab.packets), 1)
                    self.assertEqual(len(lab.prompts), 1)
                await page.locator('[data-stop]').click()
                self.assertTrue(await page.evaluate(
                    "fakeStream.getTracks().every(t => t.readyState === 'ended')"))
            finally:
                await lab.asyncTearDown()

    async def test_tap_stops_but_never_opens_input(self):
        await self.exercise('tap')

    async def test_complete_then_new_gesture_keeps_first_96ms(self):
        await self.exercise('complete')

    async def test_paused_render_clock_still_drains_before_tap(self):
        await self.exercise('suspend')

    async def test_frozen_render_clock_releases_capture(self):
        await self.exercise('frozen')

    async def test_reopen_during_drain_never_rearms(self):
        await self.exercise('reopen')

    async def test_revoked_before_next_turn(self):
        await self.exercise('denied')

    async def test_active_meeting_poll_closes_waiting_window(self):
        await self.exercise('poll')

    async def test_meeting_started_before_next_turn(self):
        await self.exercise('meeting')


class Acoustic(AudioFixture):
    async def test_direct(self):
        await self.run_case('direct', DIRECT)

    async def test_multipath(self):
        await self.run_case('multipath', ROOM_TAPS)

    async def test_moderate_multipath(self):
        await self.run_case('moderate multipath', LOWER_TAPS)

    async def test_long_delay(self):
        await self.run_case('delayed route', DELAYED)

    async def test_tap(self):
        await self.run_case('tap without human speech', LOWER_TAPS, manual=True)

    async def test_background(self):
        await self.run_case('brief background', DIRECT, noise=True)

    async def test_double_talk(self):
        await self.run_case('speech over speaker', DIRECT, talk=True)

    async def test_near_after(self):
        await self.run_case('user just after answer', DIRECT, talk=True, after=True)

    async def test_double_talk_room(self):
        await self.run_case('speech over reflective speaker', LOWER_TAPS, talk=True)


class Stress(AudioFixture):
    """Alternate settings to keep the cut/no-cut decision honest across voices and timing."""

    async def test_step_gain(self):
        await self.run_case('suddenly louder output', ROOM_TAPS, step=True)

    async def test_noise_then_volume_step(self):
        # A 144ms noise burst must not lend its onset to a louder moving speaker.
        await self.run_case('noise over dynamic echo', ROOM_TAPS,
                            noise=True, moving=True, step=True)

    async def test_reflector(self):
        taps = [[1010, .42], [1086, -.29], [1109, -.18], [2018, .17]]
        await self.run_case('changing delay 1.31ms', taps, moving=True)

    async def test_other_voice(self):
        near = await asyncio.to_thread(
            speech, 'kal16', 'I really need to interrupt you for a quick point', .91, .89)
        await self.run_case('different speaker', LOWER_TAPS, talk=True, near=near)

    async def test_similar_voice(self):
        # Same synthetic timbre as the far-end TTS; different words, not a delayed copy.
        near = await asyncio.to_thread(
            speech, 'slt', 'Wait for me a minute I have a quick question', .91, .94)
        await self.run_case('near voice like TTS', LOWER_TAPS, talk=True, near=near)

    async def test_low_echo(self):
        taps = [[1217, .08], [1368, -.065], [1566, .059]]
        await self.run_case('quieter room speaker', taps, talk=True)

    async def test_shifted_talk(self):
        await self.run_case('later interjection', DIRECT, talk=True, onset=18100)


class DelayedOutput(AudioFixture):
    """AEC was reported active, but the handset still captures a late copy."""

    async def test_route_change_cannot_become_a_question(self):
        await self.run_case('speaker path changes mid-answer',
                            [[12480,.92],[12784,-.19],[13664,.10]], switch_at=19360)

    async def test_route_change_allows_real_speech(self):
        await self.run_case('new voice over changed speaker route',
                            [[12480,.92],[12784,-.19],[13664,.10]], switch_at=19360,
                            talk=True, onset=17600)

    # Stronger post-AEC residual than the default .22 soft clip.
    # The same room must not self-interrupt OR suppress a real interjection.
    reflected = [[680, 1], [2256, -.44], [2660, .27], [3100, -.18], [1780, .12], [2120, -.2]]

    async def test_gain_change_without_near_end(self):
        await self.run_case('loud route alone', self.reflected, moving=True,
                            switch_at=19400, limit=.48, reply=male_reply)

    async def test_gain_change_with_near_end(self):
        await self.run_case('speech over loud route', self.reflected, moving=True,
                            switch_at=19400, limit=.48, reply=male_reply, talk=True, onset=20200)

    # A delayed output jumps in gain on a moving path. Keep the playback
    # and room identical and add a voice only in the second test.
    overload = [[14720, 2.464], [14880, -.532], [15360, .728], [15660, -.364]]

    async def test_overload_does_not_interrupt_itself(self):
        await self.run_case('delayed gain jump alone', self.overload, moving=True,
                            switch_at=19400, limit=.72, reply=male_reply)

    async def test_overload_allows_interjection(self):
        await self.run_case('speech over delayed gain jump', self.overload, moving=True,
                            switch_at=19400, limit=.72, reply=male_reply, talk=True, onset=17600)

    async def test_opposite_channels_do_not_restart_asr(self):
        await self.run_case('anti-phase playback, mic near left speaker', DIRECT, reply=opposite_reply)

    async def test_opposite_channels_allow_natural_interruption(self):
        await self.run_case('interruption over anti-phase playback', DIRECT, talk=True, reply=opposite_reply)

    async def test_delayed_speaker_does_not_talk_to_itself(self):
        await self.run_case('920 ms speaker return', [[14720, .58]], moving=True)

    async def test_late_output_after_explicit_stop(self):
        # Tap before the first reflected sample arrives. One initial ASR
        # turn only; the delayed first sentence is not a new user question.
        await self.run_case('tap, then 920 ms speaker return', [[14720, .58]], manual=True)

    async def test_pause_and_resume_keeps_one_clock(self):
        await self.run_case('suspend and resume', ROOM_TAPS, moving=True, pause=True)

    async def test_real_followup_during_delayed_speaker_return(self):
        # The same path must not turn into a fixed post-playback mute.
        await self.run_case('human over 920 ms return', [[14720, .58]], talk=True, after=True)


class Alternate(AudioFixture):
    """A different far-end speaker with a different pitch and natural level profile."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        male_reply(1.4)
        male_reply(.23)

    async def test_only_speaker(self):
        await self.run_case('male speaker alone', ROOM_TAPS, moving=True, reply=male_reply)

    async def test_quieter_interjection(self):
        near = await asyncio.to_thread(
            speech, 'kal16', 'I want to start a new meeting this afternoon', .91, .76)
        await self.run_case('quieter male over male', LOWER_TAPS, talk=True,
                            near=near, reply=male_reply)


if __name__ == '__main__':
    unittest.main()
