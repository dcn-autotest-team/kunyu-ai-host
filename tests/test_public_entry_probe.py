"""#256 回归：源站自环的公网探活不得判失败。

用本机临时 HTTP 服务模拟三种现场：
- 公网正常 → pass；
- 公网 0 字节/超时、内网直连正常 → inconclusive（退出码 0，日志带 self-loop）；
- 两边都失败 → fail（退出码 2）。
"""
import contextlib
import io
import sys
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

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


if __name__ == "__main__":
    unittest.main()
