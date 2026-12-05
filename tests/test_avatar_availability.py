"""Completed avatar metadata is not usable when the model directory is gone."""
import os
import tempfile
import unittest
from pathlib import Path

from server.avatar_routes import _avatar_available


class AvatarAvailabilityTest(unittest.TestCase):
    def test_missing_directory_is_unavailable(self):
        with tempfile.TemporaryDirectory() as root:
            self.assertFalse(_avatar_available(os.path.join(root, "missing")))

    def test_empty_directory_is_unavailable(self):
        with tempfile.TemporaryDirectory() as root:
            empty = Path(root) / "empty"
            empty.mkdir()
            self.assertFalse(_avatar_available(str(empty)))

    def test_directory_with_model_data_is_available(self):
        with tempfile.TemporaryDirectory() as root:
            ready = Path(root) / "ready"
            ready.mkdir()
            (ready / "latents.pt").write_bytes(b"x")
            self.assertTrue(_avatar_available(str(ready)))


if __name__ == "__main__":
    unittest.main()
