"""Opening-audio regression: real 390px browser interactions; strictly loopback."""
import base64
import json
import unittest

if __package__:
    from . import verify_home_voice_bargein as base
else:
    import verify_home_voice_bargein as base


def frame(kind, **data):
    return f"event: {kind}\ndata: {json.dumps(data)}\n\n"


def clause(text, seconds, **delivery):
    samples = base.tone(seconds)[44:]
    body = frame("synthesizing") + frame("opening", text=text, channels=1, seconds=seconds)
    for i in range(0, len(samples), 4800):
        body += frame("audio", **delivery, samples=base64.b64encode(samples[i:i+4800]).decode("ascii"))
    return body + frame("audio-end")


class OpeningBrowser(unittest.IsolatedAsyncioTestCase):
    # Shared app, real /kunyu page entry button and websocket fixture. Force
    # only the synthetic mic input to identify itself as a paired worklet.
    asyncSetUp = base.VoiceCall.asyncSetUp
    asyncTearDown = base.VoiceCall.asyncTearDown
    phase = base.VoiceCall.phase

    async def speak(self, body):
        self.bodies = []

        async def turn(route):
            self.bodies.append(route.request.post_data_json)
            await route.fulfill(status=200, content_type="text/event-stream", body=body)

        await self.page.route("**/api/home-chat/turn", turn)
        await self.page.evaluate("""() => {
          mic.onmessage({data:{samples:new Float32Array(1024),output:new Float32Array(1024)}});
          say(4); quiet();
        }""")

    async def test_two_clauses_then_legacy_preview_exactly_once(self):
        await self.speak(clause("第一句。", .9) + clause("第二句。", .9) +
                         frame("sentence", text="第三句。") + frame("done"))
        await self.phase("reply")
        await self.phase("listen")
        self.assertEqual(self.bodies[0]["opening_audio"], "wav-v1")
        self.assertEqual(self.synth, ["第三句。"])
        self.assertIn("鲲语第一句。第二句。第三句。", await self.page.locator("[role=log]").text_content())
        self.assertEqual(await self.page.evaluate("framesOut.reduce((n,x)=>n+x.source.buffer.length,0)"),
                         round((.9+.9+.23)*16000))

    async def test_initial_burst_not_mistaken_for_sustained_production(self):
        await self.speak(clause("第一句。", .9, pace=0) + frame("done"))
        await self.phase("reply")
        await self.phase("listen")
        self.assertEqual(await self.page.evaluate("framesOut.map(x=>x.source.buffer.length)"), [14400])
        self.assertFalse(self.synth)

    async def test_interrupt_discards_every_queued_source_and_second_clause(self):
        await self.speak(clause("第一句。", 2.4) + clause("第二句。", 1.3) + frame("done"))
        await self.phase("reply")
        await self.page.wait_for_function("framesOut.length > 3")
        await self.page.locator("[data-interrupt]").click()
        await self.phase("listen")
        seen = await self.page.evaluate("framesOut.length")
        await self.page.wait_for_timeout(250)
        self.assertEqual(await self.page.evaluate("framesOut.length"), seen)
        self.assertTrue(await self.page.evaluate("framesOut.every(x=>x.stopped)"))
        self.assertNotIn("第二句", await self.page.locator("[role=log]").text_content())
        self.assertIn("/kunyu/api/home-chat/turn", await self.page.evaluate("cancelled"))
        self.assertFalse(self.synth)

    async def test_stage_role_change_fences_scheduled_and_followup_audio(self):
        await self.speak(clause("第一句。", 2.4) + clause("第二句。", 1.3) + frame("done"))
        await self.phase("reply")
        await self.page.wait_for_function("framesOut.length > 3")
        await self.page.evaluate("dispatchEvent(new Event('kunyu-stage-media-standby'))")
        await self.page.wait_for_function("tracks.every(t=>t.readyState==='ended')")
        self.assertTrue(await self.page.evaluate("framesOut.every(x=>x.stopped)"))
        self.assertFalse(self.synth)

    async def test_short_or_empty_frame_cannot_become_success_or_replay(self):
        await self.speak(frame("opening", text="第一句。", channels=1, seconds=0) +
                         frame("audio", samples="AA==") + frame("done"))
        await self.page.wait_for_function("tracks.every(t=>t.readyState==='ended')")
        self.assertEqual(await self.page.evaluate("framesOut.length"), 0)
        self.assertFalse(self.synth)


if __name__ == "__main__":
    unittest.main()
