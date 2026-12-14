"""#262 路由级回归：GET /api/admin/metrics/history 的参数校验与窗口回显。

本文件 import aiohttp（起临时 TestServer），不进 scripts/ci_static_modules.txt
的免服务静态门；纯参数逻辑的免服务用例见 tests/test_metrics_params.py。
"""
import sys
import unittest
from pathlib import Path
from unittest import mock

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from server import monitor_routes, metrics_store  # noqa: E402


class MetricsHistoryParamsRouteTest(unittest.IsolatedAsyncioTestCase):
    """#262：非法参数 400，合法参数 200 且窗口与请求一致。"""

    async def asyncSetUp(self):
        app = web.Application()
        app.router.add_get("/api/admin/metrics/history",
                           monitor_routes.metrics_history)
        self.client = TestClient(TestServer(app))
        await self.client.start_server()

    async def asyncTearDown(self):
        await self.client.close()

    async def test_invalid_params_are_rejected_with_400(self):
        for query in ("minutes=abc", "points=abc", "minutes=0",
                      "hours=3", "minutes=5&minutes=6"):
            resp = await self.client.get(
                f"/api/admin/metrics/history?{query}")
            body = await resp.json()
            self.assertEqual(resp.status, 400, query)
            self.assertEqual(body["code"], "invalid_params", query)
            self.assertTrue(body["message"], query)

    async def test_valid_params_echo_the_requested_window(self):
        with mock.patch.object(metrics_store, "_DB_PATH", None):
            resp = await self.client.get(
                "/api/admin/metrics/history?minutes=180&points=240")
            self.assertEqual(resp.status, 200)
            data = (await resp.json())["data"]
            self.assertEqual(data["window"], {"minutes": 180, "points": 240})

            resp = await self.client.get("/api/admin/metrics/history")
            self.assertEqual(resp.status, 200)
            data = (await resp.json())["data"]
            self.assertEqual(data["window"], {"minutes": 120, "points": 240})


if __name__ == "__main__":
    unittest.main()
