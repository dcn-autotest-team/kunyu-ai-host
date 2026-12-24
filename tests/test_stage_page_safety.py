"""Run #882 stage page safety regressions without a browser or live service."""
from pathlib import Path
import shutil
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[1]


class StagePageSafety(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "Node required for stage page replay")
    def test_ws_reconnect_and_bitmap_cleanup(self):
        subprocess.run(["node", "--test", str(ROOT / "tests/stage_page_safety.test.cjs")],
                       check=True, cwd=ROOT)


if __name__ == "__main__":
    unittest.main()
