"""scripts/seed_voices_8002.py 的离线回归。

用一个本地假 8002（http.server）验证“只注册缺失音色”的自愈逻辑，不接触生产：
- 全部已存在时不发 POST；
- 只补缺失的音色，退役音色即使出现在 seed 元数据里也不恢复；
- config.yaml 的 REF_FILE 不在库里时必须返回非 0；
- vLLM-Omni 的「HTTP 200 + {"error": ...}」要当成失败。
"""
import importlib.util
import json
import re
import tempfile
import threading
import unittest
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "seed_voices_8002.py"
SPEC = importlib.util.spec_from_file_location("seed_voices_8002", SCRIPT)
seed = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(seed)


def write_wav(path: Path) -> None:
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(16000)
        handle.writeframes(b"\x00\x00" * 1600)


class FakeTts:
    """最小的 /v1/audio/voices 假服务，记录收到的 POST。"""

    def __init__(self, voices):
        self.voices = set(voices)
        self.posted = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _json(self, payload, status=200):
                body = json.dumps(payload).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                names = sorted(outer.voices)
                self._json({"voices": names, "uploaded_voices": [{"name": n} for n in names]})

            def do_POST(self):
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                match = re.search(rb'name="name"\r\n\r\n([^\r\n]+)\r\n', raw)
                name = match.group(1).decode("utf-8") if match else ""
                outer.posted.append(name)
                if name.startswith("bad"):
                    self._json({"error": {"message": "Could not decode audio file", "code": 400}})
                    return
                outer.voices.add(name)
                self._json({"success": True, "voice": {"name": name}})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class SeedVoices8002Test(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="seed-voices-test-"))
        (self.tmp / "refs").mkdir()
        write_wav(self.tmp / "refs" / "zh_fleurs_f01.wav")
        write_wav(self.tmp / "refs" / "zh_meet_f03.wav")
        write_wav(self.tmp / "refs" / "zh_female_ref1.wav")
        (self.tmp / "seeds.json").write_text(json.dumps({
            "consent": "consent_seed_fleurs_test",
            "voices": [{"name": "zh_fleurs_f01", "ref_wav": "refs/zh_fleurs_f01.wav",
                        "transcript": "起初，他被送往医院。", "description": "FLEURS 女声 01 · 清亮"},
                       {"name": "zh_female_ref1", "ref_wav": "refs/zh_female_ref1.wav",
                        "transcript": "然而在这方面申根区有点像一个国家。", "description": "种子女声·纯中文"}],
        }), encoding="utf-8")
        (self.tmp / "user").mkdir()
        write_wav(self.tmp / "user" / "zh_meet_f03.wav")
        (self.tmp / "user" / "manifest.json").write_text(json.dumps([
            {"name": "zh_meet_f03", "ref": "zh_meet_f03.wav", "ref_text": "干净一点儿的环境。",
             "consent": "consent_user_test", "description": "会议实录女声 03 · 沉稳"}]), encoding="utf-8")
        self.config = self.tmp / "config.yaml"
        self.config.write_text("tts: omnitts\nREF_FILE: 'zh_meet_f03'\n", encoding="utf-8")

    def tearDown(self):
        for path in sorted(self.tmp.rglob("*"), reverse=True):
            path.unlink() if path.is_file() else path.rmdir()
        self.tmp.rmdir()

    def run_seed(self, fake, *extra):
        argv = ["--api-url", fake.url, "--data-dir", str(self.tmp), "--config", str(self.config)]
        return seed.main(argv + list(extra))

    def test_collect_skips_nothing_but_lists_all_sources(self):
        expected = seed.collect_expected(self.tmp)
        self.assertEqual(set(expected), {"zh_fleurs_f01", "zh_female_ref1", "zh_meet_f03"})
        self.assertEqual(expected["zh_fleurs_f01"]["ref_text"], "起初，他被送往医院。")
        self.assertEqual(expected["zh_meet_f03"]["description"], "会议实录女声 03 · 沉稳")
        self.assertTrue(Path(expected["zh_meet_f03"]["ref"]).is_file())

    def test_top_level_manifest_is_discovered(self):
        top = self.tmp / "manifest.json"
        top.write_text(json.dumps([{"name": "zh_top", "ref": "refs/zh_meet_f03.wav", "ref_text": "x"}]),
                       encoding="utf-8")
        self.assertIn("zh_top", seed.collect_expected(self.tmp))

    def test_user_clone_manifest_is_discovered_with_consent(self):
        clone = self.tmp / "user-clones" / "manifest.json"
        clone.parent.mkdir(parents=True, exist_ok=True)
        clone.write_text(json.dumps({"voices": [{
            "name": "yanwh", "ref": "refs/yanwh.wav", "ref_text": "大家好。",
            "consent": "consent_v1_test", "description": "男声 · 活力",
        }]}), encoding="utf-8")
        expected = seed.collect_expected(self.tmp)
        self.assertEqual(expected["yanwh"]["consent"], "consent_v1_test")
        self.assertEqual(expected["yanwh"]["description"], "男声 · 活力")
        # 缺失的可选顶层 manifest 不应产生 WARN（由 collect_expected 静默跳过）。
        self.assertFalse((self.tmp / "manifest.json").exists())

    def test_parse_ref_file_strips_quotes_and_comments(self):
        self.assertEqual(seed.parse_ref_file(self.config), "zh_meet_f03")
        self.config.write_text("REF_FILE: zh_meet_m02  # 默认\n", encoding="utf-8")
        self.assertEqual(seed.parse_ref_file(self.config), "zh_meet_m02")

    def test_complete_library_posts_nothing(self):
        fake = FakeTts(["zh_fleurs_f01", "zh_meet_f03"])
        try:
            self.assertEqual(self.run_seed(fake, "--json"), 0)
            self.assertEqual(fake.posted, [])
        finally:
            fake.close()

    def test_only_missing_voice_is_registered_and_retired_stays_out(self):
        fake = FakeTts(["zh_meet_f03"])
        try:
            self.assertEqual(self.run_seed(fake), 0)
            self.assertEqual(fake.posted, ["zh_fleurs_f01"])
            self.assertNotIn("zh_female_ref1", fake.voices)
        finally:
            fake.close()

    def test_include_retired_restores_retired_voice(self):
        fake = FakeTts(["zh_meet_f03", "zh_fleurs_f01"])
        try:
            self.assertEqual(self.run_seed(fake, "--include-retired"), 0)
            self.assertEqual(fake.posted, ["zh_female_ref1"])
        finally:
            fake.close()

    def test_missing_default_voice_fails(self):
        fake = FakeTts(["zh_fleurs_f01"])
        try:
            # zh_meet_f03 的参考音故意不可用：改名让脚本无法补齐，默认音色仍缺失
            (self.tmp / "user" / "zh_meet_f03.wav").rename(self.tmp / "user" / "gone.wav")
            self.assertEqual(self.run_seed(fake), 1)
            self.assertEqual(fake.posted, [])
        finally:
            fake.close()

    def test_vllm_error_envelope_is_a_failure(self):
        fake = FakeTts(["zh_meet_f03"])
        bad = self.tmp / "refs" / "zh_fleurs_f01.wav"
        bad.rename(self.tmp / "refs" / "bad_voice.wav")
        payload = json.loads((self.tmp / "seeds.json").read_text(encoding="utf-8"))
        payload["voices"][0]["name"] = "bad_voice"
        payload["voices"][0]["ref_wav"] = "refs/bad_voice.wav"
        (self.tmp / "seeds.json").write_text(json.dumps(payload), encoding="utf-8")
        try:
            self.assertEqual(self.run_seed(fake), 1)
            self.assertEqual(fake.posted, ["bad_voice"])
            self.assertNotIn("bad_voice", fake.voices)
        finally:
            fake.close()

    def test_dry_run_never_posts_and_judges_the_plan(self):
        fake = FakeTts(["zh_meet_f03"])
        try:
            # zh_fleurs_f01 缺失但参考音在：计划可以补齐，dry-run 返回 0 且不发请求
            self.assertEqual(self.run_seed(fake, "--dry-run"), 0)
            self.assertEqual(fake.posted, [])
            self.assertNotIn("zh_fleurs_f01", fake.voices)
        finally:
            fake.close()

    def test_dry_run_fails_when_reference_audio_is_gone(self):
        fake = FakeTts(["zh_meet_f03"])
        (self.tmp / "refs" / "zh_fleurs_f01.wav").unlink()
        try:
            self.assertEqual(self.run_seed(fake, "--dry-run"), 1)
            self.assertEqual(fake.posted, [])
        finally:
            fake.close()


if __name__ == "__main__":
    unittest.main()
