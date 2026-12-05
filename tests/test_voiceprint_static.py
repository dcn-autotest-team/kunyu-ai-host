"""Static wiring checks for the browser voiceprint identity layer."""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HOST_HTML = ROOT / "web" / "host.html"
VOICEPRINT_JS = ROOT / "web" / "assets" / "js" / "voiceprint.js"
ORT_JS = ROOT / "web" / "assets" / "vendor" / "ort" / "ort.min.js"
ORT_WASM = ROOT / "web" / "assets" / "vendor" / "ort" / "ort-wasm-simd-threaded.wasm"
MODEL = ROOT / "web" / "assets" / "models" / "campplus_cn_common.onnx"


class VoiceprintStaticTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = HOST_HTML.read_text(encoding="utf-8")
        cls.js = VOICEPRINT_JS.read_text(encoding="utf-8")

    def test_installer_script_exists(self):
        script = ROOT / "scripts" / "install-voiceprint-assets.sh"
        self.assertTrue(script.is_file(), script)
        self.assertIn("campplus", script.read_text(encoding="utf-8"))

    def test_assets_are_vendored(self):
        missing = [p for p in (ORT_JS, ORT_WASM, MODEL) if not p.is_file()]
        if missing:
            self.skipTest("run scripts/install-voiceprint-assets.sh: " + ", ".join(str(p) for p in missing))
        for path in (VOICEPRINT_JS, ORT_JS, ORT_WASM, MODEL):
            self.assertGreater(path.stat().st_size, 0, path)
        # 不依赖公网 CDN：会议内网客户端也能加载
        self.assertNotIn("cdn.jsdelivr.net", self.js)
        self.assertIn("/assets/vendor/ort/", self.js)
        self.assertIn("/assets/models/campplus_cn_common.onnx", self.js)

    def test_host_wires_voiceprint_to_transcript_and_audio(self):
        for needle in (
            '/assets/js/voiceprint.js',
            'openVoiceprintDrawer()',
            'vpObserveTranscript(',
            'vpPushPcm16k(res)',
            'function vpIdentifyEntry(',
            'function vpPatchSpeaker(',
            'function vpStartRecording(',
        ):
            self.assertIn(needle, self.html)
        # 先显示文字、后回填说话人：pending chip 不能永久挂在界面上
        self.assertIn("vpFinalizeSpeaker(item.key, vpFallbackSpeaker", self.html)
        self.assertIn("spk.className = 'kt-spk'", self.html)
        self.assertIn(".kt-spk.is-pending", self.html)

    def test_privacy_copy_is_present(self):
        self.assertIn("声纹仅保存在本机浏览器", self.html)
        self.assertIn("不上传", self.html)
        self.assertIn("已获得本人同意", self.html)


if __name__ == "__main__":
    unittest.main()
