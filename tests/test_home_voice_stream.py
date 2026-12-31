"""Loopback /kunyu/ relay and private chat stream; no real models or meeting traffic."""
import asyncio
import json
import os
import time
import unittest
from unittest.mock import patch

from aiohttp.test_utils import TestServer

from aiohttp import web

import server.home_voice_chat as home_chat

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
        self.json_choice = {"message": {"content": "兼容。"}}
        self.chunk_interval = 0.0
        self.initial_hold = False

        async def model(req):
            self.calls.append(await req.json())
            if self.json_fallback:
                return web.json_response({"choices": [self.json_choice]})
            stream = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
            await stream.prepare(req)

            async def hold_until_released():
                while not self.hold.is_set():
                    if not req.transport or req.transport.is_closing():
                        self.disconnected.set()
                        return False
                    await asyncio.sleep(.01)
                return True

            async def send(items):
                for value in items:
                    if self.chunk_interval:
                        await asyncio.sleep(self.chunk_interval)
                    data = json.dumps({"choices": [{"delta": {"content": value}}]}, ensure_ascii=False)
                    raw = ("data: " + data + "\r\n\r\n").encode()
                    # Deliberately separate network chunks inside an SSE event.
                    await stream.write(raw[:34])
                    await stream.write(raw[34:])

            try:
                if self.initial_hold and not await hold_until_released():
                    return stream
                await stream.write(b'data: {"choices":[{"delta":{"reasoning_content":"private"}}]}\n\n')
                await send(self.chunks)
                if not await hold_until_released():
                    return stream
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

    async def test_explicit_long_story_survives_stream_and_followup(self):
        self.hold.set()
        story = "苏轼在黄州留下了许多动人的故事。" * 80
        self.chunks, self.tail = [story], []
        messages = [{"role": "user", "content": "请讲一个不少于一千字的苏轼故事。"}]
        async with self.session.post(self.path, headers=self.headers, json={
                "messages": messages, "reply_mode": "continuous"}) as response:
            pieces = []
            while True:
                name, item = await event(response)
                if name == "done":
                    break
                self.assertEqual(name, "sentence")
                pieces.append(item["text"])
        self.assertEqual("".join(pieces), story)
        self.assertLessEqual(len(pieces), 48)
        self.assertGreaterEqual(self.calls[0]["max_tokens"], 2000)
        messages.extend([{"role": "assistant", "content": story},
                         {"role": "user", "content": "他后来去了哪里？"}])
        self.chunks = ["杭州。"]
        async with self.session.post(self.path, headers=self.headers, json={
                "messages": messages, "reply_mode": "continuous"}) as response:
            self.assertEqual(await event(response), ("sentence", {"text": "杭州。"}))
            self.assertEqual(await event(response), ("done", {}))
        self.assertEqual(self.calls[-1]["messages"][1:], messages)

    async def test_continuous_followup_uses_natural_pause_before_model_finishes(self):
        first = ["好的。", "分三步。", "先把下午14:30要用的材料准备好，"]
        self.chunks = list("".join(first))
        self.tail = ["再核对1,500份记录，确保没有漏项。"]
        body = {**relay.MSG, "reply_mode": "continuous"}
        async with self.session.post(self.path, headers=self.headers, json=body) as response:
            for part in first:
                self.assertEqual(await asyncio.wait_for(event(response), 2), ("sentence", {"text": part}))
            self.assertFalse(self.hold.is_set())
            self.hold.set()
            self.assertEqual(await event(response), ("sentence", {"text": self.tail[0]}))
            self.assertEqual(await event(response), ("done", {}))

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

    async def test_math_less_than_does_not_block_streaming_sentences(self):
        self.chunks = ["2 ", "<", " 3。"]
        self.tail = ["下一句。"]
        async with await self.turn() as response:
            self.assertEqual(await asyncio.wait_for(event(response), 1),
                             ("sentence", {"text": "2 < 3。"}))
            self.assertFalse(self.hold.is_set())
            self.hold.set()
            self.assertEqual(await event(response), ("sentence", {"text": "下一句。"}))
            self.assertEqual(await event(response), ("done", {}))

    async def test_plain_less_than_at_end_is_spoken(self):
        self.hold.set()
        self.chunks = ["甲 < 乙"]
        self.tail = []
        async with await self.turn() as response:
            self.assertEqual(await event(response), ("sentence", {"text": "甲 < 乙"}))
            self.assertEqual(await event(response), ("done", {}))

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
        self.chunks = ["测试。"] * 20 + ["填" * 940]  # exactly the safe history budget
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
            self.assertLessEqual(max(map(len, pieces)), 140)
            self.assertEqual("".join(pieces), "".join(self.chunks))

    async def collect_turn(self):
        pieces = []
        async with await self.turn() as response:
            while True:
                name, item = await asyncio.wait_for(event(response), 2)
                if name != "sentence":
                    self.assertEqual(await response.read(), b"")
                    return pieces, name, item
                pieces.append(item["text"])
                self.assertLessEqual(len(pieces), 12)

    async def test_followup_audio_can_start_before_model_finishes_long_sentence(self):
        opening = "先看预算。"
        pause = "再核对每个会场的音频和网络，"
        rest = "确保所有设备已连接并且可以播放" * 9 + "。"
        self.chunks = [opening, pause, rest[:35]]
        self.tail = [rest[35:]]
        async with await self.turn() as response:
            for text in (opening, pause):
                self.assertEqual(await asyncio.wait_for(event(response), 1),
                                 ("sentence", {"text": text}))
            self.assertFalse(self.hold.is_set())
            self.hold.set()
            pieces = []
            while True:
                name, item = await event(response)
                if name == "done":
                    break
                self.assertEqual(name, "sentence")
                pieces.append(item["text"])
            self.assertEqual("".join(pieces), rest)
            self.assertLessEqual(max(map(len, pieces)), 140)
        # The same input, different model chunking: no mid-number cuts,
        # duplicate text, lost syllables or fallback to a paragraph-sized WAV.
        full = opening + pause + "会议从14:30开始，预计1,500人参加。" + rest
        self.tail = []
        results = []
        for chunks in ([full], list(full), [full[:41], full[41:]]):
            self.chunks = chunks
            pieces, outcome, _ = await self.collect_turn()
            self.assertEqual(outcome, "done")
            self.assertEqual("".join(pieces), full)
            self.assertTrue(any("14:30" in part for part in pieces))
            self.assertTrue(any("1,500" in part for part in pieces))
            results.append(pieces)
        self.assertEqual(results[0], results[1])
        self.assertEqual(results[0], results[2])

    async def test_length_and_dropped_stream_do_not_speak_residual_or_claim_done(self):
        self.hold.set()
        self.chunks, self.tail = ["先看预算。"], ["再看供应商是否"]
        for ending in (b'data: {"choices":[{"delta":{},"finish_reason":"length"}]}\n\ndata: [DONE]\n\n',
                       b'data: {"choices":[{"finish_reason":"length"}]}\n\ndata: [DONE]\n\n',
                       b''):
            self.ending = ending
            pieces, outcome, item = await self.collect_turn()
            self.assertEqual(pieces, ["先看预算。"])
            self.assertEqual(outcome, "error")
            self.assertEqual(item["stage"], "incomplete")

    async def test_torn_sse_line_including_half_a_character_is_resumable(self):
        self.hold.set()
        self.chunks, self.tail = ["先看预算。"], ["再看供应商是否"]
        for line in (b'data: {"choices":[{"delta":{"content":"next',
                     b'data: {"choices":[{"delta":{"content":"\xe6\x95'):
            self.ending = line
            pieces, outcome, item = await self.collect_turn()
            self.assertEqual(pieces, ["先看预算。"])
            self.assertEqual((outcome, item.get("stage")), ("error", "incomplete"))

    async def test_incomplete_batch_keeps_complete_sentences_only(self):
        self.hold.set()
        finished = "第一步。第二步。第三步。第四步。第五步。第六步。"
        self.tail = ["还有一项还没讲"]
        for chunks in ([finished], list(finished)):
            for end in (b'', b'data: {"choices":[{"finish_reason":"length"}]}\n\ndata: [DONE]\n\n'):
                self.chunks, self.ending = chunks, end
                pieces, outcome, item = await self.collect_turn()
                self.assertEqual("".join(pieces), finished)
                self.assertEqual((outcome, item.get("stage")), ("error", "incomplete"))

    async def test_complete_invalid_or_filtered_frames_are_not_resumable(self):
        self.hold.set()
        self.chunks, self.tail = ["预算已确认。"], []
        for line in (b'data: {bad json}\n\n',
                     b'data: {"choices":[{"finish_reason":"content_filter"}]}\n\n',
                     b'data: {"choices":[{"finish_reason":"tool_calls"}]}\n\n'):
            self.ending = line
            pieces, outcome, item = await self.collect_turn()
            self.assertEqual(pieces, ["预算已确认。"])
            self.assertEqual(outcome, "error")
            self.assertNotIn("stage", item)

    async def test_overflow_and_eof_at_exact_cap_are_never_success(self):
        self.hold.set()
        self.tail = []
        for chunks, end in ((["语" * 1000], b""),
                            (["语" * 1001], b"data: [DONE]\n\n"),
                            (["语" * 1000, "续"], b"data: [DONE]\n\n")):
            self.chunks, self.ending = chunks, end
            pieces, outcome, item = await self.collect_turn()
            self.assertEqual(outcome, "error")
            self.assertEqual(item["stage"], "incomplete")
            self.assertLessEqual(len("".join(pieces)), 1000)
            self.assertNotIn("续", "".join(pieces))

    async def test_finish_only_event_and_usage_do_not_abort_complete_sentence(self):
        self.hold.set()
        self.chunks, self.tail = ["已说完。"], []
        self.ending = (b'data: {"choices":[{"finish_reason":"stop"}]}\n\n'
                       b'data: {"choices":[],"usage":{}}\n\ndata: [DONE]\n\n')
        self.assertEqual(await self.collect_turn(), (["已说完。"], "done", {}))
        self.assertEqual(self.calls[0]["max_tokens"], 450)
        instruction = self.calls[0]["messages"][0]["content"]
        self.assertIn("你不能控制会议", instruction)
        self.assertNotIn("自然简短地回答", instruction)

    async def test_incomplete_json_fallback_and_direct_turn(self):
        self.json_fallback = True
        self.json_choice = {"message": {"content": "先看预算。再看供应商是否"}, "finish_reason": "length"}
        pieces, outcome, item = await self.collect_turn()
        self.assertEqual(pieces, ["先看预算。"])
        self.assertEqual(outcome, "error")
        self.assertEqual(item["stage"], "incomplete")
        for choice in (self.json_choice, {"message": {"content": "语" * 1001}, "finish_reason": "stop"}):
            self.json_choice = choice
            async with self.session.post(self.path, headers={**self.headers, "Accept": "application/json"},
                                         json=relay.MSG) as response:
                self.assertEqual(response.status, 503)
                body = await response.json()
                self.assertEqual(body["reason"], "incomplete")
                self.assertNotIn("text", body)

    async def test_slow_continuous_stream_past_30s_completes_incrementally(self):
        segments = [f"第{i:02d}段内容。" for i in range(1, 35)]
        self.hold.set()
        self.chunks, self.tail = segments, []
        self.chunk_interval = 1.0
        body = {**relay.MSG, "reply_mode": "continuous"}
        started = time.monotonic()
        first_at = None
        pieces = []
        async with self.session.post(self.path, headers=self.headers, json=body) as response:
            while True:
                name, item = await asyncio.wait_for(event(response), 40)
                if name == "done":
                    self.assertEqual(item, {})
                    break
                self.assertEqual(name, "sentence")
                if first_at is None:
                    first_at = time.monotonic() - started
                pieces.append(item["text"])
        elapsed = time.monotonic() - started
        self.assertGreater(elapsed, 30)
        self.assertLess(first_at, 5)
        self.assertEqual("".join(pieces), "".join(segments))
        self.assertGreater(len(pieces), 1)

    async def test_true_stall_after_delivery_is_incomplete_within_idle_timeout(self):
        self.chunks, self.tail = ["先看预算。"], []
        started = time.monotonic()
        with patch.multiple(home_chat, _MODEL_FIRST_PACKET_TIMEOUT=5.0,
                            _MODEL_READ_IDLE_TIMEOUT=0.3, _MODEL_STREAM_TOTAL_TIMEOUT=10.0):
            pieces, outcome, item = await self.collect_turn()
        self.assertEqual(pieces, ["先看预算。"])
        self.assertEqual(outcome, "error")
        self.assertEqual(item["stage"], "incomplete")
        self.assertLess(time.monotonic() - started, 2.0)
        await asyncio.wait_for(self.disconnected.wait(), 2)

    async def test_stall_before_first_packet_times_out_and_releases_slot(self):
        self.initial_hold = True
        self.chunks, self.tail = ["迟到。"], []
        started = time.monotonic()
        with patch.multiple(home_chat, _MODEL_FIRST_PACKET_TIMEOUT=0.3,
                            _MODEL_READ_IDLE_TIMEOUT=5.0, _MODEL_STREAM_TOTAL_TIMEOUT=10.0):
            async with await self.turn() as response:
                name, item = await asyncio.wait_for(event(response), 2)
                self.assertEqual(name, "error")
                self.assertNotIn("stage", item)
                self.assertEqual(await response.read(), b"")
        self.assertLess(time.monotonic() - started, 2.0)
        await asyncio.wait_for(self.disconnected.wait(), 2)
        self.initial_hold = False
        self.hold.set()
        self.chunks = ["好了。"]
        self.assertEqual(await self.collect_turn(), (["好了。"], "done", {}))

    async def test_total_stream_budget_bounds_an_active_stream(self):
        self.hold.set()
        self.chunks, self.tail = [f"第{i:02d}段内容。" for i in range(1, 21)], []
        self.chunk_interval = 0.1
        started = time.monotonic()
        with patch.multiple(home_chat, _MODEL_FIRST_PACKET_TIMEOUT=5.0,
                            _MODEL_READ_IDLE_TIMEOUT=5.0, _MODEL_STREAM_TOTAL_TIMEOUT=1.0):
            pieces, outcome, item = await self.collect_turn()
        elapsed = time.monotonic() - started
        self.assertEqual(outcome, "error")
        self.assertEqual(item["stage"], "incomplete")
        self.assertLess(elapsed, 3.0)
        self.assertTrue(pieces)
        self.assertLess(len("".join(pieces)), len("".join(self.chunks)))
        await asyncio.wait_for(self.disconnected.wait(), 2)

    async def test_cancel_mid_stream_releases_upstream_and_slot(self):
        self.hold.set()
        self.chunks, self.tail = ["先看预算。"] + [f"第{i:02d}段。" for i in range(2, 20)], []
        self.chunk_interval = 0.1
        response = await self.turn()
        self.assertEqual(await asyncio.wait_for(event(response), 2), ("sentence", {"text": "先看预算。"}))
        response.close()
        await asyncio.wait_for(self.disconnected.wait(), 2)
        self.chunk_interval = 0
        self.chunks, self.tail = ["继续。"], []
        self.assertEqual(await self.collect_turn(), (["继续。"], "done", {}))
