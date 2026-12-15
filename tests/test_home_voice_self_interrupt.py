"""#395: playback-time ASR must not become a user turn. Real routes, fake engines.

The conversation endpoint, the /api/asr WebSocket and the playback gate all run
as production objects. Only the LLM upstream and ASR inference are replaced, so
the gate is exercised through the same frames the browser and 150 exchange.
"""
import asyncio
import inspect
import json
import os
import unittest
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from server import asr_server
from server.home_voice_chat import BARGE_IN_WORDS, PlaybackGate, setup_home_voice_chat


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

        def infer(audio, rate, itn):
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

    async def turn(self, text="你好"):
        """Run one real streaming turn; return the sentence/done frames."""
        response = await self.client.post("/api/home-chat/turn", headers=self.headers,
                                          json={"messages": [{"role": "user", "content": text}]})
        self.assertEqual(response.status, 200)
        frames = []
        while True:
            name, data = await asyncio.wait_for(event(response), 5)
            frames.append((name, data))
            if name in ("done", "error"):
                return frames

    async def utter(self, spoken, wav_name="home-chat", error=None):
        """One browser-shaped utterance: config, PCM and is_speaking=false."""
        self.spoken, self.asr_error = spoken, error
        await self.ws.send_json({"is_speaking": True, "wav_name": wav_name,
                                 "mode": "2pass", "itn": True})
        await self.ws.send_bytes(b"\x01\x00" * 1600)  # 3200 bytes, 4x the 20 ms floor
        await self.ws.send_json({"is_speaking": False})
        message = await asyncio.wait_for(self.ws.receive(), 5)
        self.assertEqual(message.type.name, "TEXT")
        return json.loads(message.data)

    def test_helpers(self):
        # The real interrupt vocabulary stays short and explicit.
        self.assertIn("停", BARGE_IN_WORDS)
        self.assertIn("打断", BARGE_IN_WORDS)
        self.assertEqual(set(self.gate.stats()), {"self_playback", "barge_in", "passed"})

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
