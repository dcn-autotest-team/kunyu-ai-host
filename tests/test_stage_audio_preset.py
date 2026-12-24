"""No speaker, vendor or meeting: real HTTP/WS, only synthesis is replaced."""
import asyncio
import os
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from server import programme_routes, programme_state, stage_audio
from tests import test_stage_audio_reminders as base

PATH = "/api/show/stage-audio"


class PresetTest(unittest.IsolatedAsyncioTestCase):
    headers = base.StageAudioTest.headers
    command = base.StageAudioTest.command
    receive = base.StageAudioTest.receive
    ack = base.StageAudioTest.ack
    send_file = base.StageAudioTest.send_file

    async def asyncSetUp(self):
        await base.StageAudioTest.asyncSetUp(self)
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        env = patch.dict(os.environ, {"TTS_SERVER": "http://127.0.0.1:1",
                                     "KUNYU_PROGRAMME_PATH": root.name + "/programme.json"})
        env.start()
        self.addCleanup(env.stop)
        programme_state.save("A", "fixture")
        self.lane = self.bridge.stage_audio
        self.entered, self.resume = asyncio.Event(), asyncio.Event()
        self.resume.set()
        self.calls, self.active = [], 0

        async def synth(request, text, timeout, *, max_bytes):
            voice = programme_state.load()["voice"]
            self.calls.append((text, voice))
            self.active += 1
            try:
                self.assertEqual(self.active, 1)
                self.assertEqual(max_bytes, stage_audio.MAX_BYTES)
                self.entered.set()
                await self.resume.wait()
                return base.wav(.05 if voice == "A" else .1), voice, "audio/wav"
            finally:
                self.active -= 1

        mock = patch.object(programme_routes, "_synth_wav", synth)
        mock.start()
        self.addCleanup(mock.stop)

    async def prepare(self):
        return await self.client.post(PATH + "/preset", headers=self.headers())

    async def send(self, text=stage_audio.PRESET_TEXT, headers=None):
        return await self.client.post(PATH, headers=headers or self.headers(), json={"text": text})

    async def stop(self, headers=None):
        req = asyncio.create_task(self.client.post(PATH + "/stop", headers=headers or self.headers()))
        await self.ack(await self.receive("stage_audio_stop"), {"stopped": True})
        self.assertEqual((await req).status, 200)

    async def play(self, raw, text=stage_audio.PRESET_TEXT, headers=None):
        req = asyncio.create_task(self.send(text, headers) if text else self.send_file(raw))
        cmd = await self.receive("stage_audio_play")
        self.assertEqual(cmd["args"].get("text"), text)
        url = PATH + "/" + cmd["args"]["clip_id"]
        res = await self.client.get(url, headers={"X-Kunyu-Stage": self.key})
        self.assertEqual(await res.read(), raw)
        self.assertFalse(req.done())
        await self.ack(cmd, {"started": True})
        self.assertEqual((await (await req).json())["data"], {"started": True})
        await self.stop()
        self.assertEqual((await self.client.get(url, headers={"X-Kunyu-Stage": self.key})).status, 404)
        return url

    async def test_preparation_has_no_play_rights_and_each_send_needs_a_new_receipt(self):
        state = self.state.snapshot()
        with patch.object(self.bridge, "send_command", new_callable=AsyncMock) as call:
            res = await self.prepare()
            self.assertEqual((await res.json())["data"], {"prepared": True})
            self.assertEqual(res.headers["Cache-Control"], "no-store")
            self.assertEqual((await self.prepare()).status, 200)
            call.assert_not_called()
        self.assertIsNone(self.lane.clip)
        self.assertIsNone(self.lane.ws)
        self.assertFalse(self.lane.ids)
        self.assertEqual(self.state.snapshot()["program"], state["program"])
        h = self.headers()
        first = await self.play(base.wav(), headers=h)
        self.assertEqual((await self.send(headers=h)).status, 409)
        second = await self.play(base.wav())
        self.assertNotEqual(first, second)
        self.assertEqual(self.calls, [(stage_audio.PRESET_TEXT, "A")])

    async def test_scope_and_body_checked_before_synthesis(self):
        for extra, status in [({"X-Control-Token": ""}, 401), ({"X-Show-Lease": ""}, 403),
                              ({"X-Show-Revision": "-1"}, 409)]:
            res = await self.client.post(PATH + "/preset", headers={**self.headers(), **extra})
            self.assertEqual(res.status, status)
        res = await self.client.post(PATH + "/preset", headers=self.headers(), json={"voice": "B"})
        self.assertEqual(res.status, 400)
        with stage_audio.ending(self.app):
            self.assertEqual((await self.prepare()).status, 409)
        await self.command("audio_set", {"muted": True})
        self.assertEqual((await self.prepare()).status, 409)
        self.assertEqual(self.calls, [])

    async def test_fill_then_immediate_send_joins_same_work_and_stop_cancels_both(self):
        self.resume.clear()
        fill = asyncio.create_task(self.prepare())
        await asyncio.wait_for(self.entered.wait(), 2)
        h = self.headers()
        h["X-Show-Command-Id"] = "notice:pending"
        joined = asyncio.Event()
        original = self.lane.preset

        async def preset(*args, **kwargs):
            joined.set()
            return await original(*args, **kwargs)

        with patch.object(self.lane, "preset", preset):
            send = asyncio.create_task(self.send(headers=h))
            await asyncio.wait_for(joined.wait(), 2)
            await self.stop(h)
        self.resume.set()
        self.assertEqual((await fill).status, 409)
        self.assertEqual((await send).status, 409)
        self.assertIsNone(self.lane.clip)
        self.assertIsNone(self.lane._preset)
        self.assertEqual(len(self.calls), 1)
        await self.play(base.wav())
        self.assertEqual(len(self.calls), 2)

    async def test_edited_text_and_wav_do_not_join_or_race_a_fill(self):
        for text in ("修改后的提醒", None):
            self.entered.clear()
            self.resume.clear()
            fill = asyncio.create_task(self.prepare())
            await asyncio.wait_for(self.entered.wait(), 2)
            playback = asyncio.create_task(self.play(base.wav(), text))
            self.assertEqual((await asyncio.wait_for(fill, 2)).status, 409)
            self.resume.set()
            await playback
        self.assertEqual([text for text, voice in self.calls],
                         [stage_audio.PRESET_TEXT, "修改后的提醒", stage_audio.PRESET_TEXT])

    async def test_voice_change_invalidates_ready_and_inflight_preparations(self):
        self.resume.clear()
        pending = asyncio.create_task(self.prepare())
        await asyncio.wait_for(self.entered.wait(), 2)
        programme_state.save("B", "fixture")
        self.resume.set()
        self.assertEqual((await pending).status, 409)
        self.assertEqual((await self.prepare()).status, 200)
        programme_state.save("A", "fixture")
        await self.play(base.wav())
        self.assertEqual([voice for text, voice in self.calls], ["A", "B", "A"])

    async def test_voice_change_after_send_invalidates_stage_download_and_recheck(self):
        self.assertEqual((await self.prepare()).status, 200)
        send = asyncio.create_task(self.send())
        cmd = await self.receive("stage_audio_play")
        url = PATH + "/" + cmd["args"]["clip_id"]
        programme_state.save("B", "fixture")
        for suffix in ["", "?recheck=1"]:
            self.assertEqual((await self.client.get(url + suffix, headers={"X-Kunyu-Stage": self.key})).status, 404)
        await self.ack(cmd, {"started": False})
        self.assertEqual((await send).status, 409)
        await self.ack(await self.receive("stage_audio_stop"), {"stopped": True})
        await self.play(base.wav(.1))

    async def test_failed_or_invalid_wav_is_never_reused(self):
        synth = AsyncMock(side_effect=[programme_routes.SynthError(502, "tts_error", "合成失败"),
                                       (b"bad", "A", "audio/wav")])
        with patch.object(programme_routes, "_synth_wav", synth):
            self.assertEqual((await self.prepare()).status, 502)
            self.assertEqual((await self.prepare()).status, 400)
        self.assertIsNone(self.lane._preset)
        await self.play(base.wav())

    async def test_expiry_new_meeting_and_service_change_force_fresh_audio(self):
        self.assertEqual((await self.prepare()).status, 200)
        self.lane.discard_preset()
        self.assertEqual((await self.prepare()).status, 200)
        self.state.update_meeting({"running": True, "instance_id": "next", "program_session_id": "new"})
        self.assertEqual((await self.prepare()).status, 200)
        with patch.dict(os.environ, {"TTS_SERVER": "http://127.0.0.1:2"}):
            await self.play(base.wav())
        self.assertEqual(len(self.calls), 4)

    async def test_warming_is_advisory_while_explicit_play_is_busy(self):
        """WAV/文字提醒播放中，后台预热返回 prepared:false 且不干扰正式播报。"""
        self.resume.clear()
        send = asyncio.create_task(self.send("自定义提醒"))
        await asyncio.wait_for(self.entered.wait(), 2)
        warming = await self.prepare()
        self.assertEqual(warming.status, 200)
        self.assertEqual((await warming.json())["data"], {"prepared": False})
        self.assertEqual(warming.headers["Cache-Control"], "no-store")
        self.resume.set()
        cmd = await self.receive("stage_audio_play")
        self.assertEqual(cmd["args"].get("text"), "自定义提醒")
        await self.ack(cmd, {"started": True})
        result = await send
        self.assertEqual(result.status, 200)
        self.assertEqual((await result.json())["data"], {"started": True})
        await self.stop()

        play = asyncio.create_task(self.send_file(base.wav()))
        cmd = await self.receive("stage_audio_play")
        for _ in range(2):
            warming = await self.prepare()
            self.assertEqual(warming.status, 200)
            self.assertEqual((await warming.json())["data"], {"prepared": False})
        await self.ack(cmd, {"started": True})
        self.assertEqual((await play).status, 200)
        await self.stop()
        self.assertEqual((await self.prepare()).status, 200)

    async def test_lease_loss_while_warming_cannot_publish_a_late_clip(self):
        self.resume.clear()
        request = asyncio.create_task(self.prepare())
        await asyncio.wait_for(self.entered.wait(), 2)
        await self.command("lease_release")
        self.resume.set()
        self.assertEqual((await request).status, 409)
        self.assertEqual((await self.send()).status, 403)
        self.assertIsNone(self.lane.clip)
        self.assertIsNone(self.lane._preset)
