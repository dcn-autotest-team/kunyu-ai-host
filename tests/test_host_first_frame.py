"""Replay the manual and one-click host entry points offline with a fake remote peer."""
from pathlib import Path
import shutil
import subprocess
import unittest


class HostFirstFrame(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "Node required for host frame replay")
    def test_first_frame_and_one_click(self):
        replay = Path(__file__).with_name("host_first_frame.cjs")
        subprocess.run(["node", "--test", str(replay)], check=True)
