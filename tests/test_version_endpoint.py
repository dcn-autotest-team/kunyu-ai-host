"""Build identity exposed at GET /api/version."""
import unittest
from types import SimpleNamespace
from unittest import mock

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from server import monitor_routes


class VersionInfoTest(unittest.TestCase):
    def setUp(self):
        monitor_routes._VERSION_CACHE = None

    def tearDown(self):
        monitor_routes._VERSION_CACHE = None

    def _info(self, root_version, web_version, head):
        def read_text(path):
            return web_version if path.parent.name == "web" else root_version

        with mock.patch.object(monitor_routes, "_read_text", side_effect=read_text), \
                mock.patch.object(monitor_routes, "_git_head", return_value=head):
            return monitor_routes._version_info()

    def test_matching_version_and_head_are_consistent(self):
        head = "abc123def456"
        info = self._info(head + "-hotfix", head, head)
        self.assertEqual(info["version"], head + "-hotfix")
        self.assertEqual(info["git_head"], head)
        self.assertTrue(info["consistent"])
        self.assertEqual(info["source"], "git")

    def test_stale_version_is_reported_as_inconsistent(self):
        info = self._info("oldcommit-audio", "oldcommit-audio", "newcommit")
        self.assertFalse(info["consistent"])
        self.assertEqual(info["web_version"], "oldcommit-audio")

    def test_snapshot_without_git_is_not_claimed_consistent(self):
        info = self._info("620b943-snapshot", "620b943-snapshot", "")
        self.assertFalse(info["consistent"])
        self.assertEqual(info["source"], "snapshot")


class VersionEndpointTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        monitor_routes._VERSION_CACHE = None
        app = web.Application()
        app["opt"] = SimpleNamespace(
            model="remote_m150", avatar_id="a36", tts="omnitts", listenport=8010,
        )
        app.router.add_get("/api/version", monitor_routes.version)
        self.client = TestClient(TestServer(app))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    async def test_endpoint_returns_build_and_runtime_identity(self):
        resp = await self.client.get("/api/version")
        self.assertEqual(resp.status, 200)
        body = await resp.json()
        self.assertEqual(body["code"], 0)
        data = body["data"]
        for key in ("version", "web_version", "git_head", "consistent", "source"):
            self.assertIn(key, data)
        self.assertEqual(data["model"], "remote_m150")
        self.assertEqual(data["avatar_id"], "a36")
        self.assertEqual(data["listenport"], 8010)


if __name__ == "__main__":
    unittest.main()
