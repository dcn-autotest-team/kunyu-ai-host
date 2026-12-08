"""CLI-level coverage contract. All files and unittest modules are temporary fixtures."""
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SPEECH = Path(__file__).resolve().parents[1] / 'scripts/speech_gate.py'
NAMES = ('test_speech_gate', 'test_tts_markdown_clean', 'test_caption_text_js', 'test_caption_static')
GOOD = """import unittest
class Cases(unittest.TestCase):
    def test_ok(self): self.assertTrue(True)
"""
CORPUS = """
    def test_corpus_diversity_and_no_leaks(self):
        for n in range(2):
            with self.subTest(category='fixture', index=n):
                self.assertTrue(True)
    def test_seeded_fuzz_never_leaks(self):
        for n in range(200):
            with self.subTest(index=n, src='example'):
                self.assertTrue(True)
"""
SKIP = """import unittest
@unittest.skip('test environment unavailable')
class Cases(unittest.TestCase):
    def test_skipped(self): self.fail()
"""


class SpeechGateCoverageTest(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root = Path(d.name)
        (self.root/'scripts').mkdir()
        (self.root/'tests').mkdir()
        (self.root/'tests/__init__.py').touch()
        (self.root/'tests/speech_corpus.py').write_text("CORPUS={'fixture':['x','y']}")
        shutil.copyfile(SPEECH, self.root/'scripts/speech_gate.py')
        for i, name in enumerate(NAMES):
            (self.root/'tests'/f'{name}.py').write_text(GOOD + (CORPUS if i == 0 else ''))

    def run_child(self):
        q = subprocess.run([sys.executable, 'scripts/speech_gate.py', '--timestamp', 'fixture',
                            '--quiet', '--out-dir', 'reports'], cwd=self.root, capture_output=True,
                           text=True, timeout=12, env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
        return q.returncode, json.loads((self.root/'reports/fixture.SPEECH-GATE.json').read_text())

    def test_all_skipped_not_reported_as_200_fuzz_passes(self):
        for n in NAMES:
            (self.root/'tests'/f'{n}.py').write_text(SKIP)
        rc, result = self.run_child()
        self.assertNotEqual(rc, 0)
        self.assertEqual((result['status'], result['fuzz_cases'], result['corpus_cases']), ('FAIL', 0, 0))
        self.assertTrue(any(t['status']=='skipped' for t in result['tests']))

    def test_one_partially_skipped_module_blocks_gate(self):
        (self.root/'tests'/f'{NAMES[-1]}.py').write_text(GOOD + ''.join(
            f"    @unittest.skip('missing renderer')\n    def test_optional_{n}(self): self.fail()\n"
            for n in range(8)))
        rc, result = self.run_child()
        self.assertNotEqual(rc, 0)
        self.assertEqual(sum(t['status']=='skipped' for t in result['tests']), 8)
        self.assertEqual(result['fuzz_cases'], 200)

    def test_reduced_fuzz_fixture_causes_failure_and_counts_observed_work(self):
        (self.root/'tests/test_speech_gate.py').write_text(GOOD+CORPUS.replace('range(200)', 'range(1)'))
        rc, result = self.run_child()
        self.assertNotEqual(rc, 0)
        self.assertEqual(result['fuzz_cases'], 1)

    def test_genuine_full_subtest_coverage_can_pass(self):
        rc, result = self.run_child()
        self.assertEqual((rc,result['status'],result['corpus_cases'],result['fuzz_cases']), (0,'PASS',2,200))
        self.assertEqual(len(result['tests']), 6)

    def test_timeout_is_a_written_failure_not_a_missing_artifact(self):
        old = list(sys.path)
        self.addCleanup(lambda: sys.path.__setitem__(slice(None), old))
        spec = importlib.util.spec_from_file_location('subject', self.root/'scripts/speech_gate.py')
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        args = ['gate','--timestamp','timeout','--quiet','--out-dir',str(self.root/'reports')]
        with patch.object(sys,'argv',args), patch.object(mod, 'git_version', return_value='file'), patch.object(
                mod.subprocess,'run', side_effect=subprocess.TimeoutExpired(['isolated fixture'],120)):
            self.assertNotEqual(mod.main(), 0)
        report = json.loads((self.root/'reports/timeout.SPEECH-GATE.json').read_text())
        self.assertEqual(report['status'], 'FAIL')
        self.assertEqual(report['returncode'], 124)
        self.assertEqual(report['fuzz_cases'], 0)
