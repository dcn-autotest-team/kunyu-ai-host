"""#256 回归：源站自环的公网探活不得判失败。

用本机临时 HTTP 服务模拟现场：
- 公网正常 → pass；
- 公网 0 字节/超时、内网直连正常 → inconclusive（退出码 0，日志带 self-loop）；
- 两边都失败 → fail（退出码 2）；401 保留真实状态码；
- Basic Auth 凭据只从环境变量读、未配置 URL → 结构化 skip（退出码 0）；
- 显式探针 UA 避开 Cloudflare 对 Python-urllib 的 403 1010 拦截（#776）。
"""
import contextlib
import io
import json
import os
import sys
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts import public_entry_probe as probe_mod


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802 - http.server contract
        self.server.hits += 1
        status, body, delay = self.server.behavior(self, self.server.hits)
        if delay:
            time.sleep(delay)
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):  # silence test noise
        pass


def serve(behavior):
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    server.hits = 0
    server.behavior = behavior
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server


class PublicEntryProbeTest(unittest.TestCase):
    def setUp(self):
        self._servers = []

    def tearDown(self):
        for server in self._servers:
            server.shutdown()
            server.server_close()

    def _serve(self, behavior):
        server = serve(behavior)
        self._servers.append(server)
        return f"http://127.0.0.1:{server.server_address[1]}"

    def test_public_ok_is_pass(self):
        base = self._serve(lambda h, n: (200, b"<html>ok</html>", 0))
        result = probe_mod.classify(probe_mod.probe(base + "/console-next.html", timeout=2))
        self.assertEqual(result["verdict"], probe_mod.PASS)
        self.assertEqual(result["exit_code"], 0)

    def test_zero_byte_public_with_lan_fallback_is_inconclusive(self):
        # 模拟 hairpin：公网侧一直挂住；内网直连同一页面正常。
        stalled = self._serve(lambda h, n: (200, b"", 30))
        healthy = self._serve(lambda h, n: (200, b"x" * 2048, 0))
        public = probe_mod.probe(stalled + "/console-next.html", timeout=0.2, retries=2)
        fallback = probe_mod.probe(healthy + "/console-next.html", timeout=2)
        result = probe_mod.classify(public, fallback)
        self.assertEqual(result["verdict"], probe_mod.INCONCLUSIVE)
        self.assertEqual(result["exit_code"], 0)
        self.assertIn("self-loop", result["reason"])
        self.assertIn("外部节点", result["reason"])

    def test_empty_200_public_body_never_counts_as_pass(self):
        empty = self._serve(lambda h, n: (200, b"", 0))
        result = probe_mod.classify(probe_mod.probe(empty + "/page", timeout=2))
        self.assertNotEqual(result["verdict"], probe_mod.PASS)
        self.assertEqual(result["exit_code"], 0)

    def test_both_failed_is_fail(self):
        dead_public = self._serve(lambda h, n: (500, b"boom", 0))
        dead_fallback = self._serve(lambda h, n: (500, b"boom", 0))
        result = probe_mod.classify(
            probe_mod.probe(dead_public + "/page", timeout=2),
            probe_mod.probe(dead_fallback + "/page", timeout=2),
        )
        self.assertEqual(result["verdict"], probe_mod.FAIL)
        self.assertEqual(result["exit_code"], 2)

    def test_retry_recovers_after_transient_empty_response(self):
        flaky = self._serve(lambda h, n: (200, b"" if n == 1 else b"y" * 1024, 0))
        result = probe_mod.probe(flaky + "/page", timeout=2, retries=3)
        self.assertTrue(result["ok"])
        self.assertEqual(len(result["attempts"]), 2)

    def test_cli_exit_codes_and_self_loop_marker(self):
        stalled = self._serve(lambda h, n: (200, b"", 30))
        healthy = self._serve(lambda h, n: (200, b"x" * 64, 0))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = probe_mod.main([
                "--url", stalled + "/page", "--fallback-url", healthy + "/page",
                "--timeout", "0.2", "--retries", "1",
            ])
        self.assertEqual(code, 0)
        self.assertIn("INCONCLUSIVE", out.getvalue())
        self.assertIn("self-loop", out.getvalue())

        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = probe_mod.main(["--url", "http://127.0.0.1:1/never", "--timeout", "0.2"])
        self.assertEqual(code, 0)
        self.assertIn("INCONCLUSIVE", out.getvalue())

    def test_http_error_keeps_status_and_body(self):
        # 401/403 不是网络故障：status/bytes 要如实保留，不能被压成 000。
        denied = self._serve(
            lambda h, n: (401, b"Kunyu: authentication required\n", 0))
        result = probe_mod.probe(denied + "/page", timeout=2)
        self.assertEqual(result["final"]["status"], 401)
        self.assertEqual(result["final"]["bytes"],
                         len(b"Kunyu: authentication required\n"))
        self.assertFalse(result["ok"])
        verdict = probe_mod.classify(result)
        self.assertEqual(verdict["verdict"], probe_mod.INCONCLUSIVE)
        self.assertEqual(verdict["exit_code"], 0)
        self.assertIn("401", verdict["reason"])
        self.assertIn("认证", verdict["reason"])
        self.assertNotIn("self-loop", verdict["reason"])

    def test_basic_auth_env_turns_401_into_pass(self):
        # 公网入口有 Basic Auth 时，凭据只从环境变量读；401 → 200 才算 pass。
        behavior = lambda h, n: (  # noqa: E731 - 测试内联行为
            (200, b"x" * 4096, 0)
            if h.headers.get("Authorization", "").startswith("Basic ")
            else (401, b"Kunyu: authentication required\n", 0)
        )
        base = self._serve(behavior)
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"PROBE_AUTH": "kunyu:probe-secret"}):
            with contextlib.redirect_stdout(out):
                code = probe_mod.main([
                    "--url", base + "/console-next.html",
                    "--auth-env", "PROBE_AUTH", "--json",
                ])
        self.assertEqual(code, 0)
        payload = json.loads(out.getvalue())
        self.assertEqual(payload["verdict"], probe_mod.PASS)
        self.assertEqual(payload["public"]["final"]["status"], 200)
        self.assertNotIn("probe-secret", out.getvalue())

    def test_auth_env_without_colon_is_config_error(self):
        err = io.StringIO()
        with mock.patch.dict(os.environ, {"PROBE_AUTH": "kunyu-only-user"}):
            with contextlib.redirect_stderr(err):
                code = probe_mod.main([
                    "--url", "http://127.0.0.1:1/page",
                    "--auth-env", "PROBE_AUTH", "--timeout", "0.2",
                ])
        self.assertEqual(code, 2)
        self.assertIn("user:password", err.getvalue())

    def test_url_userinfo_is_redacted_in_output(self):
        result = probe_mod.probe(
            "http://probe-user:probe-pass@127.0.0.1:1/never", timeout=0.2)
        self.assertEqual(result["final"]["url"], "http://127.0.0.1:1/never")
        self.assertNotIn("probe-pass", json.dumps(result))

    def test_probe_sends_explicit_user_agent_not_python_urllib(self):
        seen = {}

        def behavior(h, n):
            seen["ua"] = h.headers.get("User-Agent", "")
            return (200, b"ok", 0)

        base = self._serve(behavior)
        result = probe_mod.probe(base + "/page", timeout=2)
        self.assertTrue(result["ok"])
        self.assertEqual(seen["ua"], probe_mod.DEFAULT_USER_AGENT)
        self.assertNotIn("urllib", seen["ua"].lower())

    def test_cloudflare_1010_ua_block_is_avoided_by_default(self):
        # Cloudflare 对默认 Python-urllib UA 返回 403 / error code: 1010；
        # 探针改发显式 UA 后应拿到 origin 的真实 401，而不是被边缘拦掉。
        def behavior(h, n):
            ua = h.headers.get("User-Agent", "")
            if ua.startswith("Python-urllib"):
                return (403, b"error code: 1010\n", 0)
            return (401, b"Kunyu: authentication required\n", 0)

        base = self._serve(behavior)
        result = probe_mod.probe(base + "/page", timeout=2)
        self.assertEqual(result["final"]["status"], 401)
        self.assertEqual(result["final"]["bytes"],
                         len(b"Kunyu: authentication required\n"))

    def test_cli_user_agent_override(self):
        seen = []

        def behavior(h, n):
            seen.append(h.headers.get("User-Agent", ""))
            return (200, b"ok", 0)

        base = self._serve(behavior)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = probe_mod.main([
                "--url", base + "/page", "--user-agent", "KunyuProbeTest/9",
                "--json",
            ])
        self.assertEqual(code, 0)
        self.assertEqual(seen[-1], "KunyuProbeTest/9")
        self.assertEqual(json.loads(out.getvalue())["verdict"], probe_mod.PASS)

    def test_empty_url_is_structured_skip(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = probe_mod.main(["--url", "  ", "--json"])
        self.assertEqual(code, 0)
        payload = json.loads(out.getvalue())
        self.assertEqual(payload["verdict"], probe_mod.SKIP)
        self.assertEqual(payload["exit_code"], 0)


if __name__ == "__main__":
    unittest.main()
