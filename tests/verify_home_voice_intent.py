"""Normal homepage, paired worklet: detect a candidate, commit only on ASR evidence.

Uses real loopback HTTP/SSE, ASR WebSocket, turn gate and browser. No live devices,
meeting, model or venue access. Run: python -m unittest tests.verify_home_voice_intent
Set CHROMIUM_EXECUTABLE to override the binary or KUNYU_INTENT_BROWSER=firefox.
"""
import asyncio
import json
import os
from pathlib import Path
import re
import threading
import unittest
from unittest import mock

from aiohttp import web
from aiohttp.test_utils import TestServer
from playwright.async_api import async_playwright

from server import asr_server, home_voice_chat
if __package__:
    from . import verify_home_voice_bargein as harness
else:
    import verify_home_voice_bargein as harness

ROOT = Path(__file__).resolve().parents[1]

# Paired worklet boundary: a real capture block every 64ms in the application.
# Dispatch deterministic blocks here; verify_home_voice_acoustic.py covers real
# room rendering and device-clock timing independently.
INIT = harness.INIT + r"""
const request = window.fetch;
window.fetch = async (url, options) => {
  const result = await request(url, options);
  if (window.blockHeaders && new URL(url).pathname.endsWith('/home-chat/turn'))
    await new Promise(resolve => { window.releaseHeaders = resolve; });
  return result;
};
const NativeSocket = WebSocket;
window.configs = [];
window.finals = [];
window.WebSocket = class extends NativeSocket {
  constructor(...args) {
    super(...args);
    window.sock = this;
    this.addEventListener('message', e => finals.push(JSON.parse(e.data)));
  }
  send(message) {
    if (typeof message === 'string') {
      const data = JSON.parse(message);
      if (data.is_speaking) configs.push(data);
    }
    return super.send(message);
  }
};
const createGain = AudioContext.prototype.createGain;
window.volumes = [];
AudioContext.prototype.createGain = function() {
  const node = createGain.call(this);
  volumes.push(node.gain);
  return node;
};
const WorkletCtor = window.AudioWorkletNode;
window.AudioWorkletNode = class extends WorkletCtor {
  constructor(...args) { super(...args); window.vctx = this.context; }
};
window.inject = (kind, n, mode='paired', at, audible=true) => {
  let seed = 5972;
  const random = () => ((seed = (Math.imul(seed,1664525)+1013904223)>>>0)/2147483648-1);
  for(let j=0; j<n; j++) {
    const base = j*1024;
    const output = Float32Array.from({length:1024},(_,k)=>audible ? .20*Math.sin((base+k)*.17) : 0);
    const samples = Float32Array.from({length:1024},(_,k)=>{
      const i = base+k;
      if (kind === "noise") return .19*random();
      if (kind === "echo") return .62*output[k];
      if (kind === "soft") return .019 * Math.cos(i * .091);
      if (kind === "buzz") return .125*Math.sin(i*2*Math.PI*100/16000);
      if (kind === "hiss") return .15*Math.sin(i*2*Math.PI*4900/16000);
      if (kind === "speech") return (.1+.08*Math.sin(i*.0015))*(Math.sin(i*(.073+i*.000002))+.52*Math.sin(i*.251));
      return 0;
    });
    if (kind === "soft" && j === 0) window.onset = Array.from(samples, x => Math.round(x * 32767));
    mic.onmessage({data: mode==="paired" ? {samples, output, at:at==null ? vctx.currentTime : at+.064*j} : samples});
  }
};
"""

class VoiceIntent(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.prompts = []
        self.errors = []
        self.samples = []
        self.prefixes = []
        self.reply = "第一句介绍会议安排。第二句继续说明。"
        self.speech = ["请介绍会议安排", "第一句介绍会议安排", "请改讲预算"]
        self.asr_release = threading.Event()
        self.asr_release.set()
        self.wait_model = asyncio.Event()
        self.wait_model.set()
        self.duration = 1.5
        self.gate = home_voice_chat.PlaybackGate()

        async def model(request):
            self.prompts.append(await request.json())
            stream = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
            await stream.prepare(request)
            await self.wait_model.wait()
            text = self.reply if len(self.prompts) == 1 else "这里是新话题。"
            packet = json.dumps({"choices": [{"delta": {"content": text}}]}, ensure_ascii=False)
            try:
                await stream.write(("data: " + packet + "\n\ndata: [DONE]\n\n").encode())
            except ConnectionResetError:
                pass
            return stream

        async def tts(request):
            text = (await request.json())["text"]
            return web.Response(body=harness.tone(self.duration if text.startswith("第一") else .32),
                                content_type="audio/wav")

        def infer(audio, rate, itn, hotwords="", *, private=False):
            n = len(self.samples)
            self.samples.append(len(audio))
            self.prefixes.append([int(x * 32768) for x in audio[:1024]])
            if n == 1:
                self.asr_release.wait(5)
            text = self.speech[n]
            if text is None:
                raise ValueError("test offline ASR failure")
            return text, 5., .2

        html = (ROOT / "web/index.html").read_text(encoding="utf-8")
        elements = [re.search(pattern, html, re.S)[0] for pattern in (
            r'<link rel="stylesheet" href="assets/css/home-voice-chat\.css[^"]*">',
            r'<button id="homeVoiceStart".*?</button>',
            r'<dialog id="homeVoiceChat".*?</dialog>',
            r'<script src="assets/js/home-voice-chat\.js[^"]*" defer></script>')]

        async def home(request):
            return web.Response(content_type="text/html", text=(
                '<!doctype html><meta name="viewport" content="width=device-width,initial-scale=1">' +
                elements[0] + "<nav>" + elements[1] + "</nav>" + elements[2] +
                '<div id="meetingPhaseOverlay" hidden></div>' + elements[3]))

        async def meeting(request):
            return web.json_response({"data": {"running": False}})

        upstream = web.Application()
        upstream.router.add_post("/v1/chat/completions", model)
        llm = TestServer(upstream)
        await llm.start_server()
        self.addAsyncCleanup(llm.close)

        def apply(patcher):
            patcher.start()
            self.addCleanup(patcher.stop)

        apply(mock.patch.dict(os.environ, {
            "MAGPIE_BASE_URL": str(llm.make_url("/v1")),
            "KUNYU_HOME_CHAT_TRUSTED_CIDRS": "127.0.0.1/32",
        }))
        apply(mock.patch.object(asr_server, "_run_inference", infer))
        apply(mock.patch.object(asr_server, "current_hotwords", return_value=[]))
        child = web.Application()
        home_voice_chat.setup_home_voice_chat(child, lambda req: False, lambda: "",
                                              playback_gate=self.gate)
        child.router.add_get("/index.html", home)
        child.router.add_get("/api/asr", asr_server.asr_websocket_handler)
        child.router.add_get("/api/host/status", meeting)
        child.router.add_post("/api/tts/preview", tts)
        child.router.add_static("/assets", ROOT / "web/assets")
        app = web.Application()
        app.add_subapp("/kunyu", child)
        server = TestServer(app)
        await server.start_server()
        self.addAsyncCleanup(server.close)
        pw = await async_playwright().start()
        self.addAsyncCleanup(pw.stop)
        if os.environ.get("KUNYU_INTENT_BROWSER") == "firefox":
            browser = await pw.firefox.launch()
        else:
            browser = await pw.chromium.launch(
                executable_path=os.getenv("CHROMIUM_EXECUTABLE") or os.getenv("KUNYU_TEST_CHROMIUM"))
        self.addAsyncCleanup(browser.close)
        self.page = await browser.new_page(viewport={"width": 390, "height": 844})
        self.page.set_default_timeout(6000)
        self.page.on("pageerror", lambda err: self.errors.append(str(err)))
        await self.page.add_init_script(INIT)
        await self.page.goto(str(server.make_url("/kunyu/index.html")))
        await self.page.locator("#homeVoiceStart").click()
        await self.phase("listen")

    async def asyncTearDown(self):
        self.wait_model.set()
        self.asr_release.set()
        self.assertFalse(self.errors)

    async def phase(self, phase):
        await self.page.locator('[data-call-phase="%s"]' % phase).wait_for()

    async def ask(self, phase="reply"):
        await self.page.evaluate("inject('speech',5,'paired',null,false); inject('quiet',11,'paired',null,false)")
        await self.phase(phase)
        if phase == "reply":
            await self.page.wait_for_timeout(130)

    async def intent(self, quiet=True):
        await self.page.evaluate("inject('speech',7)")
        if quiet:
            await self.page.evaluate("inject('quiet',11)")

    async def check_full(self):
        await self.phase("listen")
        self.assertEqual(len(self.prompts), 1)
        self.assertEqual(await self.page.evaluate("framesOut.filter(x=>x.stopped).length"), 0)
        text = await self.page.locator("[role=log]").text_content()
        self.assertIn(self.reply, text)
        self.assertNotIn("已打断", text)

    async def test_noise_waiting_for_first_token(self):
        self.wait_model.clear()
        await self.ask("think")
        await self.page.evaluate("inject('noise',8,'paired',null,false)")
        self.assertEqual(await self.page.evaluate("configs.length"), 1)
        self.assertEqual(await self.page.evaluate("cancelled.length"), 0)
        self.wait_model.set()
        await self.phase("reply")
        await self.check_full()

    async def test_playing_constant_hum_and_echo(self):
        await self.ask()
        await self.page.evaluate("inject('buzz',10); inject('echo',9); inject('noise',6)")
        self.assertEqual(await self.page.evaluate("configs.length"), 1)
        await self.check_full()

    async def test_suppressed_echo_never_changes_playback_level(self):
        await self.ask()
        self.assertAlmostEqual(await self.page.evaluate("volumes.at(-1).value"), 1)
        await self.intent(quiet=False)
        await self.page.wait_for_timeout(150)
        self.assertAlmostEqual(await self.page.evaluate("volumes.at(-1).value"), 1)
        self.assertEqual(await self.page.evaluate("framesOut.filter(x=>x.stopped).length"), 0)
        await self.page.evaluate("inject('echo',14)")
        await self.page.wait_for_function("finals.length===2")
        self.assertTrue(await self.page.evaluate("""() => configs[1].barge_candidate === true &&
              finals[1].suppressed === 'self_playback' && finals[1].candidate_id === configs[1].candidate_id &&
              finals[1].playback_id === configs[1].playback_id"""))
        self.assertAlmostEqual(await self.page.evaluate("volumes.at(-1).value"), 1)
        await self.check_full()

    async def test_recognized_interruption_replaces_only_current_turn(self):
        self.speech[1] = "换个问题，下午还有什么安排"
        await self.ask()
        await self.intent()
        await self.page.wait_for_function("framesOut.some(x=>x.stopped) && framesOut.some(x=>!x.stopped)")
        await self.phase("listen")
        self.assertTrue(await self.page.evaluate("!!framesOut[0].stopped"))
        self.assertEqual(len(self.prompts), 2)
        messages = self.prompts[1]["messages"]
        self.assertEqual(messages[-1]["content"], self.speech[1])
        self.assertIn("已打断", messages[-2]["content"])
        self.assertNotIn("第二句", str(messages))
        self.assertLessEqual(self.samples[1], 20 * 1024)

    async def test_quiet_lead_in_keeps_the_first_syllable(self):
        # Three softer blocks precede sustained speech. A positive detector
        # vote may lag the real onset; the existing eight-block bound suffices.
        self.speech[1] = "换个问题，下午还有什么安排"
        await self.ask()
        await self.page.evaluate("inject('soft',3); inject('speech',7); inject('quiet',11)")
        await self.page.wait_for_function("finals.length===2")
        self.assertEqual(len(self.samples), 2)
        self.assertEqual(self.prefixes[1], await self.page.evaluate("onset"))
        self.assertLessEqual(self.samples[1], (3 + 7 + 11) * 1024)

    async def test_quiet_lead_in_while_waiting_for_first_audio(self):
        # The no-reference branch runs before the first audio sample. Block
        # headers to make that interval independent of loopback network speed.
        self.speech[1] = "重说一遍下午的议程"
        await self.page.evaluate("window.blockHeaders = true")
        await self.ask("think")
        await self.page.wait_for_function("!!window.releaseHeaders")
        await self.page.evaluate("inject('soft',3,'paired',null,false); "
                                 "inject('speech',7,'paired',null,false); "
                                 "inject('quiet',11,'paired',null,false)")
        self.assertEqual(await self.page.evaluate("[configs.length, cancelled.length]"), [1, 0])
        await self.page.evaluate("releaseHeaders()")
        await self.page.wait_for_function("finals.length===2")
        self.assertEqual(len(self.samples), 2)
        self.assertEqual(self.prefixes[1], await self.page.evaluate("onset"))
        self.assertLessEqual(self.samples[1], (3 + 7 + 11) * 1024)

    async def test_stop_word_does_not_ask_another_question(self):
        self.reply = "第一句可以说停一下。第二句继续说明。"
        self.speech[1] = "停一下。"
        await self.ask()
        await self.page.evaluate("inject('echo',9)")
        self.assertEqual(await self.page.evaluate("configs.length"), 1)
        await self.intent()
        await self.page.wait_for_function("finals.length===2")
        await self.phase("listen")
        self.assertTrue(await self.page.evaluate("!!framesOut[0].stopped"))
        self.assertEqual(len(self.prompts), 1)
        self.assertEqual(await self.page.evaluate("finals[1].action"), "barge_in")

    async def test_tap_while_asr_pending_discards_late_final(self):
        self.speech[1] = "这一句已经过期"
        self.asr_release.clear()
        await self.ask()
        await self.intent()
        await self.page.locator("[data-interrupt]").click()
        await self.phase("listen")
        self.assertTrue(await self.page.evaluate("!!framesOut[0].stopped"))
        await self.page.evaluate("inject('speech',7); inject('quiet',11)")
        await self.phase("recognize")
        self.asr_release.set()
        await self.page.wait_for_function("finals.length===3 && framesOut.some(x=>!x.stopped)")
        self.assertEqual(len(self.prompts), 2)
        self.assertNotIn(self.speech[1], str(self.prompts))
        self.assertEqual(self.prompts[-1]["messages"][-1]["content"], self.speech[2])
        self.assertTrue(await self.page.evaluate("configs[2].playback_finished === true"))

    async def test_finished_answer_never_retroactively_cut(self):
        self.speech[1] = "帮我讲讲预算"
        self.asr_release.clear()
        self.duration = .6
        await self.ask()
        await self.intent()
        await self.page.wait_for_function("framesOut.length===2 && document.querySelector('dialog').dataset.callPhase==='recognize'")
        self.asr_release.set()
        await self.page.wait_for_function("framesOut.length===3")
        await self.phase("listen")
        self.assertEqual(len(self.prompts), 2)
        self.assertIn(self.reply, str(self.prompts[-1]))
        self.assertNotIn("已打断", str(self.prompts[-1]))

    async def test_noise_or_asr_errors_do_not_end_the_call(self):
        self.speech[1] = None
        await self.ask()
        await self.intent()
        await self.page.wait_for_function("finals.length===2")
        await self.check_full()

    async def test_candidate_before_http_headers_cannot_cancel_on_noise(self):
        await self.page.evaluate("window.blockHeaders = true")
        await self.ask("think")
        await self.page.wait_for_function("!!window.releaseHeaders")
        await self.page.evaluate("inject('speech',7,'paired',null,false); inject('quiet',11,'paired',null,false)")
        self.assertEqual(await self.page.evaluate("[configs.length, cancelled.length]"), [1, 0])
        await self.page.evaluate("releaseHeaders()")
        await self.page.wait_for_function("finals.length===2 && framesOut.length>0")
        self.assertTrue(await self.page.evaluate("configs[1].barge_candidate && !!configs[1].playback_id"))
        await self.check_full()

    async def test_acknowledgement_empty_and_punctuation_are_not_turns(self):
        self.speech[1:] = ["嗯。", "", "。"]
        await self.ask()
        for n in range(2, 5):
            await self.intent()
            await self.page.wait_for_function("n=>finals.length===n", arg=n)
        self.assertEqual(await self.page.evaluate("configs.slice(1).map(c=>c.candidate_id)"), [1, 2, 3])
        self.assertTrue(await self.page.evaluate("configs.slice(1).every(c=>c.playback_id===configs[1].playback_id)"))
        await self.check_full()

    async def test_wrong_candidate_or_reply_never_interrupts(self):
        self.asr_release.clear()
        await self.ask()
        await self.intent()
        await self.page.evaluate("""() => {
          const {candidate_id, playback_id} = configs[1];
          for (const tag of [{candidate_id:candidate_id+1, playback_id}, {candidate_id, playback_id:'wrong'}])
            sock.dispatchEvent(new MessageEvent('message', {data:JSON.stringify({
              is_final:true, text:'停止', action:'barge_in', ...tag})}));
        }""")
        self.assertFalse(await self.page.evaluate("framesOut.some(x=>x.stopped)"))
        self.asr_release.set()
        await self.check_full()

    async def test_tap_while_speaking_finishes_only_that_capture(self):
        self.speech[1] = "不要提交这一句"
        await self.ask()
        await self.intent(quiet=False)
        await self.page.locator("[data-interrupt]").click()
        await self.phase("listen")
        await self.page.wait_for_function("finals.length===2")
        self.assertTrue(await self.page.evaluate("framesOut.every(x=>!!x.stopped)"))
        self.assertEqual(len(self.prompts), 1)
        await self.page.evaluate("inject('speech',7); inject('quiet',11)")
        await self.page.wait_for_function("finals.length===3 && framesOut.some(x=>!x.stopped)")
        self.assertEqual(self.prompts[-1]["messages"][-1]["content"], self.speech[2])
        self.assertNotIn(self.speech[1], str(self.prompts))

    async def test_hangup_while_asr_pending_does_not_rearm_microphone(self):
        self.asr_release.clear()
        await self.ask()
        await self.intent()
        await self.page.locator("dialog [data-stop]").click()
        self.asr_release.set()
        await self.page.wait_for_function("tracks.every(t=>t.readyState==='ended') && !document.querySelector('dialog').open")
        self.assertTrue(await self.page.evaluate("framesOut.every(x=>!!x.stopped)"))
        self.assertEqual(len(self.prompts), 1)

    async def test_stale_worklet_cannot_revoke_new_answer(self):
        await self.page.evaluate("window.oldAt=vctx.currentTime")
        await self.page.wait_for_function("vctx.currentTime > oldAt + .45")
        await self.ask()
        await self.page.evaluate("inject('speech',6,'paired',oldAt,false)")
        self.assertEqual(await self.page.evaluate("configs.length"), 1)
        await self.check_full()


if __name__ == "__main__":
    unittest.main()
