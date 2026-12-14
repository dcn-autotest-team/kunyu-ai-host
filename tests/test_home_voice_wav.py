"""Inline opening audio must not synthesize a valid WAV twice."""
import base64
import os
import struct
import unittest
from importlib.util import find_spec
from types import SimpleNamespace
from unittest.mock import patch

from aiohttp import ClientSession, web
from aiohttp.test_utils import TestServer

from server.home_voice_chat import _opening_audio


def chunk(kind, data):
    return struct.pack("<4sI", kind, len(data)) + data + b"\0" * (len(data) % 2)


FMT = chunk(b"fmt ", struct.pack("<HHIIHH", 1, 1, 16000, 32000, 2, 16))
JUNK = chunk(b"JUNK", b"abc")
INFO = chunk(b"LIST", b"INFO" + chunk(b"ISFT", b"contains data marker\0"))
PCM = struct.pack("<hh", -5000, 9000) * 4000


def riff(parts):
    return b"RIFF" + struct.pack("<I", len(parts) + 4) + b"WAVE" + parts


@unittest.skipIf(find_spec("av") is None, "full deployment requires PyAV")
class OpeningWav(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.calls = []

        async def speech(req):
            self.calls.append(await req.json())
            return web.Response(body=self.source, content_type="audio/wav")

        app = web.Application()
        app.router.add_post("/v1/audio/speech", speech)
        self.server = TestServer(app)
        await self.server.start_server()
        self.addAsyncCleanup(self.server.close)
        self.opt = SimpleNamespace(tts="omnitts", TTS_SERVER=str(self.server.make_url("/")),
                                   REF_FILE="zh_meet_m01")

    async def play(self, source):
        self.source, self.events = source, []

        async def send(kind, **data):
            self.events.append((kind, data))

        request = SimpleNamespace(app={"opt": self.opt})
        with patch.dict(os.environ, {"KUNYU_HOME_CHAT_STREAM_AUDIO": "1"}), \
                patch("server.programme_state.load", return_value={}):
            async with ClientSession() as client:
                return await _opening_audio(request, client, "会议三点开始。", send)

    async def test_metadata_before_or_after_fmt_keeps_pcm_and_avoids_preview(self):
        for head in (FMT + INFO, JUNK + FMT, JUNK + FMT + JUNK + INFO):
            with self.subTest(head=head):
                before = len(self.calls)
                self.assertTrue(await self.play(riff(head + chunk(b"data", PCM))))
                self.assertEqual(len(self.calls), before + 1)
                self.assertEqual(self.events[1][1]["seconds"], .5)
                self.assertEqual(self.events[-1][0], "audio-end")
                self.assertEqual(b"".join(base64.b64decode(d["samples"]) for k, d in self.events
                                          if k == "audio"), PCM)

    async def test_pipe_unknown_length_and_unsupported_codec(self):
        self.assertTrue(await self.play(b"RIFF" + b"\xff"*4 + b"WAVE" + FMT + INFO +
                                        b"data" + b"\xff"*4 + PCM))
        self.assertEqual(self.events[1][1]["seconds"], 0)
        for header in (FMT[:8] + b"\x03\x00" + FMT[10:], FMT + chunk(b"xxxx", b"")):
            self.assertFalse(await self.play(riff(INFO + header + chunk(b"data", PCM))))
            self.assertEqual([k for k, _ in self.events], ["synthesizing"])

    async def test_bad_metadata_never_speaks_or_retries(self):
        for parts in (FMT + FMT, JUNK + b"data\0\0\0\0", FMT + INFO[:-1],
                      FMT + b"LIST" + b"\xff"*4, FMT + JUNK*17 + chunk(b"data", PCM)):
            with self.subTest(size=len(parts)):
                with self.assertRaises(ValueError):
                    await self.play(riff(parts))
                self.assertEqual([k for k, _ in self.events], ["synthesizing"])

    async def test_truncated_after_audio_does_not_replay_or_claim_complete(self):
        with self.assertRaises(ValueError):
            await self.play(riff(FMT + INFO + chunk(b"data", PCM))[:-2])
        events = [k for k, _ in self.events]
        self.assertIn("audio", events)
        self.assertNotIn("audio-end", events)
