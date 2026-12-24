"""Issue #909 show-agent / stage-control regressions (pure node:vm, no services)."""
from pathlib import Path
import shutil
import subprocess
import unittest


class ShowAgentIssue909(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "Node required for show-agent replay")
    def test_issue909_regressions(self):
        subprocess.run(
            ["node", "--test", str(Path(__file__).with_name("show_agent_issue909.cjs"))],
            check=True,
        )
