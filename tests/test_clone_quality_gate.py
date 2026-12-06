"""声音克隆「发布前验收」回归。

覆盖：
- 参考音频/参考文本时长不匹配时，验收按钮不可用、创建按钮保持禁用；
- 验收试听请求必须带 ref_audio data URL，不创建命名音色；
- 30 秒异常输出被时长门禁拦住；
- 正常 4 秒样本 + 匹配文本可以通过验收，创建按钮才可用；
- 会议进行中时验收/合成被暂停。

全部使用本地静态服务器 + Playwright 路由假数据，不连接 8010/8002/18800。
"""
from __future__ import annotations

import io
import json
import math
import struct
import tempfile
import threading
import unittest
import wave
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WEB_DIR = ROOT / "web"
GATE_TEXT = "你好，欢迎使用鲲语 AI 会议主持。"
ASR_TEXT = GATE_TEXT


def wav_bytes(seconds: float, rate: int = 16000) -> bytes:
    frames = int(seconds * rate)
    samples = bytearray()
    for i in range(frames):
        value = int(0.08 * 32767 * math.sin(2 * math.pi * 440 * i / rate))
        samples += struct.pack("<h", value)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        wav.writeframes(bytes(samples))
    return buf.getvalue()


def json_route(payload, status=200):
    def handler(route):
        route.fulfill(
            status=status,
            content_type="application/json; charset=utf-8",
            body=json.dumps(payload, ensure_ascii=False),
        )
    return handler


def wav_route(body: bytes):
    def handler(route):
        route.fulfill(status=200, content_type="audio/wav", body=body)
    return handler


def status_payload(running: bool):
    return {
        "code": 0,
        "data": {
            "running": running,
            "brain": {"state": "discussing" if running else "idle"},
        },
    }


def profiles_payload(busy: bool):
    return {
        "code": 0,
        "data": {
            "active": "",
            "current": {"config": {}, "env": {}},
            "current_profile_exists": False,
            "profiles": [],
            "meeting": {
                "available": True,
                "busy": busy,
                "switching_allowed": not busy,
            },
            "services": {"c2w": {"active": False, "ready": False}},
        },
    }


class QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, fmt, *args):  # noqa: A003
        pass

    def handle_error(self, request, client_address):
        pass


class CloneQualityGateBrowserTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            import playwright.sync_api  # noqa: F401
        except Exception as exc:  # pragma: no cover
            raise unittest.SkipTest(f"playwright unavailable: {exc}")
        cls.server = ThreadingHTTPServer(
            ("127.0.0.1", 0), partial(QuietHandler, directory=str(WEB_DIR))
        )
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base_url = "http://127.0.0.1:%d" % cls.server.server_address[1]
        from playwright.sync_api import sync_playwright
        cls._pw = sync_playwright().start()
        cls.browser = cls._pw.chromium.launch(headless=True)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls._pw.stop()
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        self.contexts = []
        self.speech_requests = []
        self.tmpdir = tempfile.TemporaryDirectory(prefix="kunyu-clone-gate-")
        self.tmp_path = Path(self.tmpdir.name)

    def tearDown(self):
        for context in reversed(self.contexts):
            context.close()
        self.tmpdir.cleanup()

    def open_page(self, speech_wav: bytes, running: bool = False):
        context = self.browser.new_context(viewport={"width": 1440, "height": 1000})
        self.contexts.append(context)
        page = context.new_page()
        page_errors = []
        page.on("pageerror", lambda e: page_errors.append(str(e)))

        def capture_speech_request(request):
            if "/v1/audio/speech" not in request.url:
                return
            try:
                self.speech_requests.append(json.loads(request.post_data or "{}"))
            except Exception:
                self.speech_requests.append({})

        page.on("request", capture_speech_request)
        page.route("**/v1/audio/speech", wav_route(speech_wav))
        page.route("**/v1/audio/voices", json_route({
            "voices": ["zh_meet_f03"], "uploaded_voices": [],
        }))
        page.route("**/api/tts/transcribe", json_route({
            "code": 0, "data": {"text": ASR_TEXT},
        }))
        page.route("**/api/host/voices*", json_route({
            "code": 0, "data": {
                "voices": [], "uploaded_voices": [], "default": "",
                "tts_server": "http://localhost:8002",
            },
        }))
        page.route("**/api/host/status*", json_route(status_payload(running)))
        page.route("**/api/admin/profiles*", json_route(profiles_payload(running)))
        page.route("**/api/admin/config*", json_route({
            "code": 0, "data": {"config": {"TTS_SERVER": "http://localhost:8002"}},
        }))
        page.route("**/api/host/voiceprints*", json_route({"code": 0, "data": []}))
        page.route("**/VERSION", json_route({}))
        page.goto(self.base_url + "/manage.html#tts", wait_until="load", timeout=30000)
        page.wait_for_selector("#cloneCard", state="attached", timeout=15000)
        page.locator("#pane-tts button", has_text="连接设置").click()
        # 静态页没有代理注入的 meta；把 TTS 地址固定到被 mock 的本地地址。
        page.fill("#serverUrl", "http://localhost:8002")
        page.locator("#pane-tts button", has_text="新建克隆音色").click()
        page.wait_for_selector("#cloneDialog[open]", timeout=5000)
        return page, page_errors

    def upload_sample(self, page, seconds: float, ref_text: str = ""):
        path = self.tmp_path / f"sample_{seconds:g}s.wav"
        path.write_bytes(wav_bytes(seconds))
        page.set_input_files("#cloneAudioFile", str(path))
        page.wait_for_function(
            "() => document.getElementById('cloneAnalysis')"
            " && !document.getElementById('cloneAnalysis').hidden",
            timeout=20000,
        )
        # 自动识别是异步的；等状态从“识别中”结束再按需要覆盖文本。
        page.wait_for_function(
            "() => { const el = document.getElementById('cloneAsrState');"
            " return el && !/识别中|正在/.test(el.textContent); }",
            timeout=20000,
        )
        if ref_text:
            page.fill("#cloneRefText", ref_text)
        page.wait_for_timeout(200)
        return path

    def enable_create_inputs(self, page):
        page.fill("#cloneName", "gate_test_voice")
        page.check("#cloneConsentCheck", force=True)
        page.wait_for_timeout(200)

    def test_normal_4s_sample_passes_and_create_enabled(self):
        page, errors = self.open_page(wav_bytes(4))
        self.assertFalse(errors, errors)
        self.upload_sample(page, 4)
        page.wait_for_function(
            "() => !document.getElementById('btnCloneGate').disabled",
            timeout=20000,
        )
        page.click("#btnCloneGate")
        page.wait_for_function(
            "() => /验收通过/.test(document.getElementById('cloneGateStatus').textContent)",
            timeout=30000,
        )
        self.enable_create_inputs(page)
        self.assertFalse(page.locator("#btnUpload").is_disabled())
        self.assertTrue(self.speech_requests)
        body = self.speech_requests[0]
        self.assertIn("ref_audio", body)
        self.assertTrue(str(body["ref_audio"]).startswith("data:audio/"))
        self.assertEqual(body.get("task_type"), "Base")
        page_text = page.locator("#cloneGateStatus").inner_text()
        self.assertIn("验收通过", page_text)
        page_errors = errors
        self.assertFalse(page_errors, page_errors)

    def test_abnormal_30s_output_is_blocked(self):
        page, errors = self.open_page(wav_bytes(30))
        self.upload_sample(page, 4)
        page.wait_for_function(
            "() => !document.getElementById('btnCloneGate').disabled",
            timeout=20000,
        )
        page.click("#btnCloneGate")
        page.wait_for_function(
            "() => /验收失败|明显不符/.test(document.getElementById('cloneGateStatus').textContent)",
            timeout=30000,
        )
        self.enable_create_inputs(page)
        self.assertTrue(page.locator("#btnUpload").is_disabled())
        self.assertIn("验收失败", page.locator("#cloneGateStatus").inner_text())
        self.assertFalse(errors, errors)

    def test_text_duration_mismatch_blocks_before_network(self):
        page, errors = self.open_page(wav_bytes(4))
        self.upload_sample(page, 9, ref_text="大家，欢迎参今。")
        page.wait_for_timeout(500)
        self.assertTrue(page.locator("#btnCloneGate").is_disabled())
        self.assertIn("与音频匹配的参考文本", page.locator("#cloneSubmitHint").inner_text())
        # 9 秒/8 字在调用 TTS 前就被拦住；不应有验收请求。
        self.assertEqual(len(self.speech_requests), 0)
        self.assertFalse(errors, errors)

    def test_meeting_running_disables_gate_and_synth(self):
        page, errors = self.open_page(wav_bytes(4), running=True)
        self.upload_sample(page, 4)
        page.wait_for_timeout(3500)
        self.assertTrue(page.locator("#btnCloneGate").is_disabled())
        self.assertTrue(page.locator("#synthMeetingHint").is_visible())
        self.assertIn("会议进行中", page.locator("#cloneGateStatus").inner_text())
        self.assertFalse(errors, errors)


if __name__ == "__main__":
    unittest.main()
