"""Voiceprint engine tests (web/assets/js/voiceprint.js).

Runs the pure JS functions through Node. ONNX inference is covered by the
browser smoke test on 150; here we pin the Kaldi-compatible FBank shape and
the cosine matching rules that the caption labels depend on.
"""
import json
import os
import shutil
import subprocess
import unittest
from pathlib import Path

MODULE = Path(__file__).resolve().parents[1] / "web" / "assets" / "js" / "voiceprint.js"

NODE_CODE = r"""
const V = require(process.env.VOICEPRINT_MODULE);
const pcm = new Float32Array(16000 * 5);
let x = 7;
for (let i = 0; i < pcm.length; i++) {
  x = (x * 1103515245 + 12345) & 0x7fffffff;
  pcm[i] = (x / 0x7fffffff) * 2 - 1;
}
for (let i = 1; i < pcm.length; i++) pcm[i] = pcm[i] * 0.3 + pcm[i - 1] * 0.7;
const fbank = V.computeFbank(pcm);
const shortFbank = V.computeFbank(new Float32Array(100));

function unit(i) {
  const v = new Float32Array(192);
  v[i] = 1;
  return v;
}
const mixed = new Float32Array(192);
mixed[0] = 0.8; mixed[1] = 0.6;
const norm = V.l2normalize(mixed);
const lib = [
  { id: 'a', name: 'A', embedding: unit(0) },
  { id: 'b', name: 'B', embedding: unit(1) },
];
console.log(JSON.stringify({
  length: fbank.length,
  first: [fbank[0], fbank[1], fbank[2], fbank[3], fbank[4]],
  last: fbank[fbank.length - 1],
  finite: Array.from(fbank).every(Number.isFinite),
  shortLength: shortFbank.length,
  norm: Math.sqrt(Array.from(norm).reduce((s, v) => s + v * v, 0)),
  cosineSelf: V.cosineSimilarity(norm, norm),
  matchA: V.matchSpeaker(norm, lib, 0.62),
  matchB: V.matchSpeaker(unit(1), lib, 0.62),
  below: V.matchSpeaker(unit(2), lib, 0.62),
}));
"""


@unittest.skipUnless(shutil.which("node"), "node not installed")
class VoiceprintJsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        env = dict(os.environ, VOICEPRINT_MODULE=str(MODULE))
        proc = subprocess.run(
            ["node", "-e", NODE_CODE], env=env, capture_output=True, text=True,
            timeout=20,
        )
        if proc.returncode != 0:
            raise AssertionError(proc.stderr)
        cls.data = json.loads(proc.stdout)

    def test_fbank_shape_and_values(self):
        self.assertEqual(self.data["length"], 39840)
        self.assertEqual(self.data["shortLength"], 0)
        self.assertTrue(self.data["finite"])
        expected = [0.036210305988788605, 0.4223636984825134, 0.8061241507530212,
                    1.291635, 1.434225]
        for got, want in zip(self.data["first"], expected):
            self.assertAlmostEqual(got, want, places=3)

    def test_l2_and_cosine(self):
        self.assertAlmostEqual(self.data["norm"], 1.0, places=5)
        self.assertAlmostEqual(self.data["cosineSelf"], 1.0, places=5)

    def test_match_speaker_threshold(self):
        self.assertTrue(self.data["matchA"]["matched"])
        self.assertEqual(self.data["matchA"]["name"], "A")
        self.assertTrue(self.data["matchB"]["matched"])
        self.assertEqual(self.data["matchB"]["name"], "B")
        # unit(2) 与库中两人都正交，低于阈值 → 未识别
        self.assertFalse(self.data["below"]["matched"])
        self.assertEqual(self.data["below"]["name"], "未识别")


if __name__ == "__main__":
    unittest.main()
