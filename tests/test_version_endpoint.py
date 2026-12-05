"""Build identity exposed at GET /api/version."""
import unittest
from unittest import mock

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


if __name__ == "__main__":
    unittest.main()
