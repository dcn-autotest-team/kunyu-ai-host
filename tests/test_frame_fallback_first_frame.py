"""Offline regression for issue #890: degraded first-frame wait vs post-playback stall."""
from pathlib import Path
import shutil
import subprocess
import unittest


class FrameFallbackFirstFrame(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "Node required for frame fallback replay")
    def test_first_frame_wait_and_cancellation(self):
        replay = Path(__file__).with_name("frame_fallback_first_frame.cjs")
        subprocess.run(["node", "--test", str(replay)], check=True)
