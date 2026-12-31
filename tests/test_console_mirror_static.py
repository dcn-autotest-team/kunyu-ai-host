"""Static contract for the state-driven console program mirror and its gate inputs."""
import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class ConsoleMirrorStatic(unittest.TestCase):
    def test_console_uses_state_projection_not_a_second_stage_iframe(self):
        guide = (ROOT / "web/assets/js/director-guide.js").read_text(encoding="utf-8")
        mirror = (ROOT / "web/assets/js/director-mirror.js").read_text(encoding="utf-8")
        self.assertIn("director-mirror.js", guide)
        self.assertIn("KunyuDirectorMirror?.render", guide)
        self.assertNotIn("index.html?role=viewer", guide)
        self.assertNotIn("frame.id='guideLive'", guide)
        self.assertIn("./api/show/state", mirror)
        self.assertIn("caps.current", mirror)
        self.assertIn("./api/show/frame", mirror)
        self.assertIn("api/show/audio", mirror)
        for forbidden in ("new RTCPeerConnection", "'/offer'", "/api/rtc/viewer-leave",
                          "index.html?role=viewer", "sendBeacon"):
            self.assertNotIn(forbidden, mirror)
        # 预览必须独立于小泰渲染器与 ShowState 轮询，不写任何播控。
        self.assertIn("KunyuRehearsalWings", mirror)

    def test_stage_monitor_projection_code_removed(self):
        index = (ROOT / "web/index.html").read_text(encoding="utf-8")
        agent = (ROOT / "web/assets/js/show-agent.js").read_text(encoding="utf-8")
        self.assertNotIn("KUNYU_DIRECTOR_MONITOR", index)
        self.assertNotIn("kunyuDirectorMonitor", index)
        self.assertNotIn("director_monitor", index)
        self.assertNotIn("kunyuDirectorMonitor", agent)
        self.assertNotIn("isDirectorMonitor", agent)
        # 旧 URL 仍可声明 monitor=1，服务端据此不把只读页当接班候选。
        self.assertIn("monitor=1", agent)

    def test_stage_reports_live_caption_lifecycle(self):
        index = (ROOT / "web/index.html").read_text(encoding="utf-8")
        agent = (ROOT / "web/assets/js/show-agent.js").read_text(encoding="utf-8")
        self.assertIn("kunyu-stage-caption-live", index)
        self.assertIn("reportCaptionLive(true", index)
        self.assertIn("reportCaptionLive(false)", index)
        self.assertIn("caption_live", agent)
        self.assertIn("installCaptionLiveRelay", agent)

    def test_server_tracks_current_caption_and_pushes_projection(self):
        state = (ROOT / "server/show_state.py").read_text(encoding="utf-8")
        routes = (ROOT / "server/show_routes.py").read_text(encoding="utf-8")
        self.assertIn("_caption_current", state)
        self.assertIn("def set_caption_live", state)
        self.assertIn('"current": copy.deepcopy(self._caption_current)', state)
        self.assertIn("def update_stage_status(self, data: Any, now_ms: Optional[int] = None) -> bool",
                      state)
        self.assertIn("broadcast_viewer_state", routes)
        self.assertIn('kind == "caption_live"', routes)
        self.assertIn("STAGE_FRAME_MAX_AGE_MS", routes)

    def test_functional_baseline_matrix_and_gate_inputs_exist(self):
        baseline = json.loads((ROOT / "tests/baseline/20261224_console_mirror/functional.json").read_text(encoding="utf-8"))
        ids = {row["id"] for row in baseline["matrix"]}
        expected = {
            "live_preview_state_projection", "live_preview_no_second_stage",
            "live_caption_current_projects_and_clears", "caption_scope_and_visibility",
            "background_stage_preview_label", "live_stage_offline_no_onair",
            "bigscreen_and_scene_follow_state", "preview_audio_readonly_channel",
            "stage_caption_live_relay", "plain_viewer_unchanged",
            "kunyu_proxy_relative_paths", "kunyu_proxy_real_relay",
        }
        self.assertEqual(ids, expected)
        self.assertTrue((ROOT / "scripts/console_mirror_gate.py").is_file())

    def test_new_browser_modules_registered(self):
        manifest = (ROOT / "scripts/ci_browser_modules.txt").read_text(encoding="utf-8")
        for module in ("tests.test_console_live_mirror", "tests.test_stage_live_caption",
                       "tests.test_console_mirror_proxy"):
            self.assertIn(module, manifest)

    def test_static_and_dynamic_mirror_loader_share_versioned_url(self):
        console = (ROOT / "web/console-next.html").read_text(encoding="utf-8")
        guide = (ROOT / "web/assets/js/director-guide.js").read_text(encoding="utf-8")
        static = re.search(r"director-mirror\.js\?v=([A-Za-z0-9._-]+)", console)
        dynamic = re.search(r"director-mirror\.js\?v=([A-Za-z0-9._-]+)", guide)
        self.assertTrue(static and dynamic, "both mirror loaders must stay versioned")
        self.assertEqual(static.group(1), dynamic.group(1))
        for asset in ("a924-stage-presenter.js", "presentation-desk.js",
                      "director-guide.js", "studio-shell-v6.css"):
            self.assertRegex(console, re.escape(asset) + r"\?v=[A-Za-z0-9._-]+")
        index = (ROOT / "web/index.html").read_text(encoding="utf-8")
        self.assertRegex(index, r"a924-stage-presenter\.js\?v=[A-Za-z0-9._-]+")
        self.assertRegex(index, r"show-agent\.js\?v=[A-Za-z0-9._-]+")

if __name__ == "__main__":
    unittest.main()
