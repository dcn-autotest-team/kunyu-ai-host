"""#395: playback-time ASR must not become a user turn. Real routes, fake engines.

The conversation endpoint, the /api/asr WebSocket and the playback gate all run
as production objects. Only the LLM upstream and ASR inference are replaced, so
the gate is exercised through the same frames the browser and 150 exchange.
"""
import asyncio
import inspect
import json
import os
import sys
import unittest
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from server import asr_server
from server.home_voice_chat import BARGE_IN_WORDS, PlaybackGate, setup_home_voice_chat

if __package__:
    from . import test_asr_server as adapter, test_home_voice_relay as relay
else:
    import test_asr_server as adapter, test_home_voice_relay as relay


async def event(response):
    while True:
        head = await response.content.readline()
        if not head:
            raise ValueError("early EOF")
        if head.startswith(b"event: "):
            line = await response.content.readline()
            if not line.startswith(b"data: ") or await response.content.readline() != b"\n":
                raise ValueError("bad frame")
            return head[7:].strip().decode(), json.loads(line[6:])


class SelfPlayback(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.now = 1000.0
        self.calls = []
        self.reply = "你好呀，很高兴见到你。今天天气不错。"
        self.spoken = ""
        self.asr_error = None
        self.gate = PlaybackGate(clock=lambda: self.now)
        self.gate.chars_per_second, self.gate.tail = 4.6, .35
        self.gate.echo_ttl, self.gate.max_seconds, self.gate.similarity = 6.0, 30.0, .72

        async def model(request):
            self.calls.append(await request.json())
            stream = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
            await stream.prepare(request)
            packet = json.dumps({"choices": [{"delta": {"content": self.reply}}]},
                                ensure_ascii=False)
            await stream.write(("data: " + packet + "\r\n\r\n").encode())
            await stream.write(b"data: [DONE]\r\n\r\n")
            return stream

        upstream = web.Application()
        upstream.router.add_post("/v1/chat/completions", model)
        self.llm = TestServer(upstream)
        await self.llm.start_server()
        self.env = patch.dict(os.environ, {"MAGPIE_BASE_URL": str(self.llm.make_url("/v1"))})
        self.env.start()

        def infer(audio, rate, itn, hotwords="", *, private=False):
            self.private_inference = private
            if self.asr_error:
                raise RuntimeError(self.asr_error)
            return self.spoken, 5.0, .2

        self.inference = patch.object(asr_server, "_run_inference", infer)
        self.inference.start()

        app = web.Application()
        setup_home_voice_chat(app, lambda r: r.headers.get("X-Control-Token") == "test-local",
                              lambda: "test-local", playback_gate=self.gate)
        app.router.add_get("/api/asr", asr_server.asr_websocket_handler)
        self.client = TestClient(TestServer(app))
        await self.client.start_server()
        self.headers = {"X-Kunyu-Voice-Chat": "1", "Sec-Fetch-Site": "same-origin",
                        "Origin": "https://external.invalid", "X-Control-Token": "test-local",
                        "Accept": "text/event-stream"}
        self.key = "127.0.0.1"
        self.ws = await self.client.ws_connect("/api/asr")

    async def asyncTearDown(self):
        await self.ws.close()
        await self.client.close()
        await self.llm.close()
        self.env.stop()
        self.inference.stop()

    async def turn(self, text="你好", **options):
        """Run one real streaming turn; return the sentence/done frames."""
        response = await self.client.post("/api/home-chat/turn", headers=self.headers,
                                           json={"messages": [{"role": "user", "content": text}], **options})
        self.assertEqual(response.status, 200)
        self.reply_id = response.headers.get("X-Kunyu-Playback-Id")
        frames = []
        while True:
            name, data = await asyncio.wait_for(event(response), 5)
            frames.append((name, data))
            if name in ("done", "error"):
                return frames

    async def utter(self, spoken, wav_name="home-chat", error=None, samples=1600, **options):
        """One browser-shaped utterance: config, PCM and is_speaking=false."""
        self.spoken, self.asr_error = spoken, error
        await self.ws.send_json({"is_speaking": True, "wav_name": wav_name,
                                 "mode": "2pass", "itn": True, **options})
        await self.ws.send_bytes(b"\x01\x00" * samples)
        await self.ws.send_json({"is_speaking": False})
        message = await asyncio.wait_for(self.ws.receive(), 5)
        self.assertEqual(message.type.name, "TEXT")
        return json.loads(message.data)

    def test_helpers(self):
        # The real interrupt vocabulary stays short and explicit.
        self.assertIn("停", BARGE_IN_WORDS)
        self.assertIn("打断", BARGE_IN_WORDS)
        self.assertEqual(set(self.gate.stats()), {"self_playback", "barge_in", "passed"})

    async def scoped(self):
        self.assertEqual((await self.turn(playback_gate="v1"))[-1][0], "done")
        self.assertRegex(self.reply_id, r"^[0-9a-f]{32}$")
        self.assertNotIn("playback_gate", self.calls[-1])
        self.assertNotIn(self.reply_id, str(self.calls[-1]))
        return dict(playback_id=self.reply_id, barge_candidate=True, candidate_id=7)

    async def test_v1_near_end_is_admitted_only_for_this_reply(self):
        probe = await self.scoped()
        first = self.gate.resolve_reply(self.key, self.reply_id)
        self.assertTrue(self.gate.speaking(first))
        question = "那项目预算是多少？"
        silent = await self.utter(question, playback_id=self.reply_id)
        self.assertEqual(silent["suppressed"], "self_playback")
        result = await self.utter(question, **probe)
        self.assertEqual(result["text"], question)
        self.assertNotIn("action", result)
        self.assertEqual((result["playback_id"], result["candidate_id"]), (self.reply_id, 7))
        self.assertTrue(self.private_inference)
        self.assertEqual(len(self.calls), 1)

    async def test_reconnecting_home_socket_keeps_reply_echo_and_barge_in(self):
        self.reply = "苏轼在黄州写下赤壁赋。"
        probe = await self.scoped()
        await self.ws.close()
        self.ws = await self.client.ws_connect("/api/asr?home_chat=1")
        self.assertEqual((await self.utter(self.reply, **probe))["text"], "")
        await self.ws.close()
        self.ws = await self.client.ws_connect("/api/asr?home_chat=1")
        self.assertEqual((await self.utter(self.reply, **probe))["suppressed"], "self_playback")
        result = await self.utter("停一下", **probe)
        self.assertEqual(result["action"], "barge_in")
        self.assertEqual(result["playback_id"], self.reply_id)

    async def test_v1_no_echo_across_clause_boundaries_or_after_delay(self):
        self.reply = "这是语音识别常见的串扰问题。现在讲讲如何改善。"
        probe = await self.scoped()
        for phrase in ("是语音识别常见的。", "识别常见的串扰问题现在讲讲", "语音识别常见得串扰",
                       "识别常见得串扰", "扰问题现再讲讲",
                       "好的。", "嗯，嗯。", "对。", "……", "", "啊"):
            with self.subTest(phrase=phrase):
                result = await self.utter(phrase, **probe)
                self.assertEqual(result["text"], "")
                self.assertEqual(result["suppressed"], "self_playback")
                self.assertEqual(result["candidate_id"], 7)
        self.now += 17
        self.assertFalse(self.gate.speaking((self.key, self.reply_id)))
        self.assertEqual((await self.utter("现在讲讲如何改善", **probe))["text"], "")

    async def test_v1_stop_tap_and_genuine_followup(self):
        probe = await self.scoped()
        result = await self.utter("停一下。", **probe)
        self.assertEqual(result["action"], "barge_in")
        self.assertNotIn("suppressed", result)
        self.assertEqual((await self.utter("很高兴见到你", **probe))["text"], "")
        await self.scoped()
        finished = dict(playback_id=self.reply_id, playback_finished=True)
        result = await self.utter("今天股市怎么样？", **finished)
        self.assertEqual(result["text"], "今天股市怎么样？")
        self.assertNotIn("candidate_id", result)
        self.assertEqual((await self.utter("你好呀很高兴见到你", **finished))["text"], "")

    async def test_v1_short_followup_not_mistaken_for_a_fragment(self):
        self.reply = "如果还不清楚，我可以再说一遍，也可以接着讲下一题。"
        await self.scoped()
        for phrase in ("不", "再说一遍", "接着讲"):
            result = await self.utter(phrase, playback_id=self.reply_id, playback_finished=True)
            self.assertEqual(result["text"], phrase)

    async def test_v1_denial_never_issues_ids_or_starts_model(self):
        for bad, expected in (({"X-Control-Token": "wrong"}, 401), ({"Sec-Fetch-Site": "cross-site"}, 403)):
            res = await self.client.post("/api/home-chat/turn", headers={**self.headers, **bad},
                                         json={"messages": [{"role": "user", "content": "你好"}],
                                               "playback_gate": "v1"})
            self.assertEqual(res.status, expected)
            self.assertNotIn("X-Kunyu-Playback-Id", res.headers)
        self.assertFalse(self.gate._turns)
        self.assertFalse(self.calls)

    async def test_v1_other_tab_and_late_disconnect_cannot_reset_new_turn(self):
        first = await self.scoped()
        second = await self.scoped()
        self.assertNotEqual(first["playback_id"], second["playback_id"])
        other_key = (self.key, second["playback_id"])
        self.assertTrue(self.gate.speaking(other_key))
        await self.utter("停", **first)
        await self.ws.close()
        self.assertTrue(self.gate.speaking(other_key))
        self.assertIsNone(self.gate.resolve_reply("other", first["playback_id"]))
        self.gate.clear(other_key)
        self.gate.note_sentence(other_key, "迟到的下一句")
        self.assertFalse(self.gate.speaking(other_key))
        self.assertEqual(self.gate.decide_home(self.key, "这是迟到的旧结果", second),
                         ("self_playback", ""))

    async def test_v1_cancel_tail_and_expiry(self):
        probe = await self.scoped()
        key = self.gate.resolve_reply(self.key, self.reply_id)
        self.gate.cancel_stream(key)
        self.assertFalse(self.gate.speaking(key))
        self.assertEqual((await self.utter("今天天气不错", **probe))["text"], "")
        self.gate._expire_later(key, 0)
        for _ in range(3):
            await asyncio.sleep(0)
        self.assertNotIn(key, self.gate._recent)
        self.assertNotIn(key, self.gate._turns)
        self.gate.note_sentence(key, "迟到的句子")
        self.assertNotIn(key, self.gate._recent)
        self.assertEqual((await self.utter("停", **probe))["text"], "")
        # Silence between turns can legitimately exceed the retention limit.
        result = await self.utter("继续讲下一条", playback_id=key[1], playback_finished=True)
        self.assertEqual(result["text"], "继续讲下一条")

    async def test_v1_error_and_empty_final_are_correlated(self):
        probe = await self.scoped()
        for kwargs in ({"error": "test failure"}, {"samples": 10}):
            result = await self.utter("", **probe, **kwargs)
            self.assertTrue(result["is_final"])
            self.assertEqual(result["text"], "")
            self.assertEqual(result["playback_id"], self.reply_id)
            self.assertEqual(result["candidate_id"], 7)
        self.assertTrue(self.gate.speaking((self.key, self.reply_id)))

    async def test_v1_does_not_change_live_or_old_client(self):
        await self.turn()
        self.assertIsNone(self.reply_id)
        probe = await self.scoped()
        result = await self.utter("停", wav_name="live", **probe)
        self.assertEqual(result["text"], "停")
        self.assertNotIn("action", result)
        self.assertNotIn("playback_id", result)
        self.assertFalse(self.private_inference)
        self.assertTrue(self.gate.speaking(self.key))
        self.assertEqual((await self.utter("那预算呢"))["text"], "")

    async def test_meeting_still_uses_legacy_adapter_and_response_shape(self):
        probe = await self.scoped()
        with patch.object(asr_server, "_run_inference", return_value=("会议收音", 1, .1)) as infer:
            result = await self.utter("会议收音", wav_name="live", **probe)
        self.assertEqual(len(infer.call_args.args), 4)
        self.assertFalse(infer.call_args.kwargs)
        self.assertEqual(result, {"text": "会议收音", "mode": "2pass-offline",
                                  "is_final": True, "timestamp": None})

    def test_v1_private_logs_never_include_the_candidate_or_raw_provider_error(self):
        module = adapter.load_asr_server()
        module.ASR_RETRY = 0
        phrase = "这是一段仅供门控判断的声音"
        calls = adapter.FakeRequests([adapter.FakeResponse(payload={"text": phrase}),
                                      adapter.FakeResponse(status_code=503, text=phrase),
                                      RuntimeError(phrase)])
        with patch.dict(sys.modules, {"requests": calls}), patch.object(module, "logger") as log:
            audio = module.np.zeros(640, dtype=module.np.float32)
            self.assertEqual(module._run_inference(audio, 16000, True, private=True)[0], phrase)
            for _ in range(2):
                with self.assertRaises(RuntimeError) as e:
                    module._run_inference(audio, 16000, True, private=True)
                self.assertNotIn(phrase, str(e.exception))
            self.assertNotIn(phrase, str(log.mock_calls))

    def test_gate_window_serializes_capped_sentences(self):
        window = PlaybackGate(clock=lambda: self.now, chars_per_second=4.6,
                              tail=.35, echo_ttl=6.0, max_seconds=30.0, similarity=.72)
        window.note_sentence("k", "第一句", seconds=2)      # ends at 1002.35
        window.note_sentence("k", "第二句", seconds=2)      # starts at 1002.35
        self.assertTrue(window.speaking("k"))
        self.now += 4.6
        self.assertTrue(window.speaking("k"))               # 第二句仍在播
        self.now += .5
        self.assertFalse(window.speaking("k"))
        self.assertTrue(window._echo("k", "第一句", 1000 + 2.35 + 6.0 - .01))
        self.assertEqual(window.decide("k", "第一句"), ("self_playback", ""))
        self.assertEqual(window.decide("k", "停"), ("barge_in", "停"))
        self.assertFalse(window.speaking("k"))

    def test_ws_handler_is_async(self):
        self.assertTrue(inspect.iscoroutinefunction(asr_server.asr_websocket_handler))

    async def test_asr_disconnect_resets_playback_state(self):
        await self.turn()
        self.assertTrue(self.gate.speaking(self.key))
        other = await self.client.ws_connect("/api/asr")
        await other.send_json({"is_speaking": True, "wav_name": "home-chat", "mode": "2pass"})
        await other.close()
        for _ in range(50):
            if not self.gate.speaking(self.key):
                break
            await asyncio.sleep(.02)
        self.assertFalse(self.gate.speaking(self.key))
        # Recognition resumes on the still-open conversation socket.
        self.assertEqual((await self.utter("今天股市怎么样"))["text"], "今天股市怎么样")

    async def test_echo_during_playback_is_dropped_and_creates_no_turn(self):
        self.assertEqual([f[0] for f in await self.turn()], ["sentence", "sentence", "done"])
        self.assertTrue(self.gate.speaking(self.key))
        answer = await self.utter("你好呀，很高兴见到你！")
        self.assertEqual(answer["text"], "")
        self.assertEqual(answer["suppressed"], "self_playback")
        self.assertIs(answer["is_final"], True)
        self.assertEqual(answer["mode"], "2pass-offline")
        self.assertEqual(self.gate.stats()["self_playback"], 1)
        # The echoed transcript never reached the conversation endpoint.
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(len(self.calls[0]["messages"]), 2)

    async def test_three_rounds_without_self_interrupt(self):
        records = []
        for index, phrase in enumerate(("你好呀，很高兴见到你。", "我在认真听你说话。", "还有别的问题吗。")):
            self.reply = phrase
            frames = await self.turn(f"第{index}个问题")
            self.assertEqual(frames[-1][0], "done")
            records.append(await self.utter(phrase))
        self.assertEqual([record["suppressed"] for record in records],
                         ["self_playback"] * 3)
        self.assertEqual(self.gate.stats()["self_playback"], 3)
        # One model call per real user turn: no round turned the echo into input.
        self.assertEqual([len(call["messages"]) for call in self.calls], [2, 2, 2])

    async def test_stop_word_still_interrupts(self):
        await self.turn()
        answer = await self.utter("停")
        self.assertEqual(answer["text"], "停")
        self.assertNotIn("suppressed", answer)
        self.assertEqual(self.gate.stats()["barge_in"], 1)
        self.assertFalse(self.gate.speaking(self.key))
        # After the accepted stop the next real sentence is recognized normally.
        answer = await self.utter("帮我讲个笑话")
        self.assertEqual(answer["text"], "帮我讲个笑话")
        self.assertEqual(self.gate.stats()["passed"], 1)

    async def test_after_playback_normal_speech_is_recognized(self):
        await self.turn()
        self.now += self.gate.max_seconds + self.gate.echo_ttl + 1
        self.assertFalse(self.gate.speaking(self.key))
        answer = await self.utter("今天股市怎么样")
        self.assertEqual(answer["text"], "今天股市怎么样")
        self.assertNotIn("suppressed", answer)
        await self.turn("今天股市怎么样")
        self.assertEqual(len(self.calls), 2)

    async def test_asr_failure_keeps_the_original_error_path(self):
        await self.turn()
        answer = await self.utter("随便说点什么", error="ASR inference failed")
        self.assertEqual(answer["text"], "")
        self.assertEqual(answer["error"], "ASR inference failed")
        self.assertNotIn("suppressed", answer)
        self.assertEqual(self.gate.stats()["self_playback"], 0)
        # The socket stays usable, exactly as before this change.
        answer = await self.utter("停")
        self.assertEqual(answer["text"], "停")

    async def test_meeting_asr_untouched_during_playback(self):
        await self.turn()
        self.assertTrue(self.gate.speaking(self.key))
        answer = await self.utter("你好呀，很高兴见到你。", wav_name="live")
        self.assertEqual(answer["text"], "你好呀，很高兴见到你。")
        self.assertNotIn("suppressed", answer)
        self.assertEqual(self.gate.stats()["self_playback"], 0)

    async def test_records_never_carry_a_json_envelope(self):
        self.reply = '{"text":"你好呀"}'
        frames = await self.turn()
        self.assertEqual(frames[0], ("sentence", {"text": "你好呀"}))
        self.reply = "你好呀，很高兴见到你。"
        await self.turn()
        answer = await self.utter('{"text":"停"}')
        self.assertEqual(answer["text"], "停")
        self.assertEqual(self.gate.stats()["barge_in"], 1)
        # The accepted stop ended the previous playback: a new turn re-arms it.
        await self.turn()
        # A truncated envelope (unparsable JSON) loses only its envelope text.
        answer = await self.utter('{"text":"你好呀，很高兴见到你。')
        self.assertEqual(answer["text"], "")
        self.assertEqual(answer["suppressed"], "self_playback")


class RelayPlayback(unittest.IsolatedAsyncioTestCase):
    """Both transports through the real /kunyu relay, synthetic models only."""

    async def asyncSetUp(self):
        def configure(app, *args):
            setup_home_voice_chat(app, *args)
            app.router.add_get("/api/asr", asr_server.asr_websocket_handler)

        with patch.object(relay, "setup_home_voice_chat", configure):
            await relay.VoiceRelay.asyncSetUp(self)
        self.addAsyncCleanup(relay.VoiceRelay.asyncTearDown, self)

    async def test_two_authorized_tabs_one_relay_json_and_stream(self):
        headers = {**relay.H, **relay.CREDS, "Origin": relay.ORIGIN}
        tickets = []
        for accept in ("application/json", "text/event-stream"):
            async with self.session.post(self.base + "/api/home-chat/turn",
                                         headers={**headers, "Accept": accept},
                                         json={**relay.MSG, "playback_gate": "v1"}) as res:
                self.assertEqual(res.status, 200)
                tickets.append(res.headers["X-Kunyu-Playback-Id"])
                self.assertNotIn(tickets[-1].encode(), await res.read())
                self.assertIn("no-store", res.headers["Cache-Control"])
        self.assertNotEqual(*tickets)
        self.assertEqual(len(self.calls), 2)

        async def sample(ws, ticket, phrase):
            with patch.object(asr_server, "_run_inference", return_value=(phrase, 1, .2)):
                await ws.send_json({"is_speaking": True, "wav_name": "home-chat",
                                    "barge_candidate": True, "playback_id": ticket, "candidate_id": 1})
                await ws.send_bytes(bytes(6400))
                await ws.send_json({"is_speaking": False})
                result = await ws.receive_json(timeout=3)
                self.assertEqual(result["playback_id"], ticket)
                return result

        url = self.base + "/api/asr"
        async with self.session.ws_connect(url, headers=headers) as second:
            async with self.session.ws_connect(url, headers=headers) as first:
                self.assertEqual((await sample(first, tickets[0], "停一下"))["action"], "barge_in")
            self.assertEqual((await sample(second, tickets[1], "test reply"))["text"], "")
            self.assertEqual((await sample(second, tickets[1], "请解释第一点"))["text"], "请解释第一点")
