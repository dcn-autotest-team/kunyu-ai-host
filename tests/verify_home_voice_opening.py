"""Opening-audio regression: real 390px browser interactions; strictly loopback."""
import asyncio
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

    async def speak(self, body, content_type="text/event-stream"):
        self.bodies = []

        async def turn(route):
            self.bodies.append(route.request.post_data_json)
            if len(self.bodies) == 1:
                await route.fulfill(status=200, content_type=content_type, body=body)
            else:
                await route.fulfill(status=200, json={'text':'新回答。'})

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
        self.assertIn("小泰第一句。第二句。第三句。", await self.page.locator("[role=log]").text_content())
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

    async def settled(self):
        await self.page.wait_for_function("""() => ['listen', 'error'].includes(
            document.getElementById('homeVoiceChat').dataset.callPhase)""")
        return await self.page.locator('#homeVoiceChat').get_attribute('data-call-phase')

    async def test_proxy_changed_mime_keeps_inline_pcm_and_following_preview(self):
        await self.speak(': keepalive\r\n\r\n' + clause('第一句。', .3) + clause('第二句。', .3) +
                         frame('sentence', text='第三句。') + frame('done'), 'text/plain')
        self.assertEqual(await self.settled(), 'listen')
        self.assertEqual(self.synth, ['第三句。'])
        self.assertEqual(await self.page.evaluate('framesOut.map(x=>x.source.buffer.length)'),
                         [4800, 4800, 3680])
        self.assertIn('第一句。第二句。第三句。', await self.page.locator('[role=log]').text_content())

    async def test_proxy_changed_mime_cannot_turn_missing_done_into_success(self):
        await self.speak(frame('sentence', text='只收到一句。'), 'application/json')
        # 已完整播出的句子允许安全交还麦克风，但必须明确提示回答中途断开，不能冒充成功。
        self.assertEqual(await self.settled(), 'listen')
        self.assertIn('回答中途断开', await self.page.locator('[role=status]').inner_text())
        self.assertEqual(self.synth, ['只收到一句。'])
        self.assertFalse(await self.page.evaluate('!!framesOut[0].stopped'))
        # 已安全交还麦克风继续下一轮，而不是报错把轨道关掉。
        self.assertTrue(await self.page.evaluate("tracks.length===1 && tracks[0].readyState==='live'"))

    async def test_decoded_wave_queues_on_same_clock_and_never_reports_unheard_words(self):
        await self.page.evaluate("""() => {
          window.schedule = [];
          const start = AudioBufferSourceNode.prototype.start;
          AudioBufferSourceNode.prototype.start = function(...args) {
            schedule.push({at:args[0], now:this.context.currentTime, duration:this.buffer.duration});
            return start.apply(this,args);
          };
        }""")
        await self.speak(clause('开头。', 1.3, pace=0) +
                         frame('sentence', text='下一句。') + frame('sentence', text='之后。') +
                         frame('sentence', text='第三段预取。') + frame('sentence', text='第四段预取。') +
                         frame('sentence', text='第五段预取。') + frame('sentence', text='还没请求。') +
                         frame('done'))
        await self.page.wait_for_function('schedule.length >= 6')
        first, second = (await self.page.evaluate('schedule'))[:2]
        self.assertIsNotNone(second.get('at'))
        self.assertAlmostEqual(second['at'], first['at'] + first['duration'], delta=1/16000)
        self.assertLess(second['now'], second['at'])
        expected = ['下一句。', '之后。', '第三段预取。', '第四段预取。', '第五段预取。']
        self.assertCountEqual(self.synth, expected)
        self.assertNotIn('下一句', await self.page.locator('[role=log]').text_content())
        await self.page.locator('[data-interrupt]').click()
        await self.phase('listen')
        self.assertTrue(await self.page.evaluate('framesOut.every(x=>x.stopped)'))
        await self.page.evaluate('say(4); quiet()')
        self.assertEqual(await self.settled(), 'listen')
        self.assertIn('已打断', str(self.bodies[-1]))
        self.assertNotIn('下一句', str(self.bodies[-1]))
        self.assertCountEqual(self.synth, expected + ['新回答。'])
        self.assertFalse(await self.page.evaluate('!!framesOut.at(-1).stopped'))

    async def test_slow_fourth_wave_after_short_phrases_stays_on_render_clock(self):
        await self.page.evaluate("""() => {
          window.timeline = [];
          const start = AudioBufferSourceNode.prototype.start;
          AudioBufferSourceNode.prototype.start = function(at) {
            timeline.push({at, end:at+this.buffer.duration});
            return start.call(this,at);
          };
        }""")
        segments = ['先说会议安排。', '其次，', '还有，', '这是一段需要较长合成时间的完整说明。', '说完了。']
        async def preview(route):
            i = segments.index(route.request.post_data_json['text'])
            if i == 3:
                await asyncio.sleep(.95)
            await route.fulfill(body=base.tone([1.75, .4, .35, 1, .3][i]), content_type='audio/wav')
        await self.page.route('**/api/tts/preview', preview)
        await self.speak(''.join(frame('sentence', text=text) for text in segments) + frame('done'))
        await self.phase('reply')
        await self.phase('listen')
        timeline = await self.page.evaluate('timeline')
        self.assertEqual(len(timeline), len(segments))
        for a, b in zip(timeline, timeline[1:]):
            self.assertAlmostEqual(a['end'], b['at'], delta=1/16000)
        self.assertIn(''.join(segments), await self.page.locator('[role=log]').text_content())

    async def test_long_reserve_bounds_prefetch_and_tap_cancels_unheard_clauses(self):
        requested = []
        async def preview(route):
            requested.append(route.request.post_data_json['text'])
            await route.fulfill(body=base.tone(6.5), content_type='audio/wav')
        await self.page.route('**/api/tts/preview', preview)
        await self.speak(clause('第一句。', 7, pace=0) + clause('第二句。', 6.5, pace=0)
                         + frame('sentence', text='提前准备的长句。')
                         + frame('sentence', text='稍后合成。') + frame('done'))
        await self.page.wait_for_function('framesOut.length === 3')
        await self.page.wait_for_timeout(150)
        self.assertEqual(requested, ['提前准备的长句。'])
        self.assertEqual(await self.page.locator('[data-caption]').inner_text(), '第一句。')
        await self.page.locator('[data-interrupt]').click()
        await self.phase('listen')
        self.assertEqual(requested, ['提前准备的长句。'])
        self.assertTrue(await self.page.evaluate('framesOut.every(x=>x.stopped)'))
        self.assertNotIn('第二句', await self.page.locator('[role=log]').text_content())

    async def test_overlap_is_bounded_and_out_of_order_wavs_play_in_text_order(self):
        requests = []
        lengths = {'慢句。': .45, '快句。': .25, '收尾。': .35}
        release = asyncio.Event()
        second_done = asyncio.Event()

        async def preview(route):
            text = route.request.post_data_json['text']
            requests.append(text)
            if text == '慢句。':
                await release.wait()
            await route.fulfill(body=base.tone(lengths[text]), content_type='audio/wav')
            if text == '快句。':
                second_done.set()

        await self.page.route('**/api/tts/preview', preview)
        await self.speak(clause('开始。', 1.6, pace=0) +
                         ''.join(frame('sentence', text=t) for t in lengths) + frame('done'))
        try:
            await asyncio.wait_for(second_done.wait(), 1.2)
            await self.page.wait_for_timeout(100)
            self.assertCountEqual(requests, ['慢句。', '快句。'])
            self.assertEqual(await self.page.evaluate('framesOut.length'), 1)
            self.assertEqual(await self.page.locator('[data-caption]').inner_text(), '开始。')
        finally:
            release.set()
        await self.phase('listen')
        self.assertEqual(await self.page.evaluate('framesOut.map(x=>x.source.buffer.duration)'),
                         [1.6, .45, .25, .35])
        self.assertIn('开始。慢句。快句。收尾。', await self.page.locator('[role=log]').text_content())

    async def test_tap_aborts_both_pending_previews(self):
        requested = []
        release = asyncio.Event()
        both = asyncio.Event()

        async def preview(route):
            requested.append(route.request.post_data_json['text'])
            if len(requested) == 2:
                both.set()
            await release.wait()
            await route.fulfill(body=base.tone(.3), content_type='audio/wav')

        await self.page.route('**/api/tts/preview', preview)
        await self.speak(clause('开始。', 2, pace=0) + frame('sentence', text='随后。')
                         + frame('sentence', text='最后。') + frame('done'))
        try:
            await asyncio.wait_for(both.wait(), 1.5)
            await self.page.locator('[data-interrupt]').click()
            await self.phase('listen')
        finally:
            release.set()
        await self.page.wait_for_timeout(150)
        self.assertEqual((await self.page.evaluate('cancelled')).count('/kunyu/api/tts/preview'), 2)
        self.assertTrue(await self.page.evaluate('framesOut.length===1 && !!framesOut[0].stopped'))
        self.assertNotIn('随后', await self.page.locator('[role=log]').text_content())

    async def test_later_failure_does_not_truncate_slow_predecessor(self):
        async def preview(route):
            if route.request.post_data_json['text'] == '后来。':
                return await route.fulfill(status=503)
            await asyncio.sleep(.2)
            await route.fulfill(body=base.tone(.4), content_type='audio/wav')

        await self.page.route('**/api/tts/preview', preview)
        await self.speak(clause('开始。', .6, pace=0) + frame('sentence', text='前一句。')
                         + frame('sentence', text='后来。') + frame('done'))
        self.assertEqual(await self.settled(), 'error')
        self.assertTrue(await self.page.evaluate('framesOut.length===2 && framesOut.every(x=>!x.stopped)'))
        log = await self.page.locator('[role=log]').text_content()
        self.assertIn('开始。前一句。', log)
        self.assertNotIn('后来', log)

    async def test_stream_loss_drains_scheduled_pcm_without_claiming_complete(self):
        partial = clause('没有播完。', .9, pace=2).split('event: audio-end')[0]
        await self.speak(partial + frame('error', stage='voice'))
        self.assertEqual(await self.settled(), 'error')
        self.assertTrue(await self.page.evaluate('framesOut.length > 0 && framesOut.every(x=>!x.stopped)'))
        self.assertIn('未播完', await self.page.locator('[role=log]').text_content())
        self.assertTrue(await self.page.evaluate("tracks.every(t=>t.readyState==='ended')"))
        self.assertFalse(self.synth)

    async def test_model_limit_preserves_heard_answer_and_next_turn(self):
        await self.speak(clause('可用的一句。', .45) + frame('error', stage='incomplete', error='这段回答没有说完。'))
        self.assertEqual(await self.settled(), 'listen')
        self.assertIn('未说完', await self.page.locator('[role=log]').text_content())
        self.assertIn('继续', await self.page.locator('#homeVoiceChat [role=status]').text_content())
        self.assertTrue(await self.page.evaluate("tracks.every(t=>t.readyState==='live')"))
        self.assertFalse(self.synth)
        self.assertEqual(len(self.bodies), 1)
        await self.page.evaluate('say(4); quiet()')
        self.assertEqual(await self.settled(), 'listen')
        self.assertEqual(self.bodies[-1]['messages'][-2],
                         {'role':'assistant', 'content':'可用的一句。'})

    async def test_incomplete_before_any_sentence_is_not_success(self):
        await self.speak(frame('error', stage='incomplete'))
        self.assertEqual(await self.settled(), 'error')
        self.assertEqual(await self.page.evaluate('framesOut.length'), 0)
        self.assertNotIn('小泰', await self.page.locator('[role=log]').text_content())
        self.assertTrue(await self.page.evaluate("tracks.every(t=>t.readyState==='ended')"))

    async def test_tap_while_draining_lost_stream_discards_remaining_audio(self):
        partial = clause('没有播完。', 1.6, pace=2).split('event: audio-end')[0]
        await self.speak(partial + frame('error', stage='voice'))
        await self.page.wait_for_function('framesOut.length > 0')
        self.assertEqual(await self.page.locator('#homeVoiceChat').get_attribute('data-call-phase'), 'reply')
        await self.page.locator('[data-interrupt]').click()
        await self.phase('listen')
        self.assertTrue(await self.page.evaluate('framesOut.every(x=>x.stopped)'))
        self.assertIn('已打断', await self.page.locator('[role=log]').text_content())
        self.assertTrue(await self.page.evaluate("tracks.every(t=>t.readyState==='live')"))

    async def test_early_audio_end_rejects_truncated_declared_duration(self):
        short = clause('残缺的一句。', .3).replace('"seconds": 0.3', '"seconds": 0.8')
        await self.speak(short + frame('done'))
        self.assertEqual(await self.settled(), 'error')
        self.assertEqual(await self.page.evaluate('framesOut.length'), 0)
        self.assertNotIn('残缺的一句', await self.page.locator('[role=log]').text_content())
        self.assertFalse(self.synth)

    async def test_delayed_end_callback_keeps_ordered_playback_history(self):
        await self.page.evaluate("""() => {
          const start = AudioBufferSourceNode.prototype.start;
          AudioBufferSourceNode.prototype.start = function(...args) {
            if (!framesOut.length) {
              const callback = this.onended;
              this.onended = () => setTimeout(callback, 450);
            }
            return start.apply(this,args);
          };
        }""")
        await self.speak(clause('开头。', .3) + clause('后一段。', .15) + frame('done'))
        self.assertEqual(await self.settled(), 'listen')
        self.assertIn('开头。后一段。', await self.page.locator('[role=log]').text_content())
        await self.page.evaluate('say(4); quiet()')
        self.assertEqual(await self.settled(), 'listen')
        self.assertEqual(self.bodies[-1]['messages'][-2]['content'], '开头。后一段。')

    async def test_rejected_start_does_not_wait_for_impossible_ended_event(self):
        await self.page.evaluate("""() => {
          AudioBufferSourceNode.prototype.start = () => {throw new DOMException('start rejected');};
        }""")
        await self.speak(clause('不能播放。', .3) + frame('done'))
        self.assertEqual(await self.settled(), 'error')
        self.assertNotIn('不能播放', await self.page.locator('[role=log]').text_content())
        self.assertTrue(await self.page.evaluate("tracks.every(t=>t.readyState==='ended')"))


if __name__ == "__main__":
    unittest.main()
