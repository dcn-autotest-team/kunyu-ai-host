"""#252 回归：日志统一 ISO 毫秒时间戳、文件轮转、stderr 只留 WARNING+。

线上 logs/app.log 的 54 万行没有时间戳，来源是 server.webrtc 的
logging.basicConfig() 默认格式（INFO:name:msg）+ utils.logger 的记录
propagate；本用例在临时目录里跑真实的 configure_logging，断言：
- 每一行文件日志以本地 ISO-8601（毫秒）开头，不再有 INFO:name: 前缀；
- 文件 handler 是 50 MB × 7 轮转，且确实会滚出 .1；
- root 的 stderr handler 只到 WARNING，INFO 不再复制进重定向文件；
- utils.logger 不再自带第二个文件 handler（同一行只写一份）。
"""
import io
import logging
import re
import sys
import tempfile
import unittest
from logging.handlers import RotatingFileHandler
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from server.app_logging import (APP_LOG_BACKUPS, APP_LOG_MAX_BYTES,
                                IsoMillisFormatter, configure_logging)

ISO_PREFIX = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}\S* ")


class LoggingConfigTest(unittest.TestCase):
    def setUp(self):
        self.root = logging.getLogger()
        self._root_handlers = list(self.root.handlers)
        self._root_level = self.root.level
        self.app_logger = logging.getLogger("utils.logger")
        self._app_level = self.app_logger.level
        self._app_propagate = self.app_logger.propagate
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def tearDown(self):
        # configure_logging 会关闭旧 handler，不能把已关闭的对象塞回去；
        # 这里清掉本用例的新 handler，并让 utils.logger 回到无自带 handler 的状态。
        for handler in list(self.root.handlers):
            if handler not in self._root_handlers:
                self.root.removeHandler(handler)
                handler.close()
        for handler in list(self.app_logger.handlers):
            self.app_logger.removeHandler(handler)
            handler.close()
        self.root.setLevel(self._root_level)
        self.app_logger.setLevel(self._app_level)
        self.app_logger.propagate = self._app_propagate

    def test_lines_carry_iso_milliseconds_and_rotate(self):
        configure_logging(log_dir=self.tmp.name, max_bytes=4096, backups=3)
        demo = logging.getLogger("demo.child")
        for _ in range(120):
            demo.info("x" * 100)

        log = Path(self.tmp.name) / "livetalking.log"
        self.assertTrue(log.exists())
        lines = log.read_text(encoding="utf-8").splitlines()
        self.assertTrue(lines)
        for line in lines[-10:]:
            self.assertRegex(line, ISO_PREFIX)
            self.assertNotRegex(line, r"^INFO:")
        self.assertTrue((Path(self.tmp.name) / "livetalking.log.1").exists())

    def test_root_stderr_is_warning_only_with_iso_format(self):
        configure_logging(log_dir=self.tmp.name)
        streams = [h for h in self.root.handlers
                   if type(h) is logging.StreamHandler]
        self.assertEqual(len(streams), 1)
        self.assertEqual(streams[0].level, logging.WARNING)
        self.assertIsInstance(streams[0].formatter, IsoMillisFormatter)

        buffer = io.StringIO()
        streams[0].setStream(buffer)
        demo = logging.getLogger("demo.stderr")
        demo.info("info must stay out of stderr")
        demo.warning("warning is visible")
        self.assertNotIn("info must stay out of stderr", buffer.getvalue())
        self.assertEqual(buffer.getvalue().count("warning is visible"), 1)
        self.assertIn(" demo.stderr: warning is visible",
                      buffer.getvalue())

    def test_default_file_budget_matches_issue(self):
        configure_logging(log_dir=self.tmp.name)
        file_handlers = [h for h in self.root.handlers
                         if isinstance(h, RotatingFileHandler)]
        self.assertEqual(len(file_handlers), 1)
        self.assertEqual(file_handlers[0].maxBytes, APP_LOG_MAX_BYTES)
        self.assertEqual(file_handlers[0].backupCount, APP_LOG_BACKUPS)
        self.assertTrue(file_handlers[0].baseFilename.endswith("livetalking.log"))
        # 同一行不能既由 utils.logger 的文件 handler 写、又由 root 写。
        self.assertEqual(list(self.app_logger.handlers), [])
        self.assertTrue(self.app_logger.propagate)


if __name__ == "__main__":
    unittest.main()
