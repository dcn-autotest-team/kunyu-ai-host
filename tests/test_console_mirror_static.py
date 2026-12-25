"""Static contract for the console live-mirror preview and its gate inputs."""
import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class ConsoleMirrorStatic(unittest.TestCase):
    def test_console_uses_relative_viewer_monitor_src(self):
        src = (ROOT / "web/assets/js/director-guide.js").read_text(encoding="utf-8")
        self.assertIn("./index.html?role=viewer&director_monitor=1", src)
        self.assertIn("live_mirror", src)
        self.assertNotIn("'/index.html?role=viewer", src)

    def test_monitor_mode_stays_read_only_and_visible_only(self):
        src = (ROOT / "web/assets/js/director-guide.js").read_text(encoding="utf-8")
        self.assertIn("function liveMirrorEligible", src)
        self.assertIn("document.getElementById('localStage')", src)
        self.assertIn("document.hidden", src)
        self.assertIn("source!=='kunyu-monitor'", src)

    def test_stage_monitor_mode_guards_fullscreen_and_window_name(self):
        index = (ROOT / "web/index.html").read_text(encoding="utf-8")
        agent = (ROOT / "web/assets/js/show-agent.js").read_text(encoding="utf-8")
        self.assertIn("window.KUNYU_DIRECTOR_MONITOR", index)
        self.assertIn("director_monitor", index)
        self.assertIn("director_monitor", agent)
        self.assertIn("isDirectorMonitor", agent)
        self.assertIn("stage.bigscreen", agent)
        # Monitor iframe must not register the stage window name for window.open.
        self.assertIn("q0.get('director_monitor')==='1'", index)

    def test_monitor_audio_is_hard_muted_by_default_until_parent_toggle(self):
        index = (ROOT / "web/index.html").read_text(encoding="utf-8")
        guide = (ROOT / "web/assets/js/director-guide.js").read_text(encoding="utf-8")
        self.assertIn("monitorAudioOverride", index)
        self.assertIn("if (window.KUNYU_DIRECTOR_MONITOR) return !monitorAudioOverride", index)
        self.assertIn("if (window.KUNYU_DIRECTOR_MONITOR) return; // 只能由编导台父页 postMessage 打开", index)
        self.assertIn("type:'monitor-audio'", guide)
        self.assertIn("source:'kunyu-director'", guide)
        self.assertIn("guideLiveAudio", guide)
        self.assertIn("开启预览声音", guide)

    def test_stage_opening_clears_inherited_console_viewer_id(self):
        # window.open copies sessionStorage; stage would share the console
        # preview iframe's viewer_id and a display refresh would evict the
        # stage RTC peer (frozen picture / no sound). New stage windows must
        # drop the inherited ID before navigation.
        src = (ROOT / "web/assets/js/director-audience-opening.js").read_text(encoding="utf-8")
        self.assertIn("removeItem('kunyu_viewer_id_v1')", src)

    def test_preopening_reconnects_stage_media_in_place_and_resumes_audio(self):
        # Reloading the stage tab drops autoplay activation and leaves #audio
        # paused; the next start click reports “大屏声音尚未播放”. Reconnect
        # media in place and let the console start gesture resume stage audio.
        opening = (ROOT / "web/assets/js/director-audience-opening.js").read_text(encoding="utf-8")
        guide = (ROOT / "web/assets/js/director-guide.js").read_text(encoding="utf-8")
        index = (ROOT / "web/index.html").read_text(encoding="utf-8")
        self.assertIn("win.kunyuReconnectStageMedia||win.start", opening)
        self.assertIn("reconnect.call(win)", opening)
        self.assertIn("function tryResumeStageAudio(target)", guide)
        self.assertIn("tryResumeStageAudio(target)", guide)
        self.assertIn("window.kunyuResumeStageAudio = resumeStageAudio", index)
        self.assertIn("window.kunyuReconnectStageMedia = function () { return start(); }", index)
        self.assertIn("window.addEventListener('pointerdown', () => { resumeStageAudio(); }, true)", index)
        self.assertIn("window.addEventListener('keydown', () => { resumeStageAudio(); }, true)", index)

    def test_viewer_peers_use_latest_frame_video_to_avoid_queue_lag(self):
        src = (ROOT / "server/rtc_manager.py").read_text(encoding="utf-8")
        self.assertIn('viewer = self._viewer_roles.get(pc) == "viewer"', src)
        self.assertIn("relay.subscribe(player.video, buffered=latest)", src)
        self.assertIn("relay.subscribe(player.audio, buffered=latest)", src)

    def test_show_state_exposes_stage_bigscreen(self):
        src = (ROOT / "server/show_state.py").read_text(encoding="utf-8")
        self.assertIn("_stage_bigscreen", src)
        self.assertIn('"bigscreen": self._stage_bigscreen if online and not stale else None', src)

    def test_functional_baseline_matrix_and_gate_inputs_exist(self):
        baseline = json.loads((ROOT / "tests/baseline/20261224_console_mirror/functional.json").read_text(encoding="utf-8"))
        ids = {row["id"] for row in baseline["matrix"]}
        expected = {
            "live_stage_online_real_monitor", "live_deck_hides_private_pager",
            "live_stage_offline_fallback_label", "stage_offline_teardown",
            "local_stage_no_second_viewer", "rollback_live_mirror_disable",
            "monitor_follows_stage_bigscreen", "monitor_projects_captions",
            "monitor_postmessage_ready", "monitor_no_fullscreen_no_stage_slot",
            "plain_viewer_unchanged", "kunyu_proxy_relative_paths",
            "kunyu_proxy_real_relay",
            "preview_audio_button_toggle", "monitor_audio_parent_toggle",
            "viewer_unbuffered_latest_frame",
        }
        self.assertEqual(ids, expected)
        self.assertTrue((ROOT / "scripts/console_mirror_gate.py").is_file())

    def test_new_browser_modules_registered(self):
        manifest = (ROOT / "scripts/ci_browser_modules.txt").read_text(encoding="utf-8")
        for module in ("tests.test_console_live_mirror", "tests.test_stage_monitor_mode", "tests.test_console_mirror_proxy"):
            self.assertIn(module, manifest)


if __name__ == "__main__":
    unittest.main()
