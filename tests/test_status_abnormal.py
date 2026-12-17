"""runner.status() 静默失败字段 + host.html 异常横幅 回归。

覆盖：
- status() 新增字段 tts_error / llm_error / render_audio_only / render_error，
  正常与注入失败两种情况取值正确，旧字段保持不变；
- 页面横幅在 正常 / tts_error / render_audio_only 三组状态下的出现/消失与文案。
"""
import os
import threading
import unittest
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import json

WEB_DIR = Path(os.environ.get("KUNYU_WEB_DIR", Path(__file__).resolve().parent.parent / "web"))


class _Brain:
    def __init__(self, state="discussing"):
        self.state = state
        self.sessionid = "sid-1"
        self.meeting_id = None
        self.error = None

    def status(self):
        return {"state": self.state, "error": self.error}


class _Asr:
    connected = True
    error = None
    backend = "kuntai"


class _Source:
    error = None
    completed = False
    frames = 10
    last_rms = 0.01
    requires_connection = False


class _Avatar:
    def __init__(self, audio_only=False, error=None):
        self._snap = {"audio_only": audio_only, "error": error}

    def render_status(self):
        return dict(self._snap)


class StatusFieldsTest(unittest.TestCase):
    def _status(self, brain, avatar=None, tts_err=None):
        from host import runner as runner_mod
        r = runner_mod.HostRunner()
        r.brain = brain
        r.asr = _Asr()
        r.source = _Source()
        r.mode = "loopback"
        r.capture = "server"
        fake_sm = mock.Mock()
        fake_sm.get_session.return_value = avatar
        with mock.patch("server.session_manager.session_manager", fake_sm), \
             mock.patch("tts.status.last_error", return_value=tts_err):
            return r.status()

    def test_normal_status_fields_null(self):
        data = self._status(_Brain(), avatar=_Avatar(False, None), tts_err=None)
        self.assertIsNone(data["tts_error"])
        self.assertIsNone(data["llm_error"])
        self.assertFalse(data["render_audio_only"])
        self.assertIsNone(data["render_error"])
        # 旧字段语义不变
        self.assertIn("asr_error", data)
        self.assertIn("source_error", data)
        self.assertIn("error", data)

    def test_injected_failures_surface(self):
        brain = _Brain()
        brain.error = "LLM timeout"
        data = self._status(brain, avatar=_Avatar(True, "render HTTP 500"), tts_err="all fallbacks failed")
        self.assertEqual(data["tts_error"], "all fallbacks failed")
        self.assertEqual(data["llm_error"], "LLM timeout")
        self.assertTrue(data["render_audio_only"])
        self.assertEqual(data["render_error"], "render HTTP 500")

    def test_no_avatar_keeps_render_defaults(self):
        data = self._status(_Brain(), avatar=None, tts_err=None)
        self.assertFalse(data["render_audio_only"])
        self.assertIsNone(data["render_error"])

    def test_shared_status_mark_error_then_ok(self):
        from tts import status as tts_status
        tts_status.mark_error("x")
        self.assertEqual(tts_status.last_error(), "x")
        tts_status.mark_ok()
        self.assertIsNone(tts_status.last_error())

    def test_kuntai_last_error_delegates_to_shared(self):
        from tts import kuntai
        from tts import status as tts_status
        tts_status.mark_error("legacy")
        self.assertEqual(kuntai.last_error(), "legacy")
        kuntai._mark_ok()
        self.assertIsNone(tts_status.last_error())

    def test_is_audible_peak(self):
        from tts.status import is_audible_peak, SILENCE_PEAK_THRESHOLD
        self.assertFalse(is_audible_peak(0.0))
        self.assertFalse(is_audible_peak(SILENCE_PEAK_THRESHOLD))
        self.assertTrue(is_audible_peak(SILENCE_PEAK_THRESHOLD * 2))
        self.assertFalse(is_audible_peak(None))

    def test_omnitts_success_clears_prior_kuntai_error(self):
        # 单元层面确认 is_audible_peak 判定 + mark_ok 清空组合正确。
        from tts import status as tts_status
        tts_status.mark_error("old kuntai error")
        if tts_status.is_audible_peak(0.2):
            tts_status.mark_ok()
        self.assertIsNone(tts_status.last_error())

    def test_omnitts_silent_audio_flags_error(self):
        import numpy as np
        from tts import status as tts_status
        tts_status.mark_ok()
        peak = float(np.max(np.abs(np.zeros(320, dtype=np.float32))))
        self.assertFalse(tts_status.is_audible_peak(peak))


class OmniStatusBehaviourTest(unittest.TestCase):
    """真正驱动 OmniTTS.txt_to_audio，验证共享 tts_error 的置位/清空。"""

    @staticmethod
    def _wav(samples=12000, sr=24000, fill=0):
        import io
        import wave
        import numpy as np
        buf = io.BytesIO()
        with wave.open(buf, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(sr)
            data = np.full(samples, fill, dtype=np.int16)
            w.writeframes(data.tobytes())
        return buf.getvalue()

    class _Resp:
        status_code = 200
        text = ""

        def __init__(self, chunks):
            self._chunks = list(chunks)
            self.closed = False

        def iter_content(self, chunk_size=None):
            for c in self._chunks:
                yield c

        def close(self):
            self.closed = True

    def _make(self):
        import types
        from tts.omnitts import OmniTTS
        from tts import status as tts_status
        tts_status.mark_ok()

        class Parent:
            def put_audio_frame(self, frame, ep=None):
                pass

        opt = types.SimpleNamespace(
            fps=25, TTS_SERVER="http://tts.invalid", REF_FILE="ref1",
            omni_tts_task_type="Base", omni_tts_language="Chinese",
            omni_tts_format="wav", omni_tts_src_sr=24000,
        )
        with mock.patch("tts.omnitts.requests.get", return_value=types.SimpleNamespace(
                status_code=200, json=lambda: {"voices": ["ref1"]})):
            tts = OmniTTS(opt, Parent())
        return tts, tts_status

    def test_audible_success_clears_prior_error(self):
        tts, tts_status = self._make()
        tts_status.mark_error("残留错误")
        loud = self._wav(fill=8000)  # 峰值 ~0.24 非静音
        with mock.patch("tts.omnitts.requests.post", return_value=self._Resp([loud])):
            tts.txt_to_audio(("你好。", {}))
        self.assertIsNone(tts_status.last_error())

    def test_silent_audio_marks_error(self):
        tts, tts_status = self._make()
        tts.fallback = mock.Mock(txt_to_audio=lambda msg: None)
        silent = self._wav(fill=0)  # 全零
        with mock.patch("tts.omnitts.requests.post", return_value=self._Resp([silent])):
            tts.txt_to_audio(("你好。", {}))
        # 只吐静音：标记 tts_error；不改兜底行为（仍按原 _omni_spoke 判定）。
        self.assertEqual(tts_status.last_error(), "语音只输出了静音")

    def test_total_failure_with_empty_stream_leaves_error(self):
        tts, tts_status = self._make()
        # 兜底也失败时由兜底自己报错（真实 KuntaiTTS 写“主语音与兜底全部失败”）；
        # OmniTTS 不再在成功兜底后伪报“全部失败”。
        tts.fallback = mock.Mock(
            txt_to_audio=lambda msg: tts_status.mark_error("兜底也失败"))
        with mock.patch("tts.omnitts.requests.post", return_value=self._Resp([])):
            tts.txt_to_audio(("你好。", {}))
        self.assertEqual(tts_status.last_error(), "兜底也失败")


class SessionManagerIntegrationTest(unittest.TestCase):
    """确认 runner.status 走真实 session_manager 时能拿到带 render_status 的头像。"""

    def test_real_session_manager_returns_render_status(self):
        from server.session_manager import SessionManager
        from host.runner import HostRunner
        from avatars.remote_m150_avatar import RemoteMuseAvatar
        sm = SessionManager()
        # 只验证字典映射与 render_status 契约，不构造真实模型：用一个带
        # remote_m150 该方法的精简实例替代 avatar，键必须是 brain.sessionid。
        class FakeAvatar:
            _audio_only = True
            _render_error = "render HTTP 503"
            # render_status() 快照还读取这两个字段；缺了会抛 AttributeError，
            # 被 runner.status() 的 try/except 静默吞掉，字段退回默认 False。
            _af_resync_drops = 0
            _fixed_cache_info = None
            render_status = RemoteMuseAvatar.render_status
        sid = "sid-integration"
        sm.add_session(sid, FakeAvatar())
        r = HostRunner()
        r.brain = _Brain()
        r.brain.sessionid = sid
        r.asr = _Asr()
        r.source = _Source()
        r.mode = "loopback"
        r.capture = "server"
        with mock.patch("server.session_manager.session_manager", sm), \
             mock.patch("tts.status.last_error", return_value=None):
            data = r.status()
        self.assertTrue(data["render_audio_only"])
        self.assertEqual(data["render_error"], "render HTTP 503")


class _Quiet(SimpleHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass


def _status_route(payload):
    def handler(route):
        route.fulfill(status=200, content_type="application/json",
                      body=json.dumps({"code": 0, "data": payload}, ensure_ascii=False))
    return handler


NORMAL = {
    "running": False, "brain": None, "asr_error": None, "source_error": None,
    "error": None, "tts_error": None, "llm_error": None,
    "render_audio_only": False, "render_error": None,
    # Banner is intentionally suppressed for a page that never joined a
    # session; these cases test the connected/active-page path.
    "sessionid": "sid-test",
}
TTS_ERR = dict(NORMAL, brain={"state": "discussing"},
               tts_error="主语音与兜底全部失败，未播出音频")
AUDIO_ONLY = dict(NORMAL, brain={"state": "discussing"}, render_audio_only=True)


class AbnormalBannerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            import playwright.sync_api  # noqa: F401
        except Exception as exc:  # pragma: no cover
            raise unittest.SkipTest("playwright not installed") from exc
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), partial(_Quiet, directory=str(WEB_DIR)))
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

    def _open(self, payload):
        ctx = self.browser.new_context()
        page = ctx.new_page()
        page.route("**/api/host/status", _status_route(payload))
        page.goto(self.base_url + "/host.html", wait_until="load", timeout=20000)
        page.evaluate("refreshStatus()")
        page.wait_for_timeout(600)
        return ctx, page

    def test_banner_hidden_when_normal(self):
        ctx, page = self._open(NORMAL)
        try:
            self.assertFalse(page.locator("#abnormalBanner").is_visible())
        finally:
            ctx.close()

    def test_banner_tts_error(self):
        ctx, page = self._open(TTS_ERR)
        try:
            banner = page.locator("#abnormalBanner")
            banner.wait_for(state="visible", timeout=5000)
            text = banner.inner_text()
            self.assertIn("语音异常", text)
            self.assertIn("主语音与兜底全部失败", text)
        finally:
            ctx.close()

    def test_banner_audio_only(self):
        ctx, page = self._open(AUDIO_ONLY)
        try:
            banner = page.locator("#abnormalBanner")
            banner.wait_for(state="visible", timeout=5000)
            text = banner.inner_text()
            self.assertIn("人物画面降级", text)
        finally:
            ctx.close()


if __name__ == "__main__":
    unittest.main()
