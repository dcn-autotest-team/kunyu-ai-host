"""Run offline console-next screen-material text regressions (#915) with Node."""
from pathlib import Path
import shutil
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(shutil.which("node"), "Node required for console-next regressions")
class ConsoleNextMaterialText(unittest.TestCase):
    def test_offline_regressions(self):
        subprocess.run(["node", "--test", str(ROOT / "tests/console_next_material_text.test.cjs")],
                       check=True, cwd=ROOT, timeout=20)


if __name__ == "__main__":
    unittest.main()
