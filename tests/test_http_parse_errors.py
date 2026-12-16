"""#524 回归：解析层畸形请求 → 400 JSON + 单行 WARNING，不回显解析器原文。

aiohttp 在 middleware 之前就拒绝畸形请求行（未编码中文、行太长等），默认回
400 ``text/plain`` 并 echo 原始字节、打 ERROR + traceback。这里用真实
``ParseErrorApplication`` + 生产同序中间件起本机临时实例，用裸 socket 发畸形
请求（TestClient 发不出来），断言状态码/Content-Type/响应体/日志。
"""
import asyncio
import json
import re
import socket
import traceback
import unittest
from pathlib import Path

from aiohttp import web

from server.parse_errors import (ParseErrorApplication, _SAMPLE_LIMIT,
                                 request_path, request_sample)
from server.routes import (api_error_envelope_middleware,
                           json_content_type_middleware,
                           security_headers_middleware)

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent

RAW_CHINESE = b"/?q=\xe5\x90\x8c\xe6\xad\xa5\xe6\xb5\x8b\xe8\xaf\x95"  # 未编码中文
LONG_QUERY = b"/?q=" + b"A" * 10240                                  # 超长请求行
ENCODED_CHINESE = b"/api/fixture/echo?q=%E5%90%8C%E6%AD%A5%E6%B5%8B%E8%AF%95&kind=test"
SHORT_INVALID_ESCAPES = (b"/api/fixture/echo?q=%E4%", b"/api/fixture/echo?a=%ZZ")


def _raw_request(port, target, timeout=5.0):
    """按 HTTP/1.1 裸发一个 GET，按 Content-Length 收完即断开。

    畸形请求的 400 会 force_close；合法请求可能仍 keep-alive，所以不能死等 EOF。
    """
    raw = b""
    with socket.create_connection(("127.0.0.1", port), timeout=timeout) as sock:
        sock.sendall(b"GET " + target +
                     b" HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n")
        while True:
            head, sep, rest = raw.partition(b"\r\n\r\n")
            if sep:
                length = 0
                for line in head.decode("latin-1").split("\r\n")[1:]:
                    key, _, value = line.partition(":")
                    if key.strip().lower() == "content-length":
                        length = int(value.strip())
                if len(rest) >= length:
                    raw = head + sep + rest
                    break
            try:
                chunk = sock.recv(65536)
            except socket.timeout:
                break
            if not chunk:
                break
            raw += chunk
    head, _, body = raw.partition(b"\r\n\r\n")
    lines = head.decode("latin-1").split("\r\n")
    status = int(lines[0].split()[1])
    headers = {}
    for line in lines[1:]:
        if ":" in line:
            key, value = line.split(":", 1)
            headers[key.strip().lower()] = value.strip()
    return status, headers, body


class ParseErrorServerTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        async def echo(request):
            return web.json_response(
                {"code": 0, "data": {"total": len(request.query)}})

        # 生产 app.py 的同序中间件：安全头 → 错误信封 → （测试不配令牌，
        # 鉴权放行）→ JSON 闸门。解析层错误早于它们，用来证明互不干扰。
        app = ParseErrorApplication()
        app.middlewares.append(security_headers_middleware)
        app.middlewares.append(api_error_envelope_middleware)
        app.middlewares.append(json_content_type_middleware)
        app.router.add_get("/api/fixture/echo", echo)
        self.app = app
        self.runner = web.AppRunner(app)
        await self.runner.setup()
        self.site = web.TCPSite(self.runner, "127.0.0.1", 0)
        await self.site.start()
        self.port = self.site._server.sockets[0].getsockname()[1]
        self.addAsyncCleanup(self.runner.cleanup)

    # ── 畸形请求：400 JSON，不回显原文，日志单行无 traceback ──────────
    async def test_malformed_requests_are_json_400_with_one_warning(self):
        for target, detail, field in ((RAW_CHINESE, "invalid query string", "query"),
                                      (LONG_QUERY, "request line too long", "request")):
            with self.assertLogs("aiohttp.server", level="WARNING") as logs:
                status, headers, body = await asyncio.to_thread(
                    _raw_request, self.port, target)
            self.assertEqual(status, 400, target[:40])
            self.assertTrue(headers.get("content-type", "").startswith("application/json"),
                            headers.get("content-type"))
            payload = json.loads(body)
            self.assertEqual(payload["error"], "bad_request")
            self.assertEqual(payload["status"], 400)
            self.assertEqual(payload["detail"], detail)
            self.assertEqual(payload["field"], field)
            # 不回显解析器原文 / 原始查询
            self.assertNotIn("Invalid char", body.decode())
            self.assertNotIn("Got more than", body.decode())
            self.assertNotIn(b"\\xe5", body)
            self.assertNotIn(b"A" * 20, body)

            self.assertEqual(len(logs.records), 1)
            record = logs.records[0]
            self.assertEqual(record.levelname, "WARNING")
            self.assertIsNone(record.exc_info)
            message = record.getMessage()
            self.assertNotIn("Traceback", message)
            self.assertLessEqual(len(message), 120, message)
            self.assertNotIn("Invalid char", message)
            self.assertNotIn("Got more than", message)
            self.assertTrue(message.startswith("[HTTP] malformed request rejected"), message)
            self.assertNotIn(b"\\xe5".decode("latin-1"), message)
            self.assertLessEqual(message.count("A"), 16, message)

    # ── 对照：合法查询 200，行为与日志不变 ──────────────────────────
    async def test_normal_queries_stay_200_and_quiet(self):
        with self.assertNoLogs("aiohttp.server", level="WARNING"):
            status, _, body = await asyncio.to_thread(
                _raw_request, self.port, ENCODED_CHINESE)
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(body)["data"]["total"], 2)
            # 当前 aiohttp 接受这两个百分号写法（都是合法 URL 字符）；修后不变。
            for target in SHORT_INVALID_ESCAPES:
                status, _, body = await asyncio.to_thread(
                    _raw_request, self.port, target)
                self.assertEqual(status, 200, target)
                self.assertEqual(json.loads(body)["data"]["total"], 1)

    # ── 回归：真实处理器异常仍是 ERROR + traceback（不关闭全局日志） ──
    async def test_internal_errors_keep_error_and_traceback(self):
        async def boom(_request):
            raise RuntimeError("真实内部错误")

        app = ParseErrorApplication()
        app.router.add_get("/boom", boom)
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        self.addAsyncCleanup(runner.cleanup)
        port = site._server.sockets[0].getsockname()[1]
        try:
            with self.assertLogs("aiohttp.server", level="ERROR") as logs:
                status, _, body = await asyncio.to_thread(
                    _raw_request, port, b"/boom")
        finally:
            await site.stop()

        self.assertEqual(status, 500)
        self.assertEqual(len(logs.records), 1)
        record = logs.records[0]
        self.assertIsNotNone(record.exc_info)
        formatted = "".join(traceback.format_exception(*record.exc_info))
        self.assertIn("Traceback", formatted)
        self.assertIn("RuntimeError", formatted)


    async def test_malformed_log_keeps_distinct_paths_and_redacts_values(self):
        targets = (
            b"/api/history/meetings?token=SECRET&x=\x01",
            b"/api/kb/ask?token=SECRET&x=\x01",
            b"/kunyu/index.html?token=SECRET&x=\x01",
        )
        messages = []
        for target in targets:
            with self.assertLogs("aiohttp.server", level="WARNING") as logs:
                status, _headers, _body = await asyncio.to_thread(
                    _raw_request, self.port, target)
            self.assertEqual(status, 400, target[:40])
            self.assertEqual(len(logs.records), 1)
            record = logs.records[0]
            self.assertIsNone(record.exc_info)
            message = record.getMessage()
            messages.append(message)
            self.assertLessEqual(len(message), 120, message)
            self.assertEqual(len(message.splitlines()), 1, message)
            self.assertNotIn("SECRET", message)
            self.assertIn("sample=token=", message)
        paths = [re.search(r"path=([^ ]+)", message).group(1)
                 for message in messages]
        self.assertEqual(paths, ["/api/history/meetings", "/api/kb/ask",
                                 "/kunyu/index.html"])
        self.assertEqual(len(set(paths)), 3)

    # ── 纯函数：路径白名单、样本只留键名 ────────────────────────────
    def test_request_path_drops_query_and_escapes_non_whitelist(self):
        self.assertEqual(request_path(b""), "")
        self.assertEqual(
            request_path(b"GET /api/kb/ask?q=1 HTTP/1.1\r\n"),
            "/api/kb/ask")
        self.assertEqual(
            request_path(b"GET /api/history/meetings?token=SECRET HTTP/1.1\r\n"),
            "/api/history/meetings")
        self.assertEqual(
            request_path(b"GET /kunyu/index.html HTTP/1.1\r\n"),
            "/kunyu/index.html")
        self.assertEqual(
            request_path(b"GET /api/a\x01b#frag HTTP/1.1\r\n"), "/api/a?b")
        long_path = b"GET /" + b"a" * 80 + b" HTTP/1.1\r\n"
        self.assertEqual(len(request_path(long_path)), 48)

    def test_request_sample_keeps_only_query_keys_and_no_values(self):
        self.assertEqual(request_sample(b""), "")
        self.assertEqual(request_sample(b"/?q=%E4%BD%A0&x=1"), "q=&x=")
        self.assertEqual(request_sample(b"/?q=AAAAAAAAAAAAAAAAAAAAAAAA"), "q=")
        self.assertEqual(request_sample(b"/?token=SECRET"), "token=")
        self.assertEqual(request_sample(b"/?SECRET"), "")
        self.assertEqual(request_sample(b"/?to\x01ken=v&ok=1"), "ok=")
        # CRLF 截断 + 控制字符丢弃：样本不越过请求行、不混进 header。
        self.assertEqual(request_sample(b"/?\x00\r\nq=1\x1b"), "")
        self.assertEqual(request_sample(b"/?q=1 HTTP/1.1\r\nHost: x"), "q=")
        self.assertEqual(request_sample(b"//garbage"), "")
        self.assertLessEqual(
            len(request_sample(b"/?a=1&bb=2&ccc=3&dddd=4&eeeee=5")),
            _SAMPLE_LIMIT)

    # ── 接线：生产 app.py 必须用 ParseErrorApplication ──────────────
    def test_app_uses_parse_error_application(self):
        app_py = (REPO_ROOT / "app.py").read_text(encoding="utf-8")
        self.assertRegex(app_py, re.compile(r"appasync = ParseErrorApplication\("))
        self.assertNotIn("appasync = web.Application(", app_py)


if __name__ == "__main__":
    unittest.main()
