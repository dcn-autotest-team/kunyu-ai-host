"""Loopback /kunyu/ relay and private chat stream; no real models or meeting traffic."""
import asyncio
import json
import os
import unittest
from unittest.mock import patch

from aiohttp.test_utils import TestServer

from aiohttp import web

if __package__:
    from . import test_home_voice_relay as relay
else:  # unittest discover -s tests
    import test_home_voice_relay as relay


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


class StreamTurn(unittest.IsolatedAsyncioTestCase):
    # Reuse the real relay configuration, proof and admission checks.
    async def asyncSetUp(self):
        await relay.VoiceRelay.asyncSetUp(self)
        # TestServer normally cancels handler tasks automatically; web.run_app
        # does not. Exercise the production behavior through the real relay.
        self.server.runner.server.handler_cancellation = False
        self.hold = asyncio.Event()
        self.disconnected = asyncio.Event()
        self.headers = {**relay.H, **relay.CREDS, "Origin": relay.ORIGIN, "Accept": "text/event-stream"}
        self.path = self.base + "/api/home-chat/turn"
        self.chunks = ["<thi", "nk>不该播报。", "</th", "ink>", "你好", "。"]
        self.tail = ["这次", "继续吧！", "再见"]
        self.ending = b"data: [DONE]\n\n"
        self.json_fallback = False

        async def model(req):
            self.calls.append(await req.json())
            if self.json_fallback:
                return web.json_response({"choices": [{"message": {"content": "兼容。"}}]})
            stream = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
            await stream.prepare(req)

            async def send(items):
                for value in items:
                    data = json.dumps({"choices": [{"delta": {"content": value}}]}, ensure_ascii=False)
                    raw = ("data: " + data + "\r\n\r\n").encode()
                    # Deliberately separate network chunks inside an SSE event.
                    await stream.write(raw[:34])
                    await stream.write(raw[34:])

            try:
                await stream.write(b'data: {"choices":[{"delta":{"reasoning_content":"private"}}]}\n\n')
                await send(self.chunks)
                while not self.hold.is_set():
                    if not req.transport or req.transport.is_closing():
                        self.disconnected.set()
                        return stream
                    await asyncio.sleep(.01)
                await send(self.tail)
                await stream.write(self.ending)
            except asyncio.CancelledError:
                self.disconnected.set()
                raise
            except ConnectionError:
                self.disconnected.set()
            return stream

        provider = web.Application()
        provider.router.add_post("/v1/chat/completions", model)
        self.stream_model = TestServer(provider)
        await self.stream_model.start_server()
        self.model_env = patch.dict(os.environ, {
            "MAGPIE_BASE_URL": str(self.stream_model.make_url("/v1"))})
        self.model_env.start()

    async def asyncTearDown(self):
        self.hold.set()
        self.model_env.stop()
        await self.stream_model.close()
        await relay.VoiceRelay.asyncTearDown(self)

    async def turn(self):
        return await self.session.post(self.path, headers=self.headers, json=relay.MSG)

    async def test_before_eof_private_relay_and_clean_thinking(self):
        async with await self.turn() as response:
            self.assertEqual(response.status, 200)
            self.assertEqual(response.content_type, "text/event-stream")
            self.assertEqual(response.headers["X-Accel-Buffering"], "no")
            self.assertIn("no-store", response.headers["Cache-Control"])
            self.assertNotIn("X-Kunyu-Voice-Proof", response.headers)
            self.assertEqual(await asyncio.wait_for(event(response), 1),
                             ("sentence", {"text": "你好。"}))
            self.assertFalse(self.hold.is_set())
            self.assertTrue(self.grants[-1])
            self.assertTrue(self.calls[0]["stream"])
            self.assertNotIn("tools", self.calls[0])
            self.hold.set()
            self.assertEqual(await event(response), ("sentence", {"text": "这次继续吧！"}))
            self.assertEqual(await event(response), ("sentence", {"text": "再见"}))
            self.assertEqual(await event(response), ("done", {}))
            self.assertEqual(await response.read(), b"")

    async def test_abort_during_silence_frees_upstream_and_slot(self):
        first, second = await self.turn(), await self.turn()
        try:
            await asyncio.wait_for(event(first), 1)
            await asyncio.wait_for(event(second), 1)
            async with await self.turn() as busy:
                self.assertEqual(busy.status, 429)
                await busy.read()
            first.close()
            await asyncio.wait_for(self.disconnected.wait(), 2)
            async with await self.turn() as after:
                self.assertEqual(after.status, 200)
                self.assertEqual(await asyncio.wait_for(event(after), 1),
                                 ("sentence", {"text": "你好。"}))
        finally:
            first.close()
            second.close()

    async def test_cancel_before_first_event_stops_waiting_model(self):
        self.chunks = []
        response = await self.turn()
        self.assertEqual(await asyncio.wait_for(response.content.readline(), 1), b": keepalive\n")
        response.close()
        await asyncio.wait_for(self.disconnected.wait(), 2)

    async def test_no_admission_shortcut(self):
        for settings, status in (({"Origin": "https://other.invalid"}, 401),
                                 ({"Sec-Fetch-Site": "cross-site"}, 403)):
            async with self.session.post(self.path, headers={**self.headers, **settings}, json=relay.MSG) as res:
                self.assertEqual(res.status, status)
                await res.read()
        self.assertFalse(self.calls)

    async def test_short_stream_does_not_claim_done_or_leak_errors(self):
        self.hold.set()
        self.chunks = ["<think>private content"]
        async with await self.turn() as response:
            name, info = await event(response)
            self.assertEqual(name, "error")
            self.assertNotIn("private", str(info))
            self.assertEqual(await response.read(), b"")
        self.chunks = ["startnow"]
        self.tail = []
        self.ending = b""
        async with await self.turn() as response:
            name, _ = await event(response)
            self.assertEqual(name, "error")
            self.assertEqual(await response.read(), b"")

    async def question(self, text="会议几点开始？"):
        return await self.session.post(self.path, headers=self.headers, json={
            "messages": [{"role": "user", "content": text}]})

    async def test_unfinished_query_keeps_existing_sentence_boundary(self):
        self.chunks = ["会议三点开始，"]
        self.tail = ["请提前十分钟到场。"]
        self.hold.set()
        for fragment in ("请问今天的会议。", "请问今天的会议？", "请问今天的会议?", "明天下午？"):
            async with await self.question(fragment) as response:
                self.assertEqual(await event(response), ("sentence", {"text": "会议三点开始，请提前十分钟到场。"}))
                self.assertEqual(await event(response), ("done", {}))

    async def test_short_chinese_opening_is_spoken_before_the_rest(self):
        self.chunks = ["会议三", "点开始", "，"]
        self.tail = ["请提前十", "分钟到场。"]
        async with await self.question() as response:
            first = await asyncio.wait_for(event(response), 1)
            self.assertEqual(first, ("sentence", {"text": "会议三点开始，"}))
            self.assertFalse(self.hold.is_set())
            self.hold.set()
            second = await event(response)
            self.assertEqual(first[1]["text"] + second[1]["text"], "".join(self.chunks + self.tail))
            self.assertEqual(await event(response), ("done", {}))

    async def test_opening_preserves_names_numbers_markup_and_short_answers(self):
        self.hold.set()
        self.tail = []
        for chunks in [
            ["神州", "鲲泰", "欢迎您，", "请进场。"],
            ["下午的会议改到14:", "30开始。"],
            ["今天到会人数共计1,", "500名。"],
            ["下午的会议改到１４：", "３０开始。"],
            ["会议为下午三点", "三十分。"],
            ["请看 `ID", ",value` 格式。"],
            ["**会议三点开始", "，请留意**。"],
            ["Hello, ", "world!"],
            ["好", "。"],
        ]:
            with self.subTest(chunks=chunks):
                self.chunks = chunks
                async with await self.question() as response:
                    parts = []
                    while True:
                        name, value = await event(response)
                        if name == "done":
                            break
                        self.assertEqual(name, "sentence")
                        parts.append(value["text"])
                    self.assertEqual("".join(parts), "".join(chunks))
                    expected = ["神州鲲泰欢迎您，", "请进场。"] if chunks[0] == "神州" else ["".join(chunks)]
                    self.assertEqual(parts, expected)

    async def test_first_clause_is_independent_of_provider_delta_boundaries(self):
        self.hold.set()
        self.tail = []
        opening, tail = "会议三点开始，", "请提前十分钟到场。"
        total = opening + tail
        for chunks in ([total], list(total), [opening, tail], [opening[:-1], "，", tail]):
            with self.subTest(chunks=chunks):
                self.chunks = chunks
                async with await self.question() as response:
                    self.assertEqual(await event(response), ("sentence", {"text": opening}))
                    self.assertEqual(await event(response), ("sentence", {"text": tail}))
                    self.assertEqual(await event(response), ("done", {}))

    async def test_follow_up_after_barge_in_preserves_normal_pacing(self):
        self.chunks = ["会议三点开始，"]
        self.tail = ["请提前十分钟到场。"]
        self.hold.set()
        history = [{"role": "user", "content": "请问今天的会议？"},
                   {"role": "assistant", "content": "（已打断）"},
                   {"role": "user", "content": "下午几点开始？"}]
        async with self.session.post(self.path, headers=self.headers, json={"messages": history}) as response:
            self.assertEqual(await event(response), ("sentence", {"text": "会议三点开始，请提前十分钟到场。"}))
            self.assertEqual(await event(response), ("done", {}))

    async def test_closed_markers_do_not_delay_a_followup(self):
        history = [{"role": "user", "content": "继续。"},
                   {"role": "assistant", "content": "好的。"},
                   {"role": "user", "content": "还有呢？"}]
        for opening in ("A **summary** is ready,", "请查看**会议议程**，",
                        "Please read `kunyu`,", "查询会议 [时间](agenda)，"):
            with self.subTest(opening=opening):
                self.hold.clear()
                self.chunks = [opening]
                self.tail = ["请继续。"]
                async with self.session.post(self.path, headers=self.headers, json={"messages": history}) as res:
                    early = await asyncio.wait_for(event(res), 1)
                    self.assertEqual(early, ("sentence", {"text": opening}))
                    self.hold.set()
                    self.assertEqual(await event(res), ("sentence", {"text": "请继续。"}))
                    self.assertEqual(await event(res), ("done", {}))

    async def test_long_answer_starts_without_final_punctuation(self):
        self.chunks = ["这是一段没有任何标点的中文长答复" * 3]
        self.tail = []
        async with await self.turn() as response:
            _, item = await asyncio.wait_for(event(response), 1)
            self.assertTrue(0 < len(item["text"]) <= 40)
            self.hold.set()
            _, rest = await event(response)
            self.assertEqual(item["text"] + rest["text"], self.chunks[0])
            self.assertEqual(await event(response), ("done", {}))

    async def test_old_provider_fallback(self):
        self.json_fallback = True
        async with await self.turn() as response:
            self.assertEqual(await event(response), ("sentence", {"text": "兼容。"}))
            self.assertEqual(await event(response), ("done", {}))

    async def test_bounded_fan_out_and_history(self):
        self.hold.set()
        self.chunks = ["测试。"] * 20 + ["填" * 1000]
        self.tail = []
        async with await self.turn() as response:
            pieces = []
            while True:
                name, value = await event(response)
                if name == "done":
                    break
                self.assertEqual(name, "sentence")
                pieces.append(value["text"])
            self.assertLessEqual(len(pieces), 12)
            self.assertEqual("".join(pieces), "".join(self.chunks)[:1000])
