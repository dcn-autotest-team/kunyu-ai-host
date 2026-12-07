"""Static contract for the multi-viewer browser client.

These are deliberately cheap string/contract tests: the real browser behavior
is covered by tests/tools/viewer_multiplex_soak.py against an isolated app.
They pin the wiring that is easy to lose in a page refactor:
- every offer carries a stable viewer_id + role;
- a failed connect must not erase the resume credential;
- pagehide reports viewer leave without closing other screens;
- audio owner messages are consumed instead of treated as captions.
"""
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]


class MultiViewerClientContractTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.index = (ROOT / "web/index.html").read_text(encoding="utf-8")
        cls.host = (ROOT / "web/host.html").read_text(encoding="utf-8")
        cls.agent = (ROOT / "web/assets/js/show-agent.js").read_text(encoding="utf-8")

    def test_index_offer_carries_viewer_identity_and_stage_role(self):
        self.assertIn("stageViewerId()", self.index)
        self.assertIn("body.viewer_id = tabViewerId", self.index)
        self.assertIn("role: 'stage'", self.index)
        self.assertIn("const SS_VIEWER_ID = 'kunyu_viewer_id_v1'", self.index)

    def test_host_offer_carries_viewer_identity_and_host_role(self):
        self.assertIn("stageViewerId()", self.host)
        self.assertIn("offerBody.viewer_id = tabViewerId", self.host)
        self.assertIn("role: 'host'", self.host)
        self.assertIn("const SS_VIEWER_ID = 'kunyu_viewer_id_v1'", self.host)

    def test_connect_failure_keeps_resume_credential(self):
        for page in (self.index, self.host):
            self.assertIn("function rememberStageSession(sid)", page)
            self.assertIn("if (!sid) return;", page)
            self.assertIn("function forgetStageSession()", page)

    def test_pagehide_leave_is_viewer_scoped(self):
        for page in (self.index, self.host):
            self.assertIn("/api/rtc/viewer-leave", page)
            self.assertIn("viewer_id: stageViewerId()", page)
            self.assertIn("navigator.sendBeacon", page)

    def test_audio_owner_is_not_rendered_as_a_caption(self):
        self.assertIn("data.type === 'viewer_state'", self.index)
        self.assertIn("d.type === 'viewer_state'", self.host)
        for page in (self.index, self.host):
            self.assertIn("audio_owner", page)
        self.assertIn("window.__kunyuViewerAudio", self.index)
        self.assertIn("window.__kunyuViewerAudio", self.agent)
        self.assertIn("server_muted", self.agent)


if __name__ == "__main__":
    unittest.main()
