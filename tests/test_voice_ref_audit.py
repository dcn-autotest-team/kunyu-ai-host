"""scripts/voice_ref_audit.py 的纯函数回归（只用标准库）。

钉住两条经验规则（2026-12-23 实测）：
  * 带 ref_text 的 ICL 长参考（28.6s）会把整段 RTF 拉到 2.5x → 必须判 SLOW；
  * 不带 ref_text 的 x-vector 即使参考音频 28.6s 也不进 prompt → 必须判 OK。
"""
import importlib.util
import pathlib
import unittest

_PATH = pathlib.Path(__file__).resolve().parents[1] / "scripts" / "voice_ref_audit.py"
_spec = importlib.util.spec_from_file_location("voice_ref_audit", _PATH)
audit = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(audit)


class VoiceRefAuditTest(unittest.TestCase):
    def test_estimate_seconds_from_size(self):
        self.assertAlmostEqual(audit.estimate_seconds(48044), 1.0, places=2)
        self.assertEqual(audit.estimate_seconds(0), 0.0)

    def test_long_icl_is_slow_and_xvec_is_ok(self):
        voices = [
            {"name": "long_icl", "file_size": 1370958, "ref_text": "大家好"},
            {"name": "long_xvec", "file_size": 1370958},
            {"name": "normal_icl", "file_size": 130764, "ref_text": "大家好"},
            {"name": "six_sec_icl", "file_size": 290000, "ref_text": "大家好"},
            {"name": "warn_icl", "file_size": 254444, "ref_text": "大家好"},
        ]
        rows = {r["name"]: r for r in audit.audit_voices(voices)}
        self.assertEqual(rows["long_icl"]["verdict"], "SLOW")
        self.assertEqual(rows["long_icl"]["mode"], "icl")
        self.assertEqual(rows["long_xvec"]["verdict"], "OK")
        self.assertEqual(rows["long_xvec"]["mode"], "xvec")
        self.assertEqual(rows["normal_icl"]["verdict"], "OK")
        self.assertEqual(rows["six_sec_icl"]["verdict"], "SLOW")
        self.assertEqual(rows["warn_icl"]["verdict"], "WARN")

    def test_rows_sorted_slow_first(self):
        rows = audit.audit_voices([
            {"name": "a", "file_size": 130764, "ref_text": "x"},
            {"name": "b", "file_size": 1370958, "ref_text": "x"},
        ])
        self.assertEqual(rows[0]["name"], "b")


if __name__ == "__main__":
    unittest.main()
