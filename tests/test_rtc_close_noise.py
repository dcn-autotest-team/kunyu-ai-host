"""#313：已关闭 RTC 会话的 loop 异常降噪，其它异常保持原样。"""
import asyncio

import sys
import types

try:  # 本机精简 Python 没有 aiortc；只测日志 handler，用占位类型导入模块。
    import aiortc  # noqa: F401
except ImportError:
    stub = types.ModuleType("aiortc")
    for name in ("RTCPeerConnection", "RTCSessionDescription", "RTCIceServer",
                 "RTCConfiguration"):
        setattr(stub, name, type(name, (), {}))
    media = types.ModuleType("aiortc.contrib.media")
    media.MediaRelay = type("MediaRelay", (), {})
    sender = types.ModuleType("aiortc.rtcrtpsender")
    sender.RTCRtpSender = type("RTCRtpSender", (), {})
    sys.modules["aiortc"] = stub
    sys.modules["aiortc.contrib"] = types.ModuleType("aiortc.contrib")
    sys.modules["aiortc.contrib.media"] = media
    sys.modules["aiortc.rtcrtpsender"] = sender
import unittest
from types import SimpleNamespace

from server import metrics_store
from server.rtc_manager import RTCManager


class RtcCloseNoiseTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.loop = asyncio.get_running_loop()
        self.noise_before = metrics_store.rtc_close_noise().get("AttributeError", 0)
        self.previous = self.loop.get_exception_handler()
        self.manager = RTCManager(SimpleNamespace(stun="", REF_FILE="voice"))
        self.manager._install_close_noise_handler()

    async def asyncTearDown(self):
        self.loop.set_exception_handler(self.previous)

    def _call(self, exc):
        self.loop.call_exception_handler({
            "message": "Exception in callback aioice Transaction.run()",
            "exception": exc,
        })

    async def test_closed_session_error_is_one_warning_without_traceback(self):
        self.manager._note_closed_session("sid-closed")
        namespace = {}
        exec(compile("def boom():\n    return None.transport\n",
                     "aioice/fake.py", "exec"), namespace)
        try:
            namespace["boom"]()
        except AttributeError as exc:
            with self.assertLogs(level="WARNING") as caught:
                self._call(exc)
        noisy = [r for r in caught.records if "closed-session loop exception" in r.getMessage()]
        self.assertEqual(len(noisy), 1)
        self.assertEqual(noisy[0].levelname, "WARNING")
        self.assertIn("session=sid-closed", noisy[0].getMessage())
        self.assertIn("AttributeError", noisy[0].getMessage())
        self.assertIsNone(noisy[0].exc_info)
        self.assertNotIn("Traceback", noisy[0].getMessage())
        self.assertEqual(metrics_store.rtc_close_noise().get("AttributeError", 0),
                         self.noise_before + 1)
        self.assertEqual(metrics_store.history()["rtc_close_noise"].get("AttributeError"),
                         self.noise_before + 1)

    async def test_unexpected_error_keeps_error_and_traceback(self):
        self.manager._note_closed_session("sid-closed")
        try:
            raise ValueError("business failure")
        except ValueError as exc:
            with self.assertLogs(level="ERROR") as caught:
                self._call(exc)
        errors = [r for r in caught.records if r.levelname == "ERROR"]
        self.assertTrue(errors)
        self.assertIsNotNone(errors[0].exc_info)
        self.assertIsInstance(errors[0].exc_info[1], ValueError)
        self.assertIn("Exception in callback", errors[0].getMessage())
        self.assertNotIn("closed-session loop exception", errors[0].getMessage())
        self.assertEqual(metrics_store.rtc_close_noise().get("AttributeError", 0),
                         self.noise_before)


    async def test_application_attribute_error_keeps_error_not_suppressed(self):
        """反向：关闭窗口内、只有本仓帧的 `None.sendto` 仍必须 ERROR+traceback。"""
        self.manager._note_closed_session("sid-closed")
        try:
            getattr(None, "sendto")("x")
        except AttributeError as exc:
            with self.assertLogs(level="ERROR") as caught:
                self._call(exc)
        errors = [r for r in caught.records if r.levelname == "ERROR"]
        self.assertTrue(errors)
        self.assertIsNotNone(errors[0].exc_info)
        self.assertIsInstance(errors[0].exc_info[1], AttributeError)
        self.assertNotIn("closed-session loop exception", errors[0].getMessage())
        self.assertEqual(metrics_store.rtc_close_noise().get("AttributeError", 0),
                         self.noise_before)

if __name__ == "__main__":
    unittest.main()
