"""Static guards for the venue soundcheck page (no WebRTC session)."""
import re
import unittest
from pathlib import Path

SOUNDCHECK = Path(__file__).resolve().parents[1] / "event_host" / "web" / "soundcheck.html"


class SoundcheckStaticTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = SOUNDCHECK.read_text(encoding="utf-8")
        scripts = re.findall(r"<script[^>]*>(.*?)</script>", cls.html, re.S)
        cls.script = "\n".join(scripts)

    def test_required_controls_exist(self):
        for element_id in ("device", "meter", "btnStart", "btnStop", "btnRecord",
                           "btnPlay", "btnDownload", "btnTone", "db", "peak"):
            self.assertIn(f'id="{element_id}"', self.html, element_id)

    def test_uses_browser_microphone_and_recorder(self):
        self.assertIn("getUserMedia", self.script)
        self.assertIn("AudioContext", self.script)
        self.assertIn("MediaRecorder", self.script)
        self.assertIn("createAnalyser", self.script)

    def test_does_not_start_a_host_meeting_or_webrtc(self):
        for forbidden in ("/offer", "/api/host/start", "/api/host/audio",
                          "/api/host/rebind", "RTCPeerConnection"):
            self.assertNotIn(forbidden, self.script, forbidden)

    def test_mentions_secure_context_and_no_server_storage(self):
        self.assertIn("isSecureContext", self.script)
        self.assertIn("不保存音频到服务器", self.html)


if __name__ == "__main__":
    unittest.main()
