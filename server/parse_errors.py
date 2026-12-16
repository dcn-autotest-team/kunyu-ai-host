"""#524：HTTP 解析层的 400 统一 JSON 外壳 + 单行 WARNING。

aiohttp 在 llhttp 解析请求行时就拒绝未编码中文、超过 8190 字节的请求行等
畸形请求；``aiohttp.web_protocol.RequestHandler.data_received`` 把
``HttpProcessingError`` 收成 ``_ErrInfo``，随后由 ``handle_error`` 回
400 ``text/plain``（正文是解析器描述 + 原始请求字节片段），并
``log_exception`` 打 ERROR + traceback。这一切发生在任何 middleware 之前，
所以只能在 ``RequestHandler`` 这一层改写。

钩子选择：``aiohttp.web_runner.AppRunner._make_server`` 只经
``Application._make_handler`` 创建 ``web.Server``，后者在 ``__call__`` 里
固定使用 ``RequestHandler``。这里子类化 ``Application``/``Server``/
``RequestHandler`` 三个公开类，只在 ``_make_handler`` 里换掉 Server 实现；
启动、清理、access log、handler_args、debug 仍走 aiohttp 原路径，不做猴子
补丁，也不 try/except 包住请求处理。非解析错误的 500/504 日志保持原样。
"""
from aiohttp.abc import AbstractAccessLogger
from aiohttp.http_exceptions import (
    HttpProcessingError, InvalidURLError, LineTooLong,
)
from aiohttp.web_app import Application
from aiohttp.web_log import AccessLogger
from aiohttp.web_protocol import RequestHandler
from aiohttp.web_response import json_response
from aiohttp.web_server import Server

# 日志只留查询串里的一小段白名单字符：足够定位客户端,又不回显原始字节。
_SAMPLE_CHARS = frozenset(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_=&%."
)
_SAMPLE_LIMIT = 16
_RAW_HEAD_BYTES = 64


def request_sample(raw: bytes) -> str:
    """畸形请求的日志样本：只取 ``?`` 之后的白名单字符，最多 16 个。"""
    if not raw:
        return ""
    query = raw.partition(b"?")[2] or raw
    # 截到请求行结尾：样本只能说明查询串本身，不能混进后续 header。
    query = query.split(b" ", 1)[0].split(b"\r\n", 1)[0]
    kept = []
    for char in query.decode("latin-1", "replace"):
        if char in _SAMPLE_CHARS:
            kept.append(char)
            if len(kept) == _SAMPLE_LIMIT:
                break
    return "".join(kept)


def _classify(exc):
    if isinstance(exc, InvalidURLError):
        return "invalid query string", "query"
    if isinstance(exc, LineTooLong):
        return "request line too long", "request"
    return "malformed request", "request"


class ParseErrorRequestHandler(RequestHandler):
    """把解析层 4xx 改成 JSON 400，日志降为一行 WARNING（无 traceback）。"""

    def data_received(self, data: bytes) -> None:
        # handle_error 拿到的 request 是 aiohttp 的 ERROR 占位对象，没有原始
        # 请求行；在喂解析器之前留住长度和一窄段字节，供一行日志使用。
        self._last_raw_len = len(data)
        self._last_raw_head = data[:_RAW_HEAD_BYTES]
        super().data_received(data)

    def handle_error(self, request, status=500, exc=None, message=None):
        if (status < 500 and isinstance(exc, HttpProcessingError)
                and not request.writer.output_size):
            return self._malformed_request_response(status, exc)
        return super().handle_error(request, status, exc, message)

    def _malformed_request_response(self, status, exc):
        detail, field = _classify(exc)
        self.logger.warning(
            "[HTTP] malformed request rejected: status=%d len=%d sample=%s",
            status, getattr(self, "_last_raw_len", 0),
            request_sample(getattr(self, "_last_raw_head", b"")) or "-")
        response = json_response(
            {"error": "bad_request", "detail": detail,
             "field": field, "status": status},
            status=status,
        )
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.force_close()
        return response


class ParseErrorServer(Server):
    __slots__ = ()

    def __call__(self):
        return ParseErrorRequestHandler(self, loop=self._loop, **self._kwargs)


class ParseErrorApplication(Application):
    """生产 ``web.Application``：把底层 Server 换成解析错误友好的实现。"""

    def _make_handler(self, *, loop=None, access_log_class=AccessLogger, **kwargs):
        # 对齐 aiohttp.Application._make_handler（对照本机 3.14.3 源码），
        # 只把最后的 Server 换成 ParseErrorServer。
        if not issubclass(access_log_class, AbstractAccessLogger):
            raise TypeError(
                "access_log_class must be subclass of "
                f"aiohttp.abc.AbstractAccessLogger, got {access_log_class!r}")
        self._set_loop(loop)
        self.freeze()
        kwargs["debug"] = self._debug
        kwargs["access_log_class"] = access_log_class
        if self._handler_args:
            for key, value in self._handler_args.items():
                kwargs[key] = value
        return ParseErrorServer(
            self._handle,
            request_factory=self._make_request,
            loop=self._loop,
            **kwargs,
        )
