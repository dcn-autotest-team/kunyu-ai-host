import asyncio
import contextlib
from importlib.util import module_from_spec, spec_from_file_location
from io import StringIO
from pathlib import Path
import tempfile
import unittest
from PIL import Image

spec = spec_from_file_location("check_deck_runtime", Path(__file__).resolve().parents[1]/"scripts"/"check_deck_runtime.py")
probe = module_from_spec(spec)
spec.loader.exec_module(probe)


class DeckProbe(unittest.TestCase):
    def run_probe(self, colors=None, failure=None):
        seen = []
        async def convert(job, ext):
            seen.append(ext)
            if ext == failure:
                raise ValueError("synthetic converter failure")
            paths = []
            for i, color in enumerate(colors or probe.COLORS):
                p = job / (str(i)+".jpg")
                Image.new("RGB",(320,200),color).save(p)
                paths.append(p)
            return paths
        with tempfile.TemporaryDirectory() as temp, contextlib.redirect_stderr(StringIO()), contextlib.redirect_stdout(StringIO()):
            root=Path(temp)
            for ext in probe.FORMATS:
                (root / ("probe."+ext)).write_bytes(b"fixture")
            result=asyncio.run(probe.check(root, convert))
        self.assertEqual(seen, [".pptx", ".pdf"])
        return result

    def test_ordered_known_pixels_pass(self):
        self.assertEqual(self.run_probe(),0)

    def test_two_blank_jpegs_fail_even_with_the_right_page_count(self):
        self.assertEqual(self.run_probe(colors=[(0,0,0)]*2),1)

    def test_failure_is_not_hidden_by_working_pdf(self):
        self.assertEqual(self.run_probe(failure=".pptx"),1)

    def test_reversed_page_order_fails(self):
        self.assertEqual(self.run_probe(colors=probe.COLORS[::-1]),1)


if __name__=="__main__":
    unittest.main()
