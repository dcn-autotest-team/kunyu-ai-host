"""应用日志初始化（纯标准库，可被免服务静态单测直接 import，见 #252）。

线上 logs/app.log 没有时间戳的来源有两层：server/webrtc.py 的
``logging.basicConfig()`` 给 root 装了默认格式（无 asctime）的 stderr handler，
``utils.logger`` 的记录又 propagate 到它，于是全量 INFO 被复制进一个不轮转的
重定向文件。:func:`configure_logging` 在 app 启动时调一次：

- root 只留一个轮转文件 handler（livetalking.log*，50 MB × 7）和一个
  WARNING+ 的 stderr handler；应用与库日志都进同一个带时间的文件；
- ``utils.logger`` 原来的文件 handler 关闭并移除，同一行不再写两份；
- 带时间的 INFO 不再进 stderr，重定向文件只剩 WARNING/ERROR。

perf/AVSync 门禁仍读 livetalking.log*，文件名与目录保持原约定不变。

本模块只依赖标准库；utils.logger 同样只用标准库。aiohttp/路由层不在这里，
避免 CI 静态门为了测一份日志格式而被迫安装第三方包。
"""
from __future__ import annotations

import logging
from datetime import datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path

LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"
LOG_NAME = "livetalking.log"
APP_LOG_MAX_BYTES = 50 * 1024 * 1024
APP_LOG_BACKUPS = 7
STREAM_LOG_LEVEL = logging.WARNING


class IsoMillisFormatter(logging.Formatter):
    """日志时间统一为本地 ISO-8601 到毫秒，例如 2026-12-14T13:35:02.123+08:00。"""

    def formatTime(self, record, datefmt=None):
        return datetime.fromtimestamp(record.created).astimezone().isoformat(
            timespec="milliseconds")


def configure_logging(*, log_dir=None, max_bytes=APP_LOG_MAX_BYTES,
                      backups=APP_LOG_BACKUPS, stream_level=STREAM_LOG_LEVEL):
    """应用启动时调用一次，统一时间格式、单文件上限与 stderr 去向（#252）。

    log_dir 仅供测试注入；生产沿用 utils.logger 的目录（/var/log/kunyu-ai-host
    或 KUNYU_LOG_DIR），文件名仍是 livetalking.log。
    """
    from utils.logger import LOG_DIR, LOG_FILE, logger as app_logger

    root = logging.getLogger()
    for handler in list(root.handlers):
        root.removeHandler(handler)
        handler.close()
    formatter = IsoMillisFormatter(LOG_FORMAT)
    stream = logging.StreamHandler()
    stream.setLevel(stream_level)
    stream.setFormatter(formatter)
    root.setLevel(logging.INFO)
    root.addHandler(stream)

    directory = Path(log_dir) if log_dir is not None else LOG_DIR
    target = (directory / LOG_NAME) if log_dir is not None else LOG_FILE
    try:
        directory.mkdir(parents=True, exist_ok=True)
        file_handler = RotatingFileHandler(
            target, maxBytes=max_bytes, backupCount=backups, encoding="utf-8")
    except OSError as exc:
        app_logger.warning("[LOG] 文件日志不可写（%s）：仅 stderr %s+",
                           target, logging.getLevelName(stream_level))
    else:
        file_handler.setLevel(logging.INFO)
        file_handler.setFormatter(formatter)
        root.addHandler(file_handler)

    # #242：客户端中途断开在 aiohttp/asyncio 里会按 ERROR 打完整 traceback；
    # filter 只把它们压成一行 WARNING，其它异常保持 ERROR + traceback。
    from server.client_abort import install_client_abort_filter
    install_client_abort_filter()

    for handler in list(app_logger.handlers):
        app_logger.removeHandler(handler)
        handler.close()
    app_logger.setLevel(logging.INFO)
    app_logger.propagate = True
    return app_logger
