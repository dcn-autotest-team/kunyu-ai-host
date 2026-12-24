"""Run recording session race regressions without a browser or live services."""
from pathlib import Path
import shutil
import subprocess
import unittest


class RecordingSessionRace(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "Node required for recording race replay")
    def test_recording_session_race(self):
        subprocess.run(
            ["node", "--test", str(Path(__file__).with_name("recording_session_race.test.cjs"))],
            check=True,
        )
