"""Where the glossary actually ends up: real request bodies (issue #324).

A local aiohttp server stands in for the ASR backends and records the form it
receives. These tests prove the words enter the *request*, not the transcript;
they say nothing about transcription accuracy (that needs the 150 service and
real audio).

Run from repo root:
    python -m unittest tests.test_asr_hotwords -v
"""
import asyncio
import io
import json
import os
import tempfile
import unittest
import wave
from pathlib import Path
from unittest import mock

from aiohttp import WSMsgType, web
from aiohttp.test_utils import TestClient, TestServer

from host import vocab
from host.kuntai_asr import KuntaiASR
from host.local_asr import LocalASR
from host.qwen_asr import QwenASR
from tests.test_asr_server import load_asr_server


def _wav_bytes(seconds=0.2):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(b"\x00\x00" * int(16000 * seconds))
    return buf.getvalue()


class RecordingBackend:
    """Records every multipart form the ASR clients POST."""

    def __init__(self):
        self.calls = []

    qwen_text = "测试文本"

    async def transcriptions(self, request):
        form = await request.post()
        self.calls.append(("qwen", dict(form), _wav_len(form)))
        return web.json_response({"text": self.qwen_text})

    async def sensevoice(self, request):
        form = await request.post()
        self.calls.append(("kuntai", dict(form), _wav_len(form)))
        return web.json_response({"text": "鲲语"})

    async def local_ws(self, request):
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        config = None
        async for msg in ws:
            if msg.type == WSMsgType.TEXT:
                data = json.loads(msg.data)
                if data.get("is_speaking") is True:
                    config = data
                elif data.get("is_speaking") is False:
                    self.calls.append(("local-ws", dict(config or {}), 0))
                    await ws.send_str(json.dumps({"text": "鲲语"}))
        return ws


def _wav_len(form):
    field = form.get("file")
    return len(field.file.read()) if field is not None else 0


class AsrHotwordsTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="asr-hotwords-")
        self.patch = mock.patch.object(vocab, "VOCAB_DIR", Path(self.tmp.name))
        self.patch.start()
        self.env_patch = mock.patch.dict(os.environ)
        self.env_patch.start()
        os.environ.pop("HOST_ASR_HOTWORDS_MODE", None)
        vocab.set_active_meeting(None)

        self.backend = RecordingBackend()
        app = web.Application()
        app.router.add_post("/v1/audio/transcriptions", self.backend.transcriptions)
        app.router.add_post("/asr", self.backend.sensevoice)
        app.router.add_get("/api/asr", self.backend.local_ws)
        self.server = TestServer(app)
        self.client = TestClient(self.server)
        await self.client.start_server()
        url = str(self.server.make_url("")).rstrip("/")
        self.redirects = [
            mock.patch("host.qwen_asr.QWEN_ASR_URL", url),
            mock.patch("host.qwen_asr.ASR_URL", url),
            mock.patch("host.kuntai_asr.ASR_URL", url),
            mock.patch("host.local_asr.LOCAL_ASR_WS", url.replace("http", "ws", 1) + "/api/asr"),
        ]
        for redirect in self.redirects:
            redirect.start()

    async def asyncTearDown(self):
        for redirect in self.redirects:
            redirect.stop()
        vocab.set_active_meeting(None)
        self.patch.stop()
        self.env_patch.stop()
        await self.client.close()
        self.tmp.cleanup()

    def _glossary(self, global_terms, meeting_terms=None, meeting_id="m1"):
        if global_terms:
            vocab.save_global(global_terms)
        if meeting_terms:
            vocab.save_meeting(meeting_id, meeting_terms)
        if meeting_terms:
            vocab.set_active_meeting(meeting_id)

    # ── host 客户端：qwen3 / 150 sensevoice ───────────────────────────
    async def test_qwen_request_carries_the_merged_hotwords(self):
        self._glossary([{"term": "鲲泰", "synonyms": ["KunTai"]}],
                       [{"term": "鲲台"}])
        text = await asyncio.to_thread(QwenASR(on_final=lambda t: None)._transcribe,
                                       _wav_bytes())
        self.assertEqual(text, "测试文本")
        _, form, wav_len = self.backend.calls[-1]
        self.assertEqual(form.get("hotwords"), "鲲泰,KunTai,鲲台")
        self.assertEqual(form.get("model"), "qwen3-asr")
        self.assertGreater(wav_len, 0)

    async def test_kuntai_request_carries_the_hotwords(self):
        self._glossary([{"term": "鲲泰"}])
        text = await asyncio.to_thread(KuntaiASR(on_final=lambda t: None)._transcribe,
                                       _wav_bytes())
        self.assertEqual(text, "鲲语")
        _, form, _ = self.backend.calls[-1]
        self.assertEqual(form.get("hotwords"), "鲲泰")

    async def test_sensevoice_retry_carries_the_hotwords(self):
        self._glossary([{"term": "鲲泰"}])
        asr = QwenASR(on_final=lambda t: None)
        text = await asyncio.to_thread(asr._retry_sensevoice, _wav_bytes())
        self.assertEqual(text, "鲲语")
        _, form, _ = self.backend.calls[-1]
        self.assertEqual(form.get("hotwords"), "鲲泰")

    async def test_empty_glossary_keeps_the_request_byte_identical(self):
        # 空词表：三种模式都不加字段，请求体与改动前一致。
        for mode in ("field", "prompt", "off"):
            with mock.patch.dict(os.environ, {"HOST_ASR_HOTWORDS_MODE": mode}):
                text = await asyncio.to_thread(
                    QwenASR(on_final=lambda t: None)._transcribe, _wav_bytes())
            self.assertEqual(text, "测试文本")
            _, form, _ = self.backend.calls[-1]
            self.assertNotIn("hotwords", form)
            self.assertNotIn("prompt", form)
            self.assertEqual(set(form),
                             {"model", "language", "response_format", "file"}, mode)

            with mock.patch.dict(os.environ, {"HOST_ASR_HOTWORDS_MODE": mode}):
                await asyncio.to_thread(
                    KuntaiASR(on_final=lambda t: None)._transcribe, _wav_bytes())
            _, form, _ = self.backend.calls[-1]
            self.assertNotIn("hotwords", form)
            self.assertEqual(set(form), {"file"}, mode)

    # ── 注入方式（#417）：field 默认 / prompt / off ─────────────────────
    async def test_qwen_prompt_mode_puts_the_glossary_into_prompt(self):
        self._glossary([{"term": "鲲泰", "synonyms": ["KunTai"]}],
                       [{"term": "鲲台"}])
        with mock.patch.dict(os.environ, {"HOST_ASR_HOTWORDS_MODE": "prompt"}):
            text = await asyncio.to_thread(QwenASR(on_final=lambda t: None)._transcribe,
                                           _wav_bytes())
        self.assertEqual(text, "测试文本")
        _, form, _ = self.backend.calls[-1]
        self.assertEqual(form.get("prompt"), "鲲泰,KunTai,鲲台")
        self.assertNotIn("hotwords", form)
        self.assertEqual(set(form),
                         {"model", "language", "response_format", "file", "prompt"})

    async def test_qwen_off_mode_sends_no_glossary_fields(self):
        self._glossary([{"term": "鲲泰"}])
        with mock.patch.dict(os.environ, {"HOST_ASR_HOTWORDS_MODE": "off"}):
            text = await asyncio.to_thread(QwenASR(on_final=lambda t: None)._transcribe,
                                           _wav_bytes())
        self.assertEqual(text, "测试文本")
        _, form, _ = self.backend.calls[-1]
        self.assertNotIn("hotwords", form)
        self.assertNotIn("prompt", form)
        self.assertEqual(set(form), {"model", "language", "response_format", "file"})

    async def test_qwen_unknown_mode_keeps_the_field_body(self):
        self._glossary([{"term": "鲲泰"}])
        with mock.patch.dict(os.environ, {"HOST_ASR_HOTWORDS_MODE": "hotwordz"}):
            await asyncio.to_thread(QwenASR(on_final=lambda t: None)._transcribe,
                                    _wav_bytes())
        _, form, _ = self.backend.calls[-1]
        self.assertEqual(form.get("hotwords"), "鲲泰")
        self.assertNotIn("prompt", form)

    async def test_kuntai_prompt_and_off_modes_send_nothing(self):
        # 18800 /asr 只声明 file：没有 prompt/热词通道，不发送引擎会忽略的字段。
        self._glossary([{"term": "鲲泰"}])
        for mode in ("prompt", "off"):
            with mock.patch.dict(os.environ, {"HOST_ASR_HOTWORDS_MODE": mode}):
                await asyncio.to_thread(KuntaiASR(on_final=lambda t: None)._transcribe,
                                        _wav_bytes())
            _, form, _ = self.backend.calls[-1]
            self.assertEqual(set(form), {"file"}, mode)

    async def test_sensevoice_retry_prompt_mode_sends_nothing(self):
        self._glossary([{"term": "鲲泰"}])
        with mock.patch.dict(os.environ, {"HOST_ASR_HOTWORDS_MODE": "prompt"}):
            text = await asyncio.to_thread(
                QwenASR(on_final=lambda t: None)._retry_sensevoice, _wav_bytes())
        self.assertEqual(text, "鲲语")
        _, form, _ = self.backend.calls[-1]
        self.assertEqual(set(form), {"file"})

    # ── 本机 /api/asr：local_asr 客户端带词表 ────────────────────────
    async def test_local_client_puts_the_glossary_into_the_ws_config(self):
        self._glossary([{"term": "鲲泰", "synonyms": ["KunTai"]}])
        asr = LocalASR(on_final=lambda t: None)
        text = await asyncio.to_thread(asr._transcribe, _wav_bytes())
        asr.close()
        self.assertEqual(text, "鲲语")
        _, config, _ = self.backend.calls[-1]
        self.assertEqual(config.get("hotwords"), "鲲泰,KunTai")
        self.assertEqual(config.get("wav_name"), "live")

    async def test_local_client_with_empty_glossary_sends_the_old_config(self):
        asr = LocalASR(on_final=lambda t: None)
        text = await asyncio.to_thread(asr._transcribe, _wav_bytes())
        asr.close()
        self.assertEqual(text, "鲲语")
        _, config, _ = self.backend.calls[-1]
        self.assertNotIn("hotwords", config)
        self.assertEqual(set(config), {"chunk_size", "wav_name", "is_speaking",
                                       "mode", "itn"})

    # ── /api/asr 服务端：客户端没带就回落到本进程术语表 ─────────────
    async def test_server_falls_back_to_the_process_glossary(self):
        self._glossary([{"term": "鲲泰"}])
        module = load_asr_server()
        module.ASR_URL = str(self.server.make_url("")).rstrip("/")
        app = web.Application()
        app.router.add_get("/asr", module.asr_websocket_handler)
        client = TestClient(TestServer(app))
        await client.start_server()
        self.addAsyncCleanup(client.close)
        async with client.ws_connect("/asr") as ws:
            await ws.send_json({"is_speaking": True, "wav_name": "live"})
            await ws.send_bytes(bytes(641))
            await ws.send_json({"is_speaking": False})
            result = await ws.receive_json(timeout=2)
        self.assertEqual(result["text"], "测试文本")
        self.assertEqual(self.backend.calls[-1][1].get("hotwords"), "鲲泰")

    async def test_server_home_chat_never_gets_the_meeting_glossary(self):
        self._glossary([{"term": "鲲泰"}])
        module = load_asr_server()
        module.ASR_URL = str(self.server.make_url("")).rstrip("/")
        app = web.Application()
        app.router.add_get("/asr", module.asr_websocket_handler)
        client = TestClient(TestServer(app))
        await client.start_server()
        self.addAsyncCleanup(client.close)
        with mock.patch.dict(os.environ, {"HOST_ASR_HOTWORDS_MODE": "prompt"}):
            async with client.ws_connect("/asr") as ws:
                await ws.send_json({"is_speaking": True, "wav_name": "home-chat"})
                await ws.send_bytes(bytes(641))
                await ws.send_json({"is_speaking": False})
                result = await ws.receive_json(timeout=2)
        self.assertEqual(result["text"], "测试文本")
        form = self.backend.calls[-1][1]
        self.assertNotIn("hotwords", form)
        self.assertNotIn("prompt", form)
        self.assertEqual(set(form), {"model", "language", "file"})

    async def test_server_prompt_echo_is_dropped_but_normal_sentence_kept(self):
        self._glossary([{"term": "鲲语", "synonyms": ["昆语"]},
                        {"term": "神州鲲泰"}, {"term": "严文会"}])
        module = load_asr_server()
        module.ASR_URL = str(self.server.make_url("")).rstrip("/")
        app = web.Application()
        app.router.add_get("/asr", module.asr_websocket_handler)
        client = TestClient(TestServer(app))
        await client.start_server()
        self.addAsyncCleanup(client.close)
        with mock.patch.dict(os.environ, {"HOST_ASR_HOTWORDS_MODE": "prompt"}):
            for text, expected in (
                ("鲲语，昆语，神州鲲泰，严文会。", ""),
                ("鲲语，鲲语，神州鲲泰，严文会。", ""),
                ("今天请鲲语介绍一下神州鲲泰的项目。", "今天请鲲语介绍一下神州鲲泰的项目。"),
            ):
                self.backend.qwen_text = text
                async with client.ws_connect("/asr") as ws:
                    await ws.send_json({"is_speaking": True, "wav_name": "live"})
                    await ws.send_bytes(bytes(641))
                    await ws.send_json({"is_speaking": False})
                    result = await ws.receive_json(timeout=2)
                self.assertEqual(result["text"], expected, text)
        self.backend.qwen_text = "测试文本"

    async def test_server_uses_client_hotwords_and_dedupes_them(self):
        module = load_asr_server()
        module.ASR_URL = str(self.server.make_url("")).rstrip("/")
        app = web.Application()
        app.router.add_get("/asr", module.asr_websocket_handler)
        client = TestClient(TestServer(app))
        await client.start_server()
        self.addAsyncCleanup(client.close)
        async with client.ws_connect("/asr") as ws:
            await ws.send_json({"is_speaking": True, "hotwords": "甲,甲,乙"})
            await ws.send_bytes(bytes(641))
            await ws.send_json({"is_speaking": False})
            await ws.receive_json(timeout=2)
        self.assertEqual(self.backend.calls[-1][1].get("hotwords"), "甲,乙")

    async def test_server_with_no_glossary_sends_no_hotwords_field(self):
        module = load_asr_server()
        module.ASR_URL = str(self.server.make_url("")).rstrip("/")
        app = web.Application()
        app.router.add_get("/asr", module.asr_websocket_handler)
        client = TestClient(TestServer(app))
        await client.start_server()
        self.addAsyncCleanup(client.close)
        async with client.ws_connect("/asr") as ws:
            await ws.send_json({"is_speaking": True})
            await ws.send_bytes(bytes(641))
            await ws.send_json({"is_speaking": False})
            await ws.receive_json(timeout=2)
        self.assertNotIn("hotwords", self.backend.calls[-1][1])
        self.assertEqual(set(self.backend.calls[-1][1]), {"model", "language", "file"})

    async def test_server_prompt_mode_forwards_the_prompt_field(self):
        self._glossary([{"term": "鲲泰"}])
        module = load_asr_server()
        module.ASR_URL = str(self.server.make_url("")).rstrip("/")
        app = web.Application()
        app.router.add_get("/asr", module.asr_websocket_handler)
        client = TestClient(TestServer(app))
        await client.start_server()
        self.addAsyncCleanup(client.close)
        with mock.patch.dict(os.environ, {"HOST_ASR_HOTWORDS_MODE": "prompt"}):
            async with client.ws_connect("/asr") as ws:
                await ws.send_json({"is_speaking": True})
                await ws.send_bytes(bytes(641))
                await ws.send_json({"is_speaking": False})
                await ws.receive_json(timeout=2)
        form = self.backend.calls[-1][1]
        self.assertEqual(form.get("prompt"), "鲲泰")
        self.assertNotIn("hotwords", form)

    async def test_server_off_mode_sends_no_glossary_fields(self):
        self._glossary([{"term": "鲲泰"}])
        module = load_asr_server()
        module.ASR_URL = str(self.server.make_url("")).rstrip("/")
        app = web.Application()
        app.router.add_get("/asr", module.asr_websocket_handler)
        client = TestClient(TestServer(app))
        await client.start_server()
        self.addAsyncCleanup(client.close)
        with mock.patch.dict(os.environ, {"HOST_ASR_HOTWORDS_MODE": "off"}):
            async with client.ws_connect("/asr") as ws:
                await ws.send_json({"is_speaking": True})
                await ws.send_bytes(bytes(641))
                await ws.send_json({"is_speaking": False})
                await ws.receive_json(timeout=2)
        form = self.backend.calls[-1][1]
        self.assertNotIn("hotwords", form)
        self.assertNotIn("prompt", form)


class HotwordsModeTest(unittest.TestCase):
    def test_mode_defaults_and_unknown_values(self):
        with mock.patch.dict(os.environ):
            os.environ.pop("HOST_ASR_HOTWORDS_MODE", None)
            self.assertEqual(vocab.hotwords_mode(), "field")
            for value, expected in (("PROMPT ", "prompt"), ("off", "off")):
                os.environ["HOST_ASR_HOTWORDS_MODE"] = value
                self.assertEqual(vocab.hotwords_mode(), expected)


if __name__ == "__main__":
    unittest.main()
