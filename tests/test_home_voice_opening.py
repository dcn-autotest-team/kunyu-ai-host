"""Real loopback /kunyu relay, no microphones, paid models or live broadcast."""
import asyncio
import base64
import io
import os
import struct
import unittest
import wave
from contextlib import AsyncExitStack
from importlib.util import find_spec
from types import SimpleNamespace
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import TestServer

if __package__:
    from . import test_home_voice_stream as stream
else:
    import test_home_voice_stream as stream

relay = stream.relay


def wav(rate=24000, channels=1):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as f:
        f.setparams((channels, 2, rate, 0, "NONE", "not compressed"))
        f.writeframes(struct.pack("<h", 16384) * channels * rate)
    return buf.getvalue()


@unittest.skipIf(find_spec("av") is None, "full deployment requires PyAV")
class Opening(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.source, self.status, self.requests = wav(), 200, []
        self.pause, self.dropped = asyncio.Event(), asyncio.Event()
        self.pause.set()

        async def tts(req):
            self.requests.append((dict(req.headers), await req.json()))
            if self.status != 200:
                return web.Response(status=self.status, text="must not speak private error")
            response = web.StreamResponse(headers={"Content-Type": "audio/wav"})
            await response.prepare(req)
            try:
                # Split the header and a sample across writes.
                for part in (self.source[:5], self.source[5:125], self.source[125:20000]):
                    await response.write(part)
                while not self.pause.is_set():
                    if not req.transport or req.transport.is_closing():
                        self.dropped.set()
                        return response
                    await asyncio.sleep(.01)
                await response.write(self.source[20000:])
            except (ConnectionError, asyncio.CancelledError):
                self.dropped.set()
            return response

        app = web.Application()
        app.router.add_post("/v1/audio/speech", tts)
        # Python 3.10 has no TestCase.enterContext. Unwind the nested environment
        # patches before StreamTurn restores its own model and relay settings.
        stack = AsyncExitStack()
        self.addAsyncCleanup(stack.aclose)
        self.tts = await stack.enter_async_context(TestServer(app))
        self.opt = SimpleNamespace(tts="omnitts", TTS_SERVER=str(self.tts.make_url("/")),
                                   REF_FILE="zh_meet_m01")
        original = relay.setup_home_voice_chat

        def configure(target, *args):
            target["opt"] = self.opt
            original(target, *args)

        with patch.object(relay, "setup_home_voice_chat", configure):
            await stream.StreamTurn.asyncSetUp(self)
        stack.push_async_callback(stream.StreamTurn.asyncTearDown, self)
        self.hold.set()
        self.tail = ["第二句。"]
        stack.enter_context(patch.dict(os.environ, KUNYU_HOME_CHAT_STREAM_AUDIO="1",
                                      MAGPIE_API_KEY="model-only-secret"))
        self.saved = stack.enter_context(patch("server.programme_state.load", return_value={}))
        stack.callback(self.pause.set)

    async def turn(self, **opts):
        return await self.session.post(self.path, headers=self.headers, json={
            **relay.MSG, "opening_audio": "wav-v1", "voice": "not-from-browser", **opts})

    async def collect(self):
        result = []
        async with await self.turn() as response:
            while not result or result[-1][0] not in {"done", "error"}:
                result.append(await asyncio.wait_for(stream.event(response), 2))
        return result

    async def test_first_audio_before_tts_eof_one_voice_no_prompt_or_auth_leak(self):
        self.pause.clear()
        self.tail = []
        self.saved.return_value = {"voice": "zh_meet_f01"}
        async with await self.turn() as response:
            self.assertEqual(response.status, 200)
            self.assertEqual(await stream.event(response), ("synthesizing", {}))
            self.assertEqual(await stream.event(response),
                             ("opening", {"text": "你好。", "channels": 1, "seconds": 1}))
            kind, body = await asyncio.wait_for(stream.event(response), 2)
            self.assertEqual(kind, "audio")
            self.assertEqual(len(base64.b64decode(body["samples"], validate=True)), 4800)
            self.assertEqual(body["pace"], 0)  # Initial packets alone are not sustained production.
            self.assertFalse(self.pause.is_set())
            self.pause.set()
            while (frame := await stream.event(response))[0] == "audio":
                pass
            self.assertEqual(frame, ("audio-end", {}))
            self.assertEqual(await stream.event(response), ("done", {}))
        self.assertEqual(len(self.requests), 1)
        headers, payload = self.requests[0]
        self.assertFalse({"Authorization", "Cookie", "X-Kunyu-Voice-Proof"} & set(headers))
        self.assertEqual(payload, {"input": "你好。", "voice": "zh_meet_f01", "stream": True,
                                   "stream_format": "audio", "response_format": "wav"})
        self.assertNotIn("opening_audio", self.calls[0])

    async def test_only_two_short_clauses_use_inline_audio(self):
        self.tail += ["第三句。"]
        result = await self.collect()
        self.assertEqual([(n, y.get("text")) for n, y in result if n not in ("audio", "synthesizing")],
                         [("opening", "你好。"), ("audio-end", None), ("opening", "第二句。"),
                          ("audio-end", None), ("sentence", "第三句。"), ("done", None)])
        self.assertEqual([p["input"] for _, p in self.requests], ["你好。", "第二句。"])

    async def test_second_synth_starts_before_first_eof_but_never_interleaves(self):
        self.pause.clear()
        async with await self.turn(reply_mode="continuous") as response:
            events = []
            for _ in range(3):
                events.append((await asyncio.wait_for(stream.event(response), 2))[0])
            self.assertEqual(events, ["synthesizing", "opening", "audio"])
            for _ in range(100):
                if len(self.requests) == 2:
                    break
                await asyncio.sleep(.01)
            self.assertEqual([p["input"] for _, p in self.requests], ["你好。", "第二句。"])
            self.pause.set()
            while events[-1] not in ("done", "error"):
                events.append((await asyncio.wait_for(stream.event(response), 2))[0])
            self.assertEqual([e for e in events if e != "audio"], [
                "synthesizing", "opening", "audio-end", "synthesizing", "opening", "audio-end", "done"])

    async def test_long_second_sentence_uses_one_inline_clause_then_full_preview(self):
        pause = "再核对每个会场的音频和网络，"
        rest = "确保所有设备已连接并且可以播放" * 4 + "。"
        self.tail = [pause, rest]
        result = await self.collect()
        self.assertEqual([p["input"] for _, p in self.requests], ["你好。", pause])
        self.assertEqual([k for k, _ in result].count("audio-end"), 2)
        self.assertEqual("".join(d["text"] for k, d in result if k == "sentence"), rest)
        self.assertEqual(result[-1], ("done", {}))

    async def test_continuous_resampling_drops_padding_not_samples(self):
        self.tail = []
        for rate, channels in ((16000, 1), (24000, 1), (48000, 2)):
            self.source = src = wav(rate, channels)
            self.source = src[:4] + b"\xff"*4 + src[8:40] + b"\xff"*4 + src[44:]
            events = await self.collect()
            self.assertEqual(events[1][1]["channels"], channels)
            self.assertEqual(events[1][1]["seconds"], 0)
            self.assertEqual(events[-1][0], "done")
            data = b"".join(base64.b64decode(x["samples"], validate=True)
                            for kind, x in events if kind == "audio")
            self.assertEqual(len(data), channels * 32000)
            self.assertTrue(all(abs(x - 16384) < 4 for (x,) in struct.iter_unpack("<h", data)))

    async def test_aborting_stalled_stream_releases_model_and_tts(self):
        self.hold.clear()
        self.pause.clear()
        response = await self.turn()
        for name in ("synthesizing", "opening", "audio"):
            self.assertEqual((await stream.event(response))[0], name)
        response.close()
        await asyncio.wait_for(self.dropped.wait(), 2)
        await asyncio.wait_for(self.disconnected.wait(), 2)

    async def test_no_stream_when_disabled_legacy_or_untrusted(self):
        for settings, status in (({"Origin": "https://other.invalid"}, 401),
                                 ({"Sec-Fetch-Site": "cross-site"}, 403)):
            async with self.session.post(self.path, headers={**self.headers, **settings},
                                         json={**relay.MSG, "opening_audio": "wav-v1"}) as response:
                self.assertEqual(response.status, status)
        self.assertFalse(self.calls)
        for engine, flag, version in (("other", "1", "wav-v1"), ("omnitts", "0", "wav-v1"),
                                      ("omnitts", "1", "unknown")):
            self.opt.tts = engine
            with patch.dict(os.environ, {"KUNYU_HOME_CHAT_STREAM_AUDIO": flag}):
                async with await self.turn(opening_audio=version) as response:
                    self.assertEqual(await stream.event(response), ("sentence", {"text": "你好。"}))
                    await response.read()
        self.assertFalse(self.requests)

    async def test_bad_voice_never_sent_and_unsupported_stream_falls_back_once(self):
        self.saved.return_value = {"voice": "vivian"}
        self.assertEqual([n for n, _ in await self.collect()], ["error"])
        self.assertFalse(self.requests)
        self.saved.return_value = {}
        self.status = 422
        self.assertEqual([n for n, _ in await self.collect()], ["synthesizing", "sentence", "sentence", "done"])
        self.assertEqual(len(self.requests), 1)
        self.status = 500
        self.assertEqual([n for n, _ in await self.collect()], ["synthesizing", "error"])

    async def test_partial_wav_never_replays_or_claims_done(self):
        for body in (wav()[:-10], wav()[:-1], wav()[:40] + struct.pack("<I", 2**24) + wav()[44:]):
            self.source = body
            names = [n for n, _ in await self.collect()]
            self.assertEqual(names[-1], "error")
            self.assertNotIn("sentence", names)
            self.assertNotIn("audio-end", names)
