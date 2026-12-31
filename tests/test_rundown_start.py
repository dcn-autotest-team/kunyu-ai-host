"""Offline real registry/sqlite/runner. Fake stage telemetry; no hardware or remote calls."""
import asyncio
import base64
import datetime
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from urllib.parse import quote

import numpy as np

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from host import brain, runner
from host.audio_capture import SilentSource
from host.minutes import director as db
from server import meeting_routes, programme_routes, rehearsal_plan, rundown_start as api, show_routes as show
from server import show_audio
from server import frame_source
from server.meeting_registry import MeetingRegistry
from server.session_manager import session_manager
from server.show_state import ShowState


def digest(plan):
    raw = json.dumps(plan, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(raw.encode()).hexdigest()


def masked_digest(data):
    """Capability payload digest with the one-use tokens masked."""
    data = dict(data)
    data["start_token"] = data["attempt_id"] = "<masked>"
    raw = json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(raw.encode()).hexdigest()


# Captured from this fixture before owner registration existed. With no registry
# present the capability payloads must stay byte-identical.
WEBRTC_CAPABILITY_SHA = "bd83228b2b514f4270902904418421fa442a373a3521a489fe46e5f020bb9f28"
LOWBAND_CAPABILITY_SHA = "74c23863da3b5b54140fc8e3c87113ca8f875ef887ebb7ccf41a2164f9a67c18"


class OpeningTest(unittest.IsolatedAsyncioTestCase):
    def patched(self, cm):
        value = cm.start()
        self.addCleanup(cm.stop)
        return value

    async def asyncSetUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.path = root / "minutes.db"
        self.patched(patch.dict(os.environ, KUNYU_CONTROL_TOKEN="fixture-only",
            MEETING_DB=str(self.path), HOST_MINUTES_RESUME_DIR="", HOST_MINUTES_DISABLED="0",
            HOST_STATE_RESUME="0", KB_ENABLED="0", HOST_TTS_VOICE=""))
        self.patched(patch.object(brain, "TTS_VOICE", ""))
        # 隔离音频旁路：audio_source 只看这一路 PCM，别把同进程其它用例的推送算进来。
        self.audio_tap = show_audio.AudioTap()
        self.patched(patch.object(show_audio, "SOURCE", self.audio_tap))
        self.runner = runner.HostRunner()
        self.patched(patch.object(runner, "runner", self.runner))
        self.patched(patch.object(brain, "MINUTES_DIR", root))
        # 音色授权审计只写本用例临时目录：任何用例都不碰仓库 logs/。
        self.audit_log = root / "logs" / "voice-auth-audit.log"
        self.patched(patch.object(api, "AUDIT_FILE", self.audit_log))
        self.patched(patch.object(brain.llm_pool, "get_pool", return_value=None))
        self.patched(patch.object(brain.vocab, "set_active_meeting"))
        self.patched(patch.object(brain.trace, "begin_meeting"))
        self.patched(patch.object(brain.MeetingHost, "_start_state_worker"))
        self.patched(patch.object(brain.MeetingHost, "_kb_warm_async"))
        self.patched(patch.object(brain, "local_post", side_effect=AssertionError("no live calls")))
        self.session_check = self.patched(patch.object(self.runner, "_session_exists", return_value=True))
        self.speak = self.patched(patch.object(brain.MeetingHost, "speak", autospec=True))
        self.addCleanup(self.dispose)

        self.catalog = dict(voices=["zh_meet_f01", "zh_meet_m01", "zh_meet_f02",
            "zh_female_lingling_uranus_bigtts"], uploaded_voices=[])
        self.catalog_status = 200
        self.catalog_reads = 0
        async def voices(req):
            self.catalog_reads += 1
            return web.json_response(self.catalog, status=self.catalog_status)
        provider = web.Application()
        provider.router.add_get("/v1/audio/voices", voices)
        library = TestServer(provider)
        await library.start_server()
        self.addAsyncCleanup(library.close)
        self.patched(patch.dict(os.environ, KUNYU_DATA_ROOT=str(root)))
        self.frame_source = frame_source.StageFrameSource(fps=30)
        self.patched(patch.object(frame_source, "SOURCE", self.frame_source))
        self.app = app = web.Application()
        app["opt"] = SimpleNamespace(TTS_SERVER=str(library.make_url("/")).rstrip("/"))
        self.state = state = ShowState(str(root / "show.json"), str(root / "audit.jsonl"))
        self.bridge = bridge = show.StageBridge(state)
        app[show.SHOW_STATE], app[show.SHOW_STAGE] = state, bridge
        bridge.stage_ws = SimpleNamespace(closed=False)
        bridge.stage_owner, bridge.media_key = "primary", "ephemeral-key"
        bridge.broadcast_state = AsyncMock()
        self.actor, self.sid = "主编导", "programme-a"
        state._lease = state._new_lease(self.actor, state._clock(), 60)
        self.owner = state.active_lease()["id"]
        state._avatar["desired"] = "connected"
        state._avatar_intent_revision = state._revision = 4
        state.set_stage_online(True, page="index.html")
        self.status = dict(page="index.html", conn="connected", sessionid=self.sid,
            program_scene="avatar_live", muted=False, output_local_muted=False,
            viewport=dict(visible=True, width=1280, height=720), applied_revision=4,
            video=dict(width=640, height=360, frames=7, presented=True, last_frame_age_ms=20))
        self.update()
        self.session = SimpleNamespace(opt=SimpleNamespace(avatar_id="tpl_T13", programme_voice="zh_meet_f01",
                                                         REF_FILE="zh_meet_f01"))
        self.patched(patch.dict(session_manager.sessions, {self.sid: self.session}))
        self.rtc = SimpleNamespace(current_program_session=lambda: self.sid)
        app["rtc_manager"] = self.rtc
        self.registry = app[meeting_routes.REGISTRY_KEY] = MeetingRegistry(root / "meetings")
        app[meeting_routes.LIFECYCLE_LOCK] = asyncio.Lock()
        self.store = rehearsal_plan.setup_rehearsal_plan_routes(app, show._authorized, root=root/"plans")
        api.setup(app)
        self.plan = dict(schema="kunyu-kickoff-plan/1", stage_presenter="a924-glide-b",
            stage_host=dict(avatar_id="a924-glide-b", voice="zh_meet_f01"),
            cues=[dict(id=k, title=k, kind=kind, owner="", content=text, backup="", minutes=length)
                  for k, kind, text, length in [("skip", "human", "不播", 0),
                     ("opening", "fixed", "欢迎各位，会议现在开始。", 3), ("next", "human", "请发言", 5)]])
        await self.save(0)
        self.params = dict(rundown_id="run-1", plan_version="1", plan_sha256=digest(self.plan))
        self.auth = {"X-Control-Token": "fixture-only"}
        self.headers = {**self.auth, "X-Show-Lease": self.owner, "X-Show-Actor": quote(self.actor)}
        self.client = TestClient(TestServer(app))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    def dispose(self):
        if self.runner.brain:
            self.runner.brain.release_speech_worker()

    async def save(self, version):
        return await self.store.save(rundown_id="run-1", meeting_key="", actor=self.actor,
                                     version=version, plan=self.plan)

    def update(self, **changes):
        data = {**self.status, **changes}
        self.state.update_stage_status(data)
        self.bridge.note_opening_ack(self.bridge.stage_ws, data)

    async def check(self, headers=None, params=None):
        resp = await self.client.get(api.PATH, params=params or self.params,
                                     headers=self.headers if headers is None else headers)
        self.assertEqual(resp.status, 200)
        self.assertEqual(resp.headers["Cache-Control"], "no-store")
        return (await resp.json())["data"]

    async def ticket(self):
        d = await self.check()
        self.assertTrue(d["ready"], d)
        self.assertNotIn("ephemeral-key", str(d))
        self.assertEqual(d["capture"], ["none"])
        body = dict(self.params, plan_version=int(self.params["plan_version"]), expected_revision=d["expected_revision"],
                    lease_id=self.owner, actor=self.actor, capture="none", start_token=d["start_token"])
        return body, {**self.auth, "X-Show-Attempt": d["attempt_id"]}

    async def submit(self, post):
        r = await self.client.post(api.PATH, json=post, headers=self.auth)
        return r.status, await r.json()

    def assert_idle(self):
        self.assertIsNone(self.runner.brain)
        self.assertIsNone(self.runner.source)
        self.assertIsNone(self.registry.active())
        self.speak.assert_not_called()
        if self.path.exists():
            con = sqlite3.connect(str(self.path))
            try:
                for table in ("meetings", "meeting_director"):
                    self.assertEqual(con.execute("SELECT count(*) FROM " + table).fetchone()[0], 0)
            finally:
                con.close()

    async def test_exact_plan_current_screen_single_use_and_independent_receipt(self):
        post, header = await self.ticket()
        second, _ = await self.ticket()
        self.assert_idle()
        status, result = await self.submit(post)
        self.assertEqual(status, 200, result)
        data = result["data"]
        self.assertTrue(data["stage_confirmed"])
        self.assertEqual(data["mode"], "webrtc")
        self.assertEqual(self.state.snapshot()["stage"]["mode"], "webrtc")
        self.assertEqual(data["instance_id"], self.registry.active()["instance_id"])
        self.assertEqual(data["meeting_key"], self.runner.brain._meeting_key())
        plan = db.read(self.path, data["meeting_key"])
        self.assertEqual(plan["plan"]["cues"], self.plan["cues"])
        self.assertEqual(plan["version"], 1)
        self.assertIsInstance(self.runner.source, SilentSource)
        self.assertIsNone(self.runner.asr)
        self.assertEqual(self.runner.capture, "none")
        self.assertEqual([c["id"] for c in self.runner.brain.agenda], ["opening", "next"])
        self.assertEqual(self.speak.call_args.args[1], "欢迎各位，会议现在开始。")
        dispatch = self.speak.call_args.kwargs["cue_dispatch"]
        self.assertTrue(dispatch())
        self.assertEqual(await self.check(header), data)
        self.assertEqual((await self.submit(post))[0], 409)
        self.assertEqual((await self.submit(second))[0], 409)
        self.speak.assert_called_once()
        self.state._lease = None
        self.assertFalse(dispatch())
        self.assertEqual((await self.check(header))["state"], "started")
        self.runner.brain.state = "closed"
        self.assertEqual((await self.check(header))["state"], "changed")

    async def test_no_auth_wrong_owner_and_no_mode_downgrade(self):
        no_auth = await self.client.get(api.PATH, params=self.params)
        self.assertEqual(no_auth.status, 401)
        self.assertEqual((await self.check({**self.headers, "X-Show-Actor": "other"}))["reason"],
                         "lease_changed")
        post, header = await self.ticket()
        self.assertEqual((await self.client.post(api.PATH, json=post)).status, 401)
        for extra in ({"capture": "server"}, {"capture": None}, {"start_at": 1},
                      {"start_token": header["X-Show-Attempt"]}, {"expected_revision": True}):
            self.assertIn((await self.submit({**post, **extra}))[0], (400, 409))
        self.assertEqual((await self.submit(dict(post, actor="other")))[0], 422)
        self.assertEqual((await self.check(header))["state"], "declined")
        self.assert_idle()

    async def test_stale_plan_and_bound_or_modified_capture(self):
        post, h = await self.ticket()
        self.plan["cues"][1]["content"] = "已经变化"
        await self.save(1)
        self.assertEqual((await self.submit(post))[0], 409)
        self.assertEqual((await self.check(h))["state"], "declined")
        self.assertEqual((await self.check())["reason"], "plan_changed")
        self.assert_idle()

    async def test_bad_first_cue_is_not_silently_replaced(self):
        self.plan["cues"][1]["kind"] = "human"
        await self.save(1)
        d = await self.check(params=dict(self.params, plan_version="2",
            plan_sha256=digest(self.plan)))
        self.assertEqual(d["reason"], "first_cue")
        self.assertEqual(d["detail"], "not_fixed")
        self.assert_idle()

    async def test_stale_or_missing_output_proof(self):
        for patch_data in (dict(viewport={"visible": False}), dict(video={}), dict(muted=True),
                dict(output_local_muted=True), dict(program_scene="holding"),
                dict(applied_revision=None), dict(applied_revision=3), dict(sessionid="other"),
                dict(video={**self.status["video"], "last_frame_age_ms": 7000})):
            self.update()
            post, h = await self.ticket()
            self.update(**patch_data)
            self.assertEqual((await self.submit(post))[0], 409, patch_data)
            self.assertEqual((await self.check(h))["state"], "declined")
            self.assert_idle()

    async def test_pre_meeting_leftover_title_card_background_opening(self):
        snap = self.state.snapshot()
        result = await self.state.execute({
            "action": "program_set", "actor": self.actor, "lease_id": self.owner,
            "expected_revision": snap["revision"], "command_id": "leftover-title-card",
            "args": {"scene": "lower_third", "confirm": True,
                     "data": {"name": "领导致辞", "note": "kunyu:title-card",
                              "rundown_id": "old-run", "cue_id": "02"}}})
        rev = result["revision"]
        receiver = "c" * 32
        self.status.update(applied_revision=rev, program_scene="lower_third",
            viewport=dict(visible=False, width=1280, height=720),
            video={**self.status["video"], "presented": False},
            opening_background=dict(receiver=receiver, width=640, height=360,
                                    frames=10, frame_age_ms=50, audio_age_ms=50))
        self.update()
        headers = {**self.headers, "X-Show-Opening-Receiver": receiver}
        data = await self.check(headers)
        self.assertTrue(data["ready"], data)
        self.assertEqual(data.get("opening_receiver"), receiver)
        post = dict(self.params, plan_version=int(self.params["plan_version"]),
                    expected_revision=data["expected_revision"], lease_id=self.owner,
                    actor=self.actor, capture="none", start_token=data["start_token"])
        status, body = await self.submit(post)
        self.assertEqual(status, 200, body)
        self.assertEqual(body["data"]["mode"], "webrtc")

    async def test_changed_attachment_never_inherits_ack(self):
        post, _ = await self.ticket()
        self.bridge.stage_ws = SimpleNamespace(closed=False)
        self.bridge.media_key = "replacement"
        self.assertFalse((await self.check())["ready"])
        self.update()
        self.assertEqual((await self.submit(post))[0], 409)
        self.assert_idle()

    async def test_lowband_frame_source_opens_with_mode(self):
        self.state.set_stage_online(False)
        self.assertTrue(self.frame_source.observe(
            np.zeros((360, 640, 3), dtype=np.uint8)))
        self.assertEqual(self.state.snapshot()["stage"]["mode"], "lowband")
        post, _header = await self.ticket()
        status, result = await self.submit(post)
        self.assertEqual(status, 200, result)
        self.assertEqual(result["data"]["mode"], "lowband")
        self.assertTrue(result["data"]["stage_confirmed"])

    async def test_lowband_without_frame_source_still_refuses(self):
        self.state.set_stage_online(False)
        self.assertEqual(self.state.snapshot()["stage"]["mode"], "none")
        self.assertEqual((await self.check())["reason"], "no_frame_source")

    def stage_frame(self, ts=None, received_ms=None):
        raw = b"\xff\xd8\xff\xd9"
        payload = {"jpeg": base64.b64encode(raw).decode("ascii"), "w": 640, "h": 360,
                   "ts": self.state._now() if ts is None else ts}
        self.assertTrue(self.state.set_frame(payload, now_ms=received_ms))

    def non_webrtc_stage(self):
        # 舞台页在线、可见，但 WebRTC 媒体回执不成立 -> 走低带宽证据判据。
        self.update(video={"width": 640, "height": 360, "frames": 0,
                           "presented": False, "last_frame_age_ms": 0})

    async def test_stage_mode_fresh_stage_frame_is_lowband(self):
        self.non_webrtc_stage()
        self.stage_frame()
        snap = self.state.snapshot()
        self.assertEqual(snap["stage"]["mode"], "lowband")
        self.assertLessEqual(snap["stage"]["frame"]["age_sec"], 2.5)

    async def test_stage_mode_stale_stage_frame_is_not_lowband(self):
        self.non_webrtc_stage()
        self.stage_frame(received_ms=self.state._now() - 3000)
        self.assertEqual(self.state.snapshot()["stage"]["mode"], "none")

    async def test_stage_mode_fresh_frame_ignores_skewed_device_clock(self):
        self.non_webrtc_stage()
        self.stage_frame(ts=self.state._now() - 10_000)
        self.assertEqual(self.state.snapshot()["stage"]["mode"], "lowband")

    def test_stage_proof_allows_only_lowband_to_webrtc_upgrade(self):
        from server.rundown_start import proof_compatible
        base = (1, "sid", 2, 3, "key", "owner", 4, 5, "run", "presenter", "native",
                "lowband", "tts", "voice")
        upgraded = base[:11] + ("webrtc",) + base[12:]
        self.assertTrue(proof_compatible(base, base))
        self.assertTrue(proof_compatible(base, upgraded))
        self.assertFalse(proof_compatible(upgraded, base))
        changed = base[:7] + (9,) + base[8:]
        self.assertFalse(proof_compatible(base, changed))
        self.assertFalse(proof_compatible(base, upgraded[:1] + ("other-sid",) + upgraded[2:]))

    async def test_stage_mode_stale_render_frame_is_not_lowband(self):
        self.state.set_stage_online(False)
        self.frame_source._live = (b"\xff\xd8\xff\xd9",
                                   int(time.time() * 1000) - 3000, (640, 360))
        self.assertEqual(show.pick_frame(self.app)[3], "render")
        self.assertEqual(self.state.snapshot()["stage"]["mode"], "none")

    async def test_stage_mode_hidden_or_offline_stage_is_not_lowband(self):
        self.non_webrtc_stage()
        self.stage_frame()
        self.assertEqual(self.state.snapshot()["stage"]["mode"], "lowband")
        self.update(viewport={"visible": False, "width": 1280, "height": 720})
        self.assertEqual(self.state.snapshot()["stage"]["mode"], "none")
        self.update(viewport={"visible": True, "width": 1280, "height": 720})
        self.state.set_stage_online(False)
        self.assertEqual(self.state.snapshot()["stage"]["mode"], "none")

    async def test_stage_mode_webrtc_proof_wins_over_lowband_frame(self):
        self.assertEqual(self.state.snapshot()["stage"]["mode"], "webrtc")
        self.stage_frame()
        self.assertEqual(self.state.snapshot()["stage"]["mode"], "webrtc")

    async def test_lowband_silent_opening_opens_with_frame_source(self):
        # Live evidence (b620b993, ver 3): first cue kind=fixed, no deck, content empty.
        self.plan["cues"][1]["content"] = ""
        await self.save(1)
        self.params.update(plan_version="2", plan_sha256=digest(self.plan))
        self.state.set_stage_online(False)
        self.assertTrue(self.frame_source.observe(
            np.zeros((360, 640, 3), dtype=np.uint8)))
        d = await self.check()
        self.assertTrue(d["ready"], d)
        self.assertEqual(d["reason"], "lowband_stage_ok")
        self.assertFalse(d["audio_source"])
        post = dict(self.params, plan_version=2, expected_revision=d["expected_revision"],
                    lease_id=self.owner, actor=self.actor, capture="none", start_token=d["start_token"])
        status, result = await self.submit(post)
        self.assertEqual(status, 200, result)
        self.assertEqual(result["data"]["mode"], "lowband")
        self.assertTrue(result["data"]["stage_confirmed"])
        self.assertEqual(self.runner.brain.agenda[0].get("script", ""), "")
        # 没有批准台词不等于无声开场：host 走既有兜底话术，仍受同一 dispatch 守卫。
        self.assertIn("项议程", self.speak.call_args.args[1])
        self.assertTrue(self.speak.call_args.kwargs["cue_dispatch"]())

    async def test_lowband_silent_opening_still_needs_the_frame_source(self):
        self.plan["cues"][1]["content"] = ""
        await self.save(1)
        self.params.update(plan_version="2", plan_sha256=digest(self.plan))
        self.state.set_stage_online(False)
        self.assertEqual(self.state.snapshot()["stage"]["mode"], "none")
        self.assertEqual((await self.check())["reason"], "no_frame_source")
        self.assert_idle()

    async def test_webrtc_silent_opening_is_still_first_cue(self):
        self.plan["cues"][1]["content"] = ""
        await self.save(1)
        d = await self.check(params=dict(self.params, plan_version="2",
            plan_sha256=digest(self.plan)))
        self.assertFalse(d["ready"])
        self.assertEqual(d["reason"], "first_cue")
        self.assertEqual(d["detail"], "empty_script")
        self.assert_idle()

    async def test_first_cue_detail_distinguishes_deck_and_no_active_cue(self):
        self.plan["cues"][1]["deck"] = {"id": "a" * 32, "title": "slides", "pages": 3, "startPage": 1}
        await self.save(1)
        d = await self.check(params=dict(self.params, plan_version="2",
            plan_sha256=digest(self.plan)))
        self.assertFalse(d["ready"])
        self.assertEqual(d["reason"], "first_cue")
        self.assertEqual(d["detail"], "has_deck")
        self.plan["cues"][1].pop("deck", None)
        for cue in self.plan["cues"]:
            cue["minutes"] = 0
        await self.save(2)
        d = await self.check(params=dict(self.params, plan_version="3",
            plan_sha256=digest(self.plan)))
        self.assertFalse(d["ready"])
        self.assertEqual(d["reason"], "first_cue")
        self.assertEqual(d["detail"], "no_active_cue")
        self.assert_idle()

    async def test_lowband_capability_reports_audio_without_gating(self):
        self.state.set_stage_online(False)
        self.assertTrue(self.frame_source.observe(
            np.zeros((360, 640, 3), dtype=np.uint8)))
        first = await self.check()
        self.assertTrue(first["ready"], first)
        self.assertFalse(first["audio_source"])
        self.assertTrue(self.audio_tap.observe(
            np.zeros(show_audio.FRAME_SAMPLES, dtype=np.int16)))
        second = await self.check()
        self.assertTrue(second["ready"], second)
        self.assertTrue(second["audio_source"])

    async def test_lowband_opening_does_not_use_the_first_cue_guard(self):
        # 低带宽的 ready 只看帧源：首项不是 approved fixed 开场（空台词 + human）
        # 也照样能开，不再用 first_cue 拒绝。
        self.plan["cues"][1].update(kind="human", content="")
        await self.save(1)
        self.params.update(plan_version="2", plan_sha256=digest(self.plan))
        self.state.set_stage_online(False)
        self.frame_source.observe(np.zeros((360, 640, 3), dtype=np.uint8))
        d = await self.check()
        self.assertTrue(d["ready"], d)
        post = dict(self.params, plan_version=2, expected_revision=d["expected_revision"],
                    lease_id=self.owner, actor=self.actor, capture="none", start_token=d["start_token"])
        status, result = await self.submit(post)
        self.assertEqual(status, 200, result)
        self.assertEqual(result["data"]["mode"], "lowband")

    async def test_still_only_frame_source_is_not_openable(self):
        self.plan["cues"][1]["content"] = ""
        await self.save(1)
        self.params.update(plan_version="2", plan_sha256=digest(self.plan))
        self.state.set_stage_online(False)
        still = (b"still-jpeg", 1, (640, 360), "avatar-still")
        with patch.object(self.frame_source, "fallback", return_value=still):
            # frame/ws 仍推待机图（页面能看），但开场判据不认 still。
            self.assertEqual(show.pick_frame(self.app)[3], "still")
            self.assertEqual(self.state.snapshot()["stage"]["mode"], "none")
            d = await self.check()
        self.assertFalse(d["ready"])
        self.assertEqual(d["reason"], "no_frame_source")
        self.assert_idle()

    async def test_expired_lease_and_changed_host_at_dispatch(self):
        post, _ = await self.ticket()
        self.session.opt.programme_voice = "other"
        self.assertEqual((await self.submit(post))[0], 409)
        self.session.opt.programme_voice = "zh_meet_f01"
        post, _ = await self.ticket()
        self.state._lease["expires_at"] = 0
        self.assertEqual((await self.submit(post))[0], 409)
        self.assert_idle()

    async def test_meeting_already_prepared_is_untouched(self):
        post, _ = await self.ticket()
        prior = self.registry.create(instance_id="reserved", state="starting")
        self.assertEqual((await self.submit(post))[0], 409)
        self.assertEqual(self.registry.active(), prior)
        self.assertIsNone(self.runner.brain)
        self.speak.assert_not_called()

    async def test_during_preparation_loss_of_control_or_screen(self):
        post, h = await self.ticket()
        entered, proceed = threading.Event(), threading.Event()
        def wait(sid):
            entered.set()
            return proceed.wait(4)
        self.session_check.side_effect = wait
        request = asyncio.create_task(self.submit(post))
        try:
            self.assertTrue(await asyncio.to_thread(entered.wait, 2))
            self.assertEqual((await self.check(h))["state"], "pending")
            self.assertEqual((await self.submit(post))[0], 409)
            self.state._cue_epoch += 1
        finally:
            proceed.set()
        self.assertEqual((await request)[0], 409)
        self.assertEqual((await self.check(h))["state"], "declined")
        self.assert_idle()

    async def test_storage_failed_before_publication(self):
        post, h = await self.ticket()
        with patch.object(self.registry, "create", side_effect=OSError("fixture")):
            self.assertEqual((await self.submit(post))[0], 503)
        self.assertEqual((await self.check(h))["state"], "unknown")
        self.assert_idle()

    async def test_expired_confirmation_has_definite_receipt_without_replay(self):
        with patch.object(api, "TOKEN_TTL", 0):
            post, h = await self.ticket()
        self.assertEqual((await self.submit(post))[0], 409)
        self.assertEqual((await self.check(h))["state"], "declined")
        self.assertEqual((await self.check(h))["reason"], "expired")
        self.assert_idle()

    async def test_opening_rejects_changed_revision_actor_and_active_lifecycle(self):
        post, h = await self.ticket()
        async with self.app[meeting_routes.LIFECYCLE_LOCK]:
            self.assertEqual((await self.submit(post))[0], 409)
            self.assertEqual((await self.check(h))["state"], "declined")
        post, h = await self.ticket()
        self.state._revision += 1
        self.update(applied_revision=self.state._revision)
        self.assertEqual((await self.submit(post))[0], 409)
        post, h = await self.ticket()
        self.state._lease["actor"] = "另一位"
        self.assertEqual((await self.submit(post))[0], 409)
        self.assert_idle()

    async def test_legacy_plan_hash_is_not_the_normalized_editor_hash(self):
        original = digest(self.plan)
        normalized = {**self.plan, "cues": [dict(c, topic="", question="", backupQuestion="")
                                           for c in self.plan["cues"]]}
        before = self.store.path_for("run-1").read_bytes()
        self.assertNotEqual(original, digest(normalized))
        self.assertEqual((await self.check(params=dict(self.params, plan_sha256=digest(normalized))))["reason"],
                         "plan_changed")
        post, _ = await self.ticket()
        status, result = await self.submit(post)
        self.assertEqual(status, 200)
        self.assertEqual(self.store.path_for("run-1").read_bytes(), before)
        live = db.read(self.path, result["data"]["meeting_key"])
        self.assertEqual(live["plan"]["cues"], self.plan["cues"])
        self.assertEqual(self.runner.brain.event["plan_sha256"], original)

    async def test_non_reusable_rtc_or_lost_frame_proof(self):
        post, _ = await self.ticket()
        self.rtc.current_program_session = lambda: "other"
        self.assertEqual((await self.submit(post))[0], 409)
        self.rtc.current_program_session = lambda: self.sid
        post, h = await self.ticket()
        self.update(video={"presented": True})  # never combine with prior dimensions or frame timing
        self.assertEqual((await self.submit(post))[0], 409)
        self.assertEqual((await self.check(h))["state"], "declined")
        self.assert_idle()

    async def test_missing_media_during_start_does_not_adopt_other_programme(self):
        post, h = await self.ticket()
        self.session_check.return_value = False
        self.assertEqual((await self.submit(post))[0], 409)
        self.assertEqual((await self.check(h))["state"], "declined")
        self.assert_idle()

    async def test_post_registration_error_leaves_no_live_run_or_closing_speech(self):
        post, h = await self.ticket()
        with patch.object(brain.MeetingHost, "start", side_effect=RuntimeError("fixture")):
            self.assertEqual((await self.submit(post))[0], 503)
        self.assertEqual((await self.check(h))["state"], "unknown")
        self.assertIsNone(self.registry.active())
        self.assertEqual(self.registry.list()[0]["state"], "failed")
        self.assertIsNone(self.runner.brain)
        self.assertIsNone(self.runner.source)
        con = sqlite3.connect(str(self.path))
        try:
            self.assertEqual(con.execute("SELECT status FROM meetings").fetchall(), [("closed",)])
        finally:
            con.close()
        self.speak.assert_not_called()

    async def test_runtime_voice_override_is_never_substituted(self):
        for target, value in (("REF_FILE", "zh_spark_yanglan"), ("REF_FILE", "zh_meet_m01"),
                              ("REF_FILE", None), ("TTS_VOICE", "zh_spark_yanglan")):
            post, h = await self.ticket()
            with patch.object(brain if target == "TTS_VOICE" else self.session.opt, target, value):
                self.assertEqual((await self.check())["reason"], "host_changed")
                self.assertEqual((await self.submit(post))[0], 409)
                self.assertEqual((await self.check(h))["state"], "declined")
            self.assert_idle()
        with patch.dict(os.environ, HOST_TTS_VOICE="zh_spark_yanglan"):
            self.assertEqual((await self.check())["reason"], "host_changed")
        self.assert_idle()

    async def test_unapproved_voice_without_explicit_pair_does_not_open(self):
        del self.plan["stage_host"]
        await self.save(1)
        self.params.update(plan_version="2", plan_sha256=digest(self.plan))
        for name, reason in (("zh_spark_yanglan", "voice_restricted"), ("custom_clone", "voice_unverified"),
                             ("default", "host_changed"), ("", "host_changed")):
            self.session.opt.REF_FILE = self.session.opt.programme_voice = name
            self.assertEqual((await self.check())["reason"], reason)
        self.assert_idle()

    async def test_default_voice_pair_matches_fresh_session_but_explicit_choice_still_refuses(self):
        # #921: a fresh programme has no saved voice and follows config REF_FILE=m01.
        # The default pair must pass, while an explicit different voice remains blocked.
        self.session.opt.REF_FILE = self.session.opt.programme_voice = "zh_meet_m01"
        self.plan["stage_host"]["voice"] = "zh_meet_m01"
        await self.save(1)
        self.params.update(plan_version="2", plan_sha256=digest(self.plan))
        d = await self.check()
        self.assertTrue(d["ready"], d)
        self.assertEqual((await self.ticket())[0]["plan_version"], 2)
        self.plan["stage_host"]["voice"] = "zh_meet_f01"
        await self.save(2)
        self.params.update(plan_version="3", plan_sha256=digest(self.plan))
        self.assertEqual((await self.check())["reason"], "host_changed")
        self.assert_idle()

    async def test_matching_host_voice_permits_opening_but_late_override_blocks_dispatch(self):
        with patch.dict(os.environ, HOST_TTS_VOICE="zh_meet_f01"), patch.object(brain, "TTS_VOICE", "zh_meet_f01"):
            post, _ = await self.ticket()
            self.assertEqual((await self.submit(post))[0], 200)
            dispatch = self.speak.call_args.kwargs["cue_dispatch"]
            self.assertTrue(dispatch())
            self.session.opt.REF_FILE = "zh_spark_yanglan"
            self.assertFalse(dispatch())
            self.session.opt.REF_FILE = "zh_meet_f01"
            brain.TTS_VOICE = "zh_spark_yanglan"
            self.assertFalse(dispatch())

    async def test_voice_hold_is_only_for_guarded_opening_not_legacy_or_next_line(self):
        post, _ = await self.ticket()
        self.assertEqual((await self.submit(post))[0], 200)
        opening = self.speak.call_args.kwargs["cue_dispatch"]
        host = self.runner.brain
        payload = dict(sessionid=self.sid, tts=dict(ref_file="zh_meet_f01"))
        with patch.object(host, "_post") as send:
            for kind, guard in (("opening", opening), ("opening", None), ("advance", opening)):
                self.assertTrue(host._post_speech(payload, host._speech_generation, kind, guard))
                sent = send.call_args.args[1]["tts"]
                self.assertEqual(sent["ref_file"], "zh_meet_f01")
                self.assertEqual(sent.get("hold_opening_voice", False), kind == "opening" and guard is not None)
        self.assertNotIn("hold_opening_voice", payload["tts"])

    async def test_existing_provider_preset_outside_sample_library(self):
        name = "zh_female_lingling_uranus_bigtts"
        self.session.opt.REF_FILE = self.session.opt.programme_voice = name
        self.plan["stage_host"]["voice"] = name
        await self.save(1)
        self.params.update(plan_version="2", plan_sha256=digest(self.plan))
        post, _ = await self.ticket()
        self.assertEqual((await self.submit(post))[0], 200)
        self.assertEqual(self.catalog_reads, 2)
        self.assertEqual(self.runner.capture, "none")
        self.assertIsNone(self.runner.asr)
        self.assertTrue(self.speak.call_args.kwargs["cue_dispatch"]())

    async def test_catalogue_unavailable_incomplete_or_ambiguous_does_not_arm(self):
        post, h = await self.ticket()
        self.catalog_status = 503
        # #922：TTS 音色库 HTTP 失败是依赖故障，不误报成音色配置不对。
        self.assertEqual((await self.check())["reason"], "voice_service_unavailable")
        self.assertEqual((await self.submit(post))[0], 409)
        self.assertEqual((await self.check(h))["reason"], "voice_service_unavailable")
        self.catalog_status = 200
        for data in (None, {}):
            self.catalog = data
            self.assertEqual((await self.check())["reason"], "voice_service_unavailable")
        # 服务健康（200 + voices 列表）但音色目录缺失/为空/歧义时仍是音色未核验。
        for data in (dict(voices=["zh_meet_f01"]), dict(voices=[], uploaded_voices=[]),
                     dict(voices=["zh_meet_f01"], uploaded_voices=[{}]),
                     dict(voices=["zh_meet_f01", "ZH_MEET_F01"], uploaded_voices=[]),
                     dict(voices=["zh_meet_f01"], uploaded_voices=[dict(name="zh_meet_f01")])):
            self.catalog = data
            self.assertEqual((await self.check())["reason"], "voice_unverified")
        self.assert_idle()

    @staticmethod
    def _closed_port():
        import socket
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            return sock.getsockname()[1]

    async def test_tts_unreachable_reports_voice_service_unavailable_and_recovers(self):
        # #922：真实连接拒绝（TTS 服务 down）不能报成「检查主持设置」；恢复后可正常开会。
        original = self.app["opt"].TTS_SERVER
        self.app["opt"].TTS_SERVER = f"http://127.0.0.1:{self._closed_port()}"
        try:
            d = await self.check()
            self.assertFalse(d["ready"])
            self.assertEqual(d["reason"], "voice_service_unavailable")
            self.assert_idle()
            self.app["opt"].TTS_SERVER = original
            self.assertTrue((await self.check())["ready"])
            await self.ticket()
            self.assert_idle()
        finally:
            self.app["opt"].TTS_SERVER = original

    async def test_tts_outage_between_probe_and_start_declines_without_meeting(self):
        # 票据确认后 TTS 掉线：POST 仍拒绝、不建会议，回执写明依赖故障。
        post, h = await self.ticket()

        async def fail(_base):
            raise programme_routes.VoiceCatalogueUnavailable("unreachable", "connection refused")

        with patch.object(programme_routes, "_voice_catalogue", fail):
            self.assertEqual((await self.submit(post))[0], 409)
        self.assertEqual((await self.check(h))["reason"], "voice_service_unavailable")
        self.assert_idle()

    async def test_uploaded_name_or_description_never_grants_clearance(self):
        post, h = await self.ticket()
        item = dict(name="zh_meet_f01", consent="consent_v1_10", speaker_description="精选 · 会议 · AISHELL")
        self.catalog["uploaded_voices"] = [item]
        self.assertEqual((await self.check())["reason"], "voice_restricted")
        self.assertEqual((await self.submit(post))[0], 409)
        self.assertEqual((await self.check(h))["reason"], "voice_restricted")
        item["consent"] = "my_aishell_fleurs"
        self.assertEqual((await self.check())["reason"], "voice_restricted")
        item["consent"] = "consent_seed_aishell_1"
        self.assertEqual((await self.check())["reason"], "voice_unverified")
        self.assert_idle()

    async def test_curated_upload_needs_matching_server_manifest_and_fresh_proof(self):
        item = dict(name="zh_meet_f01", consent="consent_seed_aishell_20261216")
        self.catalog["uploaded_voices"] = [item]
        seed = self.path.parent / "voice-seeds" / "aishell" / "seeds.json"
        seed.parent.mkdir(parents=True)
        for data in ("not-json", "{}", json.dumps(dict(consent=item["consent"],
                voices=[dict(name=item["name"], status="failed")]))):
            seed.write_text(data)
            self.assertEqual((await self.check())["reason"], "voice_unverified")
        valid = json.dumps(dict(consent=item["consent"], voices=[dict(name=item["name"], status="ok")]))
        seed.write_text(valid)
        post, h = await self.ticket()
        seed.write_text(valid.replace("20261216", "20261217"))
        self.assertEqual((await self.submit(post))[0], 409)
        self.assertEqual((await self.check(h))["reason"], "voice_unverified")
        self.assert_idle()
        seed.write_text(valid)
        post, _ = await self.ticket()
        self.assertEqual((await self.submit(post))[0], 200)
        self.assertEqual(seed.read_text(), valid)
        self.assertEqual(self.runner.capture, "none")

    async def test_provider_reclassifies_voice_during_confirmation(self):
        post, h = await self.ticket()
        item = dict(name="zh_meet_f01", consent="consent_seed_aishell_7")
        self.catalog["uploaded_voices"] = [item]
        seed = self.path.parent / "voice-seeds" / "aishell" / "seeds.json"
        seed.parent.mkdir(parents=True)
        seed.write_text(json.dumps(dict(consent=item["consent"], voices=[dict(name=item["name"])])))
        self.assertEqual((await self.submit(post))[0], 409)
        self.assertEqual((await self.check(h))["reason"], "voice_unverified")
        self.assert_idle()

    def authorizations(self, *records):
        folder = self.path.parent / "voice-seeds"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / "owner-authorizations.json"
        path.write_text(json.dumps(dict(authorizations=list(records))))
        return path

    def authorization(self, **changes):
        record = dict(voice="zh_spark_yanglan", authorized_by="owner",
                      at="2026-12-18T00:00:00Z", reason="owner decision 2026-12-18",
                      scope="formal_host")
        record.update(changes)
        return record

    def audit_rows(self):
        if not self.audit_log.exists():
            return []
        return [json.loads(line) for line in
                self.audit_log.read_text(encoding="utf-8").splitlines()]

    async def test_owner_registered_uploaded_voice_opens_formally(self):
        name = "zh_spark_yanglan"
        self.catalog["uploaded_voices"] = [dict(name=name, consent="consent_v1_10")]
        self.authorizations(self.authorization())
        self.session.opt.REF_FILE = self.session.opt.programme_voice = name
        self.plan["stage_host"]["voice"] = name
        await self.save(1)
        self.params.update(plan_version="2", plan_sha256=digest(self.plan))
        with patch.object(api.logger, "warning") as warning:
            d = await self.check()
            self.assertTrue(d["ready"], d)
            warning.assert_any_call("[VOICE-AUTH] owner authorized voice=%s scope=%s by=%s at=%s",
                                    name, "formal_host", "owner", "2026-12-18T00:00:00Z")
        rows = self.audit_rows()
        self.assertGreaterEqual(len(rows), 1)
        self.assertEqual(rows[0]["voice"], name)
        post, _ = await self.ticket()
        status, result = await self.submit(post)
        self.assertEqual(status, 200, result)
        self.assertTrue(result["data"]["stage_confirmed"])
        self.assertEqual(self.runner.capture, "none")

    async def test_other_uploaded_voices_stay_restricted_without_their_own_record(self):
        self.catalog["uploaded_voices"] = [dict(name=name, consent="consent_v1_10")
            for name in ("zh_spark_yanglan", "yanwh", "zh_spark_nezha", "clone_x")]
        self.authorizations(self.authorization())
        self.assertEqual(api.voice_source(self.catalog, "zh_spark_yanglan"), "owner-authorization")
        for name in ("yanwh", "zh_spark_nezha", "clone_x"):
            with self.assertRaises(api.Refused) as raised:
                api.voice_source(self.catalog, name)
            self.assertEqual(str(raised.exception), "voice_restricted")
        for version, name in enumerate(("yanwh", "zh_spark_nezha"), 1):
            self.session.opt.REF_FILE = self.session.opt.programme_voice = name
            self.plan["stage_host"]["voice"] = name
            await self.save(version)
            self.params.update(plan_version=str(version + 1), plan_sha256=digest(self.plan))
            self.assertEqual((await self.check())["reason"], "voice_restricted")
        self.assert_idle()

    async def test_owner_registry_corrupt_incomplete_or_mismatched_never_grants(self):
        name = "zh_spark_yanglan"
        self.catalog["uploaded_voices"] = [dict(name=name, consent="consent_v1_10")]
        path = self.path.parent / "voice-seeds" / "owner-authorizations.json"
        path.parent.mkdir(parents=True)
        missing_voice = {k: v for k, v in self.authorization().items() if k != "voice"}
        cases = (None, "not-json", json.dumps({}), json.dumps(dict(authorizations="x")),
                 json.dumps(dict(authorizations=[{**self.authorization(), "voice": "zh_spark_other"}])),
                 json.dumps(dict(authorizations=[missing_voice])),
                 json.dumps(dict(authorizations=[self.authorization(scope="rehearsal")])),
                 json.dumps(dict(authorizations=[self.authorization(authorized_by="")])),
                 json.dumps(dict(authorizations=[self.authorization(reason="  ")])),
                 json.dumps(dict(authorizations=[self.authorization(at=None)])),
                 json.dumps(dict(authorizations=[self.authorization(at="not-a-date")])),
                 json.dumps(dict(authorizations=[self.authorization(), self.authorization()])))
        for data in cases:
            if data is None:
                path.unlink(missing_ok=True)
            else:
                path.write_text(data)
            with self.assertRaises(api.Refused) as raised:
                api.voice_source(self.catalog, name)
            self.assertEqual(str(raised.exception), "voice_restricted")
        path.unlink()
        path.mkdir()  # an unreadable path must never fail open
        with self.assertRaises(api.Refused):
            api.voice_source(self.catalog, name)
        path.rmdir()
        path.write_text(json.dumps(dict(authorizations=[self.authorization()])))
        self.assertEqual(api.voice_source(self.catalog, name), "owner-authorization")

    async def test_owner_authorization_audit_is_one_json_line_per_hit(self):
        name = "zh_spark_yanglan"
        self.catalog["uploaded_voices"] = [dict(name=name, consent="consent_v1_10")]
        self.authorizations(self.authorization())
        with patch.object(api.logger, "warning") as warning:
            for _ in range(2):
                self.assertEqual(api.voice_source(self.catalog, name), "owner-authorization")
        self.assertEqual(warning.call_count, 2)
        rows = self.audit_rows()
        self.assertEqual(len(rows), 2)
        for row in rows:
            self.assertEqual(set(row), {"voice", "authorized_by", "at", "reason", "scope",
                                        "ts", "pid"})
            self.assertEqual(row["voice"], name)
            self.assertEqual(row["scope"], "formal_host")
            self.assertEqual(row["authorized_by"], "owner")
            self.assertEqual(row["at"], "2026-12-18T00:00:00Z")
            self.assertEqual(row["reason"], "owner decision 2026-12-18")
            stamp = datetime.datetime.fromisoformat(row["ts"].replace("Z", "+00:00"))
            self.assertIsNotNone(stamp.tzinfo)
            self.assertLess(abs((datetime.datetime.now(datetime.timezone.utc)
                                 - stamp).total_seconds()), 60)
            self.assertIsInstance(row["pid"], int)
            self.assertGreater(row["pid"], 0)
            self.assertNotIn(str(self.path.parent), json.dumps(row, ensure_ascii=False))

    async def test_voice_without_owner_record_writes_no_audit_line(self):
        name = "zh_spark_yanglan"
        self.catalog["uploaded_voices"] = [dict(name=name, consent="consent_v1_10")]
        registry = self.path.parent / "voice-seeds" / "owner-authorizations.json"
        registry.parent.mkdir(parents=True, exist_ok=True)
        for data in (None, "not-json",
                     json.dumps(dict(authorizations=[self.authorization(scope="rehearsal")]))):
            if data is None:
                registry.unlink(missing_ok=True)
            else:
                registry.write_text(data)
            with self.assertRaises(api.Refused) as raised:
                api.voice_source(self.catalog, name)
            self.assertEqual(str(raised.exception), "voice_restricted")
        for other in ("yanwh", "zh_spark_nezha"):
            catalogue = dict(self.catalog,
                             uploaded_voices=[dict(name=other, consent="consent_v1_10")])
            with self.assertRaises(api.Refused) as raised:
                api.voice_source(catalogue, other)
            self.assertEqual(str(raised.exception), "voice_restricted")
        self.assertFalse(self.audit_log.exists())

    async def test_audit_write_failure_keeps_opening_and_warning(self):
        name = "zh_spark_yanglan"
        self.catalog["uploaded_voices"] = [dict(name=name, consent="consent_v1_10")]
        self.authorizations(self.authorization())
        # 用普通文件占住 logs/：mkdir 与 O_APPEND 必失败，不依赖 chmod 语义。
        self.audit_log.parent.write_text("not a directory")
        with patch.object(api.logger, "warning") as warning, \
                patch.object(api.logger, "error") as error:
            self.assertEqual(api.voice_source(self.catalog, name), "owner-authorization")
            warning.assert_called_once_with(
                "[VOICE-AUTH] owner authorized voice=%s scope=%s by=%s at=%s",
                name, "formal_host", "owner", "2026-12-18T00:00:00Z")
            self.assertEqual(error.call_count, 1)
            self.session.opt.REF_FILE = self.session.opt.programme_voice = name
            self.plan["stage_host"]["voice"] = name
            await self.save(1)
            self.params.update(plan_version="2", plan_sha256=digest(self.plan))
            post, _ = await self.ticket()
            status, result = await self.submit(post)
            self.assertEqual(status, 200, result)
            self.assertTrue(result["data"]["stage_confirmed"])
            self.assertGreaterEqual(warning.call_count, 2)
        self.assertEqual(self.runner.capture, "none")
        self.assertFalse(self.audit_log.exists())

    async def test_capability_payloads_unchanged_without_owner_registry(self):
        self.assertFalse((self.path.parent / "voice-seeds" / "owner-authorizations.json").exists())
        self.assertEqual(masked_digest(await self.check()), WEBRTC_CAPABILITY_SHA)
        self.state.set_stage_online(False)
        self.frame_source.observe(np.zeros((360, 640, 3), dtype=np.uint8))
        self.assertEqual(masked_digest(await self.check()), LOWBAND_CAPABILITY_SHA)
