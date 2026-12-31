"""At-most-once cue handoff with real SQLite, ShowState and the real host advancement method.
The stage receipt is injected; this suite does not claim a physical display or speakers.
"""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from host.brain import MeetingHost
from host.minutes import director as db, store
from server import meeting_session as session
from server.rundown_advance import transition
from server.show_state import ShowState, ShowCommandError


class Stage:
    stage_ws = object()
    media_key = "stage-incarnation"

    def __init__(self):
        self.received = []
        self.on_receipt = None
        self.ack = True

    def online(self):
        return True

    async def push_confirmed_output(self, state):
        self.received.append(state)
        if self.on_receipt:
            self.on_receipt()
        return dict(delivered=True, acked=self.ack, error=None)


class CueHandoff(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.path = root / "minutes.db"
        self.key = "run1"
        store.touch_meeting(self.key, "same-client", db_path=self.path)
        cue = lambda key, minutes=3: dict(id=key, title="同名环节", kind="human", minutes=minutes,
                                         content="串词" + key, owner="", backup="")
        self.cues = [cue("a"), cue("unused", 0), cue("b"), cue("c")]
        self.plan = {"schema": "kunyu-kickoff-plan/1", "cues": self.cues}
        # Exercise the actual queue but never start a transport worker or contact a live service.
        with patch("threading.Thread.start"), patch("host.brain.get_provider", None), patch("host.brain.MinutesEngine", None):
            self.brain = MeetingHost("test", event={"rundown_id": "plan1"},
                                     agenda=[x for x in self.cues if x["minutes"]])
        self.brain.state = "discussing"
        self.brain._kb_prefetch_async = lambda: None
        self.brain._minutes_flush = lambda *a: None
        self.brain.snapshot_state_soon = lambda: None
        self.ctx = self.brain, self.path, self.key
        self.patcher = patch.object(session, "live_context", side_effect=lambda: self.ctx)
        self.patcher.start()
        self.addCleanup(self.patcher.stop)
        self.state = ShowState(state_path=str(root/"show"), audit_path=str(root/"audit"))
        self.stage = Stage()
        self.state.set_stage_online(True, page="index.html")
        grant = await self.state.execute(dict(command_id="lease", actor="director", action="lease_acquire"))
        self.p = dict(meeting_key=self.key, rundown_id="plan1", plan_version=1,
                      from_cue_id="a", to_cue_id="b", expected_revision=grant["revision"],
                      lease_id=grant["lease_id"])
        self.save(0)
        self.root = root

    def save(self, version):
        db.save_plan(self.path, self.key, version, "plan1", db.clean_plan(self.plan),
                     still_authorized=lambda: True)

    async def go(self, **changes):
        return await transition(self.ctx, self.state, self.stage, {**self.p, **changes})

    async def test_accepted_only_once_and_replay_after_phase_checkpoint(self):
        result = await self.go()
        self.assertTrue(result["advanced"] and result["stage_confirmed"])
        self.assertEqual(self.stage.received[-1]["program"]["scene"], "avatar_live")
        self.assertEqual(self.brain.current, 1)
        self.assertEqual(self.brain._say_queue.get_nowait()[0], "串词b")
        self.assertEqual(self.stage.received[-1]["program"]["data"]["cue_id"], "b")
        db.write_phase(self.path, self.key, {"current": 1})
        self.assertEqual(db.read(self.path, self.key)["phase"], {"current": 1})
        self.assertEqual(await self.go(), result)
        self.assertTrue(self.brain._say_queue.empty())
        self.assertEqual(len(self.stage.received), 1)
        self.stage.media_key = "replacement-stage"
        with self.assertRaises(ShowCommandError):
            await self.go()
        self.assertTrue(self.brain._say_queue.empty())

    async def test_template_reaches_stage_with_cue_binding_through_sqlite(self):
        # 有台词的环节现在直接上小泰；标题卡模板只用于无台词的空白过渡环节。
        self.cues[2]["content"] = ""
        self.cues[2]["titleStyle"] = "summit"
        self.save(1)
        await self.go(plan_version=2)
        program = self.stage.received[-1]["program"]
        self.assertEqual(program["scene"], "lower_third")
        self.assertEqual(program["data"], dict(name="同名环节", title="", note="kunyu:title-card",
                                              cue_id="b", rundown_id="plan1", titleStyle="summit"))

    async def test_no_custom_css_or_guest_title_leaks_and_presenter_stays_live(self):
        for style in ("classic", "", "constructor", "url(x)", {}, ["summit"], None):
            with self.subTest(style=style):
                self.cues[2]["titleStyle"] = style
                with self.assertRaises(ValueError):
                    db.clean_plan(self.plan)
                clean = self.state._safe_scene_data("lower_third",
                    dict(note="kunyu:title-card", titleStyle=style))
                self.assertNotIn("titleStyle", clean)
        guest = self.state._safe_scene_data("lower_third", dict(name="嘉宾", titleStyle="summit"))
        self.assertEqual(guest, {"name": "嘉宾"})
        self.cues[2].update(kind="fixed", titleStyle="spotlight")
        self.save(1)
        await self.go(plan_version=2)
        program = self.stage.received[-1]["program"]
        self.assertEqual(program["scene"], "avatar_live")
        self.assertNotIn("titleStyle", program["data"])

    async def test_lost_stage_ack_no_speech_no_advance_no_automatic_retry(self):
        self.stage.ack = False
        with self.assertRaises(ShowCommandError):
            await self.go()
        with self.assertRaises(ShowCommandError):
            await self.go()
        self.assertEqual(len(self.stage.received), 1)
        self.assertEqual(self.brain.current, 0)
        self.assertTrue(self.brain._say_queue.empty())

    async def test_same_titles_other_host_rundown_other_meeting_and_skip_denied(self):
        for changes in [dict(lease_id="wrong"), dict(meeting_key="new"), dict(plan_version=2),
                        dict(to_cue_id="c"), dict(expected_revision=50)]:
            with self.subTest(changes=changes), self.assertRaises(ShowCommandError):
                await self.go(**changes)
        self.brain.event["rundown_id"] = "other"
        with self.assertRaises(ShowCommandError):
            await self.go()
        self.brain.event["rundown_id"] = "plan1"
        self.brain.agenda[0].pop("id")
        with self.assertRaises(ShowCommandError):
            await self.go()
        self.assertFalse(self.stage.received)

    async def test_pause_or_host_only_never_takes(self):
        self.brain._standby = True
        with self.assertRaises(ShowCommandError):
            await self.go()
        self.brain._standby = False
        self.state.set_stage_online(True, page="host.html")
        with self.assertRaises(ShowCommandError):
            await self.go()
        self.assertFalse(self.stage.received)

    async def test_lease_loss_during_ack_never_advances(self):
        self.stage.on_receipt = lambda: self.state._lease.update(expires_at=0)
        with self.assertRaises(ShowCommandError):
            await self.go()
        self.assertEqual(self.brain.current, 0)
        self.assertTrue(self.brain._say_queue.empty())

    async def test_concurrent_plan_edit_fails_closed_after_receipt(self):
        self.stage.on_receipt = lambda: self.save(1)
        with self.assertRaises(ShowCommandError) as error:
            await self.go()
        self.assertEqual(error.exception.data, {"stage_confirmed": True, "advanced": False})
        self.assertEqual(self.brain.current, 0)

    async def test_panic_during_receipt_is_never_rewound(self):
        stage = self.stage
        async def receipt(snap):
            stage.received.append(snap)
            await self.state.execute(dict(action="panic", args={}, expected_revision=snap["revision"],
                                          lease_id=self.p["lease_id"], command_id="panic"))
            return dict(delivered=True, acked=True, error=None)
        stage.push_confirmed_output = receipt
        with self.assertRaises(ShowCommandError):
            await self.go()
        self.assertEqual(self.state.snapshot()["program"]["scene"], "holding")
        self.assertTrue(self.state.snapshot()["audio"]["muted"])
        self.assertEqual(self.brain.current, 0)
        self.assertTrue(self.brain._say_queue.empty())

    async def test_pending_reservation_never_replays_even_after_refresh(self):
        with patch.object(self.brain, "advance", side_effect=RuntimeError("crash after reservation")):
            with self.assertRaises(RuntimeError):
                await self.go()
        db.write_phase(self.path, self.key, {"current": 0})
        with self.assertRaises(ShowCommandError):
            await self.go(expected_revision=self.state.snapshot()["revision"])
        self.assertEqual(len(self.stage.received), 1)
        self.assertTrue(self.brain._say_queue.empty())

    async def test_real_deck_ref_and_start_page_in_single_confirmed_revision(self):
        deck = "a" * 32
        where = self.root / "deck" / deck
        where.mkdir(parents=True)
        (where/"meta.json").write_text(json.dumps({"pages": 3}))
        self.cues[2]["titleStyle"] = "summit"
        self.cues[2]["deck"] = dict(id=deck, title="讲义", pages=3, startPage=2)
        self.save(1)
        with patch("server.deck_routes.ROOT", where.parent):
            with self.assertRaises(ShowCommandError):
                await self.go(plan_version=2)
            self.assertFalse(self.stage.received)
            (where/"2.jpg").write_bytes(b"fixture; primary decoding is tested separately")
            await self.go(plan_version=2)
        self.assertNotIn("titleStyle", self.stage.received[0]["program"]["data"])
        view = db.program_view(self.stage.received[0])
        self.assertEqual((view["deck_id"], view["page"], view["cue_id"]), (deck, 2, "b"))
        self.assertEqual(len(self.stage.received), 1)
        self.assertEqual(self.brain.current, 1)

    async def test_normal_cue_keeps_programme_voice_for_speech_and_stage(self):
        self.brain.base_voice = "zh_xt_f_doubao"
        self.save(1)
        await self.go(plan_version=2)
        snap = self.stage.received[-1]
        self.assertEqual(snap["voice"], "zh_xt_f_doubao")
        self.assertEqual(snap["voice_theme"], "female")
        self.assertEqual(snap["display"]["voice"], "zh_xt_f_doubao")
        entry = self.brain._say_queue.get_nowait()
        self.assertEqual(entry.voice, "zh_xt_f_doubao")
        self.assertEqual(self.brain.current_voice(), "zh_xt_f_doubao")

    async def test_award_cue_resolves_male_voice_and_switches_stage_theme(self):
        self.brain.base_voice = "zh_xt_f_doubao"
        self.cues[2]["title"] = "年度颁奖环节"
        self.cues[2]["kind"] = "fixed"
        self.save(1)
        catalogue = {"voices": ["zh_xt_f_doubao", "zh_xt_m_yunyang"], "uploaded_voices": []}
        async def catalogue_for(_base):
            return catalogue
        with patch("server.programme_routes._voice_catalogue", catalogue_for), \
                patch.dict(os.environ, TTS_SERVER="http://tts.invalid"):
            await self.go(plan_version=2)
        snap = self.stage.received[-1]
        self.assertEqual(snap["voice"], "zh_xt_m_yunyang")
        self.assertEqual(snap["voice_theme"], "male")
        self.assertEqual(snap["display"]["voice"], "zh_xt_m_yunyang")
        self.assertEqual(snap["display"]["voice_theme"], "male")
        entry = self.brain._say_queue.get_nowait()
        self.assertEqual(entry.voice, "zh_xt_m_yunyang")
        self.assertEqual(self.brain.current_voice(), "zh_xt_m_yunyang")

    async def test_tts_outage_during_voice_check_reports_dependency_failure(self):
        self.cues[2]["voice"] = "zh_xt_f_doubao"
        self.save(1)
        from server import programme_routes

        async def fail(_base):
            raise programme_routes.VoiceCatalogueUnavailable("unreachable", "connection refused")

        with patch.object(programme_routes, "_voice_catalogue", fail), \
                patch.dict(os.environ, TTS_SERVER="http://tts.invalid"):
            with self.assertRaises(ShowCommandError) as error:
                await self.go(plan_version=2)
        self.assertEqual(error.exception.code, "voice_service_unavailable")
        self.assertFalse(self.stage.received)
        self.assertEqual(self.brain.current, 0)
        self.assertTrue(self.brain._say_queue.empty())

    async def test_explicit_unknown_voice_is_refused_without_stage_or_speech(self):
        self.brain.base_voice = "zh_xt_f_doubao"
        self.cues[2]["voice"] = "evil_voice"
        self.save(1)
        catalogue = {"voices": ["zh_xt_f_doubao"], "uploaded_voices": []}
        async def catalogue_for(_base):
            return catalogue
        with patch("server.programme_routes._voice_catalogue", catalogue_for), \
                patch.dict(os.environ, TTS_SERVER="http://tts.invalid"):
            with self.assertRaises(ShowCommandError) as error:
                await self.go(plan_version=2)
        self.assertEqual(error.exception.code, "voice_unverified")
        self.assertFalse(self.stage.received)
        self.assertEqual(self.brain.current, 0)
        self.assertTrue(self.brain._say_queue.empty())

    async def test_private_preview_change_during_receipt_does_not_reject_confirmed_take(self):
        stage = self.stage
        async def receipt(snap):
            stage.received.append(snap)
            preview = await self.state.execute({
                "action": "preview_set", "args": {"scene": "holding", "data": {"title": "待播预览"}},
                "expected_revision": snap["revision"], "lease_id": self.p["lease_id"],
                "command_id": "preview-during-ack",
            })
            self.assertGreater(preview["revision"], snap["revision"])
            return dict(delivered=True, acked=True, error=None)
        stage.push_confirmed_output = receipt
        result = await self.go()
        self.assertTrue(result["advanced"] and result["stage_confirmed"])
        self.assertEqual(self.brain.current, 1)
        snap = self.state.snapshot()
        self.assertEqual(snap["program"]["data"]["cue_id"], "b")
        self.assertEqual(snap["preview"]["data"]["title"], "待播预览")
        self.assertEqual(len(self.stage.received), 1)

    async def test_private_preview_change_still_rolls_back_unconfirmed_take(self):
        stage = self.stage
        async def receipt(snap):
            stage.received.append(snap)
            await self.state.execute({
                "action": "preview_set", "args": {"scene": "holding", "data": {"title": "待播预览"}},
                "expected_revision": snap["revision"], "lease_id": self.p["lease_id"],
                "command_id": "preview-during-missing-ack",
            })
            return dict(delivered=True, acked=False, error="timeout")
        stage.push_confirmed_output = receipt
        with self.assertRaises(ShowCommandError):
            await self.go()
        snap = self.state.snapshot()
        self.assertNotEqual((snap["program"].get("data") or {}).get("cue_id"), "b")
        self.assertEqual(snap["preview"]["data"]["title"], "待播预览")
        self.assertEqual(self.brain.current, 0)
        self.assertTrue(self.brain._say_queue.empty())
