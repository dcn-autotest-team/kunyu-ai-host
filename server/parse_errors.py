"""#524/#529：HTTP 解析层的 400 统一 JSON 外壳 + 可定位的单行 WARNING。

#529 只补一行日志的定位能力：加不解析查询的 ``path``（白名单字符），
``sample`` 只留查询参数名，任何查询值都不落盘。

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

# 日志只留定位信息：路径白名单、查询参数名前缀；任何查询值都不落盘。
_PATH_CHARS = frozenset(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789/-_."
)
_KEY_CHARS = frozenset(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_."
)
_PATH_LIMIT = 48
_SAMPLE_LIMIT = 16
_RAW_HEAD_BYTES = 128


def request_path(raw: bytes) -> str:
    """畸形请求的路径前缀：去 query，非白名单字符替换为 ``?``，最多 48 个。"""
    if not raw:
        return ""
    line = raw.split(b"\r\n", 1)[0].split(b"\n", 1)[0]
    parts = line.split()
    target = parts[1] if len(parts) >= 2 else line
    target = target.partition(b"?")[0].partition(b"#")[0]
    kept = []
    for char in target.decode("latin-1", "replace"):
        kept.append(char if char in _PATH_CHARS else "?")
        if len(kept) == _PATH_LIMIT:
            break
    return "".join(kept)


def request_sample(raw: bytes) -> str:
    """畸形请求的日志样本：只留查询参数名（值一律丢弃），最多 16 个字符。"""
    if not raw:
        return ""
    query = raw.partition(b"?")[2]
    if not query:
        return ""
    # 截到请求行结尾：样本不能混进后续 header。
    query = query.split(b" ", 1)[0].split(b"\r\n", 1)[0]
    names = []
    for pair in query.split(b"&"):
        # 没有 ``=`` 的整段无法区分键值，按值处理，直接丢弃。
        if b"=" not in pair:
            continue
        name = pair.split(b"=", 1)[0].decode("latin-1", "replace")
        if not name or any(char not in _KEY_CHARS for char in name):
            continue
        names.append(name)
        if len("&".join(names)) + len(names) >= _SAMPLE_LIMIT:
            break
    return "&".join(name + "=" for name in names)[:_SAMPLE_LIMIT]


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
        # 请求行；只在首块留请求行，避免后续块覆盖掉 path 和长度。
        if not getattr(self, "_last_raw_head", b""):
            self._last_raw_head = data[:_RAW_HEAD_BYTES]
            line = data.split(b"\r\n", 1)[0].split(b"\n", 1)[0]
            self._last_raw_len = len(line)
        super().data_received(data)

    def handle_error(self, request, status=500, exc=None, message=None):
        if (status < 500 and isinstance(exc, HttpProcessingError)
                and not request.writer.output_size):
            return self._malformed_request_response(status, exc)
        return super().handle_error(request, status, exc, message)

    def _malformed_request_response(self, status, exc):
        detail, field = _classify(exc)
        self.logger.warning(
            "[HTTP] malformed request rejected: status=%d path=%s len=%d sample=%s",
            status, request_path(getattr(self, "_last_raw_head", b"")) or "-",
            getattr(self, "_last_raw_len", 0),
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
