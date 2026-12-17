"""Chromium, local ASR and real incremental PCM responses for follow-up clauses."""
import asyncio
import base64
import struct
import unittest
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import TestServer

if __package__:
    from . import verify_home_voice_opening as opening
else:
    import verify_home_voice_opening as opening

clause, frame = opening.clause, opening.frame


def reply(*texts, first=.8, second=.4):
    return (clause("开头。", first, pace=0) + clause("接着说。", second, pace=0)
            + "".join(frame("sentence", text=text) for text in texts) + frame("done"))


def scaled_clause(text, factor):
    # Exact integer ratios, identical waveform and duration for each clause.
    raw = opening.base.tone(.6)[44:]
    data = b"".join(struct.pack("<h", sample * factor) for sample, in struct.iter_unpack("<h", raw))
    body = frame("synthesizing") + frame("opening", text=text, channels=1, seconds=.6)
    for i in range(0, len(data), 4800):
        body += frame("audio", samples=base64.b64encode(data[i:i + 4800]).decode(), pace=0)
    return body + frame("audio-end")


class StreamingBrowser(unittest.IsolatedAsyncioTestCase):
    phase = opening.OpeningBrowser.phase
    speak = opening.OpeningBrowser.speak
    settled = opening.OpeningBrowser.settled

    async def asyncSetUp(self):
        self.requests = []
        self.resume = asyncio.Event()
        self.resume.set()
        self.sent = asyncio.Event()
        self.responses = {}

        @web.middleware
        async def preview(request, handler):
            if request.path != "/kunyu/api/tts/preview":
                return await handler(request)
            body = await request.json()
            self.requests.append(body)
            text = body["text"]
            head, tail = self.responses.get(text, (clause(text, .3, pace=0) + frame("done"), ""))
            stream = web.StreamResponse(headers={"Content-Type": "text/event-stream; charset=utf-8"})
            await stream.prepare(request)
            try:
                await stream.write(head.encode())
                if tail:
                    self.sent.set()
                    await self.resume.wait()
                    await stream.write(tail.encode())
            except ConnectionResetError:
                pass  # the operator interrupted playback
            return stream

        # Inject one same-origin handler before aiohttp freezes the fixture.
        # Playwright route.fulfill alone would deliver the entire body at once.
        def with_preview(app):
            app.middlewares.append(preview)
            return TestServer(app)

        with patch.object(opening.base, "TestServer", with_preview):
            await opening.OpeningBrowser.asyncSetUp(self)
        self.addAsyncCleanup(opening.OpeningBrowser.asyncTearDown, self)
        self.addCleanup(self.resume.set)
        await self.page.evaluate("""() => {
          window.timeline = [];
          const start = AudioBufferSourceNode.prototype.start;
          AudioBufferSourceNode.prototype.start = function(at) {
            timeline.push({at, length:this.buffer.length, end:at+this.buffer.duration});
            return start.call(this, at);
          };
        }""")

    def check_requests(self, *texts):
        self.assertCountEqual([r["text"] for r in self.requests], texts)
        self.assertTrue(all(r.get("home_audio") == "pcm-v1" for r in self.requests))

    async def test_multiple_streams_keep_clock_caption_and_history_in_order(self):
        self.resume.clear()
        texts = ["第三句。", "第四句。", "第五句。"]
        pending = clause(texts[0], .45, pace=0) + frame("done")
        self.responses[texts[0]] = (frame("synthesizing"), pending.removeprefix(frame("synthesizing")))
        self.responses[texts[1]] = (clause(texts[1], .25, pace=0) + frame("done"), "")
        await self.speak(reply(*texts))
        await asyncio.wait_for(self.sent.wait(), 2)
        await self.page.wait_for_timeout(120)
        self.check_requests(*texts[:2])
        self.assertEqual(await self.page.evaluate("timeline.length"), 2)
        self.assertEqual(await self.page.locator("[data-caption]").inner_text(), "开头。")
        self.resume.set()
        self.assertEqual(await self.settled(), "listen")
        self.check_requests(*texts)
        timeline = await self.page.evaluate("timeline")
        self.assertEqual([x["length"] for x in timeline], [12800, 6400, 7200, 4000, 4800])
        for a, b in zip(timeline, timeline[1:]):
            self.assertAlmostEqual(a["end"], b["at"], delta=1 / 16000)
        self.assertEqual(await self.page.locator("[data-caption]").inner_text(), texts[-1])
        await self.page.evaluate("say(4); quiet()")
        self.assertEqual(await self.settled(), "listen")
        self.assertEqual(self.bodies[-1]["messages"][-2]["content"], "开头。接着说。" + "".join(texts))

    async def test_partial_pcm_schedules_before_eof_and_tap_discards_all_successors(self):
        self.resume.clear()
        text = "需要流式播报的长句。"
        head, tail = (clause(text, 1.5, pace=2) + frame("done")).rsplit("event: audio\n", 1)
        self.responses[text] = (head, "event: audio\n" + tail)
        await self.speak(reply(text, "不应该出现。", first=2))
        await asyncio.wait_for(self.sent.wait(), 2)
        await self.page.wait_for_function("timeline.length > 2", timeout=1500)
        self.assertFalse(self.resume.is_set())
        await self.page.locator("[data-interrupt]").click()
        await self.phase("listen")
        self.resume.set()
        await self.page.wait_for_timeout(100)
        self.assertTrue(await self.page.evaluate("framesOut.every(x=>x.stopped)"))
        self.assertIn("/kunyu/api/tts/preview", await self.page.evaluate("cancelled"))
        log = await self.page.locator("[role=log]").text_content()
        self.assertNotIn(text, log)
        self.assertNotIn("不应该出现", log)
        self.assertIn("已打断", log)

    async def test_truncated_preview_does_not_retry_or_replay(self):
        text = "中途断开的句子。"
        self.responses[text] = (clause(text, .9, pace=0).split("event: audio-end")[0], "")
        await self.speak(reply(text, first=.4, second=.3))
        self.assertEqual(await self.settled(), "error")
        self.check_requests(text)
        self.assertEqual(await self.page.evaluate("timeline.map(x => x.length)"), [6400, 4800])
        self.assertTrue(await self.page.evaluate("framesOut.every(x=>!x.stopped)"))
        log = await self.page.locator("[role=log]").text_content()
        self.assertIn("开头。接着说。", log)
        self.assertNotIn(text, log)
        self.assertIn("未播完", log)

    async def test_timing_reports_render_clock_gap_without_transcript(self):
        await self.page.evaluate("""() => {
          window.timings = [];
          document.querySelector('#homeVoiceChat').addEventListener(
            'kunyu-home-voice-timing', e => timings.push(e.detail));
        }""")
        self.resume.clear()
        text = "绝不能出现在计时事件中的内容。"
        head = frame("synthesizing")
        self.responses[text] = (head, clause(text, .3, pace=0).removeprefix(head) + frame("done"))
        await self.speak(reply(text, first=.3, second=.3))
        await asyncio.wait_for(self.sent.wait(), 2)
        # Let the audio clock, not a wall-clock sleep, establish a real gap.
        await self.page.wait_for_function("""timeline.length === 2 &&
          framesOut[0].source.context.currentTime > timeline[1].end + .12""")
        self.resume.set()
        self.assertEqual(await self.settled(), "listen")
        events, timeline = await self.page.evaluate("[timings, timeline]")
        clauses = [e for e in events if e["kind"] == "clause"]
        streams = [e for e in events if e["kind"] == "stream"]
        self.assertEqual(len(clauses), 3)
        self.assertEqual(len(streams), 1)
        self.assertGreaterEqual(streams[0]["waitMs"], 0)
        for event in events:
            self.assertTrue(all(isinstance(v, (float, int)) for k, v in event.items() if k != "kind"))
        for event in clauses:
            self.assertGreaterEqual(event["elapsedMs"], 0)
            self.assertGreaterEqual(event["startMs"], event["elapsedMs"])
            self.assertGreater(event["bufferMs"], 0)
        self.assertEqual([e["gapMs"] for e in clauses[:2]], [0, 0])
        self.assertGreater(clauses[2]["gapMs"], 100)
        self.assertAlmostEqual(clauses[2]["gapMs"], (timeline[2]["at"] - timeline[1]["end"]) * 1000, delta=1)

    async def test_eof_after_playback_begins_drains_only_scheduled_samples(self):
        self.resume.clear()
        text = "已经开始播的半句话。"
        # Send only 600 ms of a declared 750 ms, then EOF without audio-end.
        head = clause(text, .75, pace=2).rsplit("event: audio\n", 1)[0]
        self.responses[text] = (head, ": closing\n\n")
        await self.speak(reply(text, first=.3, second=.3))
        await asyncio.wait_for(self.sent.wait(), 2)
        await self.page.wait_for_function("""timeline.length >= 3 &&
          framesOut[2].source.context.currentTime > timeline[2].at + .05""")
        self.assertEqual(await self.page.locator("[data-caption]").inner_text(), text)
        self.resume.set()
        self.assertEqual(await self.settled(), "error")
        self.check_requests(text)
        self.assertEqual(await self.page.evaluate("timeline.reduce((n, x) => n+x.length, 0)"), 19200)
        self.assertTrue(await self.page.evaluate("framesOut.every(x => !x.stopped)"))
        self.assertTrue(await self.page.evaluate("tracks.every(t => t.readyState === 'ended')"))
        log = await self.page.locator("[role=log]").text_content()
        self.assertEqual(log.count(text), 1)
        self.assertIn("未播完", log)

    async def test_loud_followup_is_attenuated_at_most_six_db_and_silence_stays_silent(self):
        self.responses["响句。"] = (scaled_clause("响句。", 4) + frame("done"), "")
        self.responses["静音。"] = (scaled_clause("静音。", 0) + frame("done"), "")
        await self.speak(reply("响句。", "静音。", first=.6, second=.6))
        self.assertEqual(await self.settled(), "listen")
        self.check_requests("响句。", "静音。")
        peaks = await self.page.evaluate("""framesOut.map(({source}) =>
          source.buffer.getChannelData(0).reduce((p,v) => Math.max(p,Math.abs(v)),0))""")
        self.assertEqual(len(peaks), 4)
        self.assertAlmostEqual(peaks[0], 6499 / 32768, delta=1/32768)
        self.assertAlmostEqual(peaks[1], peaks[0], delta=1/32768)
        # 6 dB attenuation, allowing both 0.5 and 10**(-6/20) gains.
        self.assertAlmostEqual(peaks[2], 2 * peaks[0], delta=.002)
        self.assertEqual(peaks[3], 0)


if __name__ == "__main__":
    unittest.main()
