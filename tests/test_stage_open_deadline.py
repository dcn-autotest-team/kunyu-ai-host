"""Run receiver/startup regressions without a GPU, browser binary or live meeting."""
from pathlib import Path
import shutil
import subprocess
import unittest


class StageOpenDeadline(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "Node required for stage startup replay")
    def test_startup_and_media(self):
        subprocess.run(["node", "--test", str(Path(__file__).with_name("stage_open_deadline.cjs"))], check=True)
