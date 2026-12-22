"""Per-cue host voice resolution and theme metadata (no live TTS or hardware)."""
import tempfile
import unittest
from pathlib import Path

from server import cue_voice
from server.show_state import ShowState


class CueVoiceRules(unittest.TestCase):
    def test_programme_default_is_female_and_normal_cues_keep_it(self):
        self.assertEqual(cue_voice.voice_theme("zh_xt_f_doubao"), "female")
        self.assertEqual(cue_voice.voice_theme("zh_xt_m_yunyang"), "male")
        self.assertEqual(cue_voice.voice_theme("zh_meet_m01"), "male")
        self.assertEqual(
            cue_voice.resolve_cue_voice({"title": "领导致辞"}, "zh_xt_f_doubao"),
            "zh_xt_f_doubao")

    def test_award_title_uses_male_voice_when_catalogue_allows_it(self):
        names = {"zh_xt_f_doubao", "zh_xt_m_yunyang"}
        self.assertEqual(
            cue_voice.resolve_cue_voice({"title": "年度颁奖环节"}, "zh_xt_f_doubao",
                                        available=names, check=lambda v: "preset"),
            "zh_xt_m_yunyang")
        self.assertEqual(cue_voice.voice_theme("zh_xt_m_yunyang"), "male")

    def test_award_falls_back_when_male_is_missing_or_refused(self):
        def refused(voice):
            raise cue_voice.CueVoiceError("voice_restricted")
        self.assertEqual(
            cue_voice.resolve_cue_voice({"title": "颁奖"}, "zh_xt_f_doubao",
                                        available={"zh_xt_f_doubao"}, check=lambda v: None),
            "zh_xt_f_doubao")
        self.assertEqual(
            cue_voice.resolve_cue_voice({"title": "颁奖"}, "zh_xt_f_doubao",
                                        available={"zh_xt_f_doubao", "zh_xt_m_yunyang"},
                                        check=refused),
            "zh_xt_f_doubao")

    def test_plan_resolution_uses_catalogue_and_consent_checks(self):
        from server import rundown_start
        catalogue = {"voices": ["zh_xt_f_doubao", "zh_xt_m_yunyang"], "uploaded_voices": []}
        agenda = [{"title": "开场"}, {"title": "颁奖环节"}]
        rundown_start.resolve_plan_voices(catalogue, agenda, "zh_xt_f_doubao")
        self.assertEqual([item["voice"] for item in agenda],
                         ["zh_xt_f_doubao", "zh_xt_m_yunyang"])
        restricted = {"voices": [], "uploaded_voices": [
            {"name": "clone_x", "consent": "consent_v1_10"}]}
        with self.assertRaises(cue_voice.CueVoiceError) as raised:
            rundown_start.resolve_plan_voices(restricted, [{"title": "分享", "voice": "clone_x"}],
                                              "zh_xt_f_doubao")
        self.assertEqual(raised.exception.reason, "voice_restricted")

    def test_explicit_voice_wins_and_must_pass_the_catalogue_check(self):
        seen = []
        def check(voice):
            seen.append(voice)
            if voice == "zh_spark_yanglan":
                raise cue_voice.CueVoiceError("voice_restricted")
        self.assertEqual(
            cue_voice.resolve_cue_voice({"title": "颁奖", "voice": "zh_meet_f01"},
                                        "zh_xt_f_doubao", check=check),
            "zh_meet_f01")
        self.assertEqual(seen, ["zh_meet_f01"])
        with self.assertRaises(cue_voice.CueVoiceError) as raised:
            cue_voice.resolve_cue_voice({"title": "颁奖", "voice": "zh_spark_yanglan"},
                                        "zh_xt_f_doubao", check=check)
        self.assertEqual(raised.exception.reason, "voice_restricted")

    def test_malformed_explicit_voice_is_rejected_not_silently_dropped(self):
        for bad in ("bad voice", "default", "x", "a" * 65, "../x"):
            with self.subTest(bad=bad), self.assertRaises(cue_voice.CueVoiceError):
                cue_voice.resolve_cue_voice({"title": "分享", "voice": bad},
                                            "zh_xt_f_doubao", check=lambda v: None)


class StateVoiceSnapshot(unittest.IsolatedAsyncioTestCase):
    async def test_snapshot_exposes_effective_voice_and_theme(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "state.json"
            state = ShowState(state_path=str(path), audit_path="")
            self.assertEqual(state.snapshot()["voice"], "")
            self.assertEqual(state.snapshot()["voice_theme"], "female")
            state.set_host_voice("zh_xt_m_yunyang")
            snap = state.snapshot()
            self.assertEqual(snap["voice"], "zh_xt_m_yunyang")
            self.assertEqual(snap["voice_theme"], "male")
            self.assertEqual(snap["display"]["voice"], "zh_xt_m_yunyang")
            self.assertEqual(snap["display"]["voice_theme"], "male")
            restored = ShowState(state_path=str(path), audit_path="")
            self.assertEqual(restored.snapshot()["voice"], "zh_xt_m_yunyang")
            self.assertEqual(restored.snapshot()["display"]["voice_theme"], "male")
            state.set_host_voice("")
            self.assertEqual(state.snapshot()["voice"], "")
            self.assertEqual(state.snapshot()["voice_theme"], "female")
