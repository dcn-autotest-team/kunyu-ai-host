"""客户端中途断开（BrokenPipe/ConnectionReset）的日志降噪（#242）。

浏览器关页/刷新、curl 超时、headless 退出都会让 aiohttp 与 asyncio 在断开
路径按 ERROR 打完整 traceback：

- ``ERROR:aiohttp.server: Unhandled exception`` + ``BrokenPipeError``；
- ``ERROR:asyncio: protocol.resume_writing() failed`` + sslproto
  ``NoneType ... resume_reading``。

这些不是服务端错误，却会把真错误淹掉（12 分钟 18 条）。这里把「对端已
断开」这一类压成一行 WARNING（保留原始消息，webrtc 断开日志里的 session
id 不丢），真正的异常继续走原 ERROR + traceback：

- :class:`ClientAbortLogFilter`：给 ``aiohttp.server`` / ``asyncio`` 日志
  降级；
- :func:`handle_loop_exception`：event loop 的 exception handler，只有
  断开类 context 自己记 WARNING，其余交给 ``default_exception_handler``。

只依赖标准库，便于免服务静态单测。
"""
from __future__ import annotations

import logging
import re
from typing import Any, Iterable

ABORT_LOGGERS = ("aiohttp.server", "asyncio")

# 明确的“对端已断开”异常类型。不要加宽到 ConnectionError：服务端自己连
# 外部服务失败也是它，必须保留 ERROR + traceback。
ABORT_EXC_TYPES = (BrokenPipeError, ConnectionResetError, ConnectionAbortedError)
ABORT_EXC_NAMES = {
    "ClientDisconnectedError",
    "ClientConnectionResetError",
    "ServerDisconnectedError",
}
# asyncio 在传输已 detach 后回调 resume_reading/writing 会抛这个 NoneType
# AttributeError；消息里带方法名，比异常类型更可靠。
_RESUME_RE = re.compile(r"resume_(?:reading|writing)")
_LOOP_FAILED_RE = re.compile(
    r"protocol\.(?:resume_reading|resume_writing|pause_writing)\(\) failed")
_PEER_CLOSED_RE = re.compile(r"(?:Connection closed|reset) by peer", re.IGNORECASE)


def is_client_abort(exc: Any) -> bool:
    """异常（含 __cause__/__context__ 链）是否属于“对端已断开”。"""
    seen = 0
    while exc is not None and seen < 5:
        if isinstance(exc, ABORT_EXC_TYPES):
            return True
        if type(exc).__name__ in ABORT_EXC_NAMES:
            return True
        if isinstance(exc, AttributeError) and _RESUME_RE.search(str(exc)):
            return True
        if _PEER_CLOSED_RE.search(str(exc)):
            return True
        exc = exc.__cause__ or exc.__context__
        seen += 1
    return False


def record_is_client_abort(record: logging.LogRecord) -> bool:
    """日志记录是否由客户端断开触发（异常类型或 asyncio 的协议消息）。"""
    if record.exc_info and record.exc_info[1] is not None:
        if is_client_abort(record.exc_info[1]):
            return True
    try:
        message = record.getMessage()
    except Exception:  # noqa: BLE001 - 坏 args 不该影响日志本身
        message = str(record.msg)
    return bool(_LOOP_FAILED_RE.search(message))


class ClientAbortLogFilter(logging.Filter):
    """把断开类 ERROR 记录改成一行 WARNING，并去掉 traceback。"""

    def filter(self, record: logging.LogRecord) -> bool:
        if not record_is_client_abort(record):
            return True
        exc = record.exc_info[1] if record.exc_info else None
        try:
            original = record.getMessage()
        except Exception:  # noqa: BLE001
            original = str(record.msg)
        detail = f"{type(exc).__name__}: {exc}" if exc is not None else original
        record.levelno = logging.WARNING
        record.levelname = "WARNING"
        record.msg = "client aborted: %s (%s)"
        record.args = (original, detail)
        record.exc_info = None
        record.exc_text = None
        record.stack_info = None
        return True


def install_client_abort_filter(logger_names: Iterable[str] = ABORT_LOGGERS) -> None:
    """给 HTTP/asyncio 日志加降噪 filter；重复调用不叠加。"""
    for name in logger_names:
        target = logging.getLogger(name)
        if any(isinstance(f, ClientAbortLogFilter) for f in target.filters):
            continue
        target.addFilter(ClientAbortLogFilter())


def handle_loop_exception(loop, context) -> None:
    """event loop exception handler：断开类一行 WARNING，其余走默认处理。"""
    exc = context.get("exception")
    message = str(context.get("message") or "")
    if _LOOP_FAILED_RE.search(message) or (exc is not None and is_client_abort(exc)):
        detail = f"{type(exc).__name__}: {exc}" if exc is not None else message
        logging.getLogger("asyncio").warning(
            "client aborted: %s (%s)", message or "transport closed", detail)
        return
    loop.default_exception_handler(context)


def install_client_abort_loop_handler(loop=None) -> None:
    """在运行中的 event loop 上安装 :func:`handle_loop_exception`。"""
    if loop is None:
        import asyncio  # noqa: PLC0415 - 只有真正安装时才需要
        loop = asyncio.get_running_loop()
    loop.set_exception_handler(handle_loop_exception)
