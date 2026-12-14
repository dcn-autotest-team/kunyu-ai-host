"""#242 回归：客户端断开只记一行 WARNING，真实异常仍 ERROR + traceback。

server.client_abort 纯标准库，可进免服务静态门。
"""
import asyncio
import io
import logging
import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from server.client_abort import (  # noqa: E402
    ClientAbortLogFilter, handle_loop_exception, install_client_abort_filter,
    is_client_abort,
)


class _CapturedLogger:
    """临时接管一个 logger 的 handler/level/propagate，避免测试互相污染。"""

    def __init__(self, name):
        self.logger = logging.getLogger(name)
        self.stream = io.StringIO()
        self.handler = logging.StreamHandler(self.stream)
        self.handler.setFormatter(
            logging.Formatter("%(levelname)s %(name)s: %(message)s"))
        self._old = (self.logger.level, self.logger.handlers[:],
                     self.logger.propagate, self.logger.filters[:])
        self.logger.handlers = [self.handler]
        self.logger.setLevel(logging.DEBUG)
        self.logger.propagate = False
        install_client_abort_filter((name,))

    def text(self):
        self.handler.flush()
        return self.stream.getvalue()

    def close(self):
        level, handlers, propagate, filters = self._old
        self.logger.handlers = handlers
        self.logger.setLevel(level)
        self.logger.propagate = propagate
        self.logger.filters[:] = filters


class ClientAbortDetectionTest(unittest.TestCase):
    def test_disconnect_exceptions_are_aborts(self):
        for exc in (BrokenPipeError(32, "Broken pipe"),
                    ConnectionResetError(104, "Connection reset by peer"),
                    AttributeError("'NoneType' object has no attribute 'resume_reading'")):
            self.assertTrue(is_client_abort(exc), exc)

    def test_real_errors_are_not_aborts(self):
        for exc in (ValueError("bad payload"), ConnectionError("connection refused"),
                    AttributeError("'NoneType' object has no attribute 'foo'")):
            self.assertFalse(is_client_abort(exc), exc)


def _raised(exc_type, *args):
    """真正 raise 一次再返回，让异常带上 traceback（贴近线上日志）。"""
    try:
        raise exc_type(*args)
    except exc_type as exc:
        return exc


class LogFilterTest(unittest.TestCase):
    def test_client_abort_logs_one_warning_without_traceback(self):
        cap = _CapturedLogger("aiohttp.server")
        try:
            cap.logger.error("Unhandled exception",
                             exc_info=_raised(BrokenPipeError, 32, "Broken pipe"))
            out = cap.text()
        finally:
            cap.close()
        self.assertIn("WARNING", out)
        self.assertNotIn("ERROR", out)
        self.assertNotIn("Traceback", out)
        self.assertIn("client aborted", out)
        self.assertIn("BrokenPipeError", out)

    def test_asyncio_resume_reading_none_error_is_downgraded(self):
        cap = _CapturedLogger("asyncio")
        try:
            cap.logger.error(
                "protocol.resume_reading() failed",
                exc_info=_raised(
                    AttributeError,
                    "'NoneType' object has no attribute 'resume_reading'"))
            out = cap.text()
        finally:
            cap.close()
        self.assertIn("WARNING", out)
        self.assertNotIn("Traceback", out)
        self.assertIn("resume_reading", out)

    def test_real_errors_keep_error_level_and_traceback(self):
        cap = _CapturedLogger("aiohttp.server")
        try:
            cap.logger.error("Unhandled exception",
                             exc_info=_raised(ValueError, "bad data"))
            out = cap.text()
        finally:
            cap.close()
        self.assertIn("ERROR", out)
        self.assertIn("Traceback", out)
        self.assertIn("ValueError: bad data", out)
        self.assertNotIn("client aborted", out)

    def test_filter_install_is_idempotent(self):
        cap = _CapturedLogger("kunyu.test.abort.idempotent")
        try:
            install_client_abort_filter(("kunyu.test.abort.idempotent",))
            filters = [f for f in cap.logger.filters
                       if isinstance(f, ClientAbortLogFilter)]
            self.assertEqual(len(filters), 1)
        finally:
            cap.close()


class LoopExceptionHandlerTest(unittest.TestCase):
    def setUp(self):
        self.loop = asyncio.new_event_loop()
        self.loop.set_exception_handler(handle_loop_exception)
        self.cap = _CapturedLogger("asyncio")

    def tearDown(self):
        self.cap.close()
        self.loop.close()

    def test_abort_context_logs_warning_without_reraising_default(self):
        self.loop.call_exception_handler({
            "message": "protocol.resume_writing() failed",
            "exception": _raised(
                AttributeError,
                "'NoneType' object has no attribute 'resume_reading'"),
        })
        out = self.cap.text()
        self.assertIn("WARNING", out)
        self.assertNotIn("Traceback", out)
        self.assertIn("client aborted", out)

    def test_real_context_falls_back_to_default_error_handler(self):
        self.loop.call_exception_handler({
            "message": "unexpected failure in callback",
            "exception": _raised(ValueError, "boom"),
        })
        out = self.cap.text()
        self.assertIn("ERROR", out)
        self.assertIn("Traceback", out)
        self.assertIn("ValueError: boom", out)


if __name__ == "__main__":
    unittest.main()
